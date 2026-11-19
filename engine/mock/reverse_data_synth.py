# Файл: engine/mock/reverse_data_synth.py
# -*- coding: utf-8 -*-
"""
Координатор обратного синтеза данных для таблиц-источников по результату CTAS:
- Обход цепочки CTAS и CTE сверху вниз с вызовом _solve_query_node.
- Умное слияние (Upsert / Diamond Merge) неконфликтующих строк по ключу (id / *_id),
  включая слияние JSON-полей по ключам из разных веток графа.
- Делегирует самопроверку и итеративное дообогащение с Сыщиком в reverse_enrichment_loop.py.
"""

import json
from typing import Any, Dict, List, Optional, Set, Tuple
import sqlglot
from sqlglot import exp

from engine.core.predicate_rules import extract_alias_map, split_and
from engine.mock.reverse_enrichment_loop import (
    _run_detective_enrichment_loop,
    _verify_proposals_in_duckdb,
)
from engine.mock.reverse_expr_solver import _parse_json_dict_safe, _unwrap, _values_match
from engine.mock.reverse_select_solver import (
    _find_non_reversible_in_expr,
    _solve_query_node,
    find_non_reversible_output_columns,
)


def _detect_non_reversible_constructs(ast_list: List[exp.Expression], dialect: str = "postgres") -> List[str]:
    warnings: List[str] = []
    seen: Set[str] = set()
    for root_ast in ast_list:
        for r in _find_non_reversible_in_expr(root_ast, dialect):
            if r not in seen:
                seen.add(r)
                warnings.append(r)
    return warnings


def _normalize_inline_subqueries_into_ctes(root_ast: exp.Expression) -> List[Tuple[str, exp.Expression]]:
    synthetic_ctes: List[Tuple[str, exp.Expression]] = []
    counter = 0

    for sel in list(root_ast.find_all(exp.Select)):
        from_c = sel.args.get("from_") or sel.args.get("from")
        if from_c and isinstance(from_c.this, exp.Subquery) and from_c.this.this is not None:
            counter += 1
            syn_name = f"__inline_subq_{counter}"
            sub_q = from_c.this.this.copy()
            al_name = from_c.this.alias or syn_name
            synthetic_ctes.append((syn_name, sub_q))
            from_c.set("this", sqlglot.exp.table_(syn_name, alias=al_name))

        for jn in sel.args.get("joins") or []:
            if isinstance(jn.this, exp.Subquery) and jn.this.this is not None:
                counter += 1
                syn_name = f"__inline_subq_{counter}"
                sub_q = jn.this.this.copy()
                al_name = jn.this.alias or syn_name
                synthetic_ctes.append((syn_name, sub_q))
                jn.set("this", sqlglot.exp.table_(syn_name, alias=al_name))

    return synthetic_ctes


def _extract_anti_predicates_by_table(ast_list: List[exp.Expression]) -> Dict[str, List[exp.Expression]]:
    anti_by_tbl: Dict[str, List[exp.Expression]] = {}

    for root_ast in ast_list:
        for not_node in root_ast.find_all(exp.Not):
            inner = _unwrap(not_node.this)
            if isinstance(inner, exp.Exists):
                sub_q = _unwrap(inner.this.this if isinstance(inner.this, exp.Subquery) else inner.this)
                if isinstance(sub_q, exp.Select):
                    sub_alias_map = extract_alias_map(sub_q)
                    if not sub_alias_map:
                        continue
                    where_c = sub_q.args.get("where")
                    for wp in split_and(where_c.this if where_c else None):
                        u_wp = _unwrap(wp)
                        if u_wp is None:
                            continue
                        cols_in_wp = list(u_wp.find_all(exp.Column))
                        lits_in_wp = list(u_wp.find_all(exp.Literal))
                        if len(cols_in_wp) == 1 and lits_in_wp:
                            c_node = cols_in_wp[0]
                            t_al = (c_node.table or "").lower()
                            target_t = (
                                sub_alias_map[t_al]["table"]
                                if t_al in sub_alias_map
                                else next(iter(sub_alias_map.values()))["table"]
                            )
                            clean_wp = u_wp.copy()
                            for c_sub in clean_wp.find_all(exp.Column):
                                c_sub.set("table", None)
                            anti_by_tbl.setdefault(target_t, []).append(clean_wp)
    return anti_by_tbl


