# Файл: engine/column_lineage.py
# -*- coding: utf-8 -*-
"""
Детерминированная поколоночная трассировка (Column-Level Lineage — CLL):
- Строит полный маршрут выбранной колонки (Upstream + Downstream).
- Для каждой голубой стрелки (active_edges) сохраняет список переходов полей (src_col ➔ dst_col),
  секцию использования (SELECT, WHERE, JOIN ON, GROUP BY) и точную SQL-формулу для тултипа при наведении мыши!
"""

from typing import Any, Dict, List, Optional, Set, Tuple
import sqlglot
from sqlglot import exp

from engine.core.predicate_rules import extract_alias_map
from engine.core.script_parser import get_full_table_name


def trace_column_lineage(
    engine: Any,
    node_id: str,
    column_name: str,
) -> Dict[str, Any]:
    state = engine.build_graph_state()
    nodes: Dict[str, Dict[str, Any]] = state.get("nodes") or {}
    edges: List[Dict[str, str]] = state.get("edges") or []

    target_nid = (node_id or "").strip().lower()
    target_col = (column_name or "").strip().lower()
    if "." in target_col:
        target_col = target_col.split(".")[-1]

    if target_nid not in nodes:
        raise ValueError(f"Узел '{node_id}' не найден на графе.")
    if not target_col:
        raise ValueError("Укажите имя колонки для трассировки.")

    known_cols: Dict[str, Set[str]] = {
        nid: {c["column"].lower() for c in (n.get("output_columns") or [])}
        for nid, n in nodes.items()
    }

    parsed_selects: Dict[str, List[exp.Select]] = {}
    for nid, ninfo in nodes.items():
        if ninfo["node_type"] == "staging":
            continue
        owner = ninfo["owner_table"]
        sub_cte = ninfo["sub_cte"]
        raw_q = engine.queries.get(owner, "")
        if not raw_q:
            continue
        try:
            root_ast = sqlglot.parse_one(raw_q, read=engine.dialect)
            if sub_cte:
                for cte in root_ast.find_all(exp.CTE):
                    if cte.alias_or_name.lower() == sub_cte.lower():
                        parsed_selects[nid] = _extract_select_branches(cte.this)
                        break
            else:
                m_copy = root_ast.copy()
                m_copy.set("with_", None)
                m_copy.set("with", None)
                parsed_selects[nid] = _extract_select_branches(m_copy)
        except Exception:
            pass

    node_badges: Dict[str, Dict[str, Any]] = {}
    edge_details_map: Dict[Tuple[str, str], Dict[str, Any]] = {}

    def _register_edge_transition(
        u_nid: str,
        v_nid: str,
        direction: str,
        src_col: str,
        dst_col: str,
        expr_sql: str,
        clauses: List[str],
    ) -> None:
        pair = (u_nid, v_nid)
        entry = edge_details_map.get(pair)
        if not entry:
            entry = {
                "from": u_nid,
                "to": v_nid,
                "from_title": nodes[u_nid]["title"] if u_nid in nodes else u_nid,
                "to_title": nodes[v_nid]["title"] if v_nid in nodes else v_nid,
                "direction": direction,
                "via_col": src_col,
                "transitions": [],
            }
            edge_details_map[pair] = entry
        tr_item = {
            "src_col": src_col,
            "dst_col": dst_col,
            "expr": expr_sql,
            "clauses": clauses,
        }
        if tr_item not in entry["transitions"]:
            entry["transitions"].append(tr_item)

    def _register_node_hit(
        nid: str,
        role: str,
        col_n: str,
        expr_sql: str,
        clauses: List[str],
    ) -> None:
        entry = node_badges.get(nid)
        if not entry:
            entry = {
                "role": role,
                "columns": [],
                "exprs": [],
                "clauses": [],
            }
            node_badges[nid] = entry
        elif role == "target":
            entry["role"] = "target"
        elif entry["role"] == "upstream" and role == "origin":
            entry["role"] = "origin"

        if col_n and col_n not in entry["columns"]:
            entry["columns"].append(col_n)
        if expr_sql and expr_sql not in entry["exprs"]:
            entry["exprs"].append(expr_sql)
        for cl in clauses:
            if cl not in entry["clauses"]:
                entry["clauses"].append(cl)

    target_expr_str = _find_projection_expr_str(
        parsed_selects.get(target_nid, []), target_col, engine.dialect
    )
    _register_node_hit(
        target_nid,
        "target",
        target_col,
        target_expr_str or target_col,
        ["SELECT" if target_expr_str else "STAGING"],
    )

    # 2. UPSTREAM BFS
    up_queue: List[Tuple[str, str]] = [(target_nid, target_col)]
    visited_up: Set[Tuple[str, str]] = {(target_nid, target_col)}

    while up_queue:
        curr_nid, curr_col = up_queue.pop(0)
        curr_node = nodes.get(curr_nid)
        if not curr_node or curr_node["node_type"] == "staging":
            if curr_nid != target_nid:
                _register_node_hit(curr_nid, "origin", curr_col, curr_col, ["SOURCE"])
            continue

        curr_expr_s = _find_projection_expr_str(
            parsed_selects.get(curr_nid, []), curr_col, engine.dialect
        )
        parent_sources = _resolve_upstream_sources_for_col(
            curr_nid,
            curr_col,
            curr_node["owner_table"],
            parsed_selects.get(curr_nid, []),
            nodes,
            edges,
            known_cols,
        )

        for src_nid, src_col in parent_sources:
            _register_edge_transition(
                src_nid,
                curr_nid,
                "upstream",
                src_col,
                curr_col,
                curr_expr_s or f"{src_col} ➔ {curr_col}",
                ["SELECT"],
            )

            src_node = nodes.get(src_nid)
            if not src_node:
                continue
            is_stg = src_node["node_type"] == "staging"
            src_expr_s = (
                src_col
                if is_stg
                else _find_projection_expr_str(
                    parsed_selects.get(src_nid, []), src_col, engine.dialect
                )
            )
            _register_node_hit(
                src_nid,
                "origin" if is_stg else "upstream",
                src_col,
                src_expr_s or src_col,
                ["SOURCE" if is_stg else "SELECT"],
            )

            if (src_nid, src_col) not in visited_up:
                visited_up.add((src_nid, src_col))
                up_queue.append((src_nid, src_col))

    # 3. DOWNSTREAM BFS
    down_queue: List[Tuple[str, str]] = [(target_nid, target_col)]
    visited_down: Set[Tuple[str, str]] = {(target_nid, target_col)}

    while down_queue:
        curr_nid, curr_col = down_queue.pop(0)
        curr_short = curr_nid.split("::cte::")[-1]
        child_nids = [e["to"] for e in edges if e["from"] == curr_nid and e["to"] in nodes]

        for dst_nid in child_nids:
            dst_branches = parsed_selects.get(dst_nid, [])
            if not dst_branches:
                continue

            derived_cols, used_clauses, matched_exprs = _find_downstream_usage_in_node(
                curr_short, curr_col, dst_branches, known_cols, engine.dialect
            )
            if not used_clauses and not derived_cols:
                continue

            if derived_cols:
                for d_col, d_expr in zip(derived_cols, matched_exprs):
                    _register_edge_transition(
                        curr_nid, dst_nid, "downstream", curr_col, d_col, d_expr, used_clauses
                    )
                    _register_node_hit(dst_nid, "downstream", d_col, d_expr, used_clauses)
                    if (dst_nid, d_col) not in visited_down:
                        visited_down.add((dst_nid, d_col))
                        down_queue.append((dst_nid, d_col))
            else:
                _register_edge_transition(
                    curr_nid,
                    dst_nid,
                    "downstream",
                    curr_col,
                    f"({', '.join(used_clauses)})",
                    f"Фильтр / связка по {curr_col}",
                    used_clauses,
                )
                _register_node_hit(
                    dst_nid, "downstream", curr_col, f"исп. {curr_col}", used_clauses
                )

    origins = [
        f"{nodes[nid]['title']}.{','.join(b['columns'])}"
        for nid, b in node_badges.items()
        if b["role"] == "origin" or (b["role"] == "target" and nodes[nid]["node_type"] == "staging")
    ]
    consumers = [
        f"{nodes[nid]['title']}.{','.join(b['columns'])}"
        for nid, b in node_badges.items()
        if b["role"] == "downstream"
    ]

    for nid, b in node_badges.items():
        role = b["role"]
        cols_str = ", ".join(b["columns"])
        clauses_str = ", ".join(b["clauses"])
        expr_preview = "; ".join(b["exprs"])
        if role == "target":
            b["status"] = "target"
            b["badge"] = f"🎯 Трассируемое поле: {cols_str}"
            b["detail"] = f"Формула: {expr_preview}"
        elif role == "origin":
            b["status"] = "origin"
            b["badge"] = f"🌱 Первоисточник: {cols_str}"
            b["detail"] = f"Исходная колонка таблицы '{nodes[nid]['title']}'"
        elif role == "upstream":
            b["status"] = "upstream"
            b["badge"] = f"⬆️ Расчёт поля: {cols_str}"
            b["detail"] = f"В SELECT: {expr_preview}"
        else:
            b["status"] = "downstream"
            b["badge"] = f"⬇️ Потребитель поля: {cols_str}"
            b["detail"] = f"Участвует в [{clauses_str}]: {expr_preview}"

    origin_txt = f"Рождается из: [{', '.join(origins)}]" if origins else "Вычисляется из констант"
    cons_txt = f" ➔ Течёт в: [{', '.join(consumers)}]" if consumers else " (финальная точка)"
    verdict = f"🧬 Трассировка поля «{nodes[target_nid]['title']}.{target_col}»: {origin_txt}{cons_txt}"

    return {
        "mode": "column_lineage",
        "target_node": target_nid,
        "target_column": target_col,
        "verdict": verdict,
        "node_badges": node_badges,
        "active_edges": list(edge_details_map.values()),
        "culprit_preds": [],
        "culprit_joins": [],
    }


