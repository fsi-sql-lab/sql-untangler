# Файл: engine/predicate_rules.py
# -*- coding: utf-8 -*-
"""
Движок правил реляционной алгебры для перетаскивания предикатов:
- WHERE ⇄ JOIN ON ⇄ HAVING внутри узла
- Двусторонний межузловой перенос (Pushdown в источник/CTE и Pullup в родителя)
- Защита от выноса межальясных связок JOIN (ch.id = c.id) в другой узел (предотвращение ON TRUE)
- Точное разрешение алиасов таблиц при Pullup (c.channel_id не путается с ch.channel_id).
"""

from typing import Any, Dict, List, Optional, Set, Tuple
from sqlglot import exp

from engine.core.script_parser import get_full_table_name

AGG_CLASSES = (exp.AggFunc, exp.Count, exp.Sum, exp.Avg, exp.Min, exp.Max)


def split_and(node: Optional[exp.Expression]) -> List[exp.Expression]:
    if node is None:
        return []
    if isinstance(node, exp.And):
        return split_and(node.left) + split_and(node.right)
    if isinstance(node, exp.Paren) and isinstance(node.this, exp.And):
        return split_and(node.this)
    return [node]


def combine_and(exprs: List[exp.Expression]) -> Optional[exp.Expression]:
    if not exprs:
        return None
    res = exprs[0]
    for e in exprs[1:]:
        res = exp.and_(res, e)
    return res


def has_aggregate(expr: exp.Expression) -> bool:
    return any(isinstance(sub, AGG_CLASSES) for sub in expr.walk())


def find_cols_in_current_scope(expr: Optional[exp.Expression]) -> List[exp.Column]:
    """
    Возвращает все exp.Column только из текущей области видимости (Scope),
    НЕ заходя внутрь вложенных подзапросов (exp.Select / exp.Subquery).
    """
    if expr is None:
        return []
    cols: List[exp.Column] = []
    for node in expr.walk(
        bfs=False,
        prune=lambda n: n is not expr and isinstance(n, (exp.Select, exp.Subquery)),
    ):
        if isinstance(node, exp.Column):
            cols.append(node)
    return cols


def get_referenced_aliases(expr: exp.Expression, alias_map: Dict[str, Dict[str, Any]]) -> Set[str]:
    refs: Set[str] = set()
    for col in find_cols_in_current_scope(expr):
        tbl_al = (col.table or "").lower()
        if tbl_al and tbl_al in alias_map:
            refs.add(tbl_al)
        elif not tbl_al and len(alias_map) == 1:
            refs.add(next(iter(alias_map.keys())))
    return refs


def detect_order_sensitive_barriers(sel: exp.Select) -> List[str]:
    barriers: List[str] = []
    if list(sel.find_all(exp.Window)):
        barriers.append("оконная функция OVER (...)")
    if sel.args.get("limit") is not None or sel.args.get("offset") is not None:
        barriers.append("LIMIT / OFFSET")
    if sel.args.get("distinct") is not None:
        barriers.append("DISTINCT")
    return barriers


def extract_alias_map(sel: exp.Select) -> Dict[str, Dict[str, Any]]:
    alias_map: Dict[str, Dict[str, Any]] = {}
    from_c = sel.args.get("from_") or sel.args.get("from")
    if from_c and isinstance(from_c.this, exp.Table):
        t = from_c.this
        t_name = get_full_table_name(t)
        al = (t.alias or t.name).lower()
        alias_map[al] = {"table": t_name, "zone": "FROM", "join_kind": "FROM", "join_idx": -1}

    for idx, j in enumerate(sel.args.get("joins") or []):
        if isinstance(j.this, exp.Table):
            t = j.this
            t_name = get_full_table_name(t)
            al = (t.alias or t.name).lower()
            side = (j.side or "").upper()
            kind = (j.kind or "INNER").upper()
            full_kind = f"{side} {kind} JOIN".strip()
            j_cat = "LEFT" if "LEFT" in full_kind else ("FULL" if "FULL" in full_kind else "INNER")
            alias_map[al] = {
                "table": t_name,
                "zone": f"JOIN_{idx}",
                "join_kind": j_cat,
                "join_idx": idx,
            }
    return alias_map


