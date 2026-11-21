# Файл: engine/core/project_manager.py
# -*- coding: utf-8 -*-
"""
Менеджер дерева проектов в папке saved/ (ProjectManager):
- Каждый проект — папка внутри saved/ (поддерживается произвольная вложенность проектов друг в друга).
- Внутри папки проекта:
    1) script.sql   — чистый SQL-код Вкладки 1 (для открытия в любой внешней IDE / DBeaver / DataGrip)
    2) project.json — параметры, состояние графа (queries, истории, фильтры) и состояние UI (вкладка, координаты)
    3) reports.json — массив сохранённых отчётов Сыщика с датами для сортировки.
"""

import copy
from datetime import datetime
import json
import os
import re
import shutil
from typing import Any, Dict, List, Optional

from engine.core.script_parser import parse_script_to_workspace


def _now_iso() -> str:
    return datetime.now().strftime("%Y-%m-%d %H:%M:%S")


def _sanitize_folder_name(name: str) -> str:
    cleaned = re.sub(r'[<>:"/\\|?*\x00-\x1f]', "_", (name or "").strip())
    cleaned = cleaned.strip(". ")
    return cleaned or "Новый_проект"


def _atomic_write_text(file_path: str, content: str) -> None:
    os.makedirs(os.path.dirname(file_path), exist_ok=True)
    tmp_path = f"{file_path}.tmp"
    try:
        with open(tmp_path, "w", encoding="utf-8") as f:
            f.write(content)
        os.replace(tmp_path, file_path)
    except Exception:
        if os.path.exists(tmp_path):
            try:
                os.remove(tmp_path)
            except Exception:
                pass


def _atomic_write_json(file_path: str, data: Any) -> None:
    raw = json.dumps(data, ensure_ascii=False, indent=2)
    _atomic_write_text(file_path, raw)


def _read_json_safe(file_path: str, default: Any) -> Any:
    if not os.path.isfile(file_path):
        return copy.deepcopy(default)
    try:
        with open(file_path, "r", encoding="utf-8") as f:
            return json.load(f)
    except Exception:
        return copy.deepcopy(default)