def _extract_select_branches(ast_node: exp.Expression) -> List[exp.Select]:
    if isinstance(ast_node, exp.Select):
        return [ast_node]
    if isinstance(ast_node, exp.Union):
        res: List[exp.Select] = []
        for s in ast_node.find_all(exp.Select):
            parent = s.parent
            if parent is None or isinstance(parent, (exp.Union, exp.CTE, exp.Create)):
                res.append(s)
        return res or [ast_node.find(exp.Select)]
    sel = ast_node.find(exp.Select)
    return [sel] if sel else []


def _find_projection_expr_str(branches: List[exp.Select], col_name: str, dialect: str) -> str:
    for sel in branches:
        for p in sel.expressions:
            if p.alias_or_name.lower() == col_name:
                return p.sql(dialect)
    return ""


def _extract_inline_subquery_map(sel: exp.Select) -> Dict[str, Tuple[List[exp.Select], bool]]:
    """
    Собирает inline-подзапросы FROM (SELECT ...) AS sub, JOIN (SELECT ...) AS sub
    и CROSS/LEFT JOIN LATERAL (SELECT ...) AS lat внутри текущего SELECT.
    Возвращает {alias_low: (select_branches, is_lateral)}.
    """
    inline_map: Dict[str, Tuple[List[exp.Select], bool]] = {}

    def _register(node: Optional[exp.Expression], fallback_alias: str = "", is_lat: bool = False) -> None:
        if node is None:
            return
        if isinstance(node, exp.Lateral):
            inner_target = node.this
            al = (
                node.alias
                or (inner_target.alias if isinstance(inner_target, exp.Subquery) else "")
                or fallback_alias
            ).lower()
            inner_q = inner_target.this if isinstance(inner_target, exp.Subquery) else inner_target
            if isinstance(inner_q, (exp.Select, exp.Union)):
                branches = _extract_select_branches(inner_q)
                if branches and al:
                    inline_map[al] = (branches, True)
            return

        if isinstance(node, exp.Subquery) and isinstance(node.this, (exp.Select, exp.Union)):
            al = (node.alias or fallback_alias).lower()
            branches = _extract_select_branches(node.this)
            if branches and al:
                inline_map[al] = (branches, is_lat)

    fc = sel.args.get("from_") or sel.args.get("from")
    if fc and fc.this is not None:
        _register(fc.this, fallback_alias="sub_from", is_lat=False)

    for idx, jn in enumerate(sel.args.get("joins") or []):
        is_lat_j = isinstance(jn.this, exp.Lateral) or bool(jn.args.get("method"))
        _register(jn.this, fallback_alias=(jn.alias or f"sub_{idx + 1}"), is_lat=is_lat_j)

    for idx, lat_node in enumerate(sel.args.get("laterals") or []):
        _register(lat_node, fallback_alias=f"lat_{idx + 1}", is_lat=True)

    return inline_map


