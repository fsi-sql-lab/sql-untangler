# Файл: engine/analysis/layout_algorithms.py
# -*- coding: utf-8 -*-
"""
Алгоритмы укладки графа с барицентрическим и каскадным выравниванием:
1) 'boxes' (Блоки):
   - внутри контейнера WITH: если правые шаги CTE/таблицы принимают прямые JOIN из стейджинга,
     выстраивает колонки плавным каскадом (освобождая прямые горизонтальные коридоры слева);
   - между контейнерами (макро-уровни): выравнивает дочерние витрины по вертикальному центру их предков;
   - колонка стейджинга (level 0): сортируется по (Y первого потребителя, -уровень потребителя)
     и привязывается по высоте напротив целевых карточек.
2) 'lanes' (Дорожки): каждая расчётная таблица располагается на своей горизонтальной полосе.
"""

from typing import Any, Callable, Dict, List, Set, Tuple


def _compute_internal_cte_levels(
    member_ids: List[str],
    edges: List[Dict[str, str]],
    owner_id: str,
) -> Tuple[Dict[str, int], Dict[int, List[str]]]:
    m_set = set(member_ids)
    preds: Dict[str, List[str]] = {k: [] for k in member_ids}
    succs: Dict[str, List[str]] = {k: [] for k in member_ids}
    in_deg: Dict[str, int] = {k: 0 for k in member_ids}

    for e in edges:
        u, v = e["from"], e["to"]
        if u in m_set and v in m_set and u != v:
            if v not in succs[u]:
                succs[u].append(v)
                preds[v].append(u)
                in_deg[v] += 1

    lvls: Dict[str, int] = {k: 0 for k in member_ids}
    q = [k for k, d in in_deg.items() if d == 0]
    visited: Set[str] = set()
    while q:
        curr = q.pop(0)
        visited.add(curr)
        for nxt in succs.get(curr, []):
            lvls[nxt] = max(lvls[nxt], lvls[curr] + 1)
            in_deg[nxt] -= 1
            if in_deg[nxt] <= 0 and nxt not in visited:
                q.append(nxt)

    for _ in range(len(member_ids)):
        changed = False
        for nid in member_ids:
            if nid == owner_id:
                continue
            s_list = succs.get(nid, [])
            if s_list:
                min_s = min(lvls[s] for s in s_list)
                p_list = preds.get(nid, [])
                min_allowed = (max(lvls[p] for p in p_list) + 1) if p_list else 0
                ideal = max(min_allowed, min_s - 1)
                if ideal > lvls[nid]:
                    lvls[nid] = ideal
                    changed = True
        if not changed:
            break

    if owner_id in lvls and len(member_ids) > 1:
        max_cte_lvl = max((lvls[k] for k in member_ids if k != owner_id), default=0)
        lvls[owner_id] = max(lvls[owner_id], max_cte_lvl + 1)

    by_lvl: Dict[int, List[str]] = {}
    for nid in sorted(member_ids):
        by_lvl.setdefault(lvls[nid], []).append(nid)

    order_pos: Dict[str, float] = {}
    for col_idx, nids in by_lvl.items():
        for i, nid in enumerate(nids):
            order_pos[nid] = float(i)

    max_l = max(by_lvl.keys(), default=0)
    for _ in range(6):
        for l_idx in range(1, max_l + 1):
            col_list = by_lvl.get(l_idx, [])
            bary = {
                nid: (sum(order_pos[p] for p in preds[nid]) / len(preds[nid]))
                if preds.get(nid)
                else order_pos[nid]
                for nid in col_list
            }
            col_list.sort(key=lambda x: (bary[x], x))
            for i, nid in enumerate(col_list):
                order_pos[nid] = float(i)
        for l_idx in range(max_l - 1, -1, -1):
            col_list = by_lvl.get(l_idx, [])
            bary = {
                nid: (sum(order_pos[s] for s in succs[nid]) / len(succs[nid]))
                if succs.get(nid)
                else order_pos[nid]
                for nid in col_list
            }
            col_list.sort(key=lambda x: (bary[x], x))
            for i, nid in enumerate(col_list):
                order_pos[nid] = float(i)

    return lvls, by_lvl