def build_projection_maps(sel: exp.Select) -> Tuple[Dict[str, exp.Expression], Dict[str, str]]:
    out_to_inner: Dict[str, exp.Expression] = {}
    inner_col_to_out: Dict[str, str] = {}
    for proj in sel.expressions:
        out_name = proj.alias_or_name.lower()
        inner_expr = proj.this if isinstance(proj, exp.Alias) else proj
        out_to_inner[out_name] = inner_expr.copy()
        if isinstance(inner_expr, exp.Column):
            c_low = inner_expr.name.lower()
            t_al = (inner_expr.table or "").lower()
            if t_al:
                inner_col_to_out[f"{t_al}.{c_low}"] = out_name
            # Сохраняем безальясный ключ только если он ещё не занят другой таблицей
            if c_low not in inner_col_to_out:
                inner_col_to_out[c_low] = out_name
    return out_to_inner, inner_col_to_out


def rewrite_for_pushdown(pred: exp.Expression, child_sel: exp.Select) -> Tuple[exp.Expression, str]:
    out_to_inner, _ = build_projection_maps(child_sel)
    from_c = child_sel.args.get("from_") or child_sel.args.get("from")
    default_inner_alias = ""
    if from_c and isinstance(from_c.this, exp.Table):
        default_inner_alias = (from_c.this.alias or from_c.this.name).lower()

    new_pred = pred.copy()
    for col in list(new_pred.find_all(exp.Column)):
        c_name = col.name.lower()
        if c_name in out_to_inner:
            mapped = out_to_inner[c_name].copy()
            if not isinstance(mapped, exp.Column):
                mapped = exp.Paren(this=mapped)
            col.replace(mapped)
        else:
            col.set("table", exp.to_identifier(default_inner_alias) if default_inner_alias else None)

    target_clause = "HAVING" if has_aggregate(new_pred) else "WHERE"
    return new_pred, target_clause


def rewrite_for_pullup(
    pred: exp.Expression,
    child_sel: exp.Select,
    parent_alias_for_child: str,
    mutate_child_select: bool = False,
) -> Tuple[exp.Expression, List[str]]:
    out_to_inner, inner_col_to_out = build_projection_maps(child_sel)
    alias_map = extract_alias_map(child_sel)
    multi_table = len(alias_map) > 1
    existing_out_names = set(out_to_inner.keys())

    added_cols: List[str] = []
    new_pred = pred.copy()

    for col in list(new_pred.find_all(exp.Column)):
        inner_name = col.name.lower()
        col_al = (col.table or "").lower()

        if col_al and f"{col_al}.{inner_name}" in inner_col_to_out:
            out_name = inner_col_to_out[f"{col_al}.{inner_name}"]
        elif not col_al or not multi_table:
            out_name = inner_col_to_out.get(inner_name)
        else:
            # В многотабличном запросе колонка с алиасом col_al НЕ должна мапиться на одноимённую колонку чужого алиаса!
            out_name = None

        if not out_name:
            # Если имя inner_name уже занято другой таблицей в SELECT (например ch.channel_id vs c.channel_id),
            # даём уникальное имя с префиксом алиаса (c_channel_id)!
            if inner_name in existing_out_names and col_al:
                out_name = f"{col_al}_{inner_name}"
            else:
                out_name = inner_name
            existing_out_names.add(out_name)
            added_cols.append(out_name)
            if mutate_child_select:
                proj_expr = (
                    exp.alias_(col.copy(), out_name)
                    if out_name != inner_name
                    else col.copy()
                )
                child_sel.append("expressions", proj_expr)

        col.set("this", exp.to_identifier(out_name))
        col.set("table", exp.to_identifier(parent_alias_for_child))

    return new_pred, added_cols