def _find_matching_projection_in_branch(
    sel: exp.Select, col_name: str, first_branch: Optional[exp.Select] = None
) -> Tuple[Optional[exp.Expression], bool]:
    """
    Ищет проекцию с именем/алиасом col_name в SELECT.
    Возвращает (выражение_проекции, has_star_passthrough).
    """
    has_star = False
    for p in sel.expressions:
        if isinstance(p, exp.Star) or (isinstance(p, exp.Column) and isinstance(p.this, exp.Star)):
            has_star = True
            continue
        if p.alias_or_name.lower() == col_name:
            return (p.this if isinstance(p, exp.Alias) else p), False

    if first_branch is not None and sel is not first_branch:
        for idx, p0 in enumerate(first_branch.expressions):
            if p0.alias_or_name.lower() == col_name and idx < len(sel.expressions):
                p = sel.expressions[idx]
                return (p.this if isinstance(p, exp.Alias) else p), False

    return None, has_star


def _resolve_expr_to_table_cols(
    expr: exp.Expression,
    sel: exp.Select,
    outer_alias_map: Optional[Dict[str, Dict[str, Any]]] = None,
    outer_inline_map: Optional[Dict[str, Tuple[List[exp.Select], bool]]] = None,
    depth: int = 0,
) -> List[Tuple[Optional[str], str]]:
    """
    Рекурсивно раскручивает выражение SELECT в пары (имя_таблицы_или_None, имя_колонки),
    проходя насквозь через inline-подзапросы FROM/JOIN, скалярные подзапросы и LATERAL.
    """
    if depth > 6:
        return []

    local_alias_map = extract_alias_map(sel)
    local_inline_map = _extract_inline_subquery_map(sel)
    merged_outer_aliases = dict(outer_alias_map or {})
    merged_outer_aliases.update(local_alias_map)
    merged_outer_inlines = dict(outer_inline_map or {})
    merged_outer_inlines.update(local_inline_map)

    found: List[Tuple[Optional[str], str]] = []

    def _add_pair(tbl_name: Optional[str], col_n: str) -> None:
        item = (tbl_name, col_n)
        if item not in found:
            found.append(item)

    def _resolve_from_inline(
        sub_branches: List[exp.Select], col_n: str
    ) -> None:
        first_b = sub_branches[0] if sub_branches else None
        for sub_sel in sub_branches:
            inner_expr, has_star = _find_matching_projection_in_branch(sub_sel, col_n, first_b)
            if inner_expr is not None:
                for pair in _resolve_expr_to_table_cols(
                    inner_expr, sub_sel, merged_outer_aliases, merged_outer_inlines, depth + 1
                ):
                    _add_pair(*pair)
            elif has_star:
                for pair in _resolve_expr_to_table_cols(
                    exp.column(col_n), sub_sel, merged_outer_aliases, merged_outer_inlines, depth + 1
                ):
                    _add_pair(*pair)

    for node in expr.walk(
        bfs=False,
        prune=lambda n: n is not expr and isinstance(n, (exp.Select, exp.Subquery)),
    ):
        if node is not expr and isinstance(node, (exp.Select, exp.Subquery)):
            sub_q = node.this if isinstance(node, exp.Subquery) else node
            if isinstance(sub_q, (exp.Select, exp.Union)):
                for sub_sel in _extract_select_branches(sub_q):
                    for sub_p in sub_sel.expressions:
                        sub_inner = sub_p.this if isinstance(sub_p, exp.Alias) else sub_p
                        for pair in _resolve_expr_to_table_cols(
                            sub_inner, sub_sel, merged_outer_aliases, merged_outer_inlines, depth + 1
                        ):
                            _add_pair(*pair)
            continue

        if not isinstance(node, exp.Column) or not node.name:
            continue

        ref_c = node.name.lower()
        ref_al = (node.table or "").lower()

        if ref_al and ref_al in local_alias_map:
            _add_pair(local_alias_map[ref_al]["table"], ref_c)
        elif ref_al and ref_al in local_inline_map:
            _resolve_from_inline(local_inline_map[ref_al][0], ref_c)
        elif ref_al and outer_alias_map and ref_al in outer_alias_map:
            _add_pair(outer_alias_map[ref_al]["table"], ref_c)
        elif ref_al and outer_inline_map and ref_al in outer_inline_map:
            _resolve_from_inline(outer_inline_map[ref_al][0], ref_c)
        elif not ref_al:
            matched_inline = False
            for sub_branches, _ in local_inline_map.values():
                first_b = sub_branches[0] if sub_branches else None
                for sub_sel in sub_branches:
                    inner_expr, has_star = _find_matching_projection_in_branch(sub_sel, ref_c, first_b)
                    if inner_expr is not None or (has_star and len(local_alias_map) == 0):
                        matched_inline = True
                        _resolve_from_inline(sub_branches, ref_c)
                        break
            if not matched_inline:
                if len(local_alias_map) == 1 and not local_inline_map:
                    only_tbl = next(iter(local_alias_map.values()))["table"]
                    _add_pair(only_tbl, ref_c)
                else:
                    _add_pair(None, ref_c)
        else:
            _add_pair(None, ref_c)

    return found