def _compute_macro_owner_graph(
    owners: List[str],
    nodes: Dict[str, Dict[str, Any]],
    edges: List[Dict[str, str]],
) -> Tuple[Dict[str, int], Dict[str, List[str]], Dict[str, List[str]]]:
    owner_set = set(owners)
    preds: Dict[str, List[str]] = {o: [] for o in owners}
    succs: Dict[str, List[str]] = {o: [] for o in owners}
    in_deg: Dict[str, int] = {o: 0 for o in owners}

    for e in edges:
        u, v = e["from"], e["to"]
        if u not in nodes or v not in nodes:
            continue
        u_owner = nodes[u]["owner_table"]
        v_owner = nodes[v]["owner_table"]
        if u_owner in owner_set and v_owner in owner_set and u_owner != v_owner:
            if v_owner not in succs[u_owner]:
                succs[u_owner].append(v_owner)
                preds[v_owner].append(u_owner)
                in_deg[v_owner] += 1

    m_lvl: Dict[str, int] = {o: 1 for o in owners}
    q = [o for o, d in in_deg.items() if d == 0]
    visited: Set[str] = set()
    while q:
        curr = q.pop(0)
        visited.add(curr)
        for nxt in succs[curr]:
            m_lvl[nxt] = max(m_lvl[nxt], m_lvl[curr] + 1)
            in_deg[nxt] -= 1
            if in_deg[nxt] <= 0 and nxt not in visited:
                q.append(nxt)

    # Sink-Pull между макро-витринами
    for _ in range(len(owners)):
        changed = False
        for o in owners:
            s_list = succs.get(o, [])
            if s_list:
                min_s = min(m_lvl[s] for s in s_list)
                p_list = preds.get(o, [])
                min_allowed = (max(m_lvl[p] for p in p_list) + 1) if p_list else 1
                ideal = max(min_allowed, min_s - 1)
                if ideal > m_lvl[o]:
                    m_lvl[o] = ideal
                    changed = True
        if not changed:
            break

    return m_lvl, preds, succs


def _place_staging_column_aligned(
    staging_ids: List[str],
    nodes: Dict[str, Dict[str, Any]],
    edges: List[Dict[str, str]],
    est_height_fn: Callable[[Dict[str, Any]], int],
    pad_left: int,
    pad_top: int,
) -> None:
    """
    Выстраивает колонку входных таблиц (staging, level 0) без пересечений:
    - сортирует по целевой вертикальной полосе потребителя, а при равной полосе —
      от более правых потребителей (больший level) к более левым, чтобы длинные транзитные стрелки
      проходили сверху/снизу, не пересекая короткие стрелки соседних колонок;
    - привязывает Y каждой карточки стейджинга напротив её основного потребителя.
    """
    if not staging_ids:
        return

    consumers_by_stg: Dict[str, List[str]] = {s: [] for s in staging_ids}
    for e in edges:
        u, v = e["from"], e["to"]
        if u in consumers_by_stg and v in nodes and nodes[v].get("node_type") != "staging":
            if v not in consumers_by_stg[u]:
                consumers_by_stg[u].append(v)

    def _stg_sort_key(s_id: str) -> Tuple[int, int, float, str]:
        cons = [c for c in consumers_by_stg.get(s_id, []) if "y" in nodes[c]]
        if not cons:
            return (999999, 0, 999999.0, s_id)
        # Основной ориентир — самый левый (ближайший) потребитель, куда входит таблица,
        # и максимальный уровень (для чистой вложенности транзитных дуг)
        nearest_c = min(cons, key=lambda c: (nodes[c].get("level", 1), nodes[c]["y"]))
        nearest_center_y = nodes[nearest_c]["y"] + est_height_fn(nodes[nearest_c]) / 2.0
        max_lvl = max(nodes[c].get("level", 1) for c in cons)
        # Округляем полосу Y до 90px, чтобы внутри одной горизонтальной полосы
        # выше вставал тот стейдж, который тянется дальше вправо (меньше пересечений!)
        y_band = int(round(nearest_center_y / 90.0))
        return (y_band, -max_lvl, nearest_center_y, s_id)

    staging_ids.sort(key=_stg_sort_key)

    STG_GAP_Y = 46
    curr_y = pad_top
    for s_id in staging_ids:
        h = est_height_fn(nodes[s_id])
        cons = [c for c in consumers_by_stg.get(s_id, []) if "y" in nodes[c]]
        if cons:
            nearest_c = min(cons, key=lambda c: (nodes[c].get("level", 1), nodes[c]["y"]))
            c_y = nodes[nearest_c]["y"]
            c_h = est_height_fn(nodes[nearest_c])
            # Если у слияния несколько входов из стейджинга, выравниваем по верху/центру карточки
            ideal_y = int(round(c_y + max(0.0, (c_h - h) * 0.25)))
            curr_y = max(curr_y, ideal_y)

        nodes[s_id]["x"] = pad_left
        nodes[s_id]["y"] = curr_y
        nodes[s_id]["layout_x"] = pad_left
        nodes[s_id]["layout_y"] = curr_y
        nodes[s_id]["level"] = 0
        curr_y += h + STG_GAP_Y