class ProjectManager:
    def __init__(self, saved_root_dir: str) -> None:
        self.saved_root = os.path.abspath(saved_root_dir)
        os.makedirs(self.saved_root, exist_ok=True)
        self._active_meta_file = os.path.join(self.saved_root, ".active_project.json")
        self.active_rel_path: str = ""
        self.current_ui_state: Dict[str, Any] = {
            "active_tab": "task",
            "is_readonly": False,
            "selected_node_id": None,
            "layout_dir": "LR",
            "layout_algo": "boxes",
            "edge_style": "orthogonal",
            "manual_positions": {},
            "collapsed_cards": {},
            "collapsed_clusters": {},
            "focused_subgraph_node_id": None,
        }
        self.current_description: str = ""
        self._load_active_pointer()

    def _load_active_pointer(self) -> None:
        meta = _read_json_safe(self._active_meta_file, {})
        rel = self._normalize_rel_path(meta.get("active_rel_path", ""))
        if rel and self._is_project_dir(self._abs_path(rel)):
            self.active_rel_path = rel

    def _save_active_pointer(self) -> None:
        _atomic_write_json(self._active_meta_file, {"active_rel_path": self.active_rel_path})

    def _normalize_rel_path(self, rel_path: str) -> str:
        if not rel_path:
            return ""
        parts = [
            _sanitize_folder_name(p)
            for p in str(rel_path).replace("\\", "/").split("/")
            if p.strip() and p.strip() not in (".", "..")
        ]
        return "/".join(parts)

    def _abs_path(self, rel_path: str) -> str:
        norm = self._normalize_rel_path(rel_path)
        full = os.path.abspath(os.path.join(self.saved_root, norm))
        if not full.startswith(self.saved_root):
            raise ValueError("Недопустимый путь проекта.")
        return full

    @staticmethod
    def _is_project_dir(dir_path: str) -> bool:
        return os.path.isdir(dir_path) and (
            os.path.isfile(os.path.join(dir_path, "project.json"))
            or os.path.isfile(os.path.join(dir_path, "script.sql"))
        )

    def _unique_rel_path(self, parent_rel: str, desired_name: str) -> str:
        base_folder = _sanitize_folder_name(desired_name)
        parent_norm = self._normalize_rel_path(parent_rel)
        cand = f"{parent_norm}/{base_folder}" if parent_norm else base_folder
        seq = 2
        while os.path.exists(self._abs_path(cand)):
            cand_folder = f"{base_folder}_{seq}"
            cand = f"{parent_norm}/{cand_folder}" if parent_norm else cand_folder
            seq += 1
        return cand

    def ensure_initialized(self, engine: Any) -> None:
        flat = self.list_flat_projects()
        if not flat:
            default_rel = self._unique_rel_path("", "Стартовый проект")
            self.active_rel_path = default_rel
            self._save_active_pointer()
            self.save_active_project(engine)
            return

        if not self.active_rel_path or not self._is_project_dir(self._abs_path(self.active_rel_path)):
            self.active_rel_path = flat[0]["rel_path"]
            self._save_active_pointer()

        self.load_project_into_engine(engine, self.active_rel_path)

    def save_active_project(
        self,
        engine: Any,
        ui_state: Optional[Dict[str, Any]] = None,
        detective_reports: Optional[List[Dict[str, Any]]] = None,
        description: Optional[str] = None,
    ) -> Dict[str, Any]:
        if not self.active_rel_path:
            self.active_rel_path = self._unique_rel_path("", "Стартовый проект")
            self._save_active_pointer()

        p_dir = self._abs_path(self.active_rel_path)
        os.makedirs(p_dir, exist_ok=True)

        old_proj = _read_json_safe(os.path.join(p_dir, "project.json"), {})
        created_at = old_proj.get("created_at") or _now_iso()
        updated_at = _now_iso()
        folder_name = self.active_rel_path.split("/")[-1]
        proj_name = old_proj.get("name") or folder_name

        if description is not None:
            self.current_description = str(description)
        elif "description" in old_proj and not self.current_description:
            self.current_description = str(old_proj.get("description") or "")

        if ui_state and isinstance(ui_state, dict):
            self.current_ui_state.update(ui_state)
        self.current_ui_state["layout_dir"] = engine.layout_dir
        self.current_ui_state["layout_algo"] = getattr(engine, "layout_algo", "boxes")

        # 1. Сохраняем чистый SQL-скрипт в script.sql
        script_path = os.path.join(p_dir, "script.sql")
        _atomic_write_text(script_path, engine.raw_script_text or "")

        # 2. Сохраняем project.json (метаданные + граф + состояние UI)
        history_serializable = []
        for h in getattr(engine, "graph_history", [])[-30:]:
            snap = h.get("snapshot") or {}
            history_serializable.append({
                "step": h.get("step"),
                "time": h.get("time"),
                "description": h.get("description"),
                "snapshot": {
                    "queries": snap.get("queries", {}),
                    "auto_added_cols": {
                        k: sorted(list(v)) for k, v in (snap.get("auto_added_cols") or {}).items()
                    },
                    "pred_lineage": snap.get("pred_lineage", {}),
                    "staging_filters": snap.get("staging_filters", {}),
                    "disabled_preds": sorted(list(snap.get("disabled_preds") or [])),
                },
            })

        project_payload = {
            "name": proj_name,
            "description": self.current_description,
            "created_at": created_at,
            "updated_at": updated_at,
            "dialect": engine.dialect,
            "fmt_config": engine.fmt_config,
            "last_action_log": engine.last_action_log,
            "graph": {
                "queries": engine.queries,
                "baseline_queries": engine.baseline_queries,
                "staging_ddl": engine.staging_ddl,
                "staging_inserts": engine.staging_inserts,
                "staging_filters": engine.staging_filters,
                "disabled_preds": sorted(list(engine.disabled_preds)),
                "auto_added_cols": {k: sorted(list(v)) for k, v in engine.auto_added_cols.items()},
                "pred_lineage": engine.pred_lineage,
                "graph_history": history_serializable,
            },
            "ui_state": self.current_ui_state,
        }
        _atomic_write_json(os.path.join(p_dir, "project.json"), project_payload)

        # 3. Сохраняем reports.json (отдельный файл под отчёты Сыщика)
        reports_path = os.path.join(p_dir, "reports.json")
        if detective_reports is not None:
            for r in detective_reports:
                if isinstance(r, dict) and not r.get("created_iso"):
                    r["created_iso"] = updated_at
            _atomic_write_json(reports_path, detective_reports)
        elif not os.path.isfile(reports_path):
            _atomic_write_json(reports_path, [])

        return project_payload

    def load_project_into_engine(self, engine: Any, rel_path: str) -> Dict[str, Any]:
        norm_rel = self._normalize_rel_path(rel_path)
        p_dir = self._abs_path(norm_rel)
        if not self._is_project_dir(p_dir):
            raise ValueError(f"Проект «{norm_rel}» не найден в папке saved/.")

        self.active_rel_path = norm_rel
        self._save_active_pointer()

        script_path = os.path.join(p_dir, "script.sql")
        proj_path = os.path.join(p_dir, "project.json")
        reports_path = os.path.join(p_dir, "reports.json")

        proj_data = _read_json_safe(proj_path, {})
        reports_data = _read_json_safe(reports_path, [])
        if os.path.isfile(script_path):
            with open(script_path, "r", encoding="utf-8") as f:
                raw_sql = f.read()
        else:
            raw_sql = proj_data.get("raw_script_text", "")

        engine.dialect = (proj_data.get("dialect") or "postgres").lower()
        if proj_data.get("fmt_config") and isinstance(proj_data["fmt_config"], dict):
            engine.fmt_config.update(proj_data["fmt_config"])

        engine.raw_script_text = raw_sql
        parsed = parse_script_to_workspace(raw_sql, dialect=engine.dialect)
        engine.script_outline = parsed["outline"]

        graph_block = proj_data.get("graph") if isinstance(proj_data.get("graph"), dict) else proj_data
        engine.staging_ddl = graph_block.get("staging_ddl") or parsed["staging_ddl"]
        engine.staging_inserts = graph_block.get("staging_inserts") or parsed["staging_inserts"]
        engine.baseline_queries = graph_block.get("baseline_queries") or parsed["queries"]
        engine.queries = graph_block.get("queries") or copy.deepcopy(parsed["queries"])
        engine.staging_filters = graph_block.get("staging_filters") or {}
        engine.disabled_preds = set(graph_block.get("disabled_preds") or [])
        engine.auto_added_cols = {
            k: set(v) for k, v in (graph_block.get("auto_added_cols") or {}).items()
        }
        engine.pred_lineage = graph_block.get("pred_lineage") or {}

        restored_hist = []
        for h in graph_block.get("graph_history") or []:
            snap = h.get("snapshot") or {}
            restored_hist.append({
                "step": h.get("step", len(restored_hist) + 1),
                "time": h.get("time", "00:00:00"),
                "description": h.get("description", ""),
                "snapshot": {
                    "queries": snap.get("queries", {}),
                    "auto_added_cols": {
                        k: set(v) for k, v in (snap.get("auto_added_cols") or {}).items()
                    },
                    "pred_lineage": snap.get("pred_lineage", {}),
                    "staging_filters": snap.get("staging_filters", {}),
                    "disabled_preds": set(snap.get("disabled_preds") or []),
                },
            })
        engine.graph_history = restored_hist

        ui_block = proj_data.get("ui_state") if isinstance(proj_data.get("ui_state"), dict) else {}
        self.current_ui_state = {
            "active_tab": ui_block.get("active_tab", "task"),
            "is_readonly": bool(ui_block.get("is_readonly", False)),
            "selected_node_id": ui_block.get("selected_node_id"),
            "layout_dir": ui_block.get("layout_dir", "LR"),
            "layout_algo": ui_block.get("layout_algo", "boxes"),
            "edge_style": ui_block.get("edge_style", "orthogonal"),
            "manual_positions": ui_block.get("manual_positions") or {},
            "collapsed_cards": ui_block.get("collapsed_cards") or {},
            "collapsed_clusters": ui_block.get("collapsed_clusters") or {},
            "focused_subgraph_node_id": ui_block.get("focused_subgraph_node_id"),
        }
        self.current_description = str(proj_data.get("description") or "")
        engine.layout_dir = self.current_ui_state["layout_dir"]
        engine.layout_algo = self.current_ui_state["layout_algo"]
        engine._cached_base_sig = None
        if hasattr(engine, "_exec_cache"):
            engine._exec_cache.clear()

        proj_title = proj_data.get("name") or norm_rel.split("/")[-1]
        engine.last_action_log = f"📂 Открыт проект «{proj_title}»."
        return {
            "project_meta": {
                "rel_path": norm_rel,
                "name": proj_title,
                "description": self.current_description,
                "updated_at": proj_data.get("updated_at", ""),
            },
            "ui_state": copy.deepcopy(self.current_ui_state),
            "detective_reports": reports_data if isinstance(reports_data, list) else [],
        }

    def _scan_dir_recursive(self, abs_dir: str, rel_prefix: str = "") -> List[Dict[str, Any]]:
        items: List[Dict[str, Any]] = []
        if not os.path.isdir(abs_dir):
            return items

        for entry in sorted(os.listdir(abs_dir), key=lambda s: s.lower()):
            if entry.startswith("."):
                continue
            full_p = os.path.join(abs_dir, entry)
            if not os.path.isdir(full_p):
                continue

            child_rel = f"{rel_prefix}/{entry}" if rel_prefix else entry
            children_nodes = self._scan_dir_recursive(full_p, child_rel)
            is_proj = self._is_project_dir(full_p)

            if is_proj or children_nodes:
                proj_meta = _read_json_safe(os.path.join(full_p, "project.json"), {})
                reports_list = _read_json_safe(os.path.join(full_p, "reports.json"), [])
                g_block = proj_meta.get("graph") if isinstance(proj_meta.get("graph"), dict) else {}
                ui_block = proj_meta.get("ui_state") if isinstance(proj_meta.get("ui_state"), dict) else {}
                q_cnt = len(g_block.get("queries") or {})
                stg_cnt = len(g_block.get("staging_ddl") or {})
                active_tab = (
                                 self.current_ui_state.get("active_tab")
                                 if child_rel == self.active_rel_path
                                 else ui_block.get("active_tab")
                             ) or "task"

                items.append({
                    "rel_path": child_rel,
                    "name": proj_meta.get("name") or entry,
                    "folder_name": entry,
                    "description": proj_meta.get("description") or "",
                    "dialect": proj_meta.get("dialect") or "postgres",
                    "updated_at": proj_meta.get("updated_at") or "",
                    "active_tab": active_tab,
                    "queries_count": q_cnt,
                    "staging_count": stg_cnt,
                    "reports_count": len(reports_list) if isinstance(reports_list, list) else 0,
                    "is_active": child_rel == self.active_rel_path,
                    "children": children_nodes,
                })
        return items

    def list_projects_tree(self) -> List[Dict[str, Any]]:
        return self._scan_dir_recursive(self.saved_root, "")

    def list_flat_projects(self) -> List[Dict[str, Any]]:
        flat: List[Dict[str, Any]] = []

        def _walk(nodes: List[Dict[str, Any]], depth: int = 0) -> None:
            for n in nodes:
                item = {k: v for k, v in n.items() if k != "children"}
                item["depth"] = depth
                flat.append(item)
                _walk(n.get("children") or [], depth + 1)

        _walk(self.list_projects_tree(), 0)
        return flat

    def create_project(
        self,
        engine: Any,
        name: str,
        parent_rel_path: str = "",
        clone_current: bool = False,
        initial_sql: str = "",
    ) -> Dict[str, Any]:
        if self.active_rel_path:
            self.save_active_project(engine)

        new_rel = self._unique_rel_path(parent_rel_path, name or "Новый_проект")
        actual_name = new_rel.split("/")[-1]
        new_dir = self._abs_path(new_rel)
        os.makedirs(new_dir, exist_ok=True)

        if clone_current and self.active_rel_path:
            src_dir = self._abs_path(self.active_rel_path)
            for fname in ("script.sql", "project.json", "reports.json"):
                s_file = os.path.join(src_dir, fname)
                if os.path.isfile(s_file):
                    shutil.copy2(s_file, os.path.join(new_dir, fname))
            proj_meta = _read_json_safe(os.path.join(new_dir, "project.json"), {})
            proj_meta["name"] = actual_name
            proj_meta["created_at"] = _now_iso()
            proj_meta["updated_at"] = _now_iso()
            _atomic_write_json(os.path.join(new_dir, "project.json"), proj_meta)
            return self.load_project_into_engine(engine, new_rel)

        self.active_rel_path = new_rel
        self._save_active_pointer()
        self.current_description = ""
        self.current_ui_state = {
            "active_tab": "task",
            "is_readonly": False,
            "selected_node_id": None,
            "layout_dir": engine.layout_dir,
            "layout_algo": getattr(engine, "layout_algo", "boxes"),
            "edge_style": "orthogonal",
            "manual_positions": {},
            "collapsed_cards": {},
            "collapsed_clusters": {},
            "focused_subgraph_node_id": None,
        }
        engine.sync_script_text(initial_sql or "")
        p_meta = _read_json_safe(os.path.join(new_dir, "project.json"), {})
        p_meta["name"] = actual_name
        _atomic_write_json(os.path.join(new_dir, "project.json"), p_meta)
        engine.last_action_log = f"✨ Создан новый проект «{actual_name}»."
        return self.load_project_into_engine(engine, new_rel)

    def rename_project(self, engine: Any, rel_path: str, new_name: str) -> str:
        norm_rel = self._normalize_rel_path(rel_path)
        old_abs = self._abs_path(norm_rel)
        if not os.path.isdir(old_abs):
            raise ValueError("Папка проекта не найдена.")

        clean_title = (new_name or "").strip()
        if not clean_title:
            raise ValueError("Имя проекта не может быть пустым.")

        parent_parts = norm_rel.split("/")[:-1]
        parent_rel = "/".join(parent_parts)
        new_folder = _sanitize_folder_name(clean_title)
        target_rel = f"{parent_rel}/{new_folder}" if parent_rel else new_folder

        if target_rel.lower() != norm_rel.lower() and os.path.exists(self._abs_path(target_rel)):
            target_rel = self._unique_rel_path(parent_rel, new_folder)

        actual_title = target_rel.split("/")[-1]
        new_abs = self._abs_path(target_rel)
        if old_abs != new_abs:
            os.rename(old_abs, new_abs)

        proj_file = os.path.join(new_abs, "project.json")
        proj_meta = _read_json_safe(proj_file, {})
        proj_meta["name"] = actual_title
        proj_meta["updated_at"] = _now_iso()
        _atomic_write_json(proj_file, proj_meta)

        if self.active_rel_path == norm_rel:
            self.active_rel_path = target_rel
            self._save_active_pointer()
        elif self.active_rel_path.startswith(norm_rel + "/"):
            self.active_rel_path = target_rel + self.active_rel_path[len(norm_rel):]
            self._save_active_pointer()

        engine.last_action_log = f"✏️ Проект переименован в «{actual_title}»."
        return target_rel

    def move_project(self, engine: Any, rel_path: str, new_parent_rel_path: str = "") -> str:
        src_rel = self._normalize_rel_path(rel_path)
        dst_parent_rel = self._normalize_rel_path(new_parent_rel_path)
        if not src_rel:
            raise ValueError("Не указан исходный проект для переноса.")

        if dst_parent_rel == src_rel or dst_parent_rel.startswith(src_rel + "/"):
            raise ValueError("Нельзя перенести проект внутрь самого себя или своего подпроекта!")

        cur_parent = "/".join(src_rel.split("/")[:-1])
        if cur_parent == dst_parent_rel:
            return src_rel

        src_abs = self._abs_path(src_rel)
        if not os.path.isdir(src_abs):
            raise ValueError("Исходный проект не найден.")

        folder_name = src_rel.split("/")[-1]
        target_rel = self._unique_rel_path(dst_parent_rel, folder_name)
        target_abs = self._abs_path(target_rel)
        os.makedirs(os.path.dirname(target_abs), exist_ok=True)
        shutil.move(src_abs, target_abs)

        if self.active_rel_path == src_rel:
            self.active_rel_path = target_rel
            self._save_active_pointer()
        elif self.active_rel_path.startswith(src_rel + "/"):
            self.active_rel_path = target_rel + self.active_rel_path[len(src_rel):]
            self._save_active_pointer()

        dest_label = dst_parent_rel if dst_parent_rel else "корень saved/"
        engine.last_action_log = f"📦 Проект «{folder_name}» перенесён в «{dest_label}»."
        return target_rel

    def delete_project(self, engine: Any, rel_path: str) -> Dict[str, Any]:
        target_rel = self._normalize_rel_path(rel_path)
        target_abs = self._abs_path(target_rel)
        if not os.path.isdir(target_abs):
            raise ValueError("Проект уже удалён или не найден.")

        shutil.rmtree(target_abs)

        was_active = (
            self.active_rel_path == target_rel
            or self.active_rel_path.startswith(target_rel + "/")
        )
        flat = self.list_flat_projects()
        if not flat:
            self.active_rel_path = ""
            return self.create_project(engine, "Стартовый проект", "", clone_current=False, initial_sql="")

        if was_active:
            return self.load_project_into_engine(engine, flat[0]["rel_path"])
        return self.load_project_into_engine(engine, self.active_rel_path)

    def build_project_bundle_for_state(self, state: Dict[str, Any]) -> Dict[str, Any]:
        p_dir = self._abs_path(self.active_rel_path) if self.active_rel_path else ""
        reports_data = _read_json_safe(os.path.join(p_dir, "reports.json"), []) if p_dir else []
        proj_meta = _read_json_safe(os.path.join(p_dir, "project.json"), {}) if p_dir else {}
        state["active_project"] = {
            "rel_path": self.active_rel_path,
            "name": proj_meta.get("name") or (self.active_rel_path.split("/")[-1] if self.active_rel_path else "Проект"),
            "description": self.current_description,
            "updated_at": proj_meta.get("updated_at") or _now_iso(),
            "ui_state": copy.deepcopy(self.current_ui_state),
        }
        state["projects_tree"] = self.list_projects_tree()
        state["projects_flat"] = self.list_flat_projects()
        state["detective_reports"] = reports_data if isinstance(reports_data, list) else []
        return state