def evaluate_drop_zones_for_predicate(
    engine: Any,
    pred_id: str,
    state: Dict[str, Any],
) -> Dict[str, Dict[str, str]]:
    src_node_id, src_zone, src_idx_str = pred_id.split("|")
    src_idx = int(src_idx_str)
    src_node = state["nodes"].get(src_node_id)
    if not src_node:
        return {}

    if src_node["node_type"] == "staging":
        stg_preds = engine.staging_filters.get(src_node_id, [])
        if not (0 <= src_idx < len(stg_preds)):
            return {}
        pred_expr = engine.parse_expr_safe(stg_preds[src_idx])
        if pred_expr is None:
            return {}
        zones_report: Dict[str, Dict[str, str]] = {
            f"{src_node_id}|WHERE": {"status": "SAME", "reason": "Условие уже в этом стейджинге"}
        }
        for target_nid, target_node in state["nodes"].items():
            if target_nid == src_node_id or target_node["node_type"] == "staging":
                continue
            t_owner, t_cte = engine.parse_node_id(target_nid)
            _, parent_sel = engine.get_select_node(t_owner, t_cte)
            parent_aliases = extract_alias_map(parent_sel)
            matching_als = [al for al, m in parent_aliases.items() if m["table"] == src_node_id]
            if matching_als:
                p_al = matching_als[0]
                rewritten = pred_expr.copy()
                for col in rewritten.find_all(exp.Column):
                    col.set("table", exp.to_identifier(p_al))
                zones_report[f"{target_nid}|WHERE"] = {
                    "status": "ALLOWED",
                    "reason": f"✅ Вынос фильтра из стейджинга в '{target_node['title']}' как: [{rewritten.sql(engine.dialect)}]",
                }
            else:
                zones_report[f"{target_nid}|WHERE"] = {
                    "status": "FORBIDDEN",
                    "reason": "⛔ Этот узел не читает данный стейджинг напрямую.",
                }
        return zones_report

    src_owner, src_cte = engine.parse_node_id(src_node_id)
    _, src_sel = engine.get_select_node(src_owner, src_cte)
    src_alias_map = extract_alias_map(src_sel)

    pred_expr = engine.get_predicate_expr(src_sel, src_zone, src_idx)
    if pred_expr is None:
        return {}

    pred_aliases = {c.table.lower() for c in find_cols_in_current_scope(pred_expr) if c.table}
    is_agg_pred = has_aggregate(pred_expr)
    has_group_by = bool(src_sel.args.get("group"))
    zones_report = {}

    for target_nid, target_node in state["nodes"].items():
        if target_nid == src_node_id:
            _eval_same_node_zones(
                target_nid, target_node, src_sel, src_zone, src_alias_map,
                pred_expr, pred_aliases, is_agg_pred, has_group_by, zones_report
            )
        elif target_node["node_type"] == "staging":
            _eval_staging_drop_zone(
                engine, src_zone, src_alias_map, pred_expr, pred_aliases,
                target_nid, target_node, zones_report
            )
        else:
            _eval_cross_node_zones(
                engine, src_node_id, src_owner, src_zone, src_sel, src_alias_map,
                pred_expr, pred_aliases, target_nid, target_node, zones_report
            )

    return zones_report


def _eval_staging_drop_zone(
    engine: Any,
    src_zone: str,
    src_alias_map: Dict[str, Dict[str, Any]],
    pred_expr: exp.Expression,
    pred_aliases: Set[str],
    target_nid: str,
    target_node: Dict[str, Any],
    zones_report: Dict[str, Dict[str, str]],
) -> None:
    where_key = f"{target_nid}|WHERE"
    if has_aggregate(pred_expr):
        zones_report[where_key] = {
            "status": "FORBIDDEN",
            "reason": "⛔ Агрегатные условия нельзя переносить в стейджинг.",
        }
        return

    if len(pred_aliases) == 1:
        only_al = next(iter(pred_aliases))
        al_meta = src_alias_map.get(only_al)
        if al_meta and al_meta["table"] == target_nid:
            clean_pred = pred_expr.copy()
            for col in clean_pred.find_all(exp.Column):
                col.set("table", None)
            preview_sql = clean_pred.sql(engine.dialect)
            is_left_warn = al_meta["join_kind"] == "LEFT" and src_zone == "WHERE"
            zones_report[where_key] = {
                "status": "WARNING" if is_left_warn else "ALLOWED",
                "reason": (
                    f"🧪 Pushdown в стейджинг '{target_node['title']}' как [{preview_sql}] "
                    f"(срежет входные данные в песочнице, в финальный скрипт не идёт)"
                ),
            }
            return

    zones_report[where_key] = {
        "status": "FORBIDDEN",
        "reason": "⛔ Таблица условия не совпадает с этим стейджингом.",
    }