def _infer_cte_col_defs(
    first_sel: exp.Select,
    local_cols: Dict[str, Set[str]],
    local_defs: Dict[str, List[Dict[str, str]]],
) -> Tuple[Set[str], List[Dict[str, str]]]:
    c_alias_map = extract_alias_map(first_sel)
    type_lookup: Dict[str, str] = {}
    for m_info in c_alias_map.values():
        for c_def in local_defs.get(m_info["table"], []):
            type_lookup.setdefault(c_def["name"].lower(), c_def.get("type", "VARCHAR(100)"))

    c_cols: List[str] = []
    c_defs: List[Dict[str, str]] = []

    for p in first_sel.expressions:
        if isinstance(p, exp.Star) or (isinstance(p, exp.Column) and isinstance(p.this, exp.Star)):
            for m_info in c_alias_map.values():
                for sc_def in local_defs.get(m_info["table"], []):
                    sc = sc_def["name"].lower()
                    if sc not in c_cols:
                        c_cols.append(sc)
                        c_defs.append({"name": sc, "type": sc_def.get("type", "VARCHAR(100)")})
        else:
            al = (p.alias_or_name or "").lower()
            if not al or al == "*" or al in c_cols:
                continue
            inner = _unwrap(p.this if isinstance(p, exp.Alias) else p)
            inferred_tp = type_lookup.get(al)
            if not inferred_tp and isinstance(inner, exp.Column) and inner.name:
                inferred_tp = type_lookup.get(inner.name.lower())
            if not inferred_tp:
                if isinstance(inner, exp.Count) or al == "id" or al.endswith(("_id", "_cnt", "_qty", "_flg", "rn")):
                    inferred_tp = "INTEGER"
                elif isinstance(inner, (exp.Sum, exp.Avg, exp.Add, exp.Sub, exp.Mul, exp.Div)) or any(
                    w in al for w in ("amount", "sum", "price", "total", "salary", "rate", "cost", "val")
                ):
                    inferred_tp = "DECIMAL(12, 2)"
                elif al.endswith(("_dt", "_date", "_month")):
                    inferred_tp = "DATE"
                else:
                    inferred_tp = "VARCHAR(100)"
            c_cols.append(al)
            c_defs.append({"name": al, "type": inferred_tp})

    return set(c_cols), c_defs


def _cells_or_json_compatible(v1: Any, v2: Any) -> Tuple[bool, Any]:
    if _values_match(v1, v2):
        return True, v1
    j1, j2 = _parse_json_dict_safe(v1), _parse_json_dict_safe(v2)
    if j1 is not None and j2 is not None:
        shared_k = set(j1.keys()) & set(j2.keys())
        if all(_values_match(j1[k], j2[k]) for k in shared_k):
            merged = {**j1, **j2}
            return True, json.dumps(merged, ensure_ascii=False)
    return False, v1


