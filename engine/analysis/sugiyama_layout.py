# Файл: engine/analysis/sugiyama_layout.py
# -*- coding: utf-8 -*-
"""
Диспетчер алгоритмов раскладки графа:
- 'boxes'    — Изолированные контейнеры (Compound Boxes, без пересечения чужих рамок WITH)
- 'lanes'    — Горизонтальные дорожки (Swimlanes: каждая витрина на своей полосе)
- 'sugiyama' — Классическая послойная раскладка Сугиямы с вертикальной центровкой по предкам.
"""

from typing import Any, Dict, List

from engine.analysis.layout_algorithms import apply_boxes_layout, apply_lanes_layout

PAD_LEFT = 1100
PAD_TOP = 420
LAYER_STEP_X = 500
NODE_STEP_Y = 260


def _estimate_node_height(node: Dict[str, Any]) -> int:
    """Точная оценка высоты DOM-карточки узла (откалибрована по фактическим замерам браузера)."""
    if node.get("node_type") == "staging":
        preds_cnt = len(node.get("where_preds") or [])
        return 108 + 28 * preds_cnt

    h = 128
    if node.get("cte_names"):
        h += 54
    if (node.get("union_branches") or 0) > 1:
        h += 34
    if node.get("subquery_warnings"):
        h += 34
    if node.get("has_select_star"):
        h += 32

    for j in node.get("joins") or []:
        h += 54 + 28 * max(1, len(j.get("on_preds") or []))

    w_preds = node.get("where_preds") or []
    h += 48 + 28 * len(w_preds)

    if node.get("group_by") or node.get("having_preds"):
        h += 48 + 28 * len(node.get("having_preds") or [])
    if node.get("window_exprs"):
        h += 44 + 22 * len(node.get("window_exprs") or [])
    if node.get("node_type") == "cte" or node.get("can_fold_into"):
        h += 38
    return h