def _find_ungrouped_columns_for_having(pred_expr: exp.Expression, sel: exp.Select) -> List[str]:
    """
    Возвращает список колонок из pred_expr, которые используются вне агрегатных функций
    и НЕ входят в список выражений GROUP BY данного SELECT (такое условие невалидно в HAVING).
    """
    group_c = sel.args.get("group")
    group_exprs = list(group_c.expressions) if group_c else []
    out_to_inner, _ = build_projection_maps(sel)
    select_exprs = list(sel.expressions)

    grouped_sqls: Set[str] = set()
    grouped_cols: Set[Tuple[str, str]] = set()
    grouped_unqual_names: Set[str] = set()

    def _register_group_expr(g_expr: exp.Expression) -> None:
        clean_g = g_expr.this if isinstance(g_expr, exp.Alias) else g_expr
        grouped_sqls.add(clean_g.sql().lower())
        if isinstance(clean_g, exp.Column) and clean_g.name:
            c_low = clean_g.name.lower()
            t_low = (clean_g.table or "").lower()
            grouped_cols.add((t_low, c_low))
            grouped_unqual_names.add(c_low)
            if not t_low and c_low in out_to_inner:
                inner = out_to_inner[c_low]
                grouped_sqls.add(inner.sql().lower())
                if isinstance(inner, exp.Column) and inner.name:
                    grouped_cols.add(((inner.table or "").lower(), inner.name.lower()))
                    grouped_unqual_names.add(inner.name.lower())

    for g in group_exprs:
        if isinstance(g, exp.Literal) and g.is_int:
            pos = int(g.this)
            if 1 <= pos <= len(select_exprs):
                proj = select_exprs[pos - 1]
                if isinstance(proj, exp.Alias) and proj.alias:
                    grouped_unqual_names.add(proj.alias.lower())
                _register_group_expr(proj)
        else:
            _register_group_expr(g)

    ungrouped: List[str] = []
    seen_ungrouped: Set[str] = set()

    def _prune(node: exp.Expression) -> bool:
        if node is pred_expr:
            return False
        if isinstance(node, AGG_CLASSES):
            return True
        if isinstance(node, (exp.Select, exp.Subquery)):
            return True
        if grouped_sqls and node.sql().lower() in grouped_sqls:
            return True
        return False

    for node in pred_expr.walk(bfs=False, prune=_prune):
        if isinstance(node, AGG_CLASSES):
            continue
        if isinstance(node, exp.Column) and node.name:
            c_low = node.name.lower()
            t_low = (node.table or "").lower()
            is_grouped = (
                (t_low, c_low) in grouped_cols
                or ("", c_low) in grouped_cols
                or (not t_low and c_low in grouped_unqual_names)
            )
            if not is_grouped:
                col_disp = node.sql()
                if col_disp.lower() not in seen_ungrouped:
                    seen_ungrouped.add(col_disp.lower())
                    ungrouped.append(col_disp)

    return ungrouped

