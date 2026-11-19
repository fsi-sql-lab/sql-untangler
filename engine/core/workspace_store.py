# Файл: engine/core/workspace_store.py
# -*- coding: utf-8 -*-
"""
Модуль автосохранения и восстановления рабочей области SQLUntangler:
- Поддерживает как одиночный файл .workspace_state.json (для обратной совместимости и юнит-тестов),
  так и автоматическую синхронизацию с активным проектом в папке saved/ через engine.project_manager.
- Принцип Fail-Fast: ошибки записи/чтения не проглатываются молча, а логируются в stderr и last_action_log.
"""

import json
import os
import sys
from typing import Any, Optional

from engine.core.script_parser import parse_script_to_workspace


def save_workspace_to_disk(engine: Any, file_path: Optional[str] = None) -> None:
    pm = getattr(engine, "project_manager", None)
    if pm is not None:
        try:
            pm.save_active_project(engine)
        except Exception as pm_ex:
            msg = f"⚠️ Ошибка автосохранения проекта в saved/: {pm_ex}"
            sys.stderr.write(f"[WorkspaceStore] {msg}\n")
            engine.last_action_log = msg

    path = file_path or getattr(engine, "storage_path", None)
    if not path:
        return
    payload = {
        "dialect": engine.dialect,
        "raw_script_text": engine.raw_script_text,
        "queries": engine.queries,
        "baseline_queries": engine.baseline_queries,
        "staging_ddl": engine.staging_ddl,
        "staging_inserts": engine.staging_inserts,
        "staging_filters": engine.staging_filters,
        "disabled_preds": sorted(list(engine.disabled_preds)),
        "auto_added_cols": {k: sorted(list(v)) for k, v in engine.auto_added_cols.items()},
        "pred_lineage": engine.pred_lineage,
        "fmt_config": engine.fmt_config,
        "layout_dir": engine.layout_dir,
        "last_action_log": engine.last_action_log,
    }
    tmp_path = f"{path}.tmp"
    try:
        with open(tmp_path, "w", encoding="utf-8") as f:
            json.dump(payload, f, ensure_ascii=False, indent=2)
        os.replace(tmp_path, path)
    except Exception as save_ex:
        sys.stderr.write(f"[WorkspaceStore] Ошибка сохранения '{path}': {save_ex}\n")
        if os.path.exists(tmp_path):
            try:
                os.remove(tmp_path)
            except OSError as rm_ex:
                sys.stderr.write(f"[WorkspaceStore] Не удалось удалить '{tmp_path}': {rm_ex}\n")


def load_workspace_from_disk(engine: Any, file_path: Optional[str] = None) -> bool:
    path = file_path or getattr(engine, "storage_path", None)
    if not path or not os.path.exists(path):
        return False
    try:
        with open(path, "r", encoding="utf-8") as f:
            data = json.load(f)
        if not isinstance(data, dict):
            return False

        raw_sql = data.get("raw_script_text", "")
        engine.raw_script_text = raw_sql
        parsed = parse_script_to_workspace(raw_sql, dialect=engine.dialect)
        engine.script_outline = parsed["outline"]

        engine.staging_ddl = data.get("staging_ddl") or parsed["staging_ddl"]
        engine.staging_inserts = data.get("staging_inserts") or parsed["staging_inserts"]
        engine.baseline_queries = data.get("baseline_queries") or parsed["queries"]
        engine.queries = data.get("queries") or parsed["queries"]
        engine.staging_filters = data.get("staging_filters") or {}
        engine.disabled_preds = set(data.get("disabled_preds") or [])
        engine.auto_added_cols = {
            k: set(v) for k, v in (data.get("auto_added_cols") or {}).items()
        }
        engine.pred_lineage = data.get("pred_lineage") or {}
        if data.get("fmt_config"):
            engine.fmt_config.update(data["fmt_config"])
        engine.layout_dir = data.get("layout_dir") or "LR"
        engine.last_action_log = "💾 Рабочая область автоматически восстановлена с диска."
        return True
    except Exception as load_ex:
        msg = f"⚠️ Не удалось прочитать файл состояния '{path}': {load_ex}"
        sys.stderr.write(f"[WorkspaceStore] {msg}\n")
        engine.last_action_log = msg
        return False