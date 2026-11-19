# Файл: engine/detective/detective_static.py
# -*- coding: utf-8 -*-
"""
Миксин Сыщика для Режима №4 («Статический анализ узких мест без данных»):
- Работает на голом SQL (без CREATE TABLE и без INSERT).
- Проходит вверх по графу от целевой таблицы и подсвечивает ВСЕ конструкции,
  способные отсечь или размножить строки (INNER/RIGHT/CROSS JOIN, WHERE, HAVING, DISTINCT, LIMIT, окна).
- Поскольку любой WHERE, HAVING или INNER JOIN отсекает всю строку целиком, никогда не скрывает их
  при указании фокус-колонки, а предикаты, напрямую содержащие исходные колонки фокус-поля,
  помечает маркером «🎯 (прямое влияние на фокус-поле)».
"""

from typing import Any, Dict, List, Set
import sqlglot
from sqlglot import exp

from engine.core.predicate_rules import (
    build_projection_maps,
    extract_alias_map,
    find_cols_in_current_scope,
    split_and,
)


class DetectiveStaticMixin:
    def _build_focus_cols_by_node(
        self,
        target_node: str,
        initial_focus_cols: Set[str],
        ordered_nodes: List[Dict[str, Any]],
        edges: List[Dict[str, str]],
    ) -> Dict[str, Set[str]]:
        """Пробрасывает фокус-колонки вверх по графу через выражения SELECT (... AS alias)."""
        if not initial_focus_cols:
            return {}

        focus_by_node: Dict[str, Set[str]] = {
            n["node_id"]: set(initial_focus_cols) for n in ordered_nodes
        }

        for n in reversed(ordered_nodes):
            nid = n["node_id"]
            if n["node_type"] == "staging":
                continue
            curr_focus = focus_by_node.get(nid, set())
            owner, sub_cte = self.eng.parse_node_id(nid)
            branches = self._get_node_select_branches(owner, sub_cte)
            if not branches:
                continue

            expanded_in_node: Set[str] = set(curr_focus)
            for sel in branches:
                out_to_in, _ = build_projection_maps(sel)
                for fc in list(curr_focus):
                    if fc in out_to_in:
                        for col in out_to_in[fc].find_all(exp.Column):
                            if col.name:
                                expanded_in_node.add(col.name.lower())

            focus_by_node[nid] = expanded_in_node
            for e in edges:
                if e["to"] == nid and e["from"] in focus_by_node:
                    focus_by_node[e["from"]] |= expanded_in_node

        return focus_by_node

    def investigate_static_bottlenecks(
        self, state: Dict[str, Any], target_node: str, focus_text: str = ""
    ) -> Dict[str, Any]:
        nodes = state.get("nodes") or {}
        if not target_node or target_node not in nodes:
            raise ValueError("Выберите целевую таблицу из списка!")

        edges = state.get("edges") or []
        upstream_ids = self._get_upstream_subgraph(target_node, edges)
        ordered = [
            n for n in self.eng._topological_node_order(nodes, edges)
            if n["node_id"] in upstream_ids
        ]

        focus_cols: Set[str] = set()
        clean_focus = focus_text.strip()
        if clean_focus and clean_focus != "1=1":
            try:
                f_ast = sqlglot.parse_one(clean_focus, read=self.dialect)
                focus_cols = {c.name.lower() for c in f_ast.find_all(exp.Column) if c.name}
            except Exception:
                for tok in clean_focus.replace(",", " ").split():
                    t_clean = tok.strip().lower().split(".")[-1]
                    if t_clean.isidentifier():
                        focus_cols.add(t_clean)

        focus_by_node = self._build_focus_cols_by_node(target_node, focus_cols, ordered, edges)

        node_badges: Dict[str, Dict[str, Any]] = {}
        culprit_preds: List[str] = []
        culprit_joins: List[str] = []
        bottleneck_summaries: List[str] = []

        for n in ordered:
            nid = n["node_id"]
            node_focus_cols = focus_by_node.get(nid, focus_cols)

            if n["node_type"] == "staging":
                stg_conds = self.eng.staging_filters.get(nid, [])
                if stg_conds:
                    for idx, _ in enumerate(stg_conds):
                        culprit_preds.append(f"{nid}|WHERE|{idx}")
                    node_badges[nid] = {
                        "status": "dup_propagated",
                        "badge": f"🧪 Фильтры стейджинга ({len(stg_conds)})",
                        "detail": f"Активные песочные фильтры: {'; '.join(stg_conds)}",
                    }
                    bottleneck_summaries.append(f"[{n['title']}]: фильтр стейджинга ({len(stg_conds)})")
                else:
                    node_badges[nid] = {
                        "status": "alive",
                        "badge": "🟢 Входная таблица",
                        "detail": "Источник данных (проверьте наличие исходных записей).",
                    }
                continue

            owner, sub_cte = self.eng.parse_node_id(nid)
            branches = self._get_node_select_branches(owner, sub_cte)
            if not branches:
                continue

            sel = branches[0]
            alias_map = extract_alias_map(sel)
            left_aliases = {
                al for al, m in alias_map.items() if m.get("join_kind") == "LEFT"
            }

            risks_in_node: List[str] = []

            # 1. Проверяем JOIN (INNER / RIGHT / FULL / LEFT)
            joins_ast = sel.args.get("joins") or []
            for j_info in n.get("joins") or []:
                j_idx = j_info["join_idx"]
                j_type = j_info["join_type"]
                j_tbl = j_info["table"]
                on_preds = j_info.get("on_preds") or []
                on_sql = " AND ".join(p["sql"] for p in on_preds if not p.get("disabled"))

                j_cols: Set[str] = set()
                if j_idx < len(joins_ast):
                    j_cols = {
                        c.name.lower()
                        for c in find_cols_in_current_scope(joins_ast[j_idx].args.get("on"))
                        if c.name
                    }
                direct_j_mark = (
                    " 🎯 (прямое влияние на фокус-поле)"
                    if (node_focus_cols and (node_focus_cols & j_cols))
                    else ""
                )

                if "INNER" in j_type or "RIGHT" in j_type or "CROSS" in j_type:
                    culprit_joins.append(f"{nid}|JOIN_{j_idx}")
                    risks_in_node.append(
                        f"{j_type} {j_tbl} ON [{on_sql or 'TRUE'}] (отсечёт строку при NULL или отсутствии ключа в '{j_tbl}'){direct_j_mark}"
                    )
                elif "LEFT" in j_type:
                    if not node_focus_cols or not j_cols or (node_focus_cols & j_cols):
                        risks_in_node.append(
                            f"LEFT JOIN {j_tbl} ON [{on_sql}] (может размножить строки при дублях ключа в '{j_tbl}'){direct_j_mark}"
                        )

            # 2. Проверяем ВСЕ активные условия WHERE (без пропуска при указании фокус-колонки!)
            where_c = sel.args.get("where")
            w_preds = split_and(where_c.this if where_c else None)
            for idx, p in enumerate(w_preds):
                p_sql = p.sql(self.dialect)
                if f"{nid}|WHERE|{p_sql}" in self.eng.disabled_preds:
                    continue
                p_cols = {c.name.lower() for c in find_cols_in_current_scope(p) if c.name}
                direct_w_mark = (
                    " 🎯 (прямое влияние на фокус-поле)"
                    if (node_focus_cols and (node_focus_cols & p_cols))
                    else ""
                )

                culprit_preds.append(f"{nid}|WHERE|{idx}")
                p_als = {c.table.lower() for c in find_cols_in_current_scope(p) if c.table}
                if p_als and p_als.issubset(left_aliases):
                    risks_in_node.append(
                        f"⚠️ Ловушка LEFT JOIN в WHERE [{p_sql}] (убивает NULL-строки правой таблицы){direct_w_mark}"
                    )
                elif "not in" in p_sql.lower():
                    risks_in_node.append(
                        f"💀 Риск NOT IN в WHERE [{p_sql}] (вернёт 0 строк, если подзапрос выдаст NULL){direct_w_mark}"
                    )
                else:
                    risks_in_node.append(f"Фильтр WHERE [{p_sql}]{direct_w_mark}")

            # 3. Проверяем GROUP BY / HAVING / DISTINCT / окна / LIMIT
            if n.get("group_by"):
                risks_in_node.append(f"Агрегация GROUP BY ({', '.join(n['group_by'])}) — схлопывает строки")

            having_c = sel.args.get("having")
            for idx, hp in enumerate(split_and(having_c.this if having_c else None)):
                hp_sql = hp.sql(self.dialect)
                if f"{nid}|HAVING|{hp_sql}" not in self.eng.disabled_preds:
                    hp_cols = {c.name.lower() for c in find_cols_in_current_scope(hp) if c.name}
                    direct_h_mark = (
                        " 🎯 (прямое влияние на фокус-поле)"
                        if (node_focus_cols and (node_focus_cols & hp_cols))
                        else ""
                    )
                    culprit_preds.append(f"{nid}|HAVING|{idx}")
                    risks_in_node.append(f"Фильтр групп HAVING [{hp_sql}]{direct_h_mark}")

            if sel.args.get("distinct"):
                risks_in_node.append("Дедупликация SELECT DISTINCT")
            if n.get("window_exprs"):
                risks_in_node.append(f"Оконная функция ({n['window_exprs'][0]})")
            if sel.args.get("limit") or sel.args.get("fetch"):
                lim_s = (sel.args.get("limit") or sel.args.get("fetch")).sql(self.dialect)
                risks_in_node.append(f"Срез {lim_s}")

            if risks_in_node:
                has_hard_filter = any(
                    k.startswith(f"{nid}|") for k in culprit_preds + culprit_joins
                )
                node_badges[nid] = {
                    "status": "dropped_here" if has_hard_filter else "dup_propagated",
                    "badge": f"🔦 Узких мест: {len(risks_in_node)}",
                    "detail": " • ".join(risks_in_node),
                }
                bottleneck_summaries.append(
                    f"• [{n['title']}]: " + "; ".join(risks_in_node)
                )
            else:
                node_badges[nid] = {
                    "status": "alive",
                    "badge": "🟢 Прямой проход",
                    "detail": "В узле нет отсекающих фильтров WHERE и INNER JOIN.",
                }

        focus_note = f" (фокус: {clean_focus})" if (clean_focus and clean_focus != "1=1") else ""
        if bottleneck_summaries:
            verdict = (
                f"🔦 Статический анализ пути к «{nodes[target_node]['title']}»{focus_note} "
                f"(без данных, найдено узлов с фильтрацией: {len(bottleneck_summaries)}): "
                + " ➔ ".join(bottleneck_summaries)
            )
        else:
            verdict = (
                f"✅ На пути к «{nodes[target_node]['title']}»{focus_note} не обнаружено "
                f"отсекающих условий WHERE, INNER JOIN или срезов LIMIT."
            )

        return {
            "mode": "static_bottlenecks",
            "target_node": target_node,
            "verdict": verdict,
            "node_badges": node_badges,
            "culprit_preds": culprit_preds,
            "culprit_joins": culprit_joins,
        }