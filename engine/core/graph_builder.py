# Файл: engine/core/graph_builder.py
# -*- coding: utf-8 -*-
"""
Миксин построения графа из AST и транспиляции диалектов (GraphBuilderMixin):
- Топологическая сортировка расчётных таблиц (_sort_queries_topologically)
- Построение карточек узлов и рёбер графа (_build_nodes_and_edges, _serialize_select_node)
- Применение отключённых пользователем предикатов (_get_effective_queries)
- Транспиляция финальных запросов в любой целевой диалект (transpile_queries_to_dialect, transpile_final_script).
"""

import sys
from typing import Any, Dict, List, Optional, Set, Tuple
import sqlglot
from sqlglot import exp

from engine.core.predicate_rules import combine_and, split_and
from engine.core.script_parser import get_full_table_name
from engine.formatter import CustomSqlFormatter
from engine.analysis.sugiyama_layout import apply_sugiyama_layout
from engine.core.dialect_adapter import (
    _adapt_clickhouse_ast,
    _adapt_oracle_ast,
    collect_untranslatable_features,
    transpile_ctas_for_target_dialect,
)


class GraphBuilderMixin:
    def _sort_queries_topologically(self, q_map: Dict[str, str]) -> Dict[str, str]:
        """
        Сортирует расчётные таблицы q_map в топологическом порядке,
        чтобы в Финальном скрипте CREATE TABLE всегда шли строго от источников к зависимым витринам!
        """
        if len(q_map) <= 1:
            return q_map

        keys_list = list(q_map.keys())
        key_set = set(keys_list)
        deps: Dict[str, Set[str]] = {k: set() for k in keys_list}

        for k, raw_sql in q_map.items():
            try:
                ast = sqlglot.parse_one(raw_sql, read=self.dialect)
                local_ctes = {c.alias_or_name.lower() for c in ast.find_all(exp.CTE)}
                for tbl in ast.find_all(exp.Table):
                    t_full = get_full_table_name(tbl)
                    if t_full in key_set and t_full not in local_ctes and t_full != k:
                        deps[k].add(t_full)
            except Exception as ex:
                sys.stderr.write(f"[GraphBuilder] Не удалось разобрать зависимости '{k}': {ex}\n")

        ordered_keys: List[str] = []
        visited: Set[str] = set()
        ready = [k for k in keys_list if not deps[k]]

        while ready:
            curr = ready.pop(0)
            if curr in visited:
                continue
            visited.add(curr)
            ordered_keys.append(curr)
            for other in keys_list:
                if other not in visited and curr in deps[other]:
                    deps[other].remove(curr)
                    if not deps[other] and other not in ready:
                        ready.append(other)

        for k in keys_list:
            if k not in visited:
                ordered_keys.append(k)

        return {k: q_map[k] for k in ordered_keys}

    @staticmethod
    def _get_top_level_selects(node_ast: Optional[exp.Expression]) -> List[exp.Select]:
        """Возвращает все верхнеуровневые ветки SELECT для узла (включая все ветки UNION / UNION ALL)."""
        if node_ast is None:
            return []
        if isinstance(node_ast, exp.Select):
            return [node_ast]
        if isinstance(node_ast, exp.Union):
            res: List[exp.Select] = []
            for s in node_ast.find_all(exp.Select):
                p = s.parent
                if p is None or isinstance(p, (exp.Union, exp.CTE, exp.Create, exp.Subquery)):
                    res.append(s)
            return res if res else ([node_ast.find(exp.Select)] if node_ast.find(exp.Select) else [])
        sel = node_ast.find(exp.Select)
        return [sel] if sel else []

    @staticmethod
    def parse_node_id(node_id: str) -> Tuple[str, Optional[str]]:
        return tuple(node_id.split("::cte::", 1)) if "::cte::" in node_id else (node_id, None)

    def parse_expr_safe(self, sql_str: str) -> Optional[exp.Expression]:
        try:
            return sqlglot.parse_one(sql_str, read=self.dialect)
        except Exception:
            return None

    @staticmethod
    def _find_select_in_ast(root_ast: exp.Expression, sub_cte: Optional[str] = None) -> exp.Select:
        if sub_cte:
            for cte in root_ast.find_all(exp.CTE):
                if cte.alias_or_name.lower() == sub_cte.lower():
                    if isinstance(cte.this, exp.Select):
                        return cte.this
                    sel = cte.this.find(exp.Select)
                    if sel:
                        return sel
            raise ValueError(f"CTE '{sub_cte}' не найден")
        return root_ast if isinstance(root_ast, exp.Select) else root_ast.find(exp.Select)

    def eng_find_select_safe(self, root_ast: exp.Expression, c_name: str) -> exp.Expression:
        for cte in root_ast.find_all(exp.CTE):
            if cte.alias_or_name.lower() == c_name.lower():
                return cte.this
        return self._find_select_in_ast(root_ast, c_name)

    def get_select_node(self, owner_table: str, sub_cte: Optional[str] = None) -> Tuple[exp.Expression, exp.Select]:
        root_ast = sqlglot.parse_one(self.queries[owner_table], read=self.dialect)
        return root_ast, self._find_select_in_ast(root_ast, sub_cte)

    def _get_effective_queries(self, q_map: Dict[str, str], apply_disabled: bool = True) -> Dict[str, str]:
        if not (apply_disabled and self.disabled_preds):
            return dict(q_map)

        eff: Dict[str, str] = {}
        for owner, raw_sql in q_map.items():
            owner_k = owner.lower()
            ast = sqlglot.parse_one(raw_sql, read=self.dialect)
            for cte in ast.find_all(exp.CTE):
                c_name = cte.alias_or_name.lower()
                c_sel = cte.this if isinstance(cte.this, exp.Select) else cte.find(exp.Select)
                if c_sel:
                    self._strip_disabled_in_select(c_sel, f"{owner_k}::cte::{c_name}")
            main_sel = ast if isinstance(ast, exp.Select) else ast.find(exp.Select)
            if main_sel:
                self._strip_disabled_in_select(main_sel, owner_k)
            eff[owner] = self._format_ast(ast)
        return eff

    def transpile_queries_to_dialect(
        self, q_map: Dict[str, str], target_dialect: str
    ) -> Dict[str, str]:
        """
        Транспилирует и форматирует словарь запросов q_map из текущего входного диалекта (self.dialect)
        в выбранный целевой диалект (target_dialect) с полным прогоном междиалектных трансформаций sqlglot
        (DISTINCT ON -> ROW_NUMBER(), QUALIFY -> подзапрос, TOP <-> LIMIT, PREWHERE -> WHERE, NVL/DECODE -> CASE).
        """
        target_clean = (target_dialect or self.dialect).lower()
        if target_clean == self.dialect:
            return dict(q_map)

        fmt = CustomSqlFormatter(dialect=target_clean, config=self.fmt_config)
        out: Dict[str, str] = {}
        for tbl_k, raw_sql in q_map.items():
            try:
                ast = sqlglot.parse_one(raw_sql, read=self.dialect)
                self._normalize_comma_joins(ast)
                if self.dialect == "clickhouse" and target_clean != "clickhouse":
                    ast = _adapt_clickhouse_ast(ast.copy())
                elif self.dialect == "oracle" and target_clean != "oracle":
                    ast = _adapt_oracle_ast(ast.copy())

                transpiled_raw = ast.sql(target_clean)
                target_ast = sqlglot.parse_one(transpiled_raw, read=target_clean)
                out[tbl_k] = fmt.format_statement(target_ast)
            except Exception:
                try:
                    transpiled = sqlglot.transpile(raw_sql, read=self.dialect, write=target_clean, pretty=True)
                    out[tbl_k] = transpiled[0] if transpiled else raw_sql
                except Exception:
                    out[tbl_k] = raw_sql
        return out

    def transpile_final_script(
        self,
        target_dialect: Optional[str] = None,
        hide_ddl: bool = False,
        include_drop: Optional[bool] = None,
    ) -> Dict[str, Any]:
        """
        Собирает полный финальный скрипт (DDL + INSERT + создание расчётных витрин)
        в выбранном целевом диалекте target_dialect для Вкладки 3.
        Если в исходных запросах есть конструкции без точного эквивалента в target_dialect
        (Oracle CONNECT BY, @dblink, ClickHouse FINAL и др.), добавляет честное предупреждение
        в SQL-комментарий и в поле warnings ответа.
        """
        target_clean = (target_dialect or self.dialect).lower()
        eff_q = self._get_effective_queries(self.queries, apply_disabled=True)
        transpiled_q = self.transpile_queries_to_dialect(eff_q, target_clean)

        fmt = CustomSqlFormatter(dialect=target_clean, config=self.fmt_config)
        ddl_parts: List[str] = []
        if not hide_ddl:
            for raw_block in self._build_ddl_and_insert_blocks():
                if target_clean == self.dialect:
                    ddl_parts.append(raw_block)
                else:
                    try:
                        b_ast = sqlglot.parse_one(raw_block.rstrip(";"), read=self.dialect)
                        ddl_parts.append(fmt.format_statement(b_ast) + ";")
                    except Exception:
                        ddl_parts.append(raw_block)

        parts: List[str] = list(ddl_parts)
        warnings_list: List[Dict[str, Any]] = []

        for t_name, q_sql in transpiled_q.items():
            table_warns: List[str] = []
            if target_clean != self.dialect:
                raw_src_sql = eff_q.get(t_name, "")
                if raw_src_sql:
                    try:
                        src_ast = sqlglot.parse_one(raw_src_sql, read=self.dialect)
                        table_warns = collect_untranslatable_features(src_ast, self.dialect, target_clean)
                    except Exception:
                        table_warns = []

            ctas_sql = transpile_ctas_for_target_dialect(
                table_name=t_name,
                query_sql=q_sql,
                source_dialect=target_clean,
                target_dialect=target_clean,
                fmt_config=self.fmt_config,
                include_drop=include_drop,
            )

            header_lines = [f"-- Таблица (Финал [{target_clean.upper()}]): {t_name}"]
            if table_warns:
                joined_w = ", ".join(table_warns)
                warn_msg = (
                    f"В таблице '{t_name}' конструкции [{joined_w}] не имеют точного "
                    f"автоматического эквивалента при переводе {self.dialect.upper()} ➔ {target_clean.upper()} — "
                    f"требуется ручная проверка!"
                )
                header_lines.append(f"-- ⚠️ ВНИМАНИЕ: {warn_msg}")
                warnings_list.append({
                    "table": t_name,
                    "features": table_warns,
                    "message": warn_msg,
                })

            parts.append("\n".join(header_lines) + "\n" + ctas_sql)

        return {
            "source_dialect": self.dialect,
            "target_dialect": target_clean,
            "queries": transpiled_q,
            "final_sql": "\n\n".join(parts),
            "warnings": warnings_list,
        }

    def _strip_disabled_in_select(self, sel: exp.Select, nid: str) -> None:
        for zone_kw, cls in (("WHERE", exp.Where), ("HAVING", exp.Having)):
            arg_k = zone_kw.lower()
            clause = sel.args.get(arg_k)
            if clause and clause.this:
                kept = [
                    p for p in split_and(clause.this)
                    if f"{nid}|{zone_kw}|{p.sql(self.dialect)}" not in self.disabled_preds
                ]
                sel.set(arg_k, cls(this=combine_and(kept)) if kept else None)

        for idx, jn in enumerate(sel.args.get("joins") or []):
            on_e = jn.args.get("on")
            if on_e:
                z_key = f"JOIN_{idx}"
                kept = [
                    p for p in split_and(on_e)
                    if f"{nid}|{z_key}|{p.sql(self.dialect)}" not in self.disabled_preds
                ]
                jn.set("on", combine_and(kept) or exp.true())

    def _get_baseline_preds_set(self, owner: str, sub_cte: Optional[str], zone: str) -> Set[str]:
        base_raw = self.baseline_queries.get(owner)
        if not base_raw:
            return set()
        try:
            b_ast = sqlglot.parse_one(base_raw, read=self.dialect)
            b_sel = self._find_select_in_ast(b_ast, sub_cte)
            if zone in ("WHERE", "HAVING"):
                c = b_sel.args.get(zone.lower())
                return {p.sql(self.dialect) for p in split_and(c.this if c else None)}
            if zone.startswith("JOIN_"):
                j_idx = int(zone.split("_")[1])
                joins = b_sel.args.get("joins") or []
                if 0 <= j_idx < len(joins):
                    return {p.sql(self.dialect) for p in split_and(joins[j_idx].args.get("on"))}
        except ValueError:
            # Штатная ситуация: CTE появился позже (например, после выноса подзапроса или ветки UNION)
            return set()
        except Exception as ex:
            sys.stderr.write(f"[GraphBuilder] Ошибка чтения базовых предикатов '{owner}': {ex}\n")
        return set()

    def _build_nodes_and_edges(self, q_map: Dict[str, str]) -> Tuple[Dict[str, Dict[str, Any]], List[Dict[str, str]]]:
        nodes: Dict[str, Dict[str, Any]] = {}
        edges: List[Dict[str, str]] = []
        all_ref: Set[str] = set()

        parsed_asts: Dict[str, exp.Expression] = {
            tbl_name.lower(): sqlglot.parse_one(raw_sql, read=self.dialect)
            for tbl_name, raw_sql in q_map.items()
        }

        def _resolve_source_node_id(src_name: str, local_ctes: Set[str], owner_k: str) -> str:
            if src_name in local_ctes:
                return f"{owner_k}::cte::{src_name}"
            if src_name in q_map:
                return src_name
            all_ref.add(src_name)
            return src_name

        for tbl_k, ast in parsed_asts.items():
            full_owner_sql = self._format_ast(ast)
            with_c = ast.args.get("with_") or ast.args.get("with")
            is_recursive = bool(with_c and with_c.args.get("recursive"))
            cte_list = list(ast.find_all(exp.CTE))
            cte_names = {c.alias_or_name.lower() for c in cte_list}
            cte_ordered_names = [c.alias_or_name.lower() for c in cte_list]

            for cte in cte_list:
                c_name = cte.alias_or_name.lower()
                c_nid = f"{tbl_k}::cte::{c_name}"
                c_sel = cte.this if isinstance(cte.this, exp.Select) else cte.find(exp.Select)
                c_sources = self._get_direct_sources(cte.this)
                is_self_rec = is_recursive and (c_name in c_sources)
                cte_body_sql = self._format_ast(cte.this)

                nodes[c_nid] = self._serialize_select_node(
                    c_nid, c_name, "cte", tbl_k, c_name, c_sel,
                    cte_body_sql, is_recursive=is_self_rec,
                    full_owner_sql=full_owner_sql, cte_names_list=[],
                )
                for src in c_sources:
                    if src == c_name:
                        continue
                    edges.append({"from": _resolve_source_node_id(src, cte_names, tbl_k), "to": c_nid})

            m_copy = ast.copy()
            m_copy.set("with_", None)
            m_copy.set("with", None)
            s_node = m_copy if isinstance(m_copy, exp.Select) else m_copy.find(exp.Select)
            main_select_sql = self._format_ast(m_copy)

            nodes[tbl_k] = self._serialize_select_node(
                tbl_k, tbl_k, "table", tbl_k, None, s_node,
                main_select_sql, is_recursive=False,
                full_owner_sql=full_owner_sql, cte_names_list=cte_ordered_names,
            )
            for src in self._get_direct_sources(m_copy):
                edges.append({"from": _resolve_source_node_id(src, cte_names, tbl_k), "to": tbl_k})

        for ref_tbl in sorted(all_ref | set(self.staging_ddl.keys()) | set(self.staging_inserts.keys())):
            if ref_tbl not in nodes and (ref_tbl in all_ref or not q_map):
                stg_conds = self.staging_filters.get(ref_tbl, [])
                stg_where_preds = [
                    {
                        "pred_id": f"{ref_tbl}|WHERE|{pi}",
                        "sql": c_sql,
                        "disabled": f"{ref_tbl}|WHERE|{c_sql}" in self.disabled_preds,
                        "history": self.pred_lineage.get(f"{ref_tbl}|{c_sql}", [f"🧪 Фильтр стейджинга: {c_sql}"]),
                    }
                    for pi, c_sql in enumerate(stg_conds)
                ]
                active_stg = [c for c in stg_conds if f"{ref_tbl}|WHERE|{c}" not in self.disabled_preds]
                where_part = "\n where " + "\n   and ".join(active_stg) if active_stg else ""
                stg_select_sql = (
                    f"-- Фильтр песочницы (НЕ идёт в финальный скрипт)\n"
                    f"select *\n  from {ref_tbl}{where_part};"
                )
                short_al = ref_tbl.split(".")[-1]
                nodes[ref_tbl] = {
                    "node_id": ref_tbl, "title": ref_tbl, "node_type": "staging", "owner_table": ref_tbl,
                    "sub_cte": None, "from_source": {"table": ref_tbl, "alias": short_al},
                    "joins": [], "where_preds": stg_where_preds, "having_preds": [],
                    "group_by": [], "window_exprs": [], "projections": [], "available_columns": [],
                    "formatted_sql": stg_select_sql, "full_owner_sql": stg_select_sql, "cte_names": [],
                    "can_fold_into": None, "fold_consumers": [], "can_unroll_subqueries": False,
                }

        for nid, ninfo in nodes.items():
            if ninfo["node_type"] == "table":
                owners = sorted({
                    e["to"].split("::cte::")[0]
                    for e in edges
                    if e["from"] == nid and e["to"].split("::cte::")[0] != nid
                })
                ninfo["fold_consumers"] = owners
                ninfo["can_fold_into"] = owners[0] if owners else None

        apply_sugiyama_layout(nodes, edges, direction=self.layout_dir, algo=getattr(self, "layout_algo", "boxes"))
        return nodes, edges

    def _build_ddl_and_insert_blocks(self) -> List[str]:
        blocks: List[str] = []
        for t_name, ddl in self.staging_ddl.items():
            blocks.append(ddl.rstrip(";") + ";")
            for ins in self.staging_inserts.get(t_name, []):
                blocks.append(ins.rstrip(";") + ";")
        return blocks

    @staticmethod
    def _get_direct_sources(node: Optional[exp.Expression]) -> List[str]:
        if not node:
            return []
        res: List[str] = []
        for t in node.find_all(exp.Table):
            if t.name:
                full_n = get_full_table_name(t)
                if full_n and full_n not in res:
                    res.append(full_n)
        return res

    def _resolve_pred_history(
        self, nid: str, owner: str, sub_cte: Optional[str], zone: str, p_sql: str
    ) -> List[str]:
        hist = list(self.pred_lineage.get(f"{nid}|{p_sql}", []))
        if not hist:
            base_set = self._get_baseline_preds_set(owner, sub_cte, zone)
            if p_sql not in base_set:
                old_diff = sorted(base_set)
                if old_diff:
                    hist = [
                        f"Исходно в {nid} ({zone}): {', '.join(old_diff)}",
                        f"✏️ Изменено в {nid} ({zone}): {p_sql}",
                    ]
                else:
                    hist = [f"✏️ Добавлено в {nid} ({zone}): {p_sql}"]
        return hist

    def _serialize_select_node(
        self, nid: str, title: str, ntype: str, owner: str, sub_cte: Optional[str],
        sel: Optional[exp.Select], formatted_sql: str, is_recursive: bool = False,
        full_owner_sql: str = "", cte_names_list: Optional[List[str]] = None,
    ) -> Dict[str, Any]:
        fc = sel.args.get("from_") or sel.args.get("from") if sel else None
        from_info = None
        can_unroll_sq = False

        fc_target = fc.this.this if (fc and isinstance(fc.this, exp.Final)) else (fc.this if fc else None)
        if isinstance(fc_target, exp.Table):
            full_t = get_full_table_name(fc_target)
            from_info = {
                "table": full_t,
                "alias": (fc_target.alias or fc_target.name).lower(),
                "source_tables": [full_t],
            }
        elif isinstance(fc_target, exp.Subquery):
            sq_al = (fc_target.alias or "sub").lower()
            from_info = {
                "table": "(SELECT ...)",
                "alias": sq_al,
                "source_tables": self._get_direct_sources(fc_target),
            }
            if isinstance(fc_target.this, (exp.Select, exp.Union)):
                can_unroll_sq = True

        joins_list = []
        for idx, j in enumerate((sel.args.get("joins") if sel else None) or []):
            j_target = j.this.this if isinstance(j.this, exp.Final) else j.this
            is_lat = isinstance(j_target, exp.Lateral) or bool(j.args.get("method"))
            if is_lat:
                t_name = "(LATERAL SELECT ...)"
                t_al = (j_target.alias or (j_target.this.alias if isinstance(getattr(j_target, "this", None),
                                                                             exp.Subquery) else "") or j.alias or f"lat_{idx + 1}").lower()
                j_src_tables = self._get_direct_sources(j_target)
            elif isinstance(j_target, exp.Subquery) and isinstance(j_target.this, (exp.Select, exp.Union)):
                can_unroll_sq = True
                t_name = "(SELECT ...)"
                t_al = (j_target.alias or f"sub_{idx + 1}").lower()
                j_src_tables = self._get_direct_sources(j_target)
            elif isinstance(j_target, exp.Table):
                t_name = get_full_table_name(j_target)
                t_al = (j_target.alias or j_target.name).lower()
                j_src_tables = [t_name]
            else:
                t_name = j.this.sql(self.dialect)
                t_al = (j.this.alias or "lat").lower()
                j_src_tables = self._get_direct_sources(j.this)

            side, kind = (j.side or "").upper(), (j.kind or "").upper()
            has_on_or_using = bool(j.args.get("on") or j.args.get("using"))
            if "CROSS" in kind or (not side and not kind and not has_on_or_using and not is_lat):
                j_type = "CROSS JOIN"
            elif side in ("LEFT", "RIGHT", "FULL"):
                j_type = f"{side} JOIN"
            else:
                j_type = "INNER JOIN"
            if is_lat:
                j_type += " LATERAL"

            zone_key = f"JOIN_{idx}"
            on_preds = []
            for pi, p in enumerate(split_and(j.args.get("on"))):
                p_clean = p.copy()
                p_clean.comments = None
                p_sql = p_clean.sql(self.dialect)
                hist = self._resolve_pred_history(nid, owner, sub_cte, zone_key, p_sql)
                on_preds.append({
                    "pred_id": f"{nid}|{zone_key}|{pi}",
                    "sql": p_sql,
                    "disabled": f"{nid}|{zone_key}|{p_sql}" in self.disabled_preds,
                    "history": hist,
                })

            if not on_preds and j.args.get("using"):
                u_cols = ", ".join(u.sql(self.dialect) for u in j.args.get("using"))
                on_preds.append({
                    "pred_id": f"{nid}|{zone_key}|0",
                    "sql": f"USING ({u_cols})",
                    "disabled": False,
                    "history": [],
                })

            joins_list.append({
                "join_idx": idx, "join_type": j_type, "is_left": "LEFT" in j_type,
                "is_lateral": is_lat, "table": t_name, "alias": t_al,
                "source_tables": j_src_tables, "on_preds": on_preds,
            })

        wc = sel.args.get("where") if sel else None
        where_preds = []
        for pi, p in enumerate(split_and(wc.this if wc else None)):
            p_clean = p.copy()
            p_clean.comments = None
            p_sql = p_clean.sql(self.dialect)
            hist = self._resolve_pred_history(nid, owner, sub_cte, "WHERE", p_sql)
            where_preds.append({
                "pred_id": f"{nid}|WHERE|{pi}",
                "sql": p_sql,
                "disabled": f"{nid}|WHERE|{p_sql}" in self.disabled_preds,
                "history": hist,
            })

        hc = sel.args.get("having") if sel else None
        having_preds = []
        for pi, p in enumerate(split_and(hc.this if hc else None)):
            p_clean = p.copy()
            p_clean.comments = None
            p_sql = p_clean.sql(self.dialect)
            hist = self._resolve_pred_history(nid, owner, sub_cte, "HAVING", p_sql)
            having_preds.append({
                "pred_id": f"{nid}|HAVING|{pi}",
                "sql": p_sql,
                "disabled": f"{nid}|HAVING|{p_sql}" in self.disabled_preds,
                "history": hist,
            })

        gc = sel.args.get("group") if sel else None
        win_exprs = [w.sql(self.dialect) for w in (sel.find_all(exp.Window) if sel else [])]
        auto_set = self.auto_added_cols.get(nid, set())
        projs = [
            {"proj_idx": i, "sql": p.sql(self.dialect), "alias": p.alias_or_name.lower(), "is_auto": p.alias_or_name.lower() in auto_set}
            for i, p in enumerate(sel.expressions if sel else [])
        ]

        union_cnt = 0
        can_unroll_union = False
        has_star_any_branch = any(p["sql"] == "*" or p["sql"].endswith(".*") for p in projs)
        subquery_warns: List[str] = []
        local_cte_set = set(cte_names_list or [])
        if full_owner_sql:
            try:
                owner_ast_chk = sqlglot.parse_one(full_owner_sql, read=self.dialect)
                for c_def in owner_ast_chk.find_all(exp.CTE):
                    local_cte_set.add(c_def.alias_or_name.lower())
            except Exception as ex:
                sys.stderr.write(f"[GraphBuilder] Не удалось прочитать CTE '{owner}': {ex}\n")
        try:
            full_node_ast = sqlglot.parse_one(formatted_sql, read=self.dialect)
            top_selects = self._get_top_level_selects(full_node_ast)
            unions = list(full_node_ast.find_all(exp.Union))
            if unions:
                union_cnt = len(unions) + 1
                base_prefix = sub_cte if sub_cte else owner
                if top_selects and not all(
                    self._is_trivial_unrolled_union_branch(b_s, local_cte_set, base_prefix) for b_s in top_selects
                ):
                    can_unroll_union = True
            for b_s in top_selects:
                for p in b_s.expressions:
                    if isinstance(p, exp.Star) or (isinstance(p, exp.Column) and isinstance(p.this, exp.Star)):
                        has_star_any_branch = True
            for sq in full_node_ast.find_all(exp.Subquery):
                sq_s = sq.sql(self.dialect)
                subquery_warns.append(sq_s[:65] + ("..." if len(sq_s) > 65 else ""))
        except Exception as ex:
            sys.stderr.write(f"[GraphBuilder] Ошибка сериализации узла '{nid}': {ex}\n")

        return {
            "node_id": nid, "title": title, "node_type": ntype, "owner_table": owner, "sub_cte": sub_cte,
            "is_recursive": is_recursive, "from_source": from_info, "joins": joins_list,
            "where_preds": where_preds, "having_preds": having_preds,
            "group_by": [g.sql(self.dialect) for g in (gc.expressions if gc else [])],
            "window_exprs": win_exprs, "projections": projs, "available_columns": [],
            "formatted_sql": formatted_sql,
            "full_owner_sql": full_owner_sql or formatted_sql,
            "cte_names": cte_names_list or [],
            "union_branches": union_cnt,
            "can_unroll_union": can_unroll_union,
            "subquery_warnings": subquery_warns,
            "can_unroll_subqueries": can_unroll_sq,
            "has_select_star": has_star_any_branch,
        }