def _eval_same_node_zones(
    target_nid: str,
    target_node: Dict[str, Any],
    src_sel: exp.Select,
    src_zone: str,
    src_alias_map: Dict[str, Dict[str, Any]],
    pred_expr: exp.Expression,
    pred_aliases: Set[str],
    is_agg_pred: bool,
    has_group_by: bool,
    zones_report: Dict[str, Dict[str, str]],
) -> None:
    where_key = f"{target_nid}|WHERE"
    having_key = f"{target_nid}|HAVING"

    if src_zone == "WHERE":
        zones_report[where_key] = {"status": "SAME", "reason": "Условие уже в этом WHERE"}
    elif is_agg_pred:
        zones_report[where_key] = {
            "status": "FORBIDDEN",
            "reason": "⛔ Агрегатные функции нельзя помещать в WHERE (используйте HAVING).",
        }
    elif src_zone == "HAVING":
        zones_report[where_key] = {
            "status": "ALLOWED",
            "reason": "✅ Перенос из HAVING в WHERE отфильтрует строки ДО группировки GROUP BY.",
        }
    else:
        src_j_idx = int(src_zone.split("_")[1])
        src_join = (src_sel.args.get("joins") or [])[src_j_idx]
        is_left = "LEFT" in f"{src_join.side or ''} {src_join.kind or ''}".upper()
        j_alias = (src_join.this.alias or src_join.this.name).lower() if isinstance(src_join.this, exp.Table) else ""
        if is_left and j_alias in pred_aliases:
            zones_report[where_key] = {
                "status": "WARNING",
                "reason": "⚠️ Ловушка LEFT JOIN: вынос фильтра правой таблицы в WHERE убьёт NULL-строки и превратит LEFT JOIN в INNER JOIN!",
            }
        else:
            zones_report[where_key] = {"status": "ALLOWED", "reason": "✅ Эквивалентный перенос в WHERE."}

    if src_zone == "HAVING":
        zones_report[having_key] = {"status": "SAME", "reason": "Условие уже в HAVING"}
    elif not is_agg_pred and not has_group_by:
        zones_report[having_key] = {
            "status": "FORBIDDEN",
            "reason": "⛔ В узле нет GROUP BY и условие не содержит агрегатов.",
        }
    else:
        ungrouped_cols = _find_ungrouped_columns_for_having(pred_expr, src_sel)
        if ungrouped_cols:
            cols_str = ", ".join(ungrouped_cols)
            zones_report[having_key] = {
                "status": "FORBIDDEN",
                "reason": (
                    f"⛔ Нельзя перенести в HAVING: колонка {cols_str} не входит в GROUP BY "
                    f"и не обёрнута в агрегатную функцию (COUNT/SUM/...)."
                ),
            }
        elif is_agg_pred:
            zones_report[having_key] = {
                "status": "ALLOWED",
                "reason": "✅ Фильтрация групп после GROUP BY в секции HAVING.",
            }
        else:
            zones_report[having_key] = {
                "status": "WARNING",
                "reason": "⚠️ Условие по полю из GROUP BY допустимо в HAVING, но обычно эффективнее фильтровать в WHERE ДО группировки.",
            }

    for j_info in target_node["joins"]:
        j_idx = j_info["join_idx"]
        j_key = f"{target_nid}|JOIN_{j_idx}"
        if src_zone == f"JOIN_{j_idx}":
            zones_report[j_key] = {"status": "SAME", "reason": "Условие уже в этом JOIN"}
            continue
        if is_agg_pred or "CROSS" in j_info["join_type"] or j_info.get("is_lateral"):
            zones_report[j_key] = {"status": "FORBIDDEN", "reason": "⛔ Недопустимо для CROSS/LATERAL JOIN или агрегатов."}
            continue
        visible = {al for al, m in src_alias_map.items() if m["join_idx"] <= j_idx}
        if not pred_aliases.issubset(visible):
            zones_report[j_key] = {"status": "FORBIDDEN", "reason": "⛔ Таблица условия ещё не подключена в этом JOIN."}
            continue
        if j_info["is_left"]:
            r_al = j_info["alias"]
            if r_al in pred_aliases and len(pred_aliases) == 1 and src_zone == "WHERE":
                zones_report[j_key] = {
                    "status": "WARNING",
                    "reason": f"⚠️ Перенос из WHERE в ON LEFT JOIN восстановит строки с NULL справа по '{r_al}'!",
                }
            elif r_al not in pred_aliases:
                zones_report[j_key] = {
                    "status": "WARNING",
                    "reason": "⚠️ Условие по левой таблице внутри ON LEFT JOIN не фильтрует левую таблицу, а лишь зануляет правую!",
                }
            else:
                zones_report[j_key] = {"status": "ALLOWED", "reason": "✅ Корректное условие связки ON."}
        else:
            zones_report[j_key] = {"status": "ALLOWED", "reason": "✅ Для INNER JOIN условие в ON и WHERE эквивалентно."}