def _merge_compatible_rows_by_key(
    rows: List[Dict[str, Any]],
    col_defs: List[Dict[str, str]],
) -> Tuple[List[Dict[str, Any]], int]:
    if len(rows) <= 1:
        return rows, 0

    col_names = [c["name"].lower() for c in (col_defs or [])]
    key_candidates = [c for c in col_names if c == "id" or c.endswith("_id")]
    if not key_candidates and col_names:
        key_candidates = [col_names[0]]

    merged_list: List[Dict[str, Any]] = []
    merged_count = 0

    for r in rows:
        r_copy = dict(r)
        if r_copy.get("__no_key_merge__"):
            merged_list.append(r_copy)
            continue

        r_locked = set(r_copy.get("__locked_cols__") or [])
        if not r_locked:
            merged_list.append(r_copy)
            continue

        key_col = next(
            (kc for kc in key_candidates if kc in r_locked and r_copy.get(kc) not in (None, "")),
            None,
        )
        if not key_col:
            merged_list.append(r_copy)
            continue

        key_val = r_copy.get(key_col)
        target_existing: Optional[Dict[str, Any]] = None
        merged_common_vals: Dict[str, Any] = {}

        for ex in merged_list:
            if ex.get("__no_key_merge__"):
                continue
            ex_locked = set(ex.get("__locked_cols__") or [])
            if key_col not in ex_locked or not _values_match(ex.get(key_col), key_val):
                continue
            common_locked = ex_locked & r_locked
            ok_all = True
            temp_merged: Dict[str, Any] = {}
            for c in common_locked:
                ok_c, m_val = _cells_or_json_compatible(ex.get(c), r_copy.get(c))
                if not ok_c:
                    ok_all = False
                    break
                temp_merged[c] = m_val
            if ok_all:
                target_existing = ex
                merged_common_vals = temp_merged
                break

        if target_existing is not None:
            ex_locked = set(target_existing.get("__locked_cols__") or [])
            for c_comm, v_comm in merged_common_vals.items():
                target_existing[c_comm] = v_comm
            for c_l in r_locked:
                if c_l not in ex_locked and c_l in r_copy:
                    target_existing[c_l] = r_copy[c_l]
            target_existing["__locked_cols__"] = list(ex_locked | r_locked)
            merged_count += 1
        else:
            merged_list.append(r_copy)

    return merged_list, merged_count


def _build_step_sql_preview(
    step_res: Dict[str, List[Dict[str, Any]]],
    local_defs: Dict[str, List[Dict[str, str]]],
    build_sql_fn: Any,
) -> str:
    sql_chunks: List[str] = []
    for k_tbl, k_rows in step_res.items():
        if not k_rows:
            continue
        disp_tbl = k_tbl.replace("__inline_subq_", "inline_subquery_")
        clean_rows = [{k: v for k, v in r.items() if not str(k).startswith("_")} for r in k_rows]
        if not clean_rows:
            continue
        cols_meta = local_defs.get(k_tbl)
        if not cols_meta:
            first_keys = list(clean_rows[0].keys())
            cols_meta = [{"name": k, "type": "VARCHAR(100)"} for k in first_keys]
        ins_sql = build_sql_fn(disp_tbl, cols_meta, clean_rows, include_create=False)
        if ins_sql.strip():
            sql_chunks.append(ins_sql.strip())
    return "\n\n".join(sql_chunks)