def _resolve_upstream_sources_for_col(
    curr_nid: str,
    curr_col: str,
    owner_table: str,
    branches: List[exp.Select],
    nodes: Dict[str, Dict[str, Any]],
    edges: List[Dict[str, str]],
    known_cols: Dict[str, Set[str]],
) -> List[Tuple[str, str]]:
    results: List[Tuple[str, str]] = []
    incoming_nids = [e["from"] for e in edges if e["to"] == curr_nid and e["from"] in nodes]

    def _resolve_nid_by_short(short_name: str) -> Optional[str]:
        cte_id = f"{owner_table}::cte::{short_name}"
        if cte_id in nodes:
            return cte_id
        if short_name in nodes:
            return short_name
        return None

    first_b = branches[0] if branches else None
    for sel in branches:
        inner, has_star = _find_matching_projection_in_branch(sel, curr_col, first_b)
        if inner is None:
            if not has_star:
                continue
            inner = exp.column(curr_col)

        resolved_pairs = _resolve_expr_to_table_cols(inner, sel)
        for tbl_name, ref_c in resolved_pairs:
            if tbl_name:
                src_nid = _resolve_nid_by_short(tbl_name)
                if src_nid and (src_nid, ref_c) not in results:
                    results.append((src_nid, ref_c))
            else:
                matched = [
                    in_nid for in_nid in incoming_nids if ref_c in known_cols.get(in_nid, set())
                ]
                if not matched and len(incoming_nids) == 1:
                    matched = [incoming_nids[0]]
                for m_nid in matched:
                    if (m_nid, ref_c) not in results:
                        results.append((m_nid, ref_c))

    return results