def apply_boxes_layout(
    nodes: Dict[str, Dict[str, Any]],
    edges: List[Dict[str, str]],
    est_height_fn: Callable[[Dict[str, Any]], int],
    pad_left: int = 1100,
    pad_top: int = 420,
) -> None:
    staging_ids = sorted(nid for nid, n in nodes.items() if n.get("node_type") == "staging")
    staging_set = set(staging_ids)

    by_owner: Dict[str, List[str]] = {}
    for nid, n in nodes.items():
        if n.get("node_type") != "staging":
            by_owner.setdefault(n["owner_table"], []).append(nid)

    owners = list(by_owner.keys())
    macro_lvls, macro_preds, macro_succs = _compute_macro_owner_graph(owners, nodes, edges)

    CARD_W = 365
    INNER_GAP_X = 145
    INNER_GAP_Y = 75
    BOX_GAP_X = 160
    BOX_GAP_Y = 105
    STG_GAP_X = 145
    STG_SLOT_H = 154  # Высота одной карточки стейджинга (108px) + вертикальный зазор (46px)

    box_meta: Dict[str, Dict[str, Any]] = {}
    for owner in owners:
        m_ids = by_owner[owner]
        in_lvls, by_in_lvl = _compute_internal_cte_levels(m_ids, edges, owner)
        num_cols = max(by_in_lvl.keys(), default=0) + 1
        box_w = num_cols * CARD_W + max(0, num_cols - 1) * INNER_GAP_X

        # Считаем, сколько стейдж-таблиц входит напрямую в каждую внутреннюю колонку c_idx:
        # для каждой колонки c_idx оставляем сверху коридор под все стейджи, идущие в колонки правее неё (m > c_idx)
        stg_By_col: Dict[int, Set[str]] = {c_i: set() for c_i in range(num_cols)}
        for e in edges:
            if e["from"] in staging_set and e["to"] in in_lvls:
                stg_By_col.setdefault(in_lvls[e["to"]], set()).add(e["from"])

        use_cascade = num_cols > 1 and any(len(stg_By_col.get(c_i, set())) > 0 for c_i in range(1, num_cols))
        corridor_offset_by_col: Dict[int, int] = {}
        running_corridor = 0
        for c_i in range(num_cols - 1, -1, -1):
            corridor_offset_by_col[c_i] = running_corridor if use_cascade else 0
            stg_cnt_here = len(stg_By_col.get(c_i, set()))
            if use_cascade:
                running_corridor += max(1, stg_cnt_here) * STG_SLOT_H if stg_cnt_here > 0 else 95

        col_heights: Dict[int, int] = {}
        max_col_h = 180
        for c_idx, col_nids in by_in_lvl.items():
            c_h = sum(est_height_fn(nodes[nid]) for nid in col_nids) + max(0, len(col_nids) - 1) * INNER_GAP_Y
            c_h += corridor_offset_by_col.get(c_idx, 0)
            col_heights[c_idx] = c_h
            max_col_h = max(max_col_h, c_h)

        box_meta[owner] = {
            "in_lvls": in_lvls,
            "by_in_lvl": by_in_lvl,
            "col_heights": col_heights,
            "corridor_offsets": corridor_offset_by_col,
            "num_cols": num_cols,
            "width": box_w,
            "height": max_col_h,
            "use_cascade": use_cascade,
        }

    owners_by_macro: Dict[int, List[str]] = {}
    for owner in owners:
        owners_by_macro.setdefault(macro_lvls.get(owner, 1), []).append(owner)

    owner_order: Dict[str, float] = {o: float(i) for i, o in enumerate(owners)}
    max_m = max(owners_by_macro.keys(), default=1)
    for _ in range(8):
        for ml in range(2, max_m + 1):
            col_o = owners_by_macro.get(ml, [])
            bary = {
                o: (sum(owner_order[p] for p in macro_preds[o]) / len(macro_preds[o]))
                if macro_preds.get(o) else owner_order[o]
                for o in col_o
            }
            col_o.sort(key=lambda x: (bary[x], x))
            for idx, o in enumerate(col_o):
                owner_order[o] = float(idx)
        for ml in range(max_m - 1, 0, -1):
            col_o = owners_by_macro.get(ml, [])
            bary = {
                o: (sum(owner_order[s] for s in macro_succs[o]) / len(macro_succs[o]))
                if macro_succs.get(o) else owner_order[o]
                for o in col_o
            }
            col_o.sort(key=lambda x: (bary[x], x))
            for idx, o in enumerate(col_o):
                owner_order[o] = float(idx)

    curr_macro_x = pad_left + (CARD_W + STG_GAP_X if staging_ids else 0)
    global_col_offset = 1 if staging_ids else 0
    box_center_y: Dict[str, float] = {}

    for m_lvl in sorted(owners_by_macro.keys()):
        m_owners = owners_by_macro[m_lvl]
        curr_box_y = pad_top
        max_box_w_in_macro = CARD_W
        max_cols_in_macro = 1

        for owner in m_owners:
            meta = box_meta[owner]
            box_h = meta["height"]
            num_cols = meta["num_cols"]
            use_cascade = meta["use_cascade"]
            corridor_offsets = meta["corridor_offsets"]
            max_box_w_in_macro = max(max_box_w_in_macro, meta["width"])
            max_cols_in_macro = max(max_cols_in_macro, num_cols)

            parent_ys = [box_center_y[p] for p in macro_preds.get(owner, []) if p in box_center_y]
            if parent_ys:
                ideal_box_top = int(round(sum(parent_ys) / len(parent_ys) - box_h / 2.0))
                curr_box_y = max(curr_box_y, ideal_box_top)

            for in_col, col_nids in sorted(meta["by_in_lvl"].items()):
                card_x = curr_macro_x + in_col * (CARD_W + INNER_GAP_X)
                if use_cascade:
                    card_y = curr_box_y + corridor_offsets.get(in_col, 0)
                else:
                    col_h = meta["col_heights"].get(in_col, box_h)
                    card_y = curr_box_y + max(0, int((box_h - col_h) / 2))

                for nid in col_nids:
                    nodes[nid]["x"] = card_x
                    nodes[nid]["y"] = card_y
                    nodes[nid]["layout_x"] = card_x
                    nodes[nid]["layout_y"] = card_y
                    nodes[nid]["level"] = global_col_offset + in_col
                    card_y += est_height_fn(nodes[nid]) + INNER_GAP_Y

            box_center_y[owner] = curr_box_y + box_h / 2.0
            curr_box_y += box_h + BOX_GAP_Y

        curr_macro_x += max_box_w_in_macro + BOX_GAP_X
        global_col_offset += max_cols_in_macro

    _place_staging_column_aligned(staging_ids, nodes, edges, est_height_fn, pad_left, pad_top)


