# Файл: engine/query_linter.py
# -*- coding: utf-8 -*-
"""
Автоматический аудитор архитектуры SQL-запроса (Query Linter):
1) Ловушка LEFT JOIN №1: фильтр по правой таблице LEFT JOIN в WHERE.
2) Ловушка LEFT JOIN №2: фильтр по левой таблице внутри ON LEFT JOIN.
3) Ловушка NOT IN (SELECT ...): срабатывает ТОЛЬКО если подзапрос реально возвращает NULL
   на текущих данных с учётом всех активных фильтров WHERE / CTE / Стейджинга (или если в БД нет данных и нет IS NOT NULL).
4) SELECT * / alias.*: предупреждает, что звёздочка скрывает поколоночный Lineage (CLL).
5) LIMIT / FETCH без ORDER BY.
"""

from typing import Any, Dict, List
import sqlglot
from sqlglot import exp

from engine.core.predicate_rules import extract_alias_map, find_cols_in_current_scope, split_and


def run_automatic_query_audit(
    engine: Any,
    nodes: Dict[str, Dict[str, Any]],
    execution: Dict[str, Any],
    con: Any = None,
) -> Dict[str, Any]:
    issues: List[Dict[str, Any]] = []
    node_warnings: Dict[str, List[Dict[str, str]]] = {}
    warn_preds: List[str] = []
    warn_joins: List[str] = []

    eff_queries = engine._get_effective_queries(engine.queries, apply_disabled=True)

    def _add_issue(
        nid: str,
        severity: str,
        title: str,
        detail: str,
        pred_id: str = "",
        join_key: str = "",
        fix_kind: str = "",
        fix_target: str = "",
    ) -> None:
        item = {
            "node_id": nid,
            "severity": severity,
            "title": title,
            "detail": detail,
            "pred_id": pred_id,
            "join_key": join_key,
            "fix_kind": fix_kind,
            "fix_target": fix_target,
        }
        issues.append(item)
        node_warnings.setdefault(nid, []).append(
            {
                "severity": severity,
                "title": title,
                "detail": detail,
                "fix_kind": fix_kind,
                "fix_target": fix_target,
            }
        )
        if pred_id and pred_id not in warn_preds:
            warn_preds.append(pred_id)
        if join_key and join_key not in warn_joins:
            warn_joins.append(join_key)

    for nid, ninfo in nodes.items():
        if ninfo.get("node_type") == "staging":
            continue
        owner = ninfo["owner_table"]
        sub_cte = ninfo["sub_cte"]
        raw_q = eff_queries.get(owner) or engine.queries.get(owner, "")
        if not raw_q:
            continue

        try:
            root_ast = sqlglot.parse_one(raw_q, read=engine.dialect)
            sel = engine._find_select_in_ast(root_ast, sub_cte)
        except Exception:
            continue

        if not isinstance(sel, exp.Select):
            continue

        # 0. Проверка на SELECT * или SELECT alias.*
        has_star = any(
            isinstance(p, exp.Star)
            or (isinstance(p, exp.Column) and isinstance(p.this, exp.Star))
            for p in sel.expressions
        )
        if has_star:
            _add_issue(
                nid,
                "medium",
                "🌟 В SELECT используется «*» (скрыта трассировка полей)",
                "Звёздочка «*» мешает сквозной поколоночной трассировке (CLL). Нажмите «✂️ Развернуть * в поля» на карточке узла, чтобы явно выписать колонки.",
                fix_kind="expand_star",
                fix_target=nid,
            )

        # 0b. Проверка на диалектные / неподдерживаемые визуальным графом конструкции
        unsupported_list = _detect_unsupported_or_dialect_constructs(sel, raw_q, engine.dialect)
        if unsupported_list:
            constructs_str = ", ".join(unsupported_list)
            _add_issue(
                nid,
                "medium",
                f"🧩 Специфичный синтаксис СУБД: {constructs_str}",
                f"Конструкция [{constructs_str}] бережно сохранена в SQL-коде узла, но не раскладывается на визуальные блоки графа (редактируйте её вручную через «✏️ Код узла»).",
            )

        alias_map = extract_alias_map(sel)
        left_join_aliases: Dict[str, int] = {
            al: meta["join_idx"]
            for al, meta in alias_map.items()
            if meta.get("join_kind") == "LEFT"
        }

        # Используем оригинальный список предикатов узла для точного совпадения индекса pred_id на карточке
        orig_root = sqlglot.parse_one(engine.queries.get(owner, raw_q), read=engine.dialect)
        orig_sel = engine._find_select_in_ast(orig_root, sub_cte)
        where_c = orig_sel.args.get("where")
        w_preds = split_and(where_c.this if where_c else None)

        # Собираем колонки, для которых в этом же WHERE уже явно написано "col IS NOT NULL"
        not_null_guarded_cols = set()
        for wp in w_preds:
            if f"{nid}|WHERE|{wp.sql(engine.dialect)}" in engine.disabled_preds:
                continue
            for is_node in wp.find_all(exp.Is):
                if isinstance(is_node.expression, exp.Null) and isinstance(is_node.parent, exp.Not):
                    if isinstance(is_node.this, exp.Column):
                        not_null_guarded_cols.add(
                            f"{(is_node.this.table or '').lower()}.{is_node.this.name.lower()}"
                        )

        for p_idx, p_expr in enumerate(w_preds):
            p_sql = p_expr.sql(engine.dialect)
            if f"{nid}|WHERE|{p_sql}" in engine.disabled_preds:
                continue
            pred_id = f"{nid}|WHERE|{p_idx}"

            # 1a. Ловушка LEFT JOIN в WHERE
            refs = {c.table.lower() for c in find_cols_in_current_scope(p_expr) if c.table}
            if len(refs) == 1:
                only_al = next(iter(refs))
                if only_al in left_join_aliases:
                    has_null_guard = any(
                        isinstance(sub, (exp.Is, exp.Coalesce, exp.If, exp.Or))
                        for sub in p_expr.walk()
                    )
                    if not has_null_guard:
                        tbl_n = alias_map[only_al]["table"]
                        _add_issue(
                            nid,
                            "high",
                            "⚠️ Ловушка LEFT JOIN в WHERE",
                            f"Условие WHERE [{p_sql}] обращается к правой таблице LEFT JOIN '{tbl_n} ({only_al})' без учёта NULL и превращает LEFT JOIN в INNER JOIN!",
                            pred_id=pred_id,
                            join_key=f"{nid}|JOIN_{left_join_aliases[only_al]}",
                            fix_kind="move_to_left_join_on",
                            fix_target=f"{nid}|JOIN_{left_join_aliases[only_al]}",
                        )

            # 1b. Ловушка WHERE x NOT IN (SELECT y FROM ...)
            # Подсвечиваем ТОЛЬКО если подзапрос реально возвращает NULL на текущих отфильтрованных данных!
            for not_node in p_expr.find_all(exp.Not):
                if isinstance(not_node.this, exp.In):
                    in_node = not_node.this
                    sq = in_node.args.get("query")
                    inner_q = sq.this if isinstance(sq, exp.Subquery) else sq
                    if isinstance(inner_q, exp.Select) and inner_q.expressions:
                        null_found = _check_subquery_has_null(con, inner_q)
                        if null_found:
                            _add_issue(
                                nid,
                                "critical",
                                "💀 Ловушка NOT IN с NULL (0 строк!)",
                                f"Подзапрос внутри [{p_sql}] возвращает NULL на текущих данных! В SQL 'x NOT IN (..., NULL)' всегда даёт UNKNOWN и убивает всю выборку (добавьте IS NOT NULL).",
                                pred_id=pred_id,
                                fix_kind="add_not_in_not_null",
                                fix_target=pred_id,
                            )

        # 2. Проверка секций ON LEFT JOIN на фильтр левой таблицы
        for j_info in ninfo.get("joins") or []:
            j_idx = j_info["join_idx"]
            j_al = j_info["alias"]
            if j_info.get("is_left"):
                joins_ast = orig_sel.args.get("joins") or []
                if j_idx < len(joins_ast):
                    on_preds = split_and(joins_ast[j_idx].args.get("on"))
                    for pi, op in enumerate(on_preds):
                        op_sql = op.sql(engine.dialect)
                        if f"{nid}|JOIN_{j_idx}|{op_sql}" in engine.disabled_preds:
                            continue
                        op_refs = {c.table.lower() for c in find_cols_in_current_scope(op) if c.table}
                        if op_refs and j_al not in op_refs:
                            _add_issue(
                                nid,
                                "medium",
                                "⚠️ Фильтр левой таблицы в ON LEFT JOIN",
                                f"Условие [{op_sql}] в ON LEFT JOIN '{j_info['table']}' не фильтрует левую таблицу, а лишь зануляет правую!",
                                pred_id=f"{nid}|JOIN_{j_idx}|{pi}",
                                join_key=f"{nid}|JOIN_{j_idx}",
                            )

        # 3. Проверка LIMIT без ORDER BY
        if (sel.args.get("limit") or sel.args.get("fetch")) and not sel.args.get("order"):
            _add_issue(
                nid,
                "low",
                "🎲 LIMIT без ORDER BY",
                "Срез LIMIT используется без сортировки ORDER BY — результат недетерминирован.",
            )

    return {
        "total_issues": len(issues),
        "issues": issues,
        "node_warnings": node_warnings,
        "warn_preds": warn_preds,
        "warn_joins": warn_joins,
    }