def _find_downstream_usage_in_node(
    src_short_table: str,
    src_col: str,
    dst_branches: List[exp.Select],
    known_cols: Dict[str, Set[str]],
    dialect: str,
    outer_valid_aliases: Optional[Set[str]] = None,
    depth: int = 0,
) -> Tuple[List[str], List[str], List[str]]:
    derived_cols: List[str] = []
    used_clauses: List[str] = []
    matched_exprs: List[str] = []
    if depth > 6:
        return derived_cols, used_clauses, matched_exprs

    def _add_clause(cl: str) -> None:
        if cl not in used_clauses:
            used_clauses.append(cl)

    def _add_derived(out_al: str, expr_s: str) -> None:
        if out_al and out_al not in derived_cols:
            derived_cols.append(out_al)
            matched_exprs.append(expr_s)

    for sel in dst_branches:
        alias_map = extract_alias_map(sel)
        inline_map = _extract_inline_subquery_map(sel)
        valid_aliases: Set[str] = {
            al for al, m in alias_map.items() if m["table"] == src_short_table
        }
        if any(m["table"] == src_short_table for m in alias_map.values()):
            valid_aliases |= {src_short_table, src_short_table.split(".")[-1]}
        if outer_valid_aliases:
            valid_aliases |= set(outer_valid_aliases)

        has_direct_source = any(m["table"] == src_short_table for m in alias_map.values())
        single_direct_source = has_direct_source and len(alias_map) == 1 and not inline_map

        # Подзапросы / LATERAL внутри FROM и JOIN: собираем, какие их выходные колонки зависят от (src_short_table, src_col)
        inline_derived_by_alias: Dict[str, Set[str]] = {}
        for sub_al, (sub_branches, is_lat) in inline_map.items():
            sub_derived, sub_clauses, _ = _find_downstream_usage_in_node(
                src_short_table,
                src_col,
                sub_branches,
                known_cols,
                dialect,
                outer_valid_aliases=valid_aliases if is_lat else None,
                depth=depth + 1,
            )
            if sub_derived or sub_clauses:
                _add_clause("LATERAL" if is_lat else "SUBQUERY")
            if sub_derived:
                inline_derived_by_alias[sub_al] = set(sub_derived)

        def _expr_uses_target(e: Optional[exp.Expression]) -> bool:
            if e is None:
                return False
            for node in e.walk(
                bfs=False,
                prune=lambda n: n is not e and isinstance(n, (exp.Select, exp.Subquery)),
            ):
                if node is not e and isinstance(node, (exp.Select, exp.Subquery)):
                    sub_q = node.this if isinstance(node, exp.Subquery) else node
                    if isinstance(sub_q, (exp.Select, exp.Union)):
                        s_der, s_cls, _ = _find_downstream_usage_in_node(
                            src_short_table,
                            src_col,
                            _extract_select_branches(sub_q),
                            known_cols,
                            dialect,
                            outer_valid_aliases=valid_aliases,
                            depth=depth + 1,
                        )
                        if s_der or s_cls:
                            return True
                    continue

                if not isinstance(node, exp.Column) or not node.name:
                    continue
                c_low = node.name.lower()
                c_al = (node.table or "").lower()

                if c_low == src_col and (c_al in valid_aliases or (not c_al and single_direct_source)):
                    return True
                if c_al and c_al in inline_derived_by_alias and c_low in inline_derived_by_alias[c_al]:
                    return True
                if not c_al and any(c_low in cols_set for cols_set in inline_derived_by_alias.values()):
                    return True
            return False

        for p in sel.expressions:
            if isinstance(p, exp.Star):
                if has_direct_source:
                    _add_derived(src_col, p.sql(dialect))
                    _add_clause("SELECT")
                for cols_set in inline_derived_by_alias.values():
                    for dc in sorted(cols_set):
                        _add_derived(dc, p.sql(dialect))
                        _add_clause("SELECT")
                continue
            if isinstance(p, exp.Column) and isinstance(p.this, exp.Star):
                star_al = (p.table or "").lower()
                if star_al in valid_aliases:
                    _add_derived(src_col, p.sql(dialect))
                    _add_clause("SELECT")
                if star_al in inline_derived_by_alias:
                    for dc in sorted(inline_derived_by_alias[star_al]):
                        _add_derived(dc, p.sql(dialect))
                        _add_clause("SELECT")
                continue

            if _expr_uses_target(p):
                out_al = p.alias_or_name.lower()
                _add_derived(out_al, p.sql(dialect))
                _add_clause("SELECT")

        for j in sel.args.get("joins") or []:
            if _expr_uses_target(j.args.get("on")):
                _add_clause("JOIN ON")

        wc = sel.args.get("where")
        if wc and _expr_uses_target(wc.this):
            _add_clause("WHERE")

        gc = sel.args.get("group")
        if gc and any(_expr_uses_target(g) for g in gc.expressions):
            _add_clause("GROUP BY")

        hc = sel.args.get("having")
        if hc and _expr_uses_target(hc.this):
            _add_clause("HAVING")

    return derived_cols, used_clauses, matched_exprs