def apply_lanes_layout(
    nodes: Dict[str, Dict[str, Any]],
    edges: List[Dict[str, str]],
    est_height_fn: Callable[[Dict[str, Any]], int],
    pad_left: int = 1100,
    pad_top: int = 420,
) -> None:
    staging_ids = sorted(nid for nid, n in nodes.items() if n.get("node_type") == "staging")
    by_owner: Dict[str, List[str]] = {}
    for nid, n in nodes.items():
        if n.get("node_type") != "staging":
            by_owner.setdefault(n["owner_table"], []).append(nid)

    owners = list(by_owner.keys())
    macro_lvls, _, _ = _compute_macro_owner_graph(owners, nodes, edges)
    owners.sort(key=lambda o: (macro_lvls.get(o, 1), o))

    CARD_W = 365
    STEP_X = CARD_W + 150
    INNER_GAP_Y = 75
    LANE_GAP_Y = 125

    start_lane_x = pad_left + (STEP_X if staging_ids else 0)
    curr_lane_y = pad_top

    for owner in owners:
        m_ids = by_owner[owner]
        _, by_in_lvl = _compute_internal_cte_levels(m_ids, edges, owner)
        lane_max_h = 180

        for in_col, col_nids in sorted(by_in_lvl.items()):
            card_x = start_lane_x + in_col * STEP_X
            card_y = curr_lane_y
            for nid in col_nids:
                nodes[nid]["x"] = card_x
                nodes[nid]["y"] = card_y
                nodes[nid]["layout_x"] = card_x
                nodes[nid]["layout_y"] = card_y
                nodes[nid]["level"] = (1 if staging_ids else 0) + in_col
                card_y += est_height_fn(nodes[nid]) + INNER_GAP_Y
            lane_max_h = max(lane_max_h, card_y - curr_lane_y - INNER_GAP_Y)

        curr_lane_y += lane_max_h + LANE_GAP_Y

    _place_staging_column_aligned(staging_ids, nodes, edges, est_height_fn, pad_left, pad_top)