def _check_subquery_has_null(con: Any, sub_sel: exp.Select) -> bool:
    if con is None or not sub_sel.expressions:
        return False
    try:
        first_proj = sub_sel.expressions[0]
        col_expr = first_proj.this if isinstance(first_proj, exp.Alias) else first_proj
        test_q = sub_sel.copy()
        test_q.set("expressions", [exp.Literal.number(1)])
        wc = test_q.args.get("where")
        is_null_cond = exp.Is(this=col_expr.copy(), expression=exp.Null())
        new_w = exp.and_(wc.this.copy(), is_null_cond) if (wc and wc.this) else is_null_cond
        test_q.set("where", exp.Where(this=new_w))
        cnt = con.execute(f"SELECT COUNT(*) FROM ({test_q.sql('duckdb')}) AS __null_chk").fetchone()[0]
        return cnt > 0
    except Exception:
        return False

def _detect_unsupported_or_dialect_constructs(
    sel: exp.Select, raw_q: str, dialect: str
) -> List[str]:
    """
    Находит специфичные конструкции СУБД, которые сохраняются в SQL-коде узла без потерь,
    но не управляются визуальными кнопками графа (или не поддерживаются локальной песочницей DuckDB).
    """
    found: List[str] = []
    if sel.args.get("connect"):
        found.append("START WITH / CONNECT BY (иерархический запрос Oracle)")
    if sel.args.get("prewhere"):
        found.append("PREWHERE (специфика ClickHouse)")
    if sel.args.get("laterals"):
        found.append("ARRAY JOIN / LATERAL VIEW")
    if sel.args.get("sample") or list(sel.find_all(exp.TableSample)):
        found.append("SAMPLE / TABLESAMPLE")
    if sel.args.get("locks"):
        found.append("FOR UPDATE / FOR SHARE (блокировка строк)")
    if sel.args.get("hints"):
        found.append("Оптимизаторные хинты (Hints)")
    if sel.args.get("settings"):
        found.append("SETTINGS (настройки выполнения ClickHouse)")

    dist = sel.args.get("distinct")
    if dist and dist.args.get("on"):
        found.append("DISTINCT ON (...)")

    grp = sel.args.get("group")
    if grp and any(grp.args.get(k) for k in ("grouping_sets", "cube", "rollup", "totals")):
        found.append("GROUPING SETS / ROLLUP / CUBE / WITH TOTALS")

    for tbl in sel.find_all(exp.Table):
        if tbl.args.get("pivots"):
            found.append("PIVOT / UNPIVOT")
        if tbl.args.get("when") or tbl.args.get("version"):
            found.append("Time Travel / Flashback (AT / BEFORE / VERSIONS)")
        if tbl.args.get("hints"):
            found.append("Табличные хинты (WITH NOLOCK / INDEX)")
        t_sql = tbl.sql(dialect)
        if "@" in t_sql:
            found.append("Oracle DBLink (@dblink)")
        if " FINAL" in t_sql.upper():
            found.append("ClickHouse FINAL")

    if "MATCH_RECOGNIZE" in raw_q.upper():
        found.append("MATCH_RECOGNIZE")

    # Убираем дубли, сохраняя порядок
    unique: List[str] = []
    for item in found:
        if item not in unique:
            unique.append(item)
    return unique