def apply_sugiyama_layout(
    nodes: Dict[str, Dict[str, Any]],
    edges: List[Dict[str, str]],
    direction: str = "LR",
    algo: str = "boxes",
) -> None:
    if not nodes:
        return

    algo_clean = (algo or "boxes").lower()
    if algo_clean == "boxes":
        apply_boxes_layout(nodes, edges, _estimate_node_height, pad_left=PAD_LEFT, pad_top=PAD_TOP)
        return
    if algo_clean == "lanes":
        apply_lanes_layout(nodes, edges, _estimate_node_height, pad_left=PAD_LEFT, pad_top=PAD_TOP)
        return

    preds: Dict[str, List[str]] = {k: [] for k in nodes}
    succs: Dict[str, List[str]] = {k: [] for k in nodes}
    in_deg: Dict[str, int] = {k: 0 for k in nodes}

    for e in edges:
        u, v = e["from"], e["to"]
        if u in nodes and v in nodes and u != v:
            if v not in succs[u]:
                succs[u].append(v)
                preds[v].append(u)
                in_deg[v] += 1

    levels: Dict[str, int] = {k: 0 for k in nodes}
    queue = [k for k, d in in_deg.items() if d == 0]
    visited = set()
    while queue:
        curr = queue.pop(0)
        visited.add(curr)
        for nxt in succs.get(curr, []):
            levels[nxt] = max(levels[nxt], levels[curr] + 1)
            in_deg[nxt] -= 1
            if in_deg[nxt] <= 0 and nxt not in visited:
                queue.append(nxt)

    for _ in range(len(nodes)):
        changed = False
        for nid in list(nodes.keys()):
            if nodes[nid].get("node_type") == "staging":
                continue
            s_list = succs.get(nid, [])
            if s_list:
                min_succ_lvl = min(levels[s] for s in s_list)
                p_list = preds.get(nid, [])
                min_allowed = (max(levels[p] for p in p_list) + 1) if p_list else 0
                ideal_lvl = max(min_allowed, min_succ_lvl - 1)
                if ideal_lvl > levels[nid]:
                    levels[nid] = ideal_lvl
                    changed = True
        if not changed:
            break

    by_level: Dict[int, List[str]] = {}
    for nid, lvl in levels.items():
        nodes[nid]["level"] = lvl
        by_level.setdefault(lvl, []).append(nid)

    max_lvl = max(by_level.keys()) if by_level else 0

    aug_preds: Dict[str, List[str]] = {k: list(v) for k, v in preds.items()}
    aug_succs: Dict[str, List[str]] = {k: list(v) for k, v in succs.items()}
    dummy_ids: set = set()

    for e_idx, e in enumerate(edges):
        u, v = e["from"], e["to"]
        if u in nodes and v in nodes and levels[v] - levels[u] > 1:
            if v in aug_succs[u]:
                aug_succs[u].remove(v)
            if u in aug_preds[v]:
                aug_preds[v].remove(u)
            prev_n = u
            for step_lvl in range(levels[u] + 1, levels[v]):
                d_id = f"__dummy_{e_idx}_{step_lvl}"
                dummy_ids.add(d_id)
                by_level.setdefault(step_lvl, []).append(d_id)
                aug_preds[d_id] = [prev_n]
                aug_succs[d_id] = []
                aug_succs[prev_n].append(d_id)
                prev_n = d_id
            aug_succs[prev_n].append(v)
            aug_preds[v].append(prev_n)

    order_pos: Dict[str, float] = {}
    for lvl, nids in by_level.items():
        nids.sort(key=lambda k: (0 if k in dummy_ids else 1, nodes.get(k, {}).get("owner_table", ""), k))
        for idx, nid in enumerate(nids):
            order_pos[nid] = float(idx)

    for _ in range(14):
        for lvl in range(1, max_lvl + 1):
            layer = by_level.get(lvl, [])
            bary = {
                nid: (sum(order_pos[p] for p in aug_preds[nid]) / len(aug_preds[nid]))
                if aug_preds.get(nid) else order_pos[nid]
                for nid in layer
            }
            layer.sort(key=lambda x: (bary[x], nodes.get(x, {}).get("owner_table", ""), x))
            for idx, nid in enumerate(layer):
                order_pos[nid] = float(idx)

        for lvl in range(max_lvl - 1, -1, -1):
            layer = by_level.get(lvl, [])
            bary = {
                nid: (sum(order_pos[s] for s in aug_succs[nid]) / len(aug_succs[nid]))
                if aug_succs.get(nid) else order_pos[nid]
                for nid in layer
            }
            layer.sort(key=lambda x: (bary[x], nodes.get(x, {}).get("owner_table", ""), x))
            for idx, nid in enumerate(layer):
                order_pos[nid] = float(idx)

    is_tb = direction.upper() == "TB"
    CARD_W = 365
    GAP_Y = 65
    CLUSTER_EXTRA = 35

    if not is_tb:
        # 1. Расставляем расчётные уровни (lvl >= 1) с выравниванием по центру предков
        for lvl in range(1, max_lvl + 1):
            real_nids = [n for n in by_level.get(lvl, []) if n not in dummy_ids]
            curr_x = PAD_LEFT + lvl * LAYER_STEP_X
            curr_y = PAD_TOP
            for nid in real_nids:
                h = _estimate_node_height(nodes[nid])
                parent_centers = [
                    nodes[p]["y"] + _estimate_node_height(nodes[p]) / 2.0
                    for p in preds.get(nid, [])
                    if p in nodes and "y" in nodes[p] and nodes[p].get("node_type") != "staging"
                ]
                if parent_centers:
                    ideal_y = int(round(sum(parent_centers) / len(parent_centers) - h / 2.0))
                    curr_y = max(curr_y, ideal_y)
                nodes[nid]["x"] = curr_x
                nodes[nid]["y"] = curr_y
                nodes[nid]["layout_x"] = curr_x
                nodes[nid]["layout_y"] = curr_y
                curr_y += h + GAP_Y

        # 2. Выстраиваем уровень 0 (staging) строго напротив своих потребителей
        lvl0_nids = [n for n in by_level.get(0, []) if n not in dummy_ids]
        lvl0_nids.sort(
            key=lambda s_id: (
                min(
                    (nodes[c]["y"] for c in succs.get(s_id, []) if c in nodes and "y" in nodes[c]),
                    default=99999,
                ),
                -max((levels.get(c, 0) for c in succs.get(s_id, [])), default=0),
                s_id,
            )
        )
        curr_y = PAD_TOP
        for nid in lvl0_nids:
            h = _estimate_node_height(nodes[nid])
            cons = [c for c in succs.get(nid, []) if c in nodes and "y" in nodes[c]]
            if cons:
                first_c = min(cons, key=lambda c: (levels.get(c, 99), nodes[c]["y"]))
                ideal_y = int(round(nodes[first_c]["y"] + (_estimate_node_height(nodes[first_c]) - h) / 2.0))
                curr_y = max(curr_y, ideal_y)
            nodes[nid]["x"] = PAD_LEFT
            nodes[nid]["y"] = curr_y
            nodes[nid]["layout_x"] = PAD_LEFT
            nodes[nid]["layout_y"] = curr_y
            curr_y += h + 52
    else:
        curr_y = PAD_TOP
        for lvl, nids in sorted(by_level.items()):
            real_nids = [n for n in nids if n not in dummy_ids]
            if not real_nids:
                continue
            curr_x = PAD_LEFT
            max_h_in_layer = 190
            prev_owner = None
            for nid in real_nids:
                cur_owner = nodes[nid].get("owner_table")
                if prev_owner is not None and cur_owner != prev_owner:
                    curr_x += CLUSTER_EXTRA
                nodes[nid]["x"] = curr_x
                nodes[nid]["y"] = curr_y
                nodes[nid]["layout_x"] = curr_x
                nodes[nid]["layout_y"] = curr_y
                curr_x += CARD_W + 135
                max_h_in_layer = max(max_h_in_layer, _estimate_node_height(nodes[nid]))
                prev_owner = cur_owner
            curr_y += max_h_in_layer + 140