def _eval_cross_node_zones(
    engine: Any,
    src_node_id: str,
    src_owner: str,
    src_zone: str,
    src_sel: exp.Select,
    src_alias_map: Dict[str, Dict[str, Any]],
    pred_expr: exp.Expression,
    pred_aliases: Set[str],
    target_nid: str,
    target_node: Dict[str, Any],
    zones_report: Dict[str, Dict[str, str]],
) -> None:
    where_key = f"{target_nid}|WHERE"
    having_key = f"{target_nid}|HAVING"

    # Защита (Пункт 1.3): связующее условие нескольких таблиц (например ch.channel_id = c.channel_id)
    # НЕЛЬЗЯ выносить за пределы узла — иначе внутри исходного узла разрушится JOIN (ON TRUE)!
    if len(pred_aliases) > 1:
        als_str = ", ".join(sorted(pred_aliases))
        zones_report[where_key] = {
            "status": "FORBIDDEN",
            "reason": (
                f"⛔ Нельзя выносить связующее условие нескольких таблиц ({als_str}) в другой узел — "
                f"это разорвёт связку JOIN (превратит его в декартово произведение ON TRUE)!"
            ),
        }
        return

    if len(pred_aliases) == 1:
        only_al = next(iter(pred_aliases))
        al_meta = src_alias_map.get(only_al)
        if al_meta:
            ref_tbl = al_meta["table"]
            if target_nid in (ref_tbl, f"{src_owner}::cte::{ref_tbl}"):
                t_owner, t_cte = engine.parse_node_id(target_nid)
                _, child_sel = engine.get_select_node(t_owner, t_cte)
                mapped_pred, dst_clause = rewrite_for_pushdown(pred_expr, child_sel)
                preview_sql = mapped_pred.sql(engine.dialect)

                if list(mapped_pred.find_all(exp.Window)):
                    zones_report[where_key] = {
                        "status": "FORBIDDEN",
                        "reason": "⛔ Запрещено: нельзя фильтровать результат оконной функции OVER (...) в секции WHERE того же запроса!",
                    }
                    return

                child_barriers = detect_order_sensitive_barriers(child_sel)
                if dst_clause == "HAVING":
                    zones_report[having_key] = {
                        "status": "WARNING" if child_barriers else "ALLOWED",
                        "reason": f"✅ Pushdown агрегата в HAVING источника как: [{preview_sql}]",
                    }
                else:
                    is_left_warn = al_meta["join_kind"] == "LEFT" and src_zone == "WHERE"
                    if is_left_warn:
                        zones_report[where_key] = {
                            "status": "WARNING",
                            "reason": f"⚠️ Внимание (LEFT JOIN): перенос в источник как [{preview_sql}] сохранит NULL-строки!",
                        }
                    elif child_barriers:
                        b_str = ", ".join(child_barriers)
                        zones_report[where_key] = {
                            "status": "WARNING",
                            "reason": f"⚠️ Внимание: в узле '{target_node['title']}' есть {b_str}! Фильтрация в WHERE ДО расчёта окна/LIMIT изменит нумерацию или агрегаты строк: [{preview_sql}]",
                        }
                    else:
                        zones_report[where_key] = {
                            "status": "ALLOWED",
                            "reason": f"✅ Pushdown внутрь '{target_node['title']}' с переименованием в: [{preview_sql}]",
                        }
                return

    t_owner, t_cte = engine.parse_node_id(target_nid)
    _, parent_sel = engine.get_select_node(t_owner, t_cte)
    parent_aliases = extract_alias_map(parent_sel)
    src_short_name = src_node_id.split("::cte::")[-1]

    matching_parent_aliases = [
        al for al, meta in parent_aliases.items() if meta["table"] == src_short_name
    ]
    if matching_parent_aliases and not has_aggregate(pred_expr):
        p_alias = matching_parent_aliases[0]
        pulled_pred, missing_cols = rewrite_for_pullup(pred_expr, src_sel, p_alias, mutate_child_select=False)
        preview_sql = pulled_pred.sql(engine.dialect)
        extra_note = f" (поле {', '.join(missing_cols)} будет добавлено в SELECT)" if missing_cols else ""

        src_barriers = detect_order_sensitive_barriers(src_sel)
        if src_barriers:
            b_str = ", ".join(src_barriers)
            zones_report[where_key] = {
                "status": "WARNING",
                "reason": f"⚠️ Внимание: в исходном узле есть {b_str}! Вынос фильтра наружу в '{target_node['title']}' изменит расчёт окна/LIMIT внутри источника: [{preview_sql}]{extra_note}",
            }
        elif parent_aliases[p_alias]["join_kind"] == "LEFT":
            zones_report[where_key] = {
                "status": "WARNING",
                "reason": f"⚠️ Внимание (LEFT JOIN): вынос фильтра в родительский WHERE убьёт NULL-строки: [{preview_sql}]{extra_note}",
            }
        else:
            zones_report[where_key] = {
                "status": "ALLOWED",
                "reason": f"✅ Pullup наружу в '{target_node['title']}' как: [{preview_sql}]{extra_note}",
            }
        return

    zones_report[where_key] = {
        "status": "FORBIDDEN",
        "reason": "⛔ Таблицы условия не связаны напрямую с этим узлом.",
    }