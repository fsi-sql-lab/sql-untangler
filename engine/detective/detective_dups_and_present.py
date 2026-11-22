# Файл: engine/detective/detective_dups_and_present.py
# -*- coding: utf-8 -*-
"""
Миксин Сыщика для:
- Режима №2 («Почему в таблице X дубли по PK»):
  включает маппинг переименованных PK вверх по графу и рекурсивный «Прыжок по ключу размножения (Join Fan-out Pivot)»
  в правую ветку JOIN вплоть до таблицы-первоисточника дублей!
- Режима №3 («Почему запись в таблице X прошла для условия Y»):
  выводит по каждой таблице полный список пройденных условий WHERE / JOIN ON / HAVING
  вместе с фактическими значениями полей по всем строкам группы (до 5 строк, например: order_id IN (101, 105)).
- Заполнение структурированных метаданных culprit_details для поповера Quick Fix (в 2 клика).
"""

import sys
from typing import Any, Dict, List, Optional, Set, Tuple
import sqlglot
from sqlglot import exp

from engine.core.predicate_rules import (
    build_projection_maps,
    extract_alias_map,
    find_cols_in_current_scope,
    split_and,
)
from engine.core.script_parser import get_full_table_name


class DetectiveDupsAndPresentMixin:
    # -------------------------------------------------------------------------
    # СЛУЧАЙ 2: ПОЧЕМУ В ТАБЛИЦЕ [X] ДУБЛИ ДЛЯ PK [Y]
    # -------------------------------------------------------------------------
    def investigate_why_duplicates(
        self, state: Dict[str, Any], target_node: str, pk_cols_str: str
    ) -> Dict[str, Any]:
        nodes = state.get("nodes") or {}
        if not target_node or target_node not in nodes:
            raise ValueError("Выберите целевую таблицу из списка!")
        pk_cols = [c.strip().lower() for c in pk_cols_str.split(",") if c.strip()]
        if not pk_cols:
            raise ValueError(
                "Укажите поле (или поля через запятую) первичного ключа PK (например: order_id)!"
            )

        edges = state.get("edges") or []
        upstream_ids = self._get_upstream_subgraph(target_node, edges)
        con = self._prepare_duckdb_con(state, upstream_ids=upstream_ids)
        try:
            return self._trace_duplicates_on_con(
                con, state, target_node, pk_cols, depth=0
            )
        finally:
            con.close()

    def _build_pk_cols_by_node(
        self,
        con: Any,
        target_node: str,
        base_pk_cols: List[str],
        ordered_nodes: List[Dict[str, Any]],
        edges: List[Dict[str, str]],
    ) -> Dict[str, List[str]]:
        """Пробрасывает имена колонок PK вверх по графу с учётом переименований AS (например cust_id -> customer_id)."""
        pk_by_node: Dict[str, List[str]] = {target_node: list(base_pk_cols)}

        for n in reversed(ordered_nodes):
            nid = n["node_id"]
            if nid not in pk_by_node or n["node_type"] == "staging":
                continue
            curr_pks = pk_by_node[nid]
            owner, sub_cte = self.eng.parse_node_id(nid)
            branches = self._get_node_select_branches(owner, sub_cte)
            if not branches:
                continue

            incoming_sources = [e["from"] for e in edges if e["to"] == nid]
            for src_nid in incoming_sources:
                src_short = src_nid.split("::cte::")[-1]
                src_cols = self._get_table_cols_in_duck(con, src_short)

                for sel in branches:
                    out_to_in, _ = build_projection_maps(sel)
                    alias_map = extract_alias_map(sel)
                    matching_als = {
                        al for al, m in alias_map.items() if m["table"] == src_short
                    } | {src_short, src_short.split(".")[-1]}

                    mapped_pks: List[str] = []
                    valid_for_src = True
                    for pk_c in curr_pks:
                        if pk_c in out_to_in and isinstance(out_to_in[pk_c], exp.Column):
                            in_col = out_to_in[pk_c]
                            in_al = (in_col.table or "").lower()
                            in_name = in_col.name.lower()
                            if (not in_al or in_al in matching_als) and in_name in src_cols:
                                mapped_pks.append(in_name)
                            elif pk_c in src_cols and not in_al:
                                mapped_pks.append(pk_c)
                            else:
                                valid_for_src = False
                                break
                        elif pk_c in src_cols:
                            mapped_pks.append(pk_c)
                        else:
                            valid_for_src = False
                            break

                    if valid_for_src and mapped_pks:
                        pk_by_node[src_nid] = mapped_pks
                        break

        return pk_by_node

    def _trace_duplicates_on_con(
        self,
        con: Any,
        state: Dict[str, Any],
        target_node: str,
        pk_cols: List[str],
        depth: int = 0,
    ) -> Dict[str, Any]:
        nodes = state.get("nodes") or {}
        edges = state.get("edges") or []
        upstream_ids = self._get_upstream_subgraph(target_node, edges)
        ordered = [
            n for n in self.eng._topological_node_order(nodes, edges)
            if n["node_id"] in upstream_ids
        ]

        target_ref = (
            nodes[target_node]["sub_cte"]
            if nodes[target_node]["node_type"] == "cte"
            else nodes[target_node]["owner_table"]
        )
        t_cols = self._get_table_cols_in_duck(con, target_ref)
        if not t_cols:
            if depth == 0:
                raise ValueError(f"Не удалось прочитать таблицу '{target_ref}'.")
            return {"verdict": "", "node_badges": {}, "culprit_joins": [], "culprit_details": {}}

        missing_pk = [c for c in pk_cols if c not in t_cols]
        if missing_pk:
            if depth == 0:
                raise ValueError(
                    f"Поле PK ({', '.join(missing_pk)}) не найдено в таблице '{nodes[target_node]['title']}'.\n"
                    f"Доступные колонки: {', '.join(sorted(t_cols))}"
                )
            return {"verdict": "", "node_badges": {}, "culprit_joins": [], "culprit_details": {}}

        pk_by_node = self._build_pk_cols_by_node(con, target_node, pk_cols, ordered, edges)

        node_badges: Dict[str, Dict[str, Any]] = {}
        culprit_joins: List[str] = []
        culprit_details: Dict[str, Dict[str, Any]] = {}
        verdict_text = ""

        for n in ordered:
            nid = n["node_id"]
            node_pks = pk_by_node.get(nid)
            if not node_pks:
                continue
            tbl_ref = n["sub_cte"] if n["node_type"] == "cte" else n["owner_table"]
            cols_set = self._get_table_cols_in_duck(con, tbl_ref)
            if not set(node_pks).issubset(cols_set):
                continue

            pk_csv = ", ".join(node_pks)
            dup_rows = con.execute(
                f"SELECT {pk_csv}, COUNT(*) AS __cnt FROM {tbl_ref} "
                f"GROUP BY {pk_csv} HAVING COUNT(*) > 1 LIMIT 5"
            ).fetchall()

            if not dup_rows:
                node_badges[nid] = {
                    "status": "alive",
                    "badge": "🟢 Уникально (дублей нет)",
                    "detail": f"По ключу ({pk_csv}) все записи уникальны.",
                }
            else:
                direct_parents = [e["from"] for e in edges if e["to"] == nid]
                parent_had_dups = any(
                    node_badges.get(p, {}).get("status") in ("dropped_here", "dup_propagated")
                    for p in direct_parents
                )
                sample_str = ", ".join(
                    f"({', '.join(str(v) for v in r[:-1])}) ×{r[-1]}" for r in dup_rows[:3]
                )

                if not parent_had_dups and n["node_type"] != "staging":
                    j_reason, bad_j_keys, fanout_pivots = self._find_pk_fanout_join_in_node(
                        con, state, n, node_pks
                    )
                    culprit_joins.extend(bad_j_keys)
                    for b_idx, b_key in enumerate(bad_j_keys):
                        r_tbl = fanout_pivots[b_idx][0] if b_idx < len(fanout_pivots) else nid
                        culprit_details[b_key] = {
                            "reason": f"Дубли по PK ({pk_csv}) [примеры: {sample_str}]. {j_reason}",
                            "kind": "join_fanout",
                            "culprit_table": r_tbl,
                        }
                    node_badges[nid] = {
                        "status": "dropped_here",
                        "badge": f"💥 РОЖДЕНИЕ ДУБЛЕЙ ({len(dup_rows)} кл.)",
                        "detail": f"Ключ ({pk_csv}) задвоился: {sample_str}. {j_reason}",
                    }
                    if not verdict_text:
                        verdict_text = (
                            f"💥 Дубли по PK ({pk_csv}) возникают в узле «{n['title']}» "
                            f"[примеры: {sample_str}]! {j_reason}"
                        )
                        if fanout_pivots and depth < 3:
                            for right_nid, right_join_cols, on_sql in fanout_pivots:
                                root_note = self._trace_join_fanout_root_cause(
                                    con,
                                    state,
                                    right_nid,
                                    right_join_cols,
                                    on_sql,
                                    node_badges,
                                    culprit_joins,
                                    culprit_details=culprit_details,
                                    depth=depth,
                                )
                                if root_note:
                                    verdict_text += root_note
                elif not parent_had_dups and n["node_type"] == "staging":
                    node_badges[nid] = {
                        "status": "dropped_here",
                        "badge": f"💥 ДУБЛИ В ИСТОЧНИКЕ ({len(dup_rows)})",
                        "detail": f"Входная таблица изначально содержит дубли по ({pk_csv}): {sample_str}",
                    }
                    if not verdict_text:
                        verdict_text = (
                            f"💥 Дубли по PK ({pk_csv}) лежат прямо во входной таблице "
                            f"«{n['title']}»: {sample_str}!"
                        )
                else:
                    node_badges[nid] = {
                        "status": "dup_propagated",
                        "badge": f"🟠 Пришли дубли ({len(dup_rows)} кл.)",
                        "detail": f"Дубли ({sample_str}) пришли из предыдущего шага.",
                    }

        if not verdict_text:
            verdict_text = (
                f"✅ В таблице «{nodes[target_node]['title']}» и её предках дублей "
                f"по ключу ({', '.join(pk_cols)}) НЕ обнаружено!"
            )

        return {
            "mode": "why_duplicates",
            "target_node": target_node,
            "verdict": verdict_text,
            "node_badges": node_badges,
            "culprit_preds": [],
            "culprit_joins": culprit_joins,
            "culprit_details": culprit_details,
        }

    def _find_pk_fanout_join_in_node(
        self,
        con: Any,
        state: Dict[str, Any],
        node: Dict[str, Any],
        pk_cols: List[str],
    ) -> Tuple[str, List[str], List[Tuple[str, List[str], str]]]:
        """
        Находит, какой именно JOIN размножил строки по pk_cols, и извлекает
        правую таблицу и её колонки связки ON для рекурсивного поиска первопричины.
        """
        nodes = state.get("nodes") or {}
        nid = node["node_id"]
        owner, sub_cte = self.eng.parse_node_id(nid)
        _, sel = self.eng.get_select_node(owner, sub_cte)
        from_c = sel.args.get("from_") or sel.args.get("from")
        joins = list(sel.args.get("joins") or [])
        if not from_c or not joins:
            return "", [], []

        out_to_in, _ = build_projection_maps(sel)
        inner_pk_exprs = [out_to_in.get(c, exp.column(c)).sql("duckdb") for c in pk_cols]
        pk_expr_csv = ", ".join(inner_pk_exprs)

        def _count_pk_dups(query_sel: exp.Select) -> int:
            sql = (
                f"SELECT COUNT(*) FROM ("
                f"SELECT {pk_expr_csv} FROM {query_sel.sql('duckdb')[len('SELECT * FROM '):]} "
                f"GROUP BY {pk_expr_csv} HAVING COUNT(*) > 1)"
            )
            return con.execute(sql).fetchone()[0]

        base_q = exp.select("*").from_(from_c.this.copy())
        try:
            prev_dups = _count_pk_dups(base_q)
        except Exception:
            prev_dups = 0

        curr_joins: List[exp.Join] = []
        bad_keys: List[str] = []
        reasons: List[str] = []
        fanout_pivots: List[Tuple[str, List[str], str]] = []

        for j_idx, j_node in enumerate(joins):
            curr_joins.append(j_node.copy())
            step_q = exp.select("*").from_(from_c.this.copy())
            step_q.set("joins", [jc.copy() for jc in curr_joins])
            try:
                after_dups = _count_pk_dups(step_q)
                if after_dups > prev_dups:
                    j_info = node["joins"][j_idx]
                    bad_keys.append(f"{nid}|JOIN_{j_idx}")
                    on_expr = j_node.args.get("on")
                    on_sql = on_expr.sql(self.dialect) if on_expr else "TRUE"
                    reasons.append(
                        f"Ключ PK задвоился на {j_info['join_type']} {j_info['table']} (ON {on_sql})"
                    )

                    if isinstance(j_node.this, exp.Table):
                        r_short = get_full_table_name(j_node.this)
                        r_alias = (j_node.this.alias or j_node.this.name).lower()
                        r_nid = (
                            f"{owner}::cte::{r_short}"
                            if f"{owner}::cte::{r_short}" in nodes
                            else r_short
                        )
                        r_cols: List[str] = []
                        if on_expr:
                            for eq in on_expr.find_all(exp.EQ):
                                if isinstance(eq.left, exp.Column) and isinstance(eq.right, exp.Column):
                                    l_al = (eq.left.table or "").lower()
                                    r_al = (eq.right.table or "").lower()
                                    if r_al == r_alias and l_al != r_alias:
                                        c_n = eq.right.name.lower()
                                        if c_n not in r_cols:
                                            r_cols.append(c_n)
                                    elif l_al == r_alias and r_al != r_alias:
                                        c_n = eq.left.name.lower()
                                        if c_n not in r_cols:
                                            r_cols.append(c_n)
                        if r_nid in nodes:
                            fanout_pivots.append((r_nid, r_cols, on_sql))
                prev_dups = after_dups
            except Exception as ex:
                sys.stderr.write(f"[DetectiveDups] Ошибка проверки шага JOIN в '{nid}': {ex}\n")

        return "; ".join(reasons), bad_keys, fanout_pivots

    def _trace_join_fanout_root_cause(
        self,
        con: Any,
        state: Dict[str, Any],
        right_nid: str,
        right_join_cols: List[str],
        on_sql: str,
        node_badges: Dict[str, Dict[str, Any]],
        culprit_joins: List[str],
        culprit_details: Optional[Dict[str, Dict[str, Any]]] = None,
        depth: int = 0,
    ) -> str:
        """
        Рекурсивно проверяет правую ветку JOIN по её ключу связки (right_join_cols),
        чтобы дойти до самой первой таблицы, где ключ связки имеет дубли!
        """
        nodes = state.get("nodes") or {}
        r_title = nodes[right_nid]["title"] if right_nid in nodes else right_nid
        if not right_join_cols:
            node_badges[right_nid] = {
                "status": "dup_propagated",
                "badge": "⚠️ Размножение по неэквивалентному ON",
                "detail": f"Связка ON [{on_sql}] не фиксирует уникальный ключ таблицы '{r_title}'.",
            }
            return (
                f" ➔ 🔗 Причина в связке с «{r_title}»: условие ON [{on_sql}] не содержит "
                f"равенства по ключу (сопоставляет несколько строк из «{r_title}»)"
            )

        sub_res = self._trace_duplicates_on_con(
            con, state, right_nid, right_join_cols, depth=depth + 1
        )
        sub_badges = sub_res.get("node_badges") or {}
        join_key_str = ", ".join(right_join_cols)

        found_dups_in_right = False
        for s_nid, s_badge in sub_badges.items():
            s_copy = dict(s_badge)
            if s_copy.get("status") == "dropped_here":
                found_dups_in_right = True
                s_copy["badge"] = f"💥 ПЕРВОПРИЧИНА ДУБЛЕЙ JOIN (по {join_key_str})"
            elif s_copy.get("status") == "dup_propagated":
                found_dups_in_right = True
                s_copy["badge"] = f"🟠 Транзит дублей ключа ({join_key_str})"
            if s_nid not in node_badges or node_badges[s_nid].get("status") == "alive":
                node_badges[s_nid] = s_copy

        for cj in sub_res.get("culprit_joins") or []:
            if cj not in culprit_joins:
                culprit_joins.append(cj)
        if culprit_details is not None:
            for ck, cv in (sub_res.get("culprit_details") or {}).items():
                culprit_details.setdefault(ck, cv)

        if found_dups_in_right:
            return (
                f" ➔ 🔗 Первопричина размножения в ветке «{r_title}» "
                f"(по ключу связки [{join_key_str}]): {sub_res.get('verdict', '')}"
            )

        return (
            f" ➔ 🔗 В таблице «{r_title}» сам ключ [{join_key_str}] уникален, "
            f"задвоение вызвано условием связки ON [{on_sql}]."
        )

    # -------------------------------------------------------------------------
    # СЛУЧАЙ 3: ПОЧЕМУ ЗАПИСЬ В ТАБЛИЦЕ [X] ПРОШЛА ДЛЯ УСЛОВИЯ [Y]
    # -------------------------------------------------------------------------
    def investigate_why_row_present(
        self, state: Dict[str, Any], target_node: str, condition_sql: str
    ) -> Dict[str, Any]:
        nodes = state.get("nodes") or {}
        if not target_node or target_node not in nodes:
            raise ValueError("Выберите целевую таблицу из списка!")
        if not condition_sql:
            raise ValueError(
                "Введите условие записи, которая попала в таблицу (например: order_id = 101)!"
            )

        cond_ast = self.parse_condition_ast(condition_sql)

        edges = state.get("edges") or []
        upstream_ids = self._get_upstream_subgraph(target_node, edges)
        con = self._prepare_duckdb_con(state, upstream_ids=upstream_ids)
        ordered = [
            n for n in self.eng._topological_node_order(nodes, edges)
            if n["node_id"] in upstream_ids
        ]

        cond_by_node = self._build_edge_specific_conditions(
            target_node, cond_ast, ordered, edges, con
        )
        node_badges: Dict[str, Dict[str, Any]] = {}
        culprit_preds: List[str] = []
        culprit_joins: List[str] = []
        culprit_details: Dict[str, Dict[str, Any]] = {}
        suspicious_notes: List[str] = []
        table_pass_summaries: List[str] = []

        for n in ordered:
            nid = n["node_id"]
            if nid not in cond_by_node:
                continue
            adapted_cond = cond_by_node[nid]
            req_cols = {c.name.lower() for c in adapted_cond.find_all(exp.Column)}
            tbl_ref = n["sub_cte"] if n["node_type"] == "cte" else n["owner_table"]

            try:
                rel_meta = con.execute(f"SELECT * FROM {tbl_ref} LIMIT 0")
                tbl_cols = [d[0].lower() for d in rel_meta.description]
            except Exception:
                continue

            if not req_cols.issubset(set(tbl_cols)):
                continue

            try:
                total_matched = con.execute(
                    f"SELECT COUNT(*) FROM {tbl_ref} WHERE {adapted_cond.sql('duckdb')}"
                ).fetchone()[0]
                rel = con.execute(
                    f"SELECT * FROM {tbl_ref} WHERE {adapted_cond.sql('duckdb')} LIMIT 5"
                )
                row_tuples = rel.fetchall()
            except Exception as ex:
                if nid == target_node:
                    con.close()
                    raise ValueError(
                        f"Условие [{condition_sql}] невалидно для '{n['title']}':\n{ex}"
                    )
                continue

            if not row_tuples:
                node_badges[nid] = {
                    "status": "absent",
                    "badge": "⚪ Нет этой записи",
                    "detail": "В этой ветке запись отсутствует.",
                }
                continue

            row_dicts = [dict(zip(tbl_cols, rt)) for rt in row_tuples]
            row_dict = row_dicts[0]
            if len(row_dicts) == 1:
                sample_kv = ", ".join(
                    f"{k}={self._fmt_val(v)}" for k, v in list(row_dict.items())[:4]
                )
            else:
                sample_parts: List[str] = []
                for k in tbl_cols[:4]:
                    uniq_vals: List[str] = []
                    for rd in row_dicts:
                        fv = self._fmt_val(rd.get(k))
                        if fv not in uniq_vals:
                            uniq_vals.append(fv)
                    if len(uniq_vals) == 1:
                        sample_parts.append(f"{k}={uniq_vals[0]}")
                    else:
                        sample_parts.append(f"{k} IN ({', '.join(uniq_vals)})")
                count_prefix = f"найдено {total_matched} стр.: " if total_matched > 1 else ""
                sample_kv = count_prefix + ", ".join(sample_parts)

            # 1. Стейджинг-таблица: выводим исходные значения (по всем строкам группы) и активные фильтры стейджинга
            if n["node_type"] == "staging":
                stg_Multi_map: Dict[str, Any] = {}
                for k in tbl_cols:
                    vals_k: List[Any] = []
                    for rd in row_dicts:
                        v = rd.get(k)
                        if v not in vals_k:
                            vals_k.append(v)
                    stg_Multi_map[k] = vals_k[0] if len(vals_k) == 1 else vals_k

                stg_passed: List[str] = []
                for f_sql in self.eng.staging_filters.get(nid, []):
                    if f"{nid}|WHERE|{f_sql}" in self.eng.disabled_preds:
                        continue
                    f_ast = self.eng.parse_expr_safe(f_sql)
                    vals_note = self._extract_expr_col_values(f_ast, row_dict, stg_Multi_map)
                    stg_passed.append(
                        f"прошла фильтр стейджинга [{f_sql}] (значение в таблице: {vals_note})"
                    )

                stg_detail = f"Исходные данные: {sample_kv}"
                if stg_passed:
                    stg_detail += " • " + "; ".join(stg_passed)
                    table_pass_summaries.append(f"[{n['title']}]: {'; '.join(stg_passed)}")
                else:
                    table_pass_summaries.append(f"[{n['title']}]: исходная запись ({sample_kv})")

                node_badges[nid] = {
                    "status": "alive",
                    "badge": "🟢 Источник записи",
                    "detail": stg_detail,
                }
                continue

            # 2. Расчётный узел или CTE: получаем фактические значения всех входных полей FROM/JOIN для этой строки/группы
            owner, sub_cte = self.eng.parse_node_id(nid)
            _, sel = self.eng.get_select_node(owner, sub_cte)
            inner_vals_map = self._fetch_inner_scope_values_for_row(con, sel, adapted_cond)

            node_passed_items: List[str] = []

            # 2a. Пройденные условия JOIN ON
            joins_ast = sel.args.get("joins") or []
            for j_info in n.get("joins") or []:
                j_idx = j_info["join_idx"]
                if j_idx >= len(joins_ast):
                    continue
                on_preds = split_and(joins_ast[j_idx].args.get("on"))
                for op in on_preds:
                    op_sql = op.sql(self.dialect)
                    if f"{nid}|JOIN_{j_idx}|{op_sql}" in self.eng.disabled_preds:
                        continue
                    vals_note = self._extract_expr_col_values(op, row_dict, inner_vals_map)
                    node_passed_items.append(
                        f"прошла {j_info['join_type']} {j_info['table']} ON [{op_sql}] (значение в таблице: {vals_note})"
                    )

            # 2b. Пройденные условия WHERE (с фактическими значениями из таблицы!)
            where_c = sel.args.get("where")
            w_preds = split_and(where_c.this if where_c else None)
            for idx, p in enumerate(w_preds):
                p_sql = p.sql(self.dialect)
                if f"{nid}|WHERE|{p_sql}" in self.eng.disabled_preds:
                    continue
                vals_note = self._extract_expr_col_values(p, row_dict, inner_vals_map)
                if isinstance(p, exp.Or) or list(p.find_all(exp.Or)):
                    p_key = f"{nid}|WHERE|{idx}"
                    culprit_preds.append(p_key)
                    culprit_details[p_key] = {
                        "reason": f"Запись прошла в «{n['title']}» через условие с OR [{p_sql}] (значения: {vals_note})",
                        "kind": "where_or_passed",
                        "culprit_table": nid,
                    }
                    msg = f"⚠️ прошла WHERE с OR [{p_sql}] (значение в таблице: {vals_note})"
                    node_passed_items.append(msg)
                    suspicious_notes.append(f"в «{n['title']}» {msg}")
                else:
                    node_passed_items.append(
                        f"прошла WHERE [{p_sql}] (значение в таблице: {vals_note})"
                    )

            # 2c. Пройденные условия HAVING
            having_c = sel.args.get("having")
            h_preds = split_and(having_c.this if having_c else None)
            for hp in h_preds:
                hp_sql = hp.sql(self.dialect)
                if f"{nid}|HAVING|{hp_sql}" in self.eng.disabled_preds:
                    continue
                vals_note = self._extract_expr_col_values(hp, row_dict, inner_vals_map)
                node_passed_items.append(
                    f"прошла HAVING [{hp_sql}] (значение в таблице: {vals_note})"
                )

            if node_passed_items:
                detail_str = "; ".join(node_passed_items)
                table_pass_summaries.append(f"[{n['title']}]: {detail_str}")
            else:
                detail_str = f"Без фильтров WHERE/JOIN (значения в таблице: {sample_kv})"
                table_pass_summaries.append(f"[{n['title']}]: {detail_str}")

            has_or_hit = any(p.startswith(f"{nid}|") for p in culprit_preds)
            node_badges[nid] = {
                "status": "dup_propagated" if has_or_hit else "alive",
                "badge": "⚠️ Прошла через OR!" if has_or_hit else "🟢 Прошла условия",
                "detail": detail_str,
            }

        con.close()
        target_status = node_badges.get(target_node)
        if not target_status or target_status["status"] == "absent":
            verdict = (
                f"ℹ️ Запись [{condition_sql}] НЕ попала в таблицу «{nodes[target_node]['title']}» (0 строк). "
                f"Переключите Сыщика в режим №1 («Почему нет данных»)."
            )
        else:
            chain_str = " ➔ ".join(table_pass_summaries)
            or_prefix = f"🕵️ Обратите внимание ({'; '.join(suspicious_notes)})! " if suspicious_notes else "✅ "
            verdict = (
                f"{or_prefix}Запись [{condition_sql}] прошла в «{nodes[target_node]['title']}» "
                f"через условия по таблицам: {chain_str}"
            )

        return {
            "mode": "why_row_present",
            "target_node": target_node,
            "verdict": verdict,
            "node_badges": node_badges,
            "culprit_preds": culprit_preds,
            "culprit_joins": culprit_joins,
            "culprit_details": culprit_details,
        }

    @staticmethod
    def _fmt_val(v: Any) -> str:
        if v is None:
            return "NULL"
        if isinstance(v, (int, float, bool)):
            return str(v)
        return f"'{v}'"

    def _fetch_inner_scope_values_for_row(
        self, con: Any, sel: exp.Select, adapted_cond: exp.Expression
    ) -> Dict[str, Any]:
        """
        Выполняет пробный запрос по FROM + JOIN узла sel для данной записи (до 5 строк группы),
        чтобы узнать фактические значения всех колонок всех входных таблиц, формирующих группу.
        """
        res_map: Dict[str, Any] = {}
        alias_map = extract_alias_map(sel)
        if not alias_map:
            return res_map

        inner_cond = self._map_cond_to_select_scope(adapted_cond, sel, con)
        if inner_cond is None:
            inner_cond = adapted_cond.copy()

        probe_q = sel.copy()
        probe_q.set("group", None)
        probe_q.set("having", None)
        probe_q.set("order", None)
        probe_q.set("distinct", None)
        probe_q.set("limit", exp.Limit(expression=exp.Literal.number(5)))

        wc = probe_q.args.get("where")
        comb_w = exp.and_(wc.this.copy(), inner_cond) if (wc and wc.this) else inner_cond
        probe_q.set("where", exp.Where(this=comb_w))

        select_projs: List[exp.Expression] = []
        proj_keys: List[Tuple[str, str]] = []
        for al, meta in alias_map.items():
            t_cols = self._get_table_cols_in_duck(con, meta["table"])
            for c_n in sorted(t_cols):
                alias_lbl = f"__v_{al}__{c_n}"
                select_projs.append(exp.alias_(exp.column(c_n, table=al), alias_lbl))
                proj_keys.append((f"{al}.{c_n}", c_n))

        if not select_projs:
            return res_map

        probe_q.set("expressions", select_projs)
        try:
            rows = con.execute(probe_q.sql("duckdb")).fetchall()
            if rows:
                for idx, (full_k, short_k) in enumerate(proj_keys):
                    vals_for_col: List[Any] = []
                    for r in rows:
                        v = r[idx]
                        if v not in vals_for_col:
                            vals_for_col.append(v)
                    merged_val = vals_for_col[0] if len(vals_for_col) == 1 else vals_for_col
                    res_map[full_k] = merged_val
                    if short_k not in res_map:
                        res_map[short_k] = merged_val
        except Exception as ex:
            sys.stderr.write(f"[DetectivePresent] Не удалось получить внутренние поля строки: {ex}\n")
        return res_map

    def _extract_expr_col_values(
        self,
        expr: Optional[exp.Expression],
        outer_row: Dict[str, Any],
        inner_vals: Dict[str, Any],
    ) -> str:
        """Собирает фактические значения всех колонок, упомянутых в условии expr, включая списки значений по группе."""
        if expr is None:
            return "—"
        pairs: List[str] = []
        seen: Set[str] = set()
        for col in find_cols_in_current_scope(expr):
            c_name = col.name.lower()
            t_al = (col.table or "").lower()
            full_k = f"{t_al}.{c_name}" if t_al else c_name
            if full_k in seen:
                continue
            seen.add(full_k)

            if full_k in inner_vals:
                val = inner_vals[full_k]
            elif c_name in inner_vals:
                val = inner_vals[c_name]
            elif c_name in outer_row:
                val = outer_row[c_name]
            else:
                continue

            if isinstance(val, list):
                fmt_list = ", ".join(self._fmt_val(x) for x in val)
                pairs.append(f"{c_name} IN ({fmt_list})")
            else:
                pairs.append(f"{c_name} = {self._fmt_val(val)}")

        if not pairs:
            sample = [f"{k} = {self._fmt_val(v)}" for k, v in list(outer_row.items())[:2]]
            return ", ".join(sample) if sample else "—"
        return ", ".join(pairs)