def synthesize_reverse_dependencies(
    engine: Any,
    target_table: str,
    target_rows: List[Dict[str, Any]],
    working_tables: Optional[List[Dict[str, Any]]],
    schema_snapshot: Dict[str, Any],
    direct_srcs: List[str],
    exclusive_srcs: List[str],
    shared_srcs: List[Dict[str, Any]],
    generate_random_fn: Any,
    build_sql_fn: Any,
) -> Dict[str, Any]:
    target_low = (target_table or "").strip().lower()
    filter_hints = schema_snapshot.get("filter_hints") or {}

    wt_map: Dict[str, Dict[str, Any]] = {}
    for t in (working_tables or schema_snapshot.get("tables") or []):
        if t.get("table_name"):
            wt_map[t["table_name"].strip().lower()] = t

    new_target_rows: List[Dict[str, Any]] = []
    for r in target_rows or []:
        if r.get("_readonly"):
            continue
        clean_r = {k: v for k, v in r.items() if not str(k).startswith("_")}
        if any(v is not None and str(v).strip() != "" for v in clean_r.values()):
            new_target_rows.append(clean_r)

    rows_cnt = len(new_target_rows)
    if rows_cnt == 0 or (not exclusive_srcs and not direct_srcs):
        return {
            "target_table": target_low,
            "target_query_sql": engine.queries.get(target_low, ""),
            "target_rows_count": 0,
            "direct_sources": direct_srcs,
            "exclusive_sources": exclusive_srcs,
            "skipped_shared_sources": shared_srcs,
            "proposals": [],
            "verification": {"ok": True, "matched_rows": 0, "total_new_rows": 0},
            "warnings": [],
            "reasoning_steps": [],
        }

    cols_by_table: Dict[str, Set[str]] = {
        t_name: {c["name"].lower() for c in (t_meta.get("columns") or [])}
        for t_name, t_meta in wt_map.items()
    }
    col_defs_by_table: Dict[str, List[Dict[str, str]]] = {
        t_name: (t_meta.get("columns") or [{"name": "id", "type": "INTEGER"}])
        for t_name, t_meta in wt_map.items()
    }
    existing_rows_by_table: Dict[str, List[Dict[str, Any]]] = {
        t_name: [
            {k: v for k, v in er.items() if not str(k).startswith("_")}
            for er in (t_meta.get("rows") or [])
        ]
        for t_name, t_meta in wt_map.items()
    }

    all_q_ordered = [q.lower() for q in engine.queries.keys()]
    candidate_ctas_set = {s for s in (set(exclusive_srcs) | set(direct_srcs)) if s in engine.queries}
    ctas_chain: List[str] = [target_low] + [
        q for q in reversed(all_q_ordered) if q in candidate_ctas_set and q != target_low
    ]

    chain_asts: List[exp.Expression] = []
    known_query_asts: Dict[str, exp.Expression] = {}
    upstream_non_rev: Dict[str, Dict[str, str]] = {}

    for q_n, q_sql in engine.queries.items():
        try:
            q_ast = sqlglot.parse_one(q_sql, read=engine.dialect)
            q_body = q_ast.copy()
            q_body.set("with_", None)
            q_body.set("with", None)
            known_query_asts[q_n.lower()] = q_body
            for cte in q_ast.find_all(exp.CTE):
                known_query_asts[cte.alias_or_name.lower()] = cte.this
        except Exception:
            pass

    for q_n in reversed(ctas_chain):
        if q_n in engine.queries:
            try:
                chain_asts.append(sqlglot.parse_one(engine.queries[q_n], read=engine.dialect))
                q_nr = find_non_reversible_output_columns(
                    engine.queries[q_n], engine.dialect, upstream_non_rev
                )
                if q_nr:
                    upstream_non_rev[q_n] = q_nr
            except Exception:
                pass
    chain_asts.reverse()
    target_non_rev_cols = upstream_non_rev.get(target_low, {})

    anti_preds_by_table = _extract_anti_predicates_by_table(chain_asts)
    synth_warnings = _detect_non_reversible_constructs(chain_asts, engine.dialect)

    desired_by_node: Dict[str, List[Dict[str, Any]]] = {target_low: new_target_rows}
    reasoning_steps: List[Dict[str, Any]] = []

    for curr_ctas in ctas_chain:
        raw_desired = desired_by_node.get(curr_ctas)
        if not raw_desired or curr_ctas not in engine.queries:
            continue

        curr_desired, _ = _merge_compatible_rows_by_key(
            raw_desired, col_defs_by_table.get(curr_ctas, [])
        )
        desired_by_node[curr_ctas] = curr_desired

        raw_ctas_sql = engine.queries[curr_ctas]
        root_ast = sqlglot.parse_one(raw_ctas_sql, read=engine.dialect).copy()
        inline_subq_ctes = _normalize_inline_subqueries_into_ctes(root_ast)

        cte_list = list(root_ast.find_all(exp.CTE))
        ordered_cte_pairs: List[Tuple[str, exp.Expression]] = []
        for cte in cte_list:
            ordered_cte_pairs.append((cte.alias_or_name.lower(), cte.this))
        for syn_name, syn_ast in inline_subq_ctes:
            ordered_cte_pairs.append((syn_name, syn_ast))

        cte_asts: Dict[str, exp.Expression] = {}
        local_cols = dict(cols_by_table)
        local_defs = dict(col_defs_by_table)

        for c_name, c_expr in ordered_cte_pairs:
            cte_asts[c_name] = c_expr
            known_query_asts[c_name] = c_expr
            first_sel = c_expr if isinstance(c_expr, exp.Select) else c_expr.find(exp.Select)
            if first_sel:
                c_col_set, c_col_defs = _infer_cte_col_defs(first_sel, local_cols, local_defs)
                local_cols[c_name] = c_col_set
                local_defs[c_name] = c_col_defs

        main_body = root_ast.copy()
        main_body.set("with_", None)
        main_body.set("with", None)

        exclusive_with_ctes = set(exclusive_srcs) | set(cte_asts.keys())
        intermediate_nodes = set(ctas_chain) | set(cte_asts.keys())

        main_events: List[Dict[str, str]] = []
        step_res = _solve_query_node(
            main_body,
            curr_desired,
            local_cols,
            local_defs,
            existing_rows_by_table,
            exclusive_with_ctes,
            intermediate_nodes,
            filter_hints,
            anti_preds_by_table,
            generate_random_fn,
            step_events=main_events,
            dialect=engine.dialect,
            known_query_asts=known_query_asts,
        )
        out_summary_parts: List[str] = []
        for k_tbl, k_rows in step_res.items():
            desired_by_node.setdefault(k_tbl, []).extend(k_rows)
            disp_k = k_tbl.replace("__inline_subq_", "подзапрос #")
            out_summary_parts.append(f"{disp_k}: {len(k_rows)} стр.")

        try:
            main_query_sql = engine._format_ast(main_body) if hasattr(engine, "_format_ast") else main_body.sql(engine.dialect, pretty=True)
        except Exception:
            main_query_sql = raw_ctas_sql

        reasoning_steps.append({
            "step_num": len(reasoning_steps) + 1,
            "node_name": curr_ctas,
            "node_kind": "ctas",
            "input_rows_count": len(curr_desired),
            "output_summary": ", ".join(out_summary_parts) if out_summary_parts else "нет выходных строк",
            "events": main_events,
            "query_sql": main_query_sql,
            "step_sql": _build_step_sql_preview(step_res, local_defs, build_sql_fn),
        })

        for c_name, _ in reversed(ordered_cte_pairs):
            if c_name in desired_by_node and c_name in cte_asts:
                cte_raw = desired_by_node.pop(c_name)
                cte_desired, _ = _merge_compatible_rows_by_key(cte_raw, local_defs.get(c_name, []))
                cte_events: List[Dict[str, str]] = []
                sub_res = _solve_query_node(
                    cte_asts[c_name],
                    cte_desired,
                    local_cols,
                    local_defs,
                    existing_rows_by_table,
                    exclusive_with_ctes,
                    intermediate_nodes,
                    filter_hints,
                    anti_preds_by_table,
                    generate_random_fn,
                    step_events=cte_events,
                    dialect=engine.dialect,
                    known_query_asts=known_query_asts,
                )
                cte_out_parts: List[str] = []
                for k_tbl, k_rows in sub_res.items():
                    desired_by_node.setdefault(k_tbl, []).extend(k_rows)
                    disp_k = k_tbl.replace("__inline_subq_", "подзапрос #")
                    cte_out_parts.append(f"{disp_k}: {len(k_rows)} стр.")

                disp_cte = (
                    f"{curr_ctas} ➔ вложенный подзапрос #{c_name.split('_')[-1]}"
                    if c_name.startswith("__inline_subq_")
                    else f"{curr_ctas} ➔ CTE {c_name}"
                )
                try:
                    cte_sql_str = engine._format_ast(cte_asts[c_name]) if hasattr(engine, "_format_ast") else cte_asts[c_name].sql(engine.dialect, pretty=True)
                except Exception:
                    cte_sql_str = cte_asts[c_name].sql(engine.dialect)

                reasoning_steps.append({
                    "step_num": len(reasoning_steps) + 1,
                    "node_name": disp_cte,
                    "node_kind": "subquery" if c_name.startswith("__inline_subq_") else "cte",
                    "input_rows_count": len(cte_desired),
                    "output_summary": ", ".join(cte_out_parts) if cte_out_parts else "нет выходных строк",
                    "events": cte_events,
                    "query_sql": cte_sql_str,
                    "step_sql": _build_step_sql_preview(sub_res, local_defs, build_sql_fn),
                })

    shared_tbl_names = [s["table_name"] for s in shared_srcs if s.get("table_name") in desired_by_node]
    candidate_proposal_tables = list(dict.fromkeys(list(exclusive_srcs) + shared_tbl_names))

    proposed_rows_by_tbl: Dict[str, List[Dict[str, Any]]] = {}

    for src_tbl in candidate_proposal_tables:
        src_meta = wt_map.get(src_tbl)
        raw_synth_rows = desired_by_node.get(src_tbl) or []
        if not src_meta or not raw_synth_rows:
            continue
        src_cols = src_meta.get("columns") or [{"name": "id", "type": "INTEGER"}]

        synth_rows, merged_cnt = _merge_compatible_rows_by_key(raw_synth_rows, src_cols)
        if merged_cnt > 0:
            reasoning_steps.append({
                "step_num": len(reasoning_steps) + 1,
                "node_name": f"Слияние веток ➔ {src_tbl}",
                "node_kind": "merge",
                "input_rows_count": len(raw_synth_rows),
                "output_summary": f"{src_tbl}: {len(synth_rows)} стр. (склеено по ключу: {merged_cnt})",
                "events": [
                    {
                        "type": "join",
                        "text": f"Алмазное слияние (Diamond Merge) для «{src_tbl}»: объединeно {merged_cnt} пар строк с общим ID и неконфликтующими полями (включая ключи JSON) из разных веток графа.",
                    }
                ],
                "query_sql": "",
                "step_sql": _build_step_sql_preview({src_tbl: synth_rows}, {src_tbl: src_cols}, build_sql_fn),
            })

        existing_clean: List[Dict[str, Any]] = []
        for er in src_meta.get("rows") or []:
            r_copy = dict(er)
            r_copy["_is_new"] = False
            existing_clean.append(r_copy)

        new_rows_list: List[Dict[str, Any]] = []
        for sr in synth_rows:
            r_item = {}
            for col_def in src_cols:
                c_n = col_def["name"]
                r_item[c_n] = sr.get(c_n, sr.get(c_n.lower(), ""))
            r_item["_is_new"] = True
            if src_meta.get("is_computed"):
                r_item["_readonly"] = False
            new_rows_list.append(r_item)

        proposed_rows_by_tbl[src_tbl] = existing_clean + new_rows_list

    verification = _run_detective_enrichment_loop(
        engine=engine,
        target_low=target_low,
        new_target_rows=new_target_rows,
        ctas_chain=ctas_chain,
        wt_map=wt_map,
        proposed_rows_by_tbl=proposed_rows_by_tbl,
        cols_by_table=cols_by_table,
        col_defs_by_table=col_defs_by_table,
        filter_hints=filter_hints,
        anti_preds_by_table=anti_preds_by_table,
        generate_random_fn=generate_random_fn,
        build_sql_fn=build_sql_fn,
        non_reversible_cols=target_non_rev_cols,
        known_query_asts=known_query_asts,
        exclusive_srcs=exclusive_srcs,
        reasoning_steps=reasoning_steps,
        build_step_sql_fn=_build_step_sql_preview,
    )

    proposals: List[Dict[str, Any]] = []
    for src_tbl in candidate_proposal_tables:
        src_meta = wt_map.get(src_tbl)
        combined_rows = proposed_rows_by_tbl.get(src_tbl)
        if not src_meta or not combined_rows:
            continue
        src_cols = src_meta.get("columns") or [{"name": "id", "type": "INTEGER"}]
        clean_existing: List[Dict[str, Any]] = []
        clean_new: List[Dict[str, Any]] = []
        clean_combined: List[Dict[str, Any]] = []
        for r in combined_rows:
            r_out = {k: v for k, v in r.items() if not str(k).startswith("__") and k != "_frozen"}
            clean_combined.append(r_out)
            if r_out.get("_is_new"):
                clean_new.append(r_out)
            else:
                clean_existing.append(r_out)

        proposals.append({
            "table_name": src_tbl,
            "is_computed": bool(src_meta.get("is_computed", False)),
            "columns": src_cols,
            "existing_rows_count": len(clean_existing),
            "new_rows_count": len(clean_new),
            "existing_rows": clean_existing,
            "new_rows": clean_new,
            "proposed_rows": clean_combined,
        })

    return {
        "target_table": target_low,
        "target_query_sql": engine.queries.get(target_low, ""),
        "target_rows_count": rows_cnt,
        "direct_sources": direct_srcs,
        "exclusive_sources": exclusive_srcs,
        "skipped_shared_sources": shared_srcs,
        "proposals": proposals,
        "verification": verification,
        "warnings": synth_warnings,
        "reasoning_steps": reasoning_steps,
    }