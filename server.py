# Файл: server.py
#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
HTTP-сервер SQLUntangler. Отдает статику из папки static/ и обрабатывает JSON API.
- Умное логирование внутренних багов и медленных запросов (> 1.0 сек) в untangler_errors.log
  через RotatingFileHandler (1 МБ, backupCount=1, UTF-8) + дублирование в sys.stderr.
- Ожидаемые пользовательские ошибки SQL-синтаксиса/валидации не спамят стектрейсами в лог.
Запуск: python server.py
"""

from datetime import date, datetime
from decimal import Decimal
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import logging
from logging.handlers import RotatingFileHandler
import mimetypes
import os
import sys
import time
import traceback
from typing import Any, Dict
import webbrowser

import sqlglot

from engine.analysis.column_lineage import trace_column_lineage
from engine.mock.ddl_from_insert import generate_create_table_for_insert_in_script
from engine.detective.detective_engine import SQLDetectiveEngine
from engine.core.graph_engine import SQLUntanglerEngine
from engine.mock.mock_data_generator import (
    apply_all_mock_tables_to_script,
    build_sql_for_table_data,
    generate_random_rows_for_columns,
    inspect_source_tables_schema,
    preview_reverse_dependencies,
)
from engine.core.project_manager import ProjectManager
from engine import APP_VERSION
from engine.core.dialect_adapter import SandboxUnsupportedError

try:
    import duckdb
    _DUCKDB_ERR_CLS: Any = duckdb.Error
except ImportError:
    _DUCKDB_ERR_CLS = ()

SQLGLOT_VERSION = getattr(sqlglot, "__version__", "unknown")
DUCKDB_VERSION = getattr(duckdb, "__version__", "not installed") if _DUCKDB_ERR_CLS else "not installed"


BASE_DIR = os.path.dirname(os.path.abspath(__file__))
STATIC_DIR = os.path.join(BASE_DIR, "static")
ERROR_LOG_FILE = os.path.join(BASE_DIR, "untangler_errors.log")
SLOW_API_THRESHOLD_MS = 1000.0

WORKSPACE_FILE = os.path.join(BASE_DIR, ".workspace_state.json")


class _VersionedRotatingFileHandler(RotatingFileHandler):
    def emit(self, record: logging.LogRecord) -> None:
        try:
            need_header = (not os.path.exists(self.baseFilename)) or (os.path.getsize(self.baseFilename) == 0)
            if need_header:
                if self.stream is None:
                    self.stream = self._open()
                self.stream.write(
                    f"=== SQLUntangler v{APP_VERSION} | sqlglot {SQLGLOT_VERSION} | duckdb {DUCKDB_VERSION} ===\n"
                )
                self.stream.flush()
        except OSError as hdr_ex:
            sys.stderr.write(f"[ErrorLogger] Не удалось записать шапку лога: {hdr_ex}\n")
        super().emit(record)


def _setup_error_logger() -> logging.Logger:
    logger = logging.getLogger("untangler.errors")
    if logger.handlers:
        return logger

    logger.setLevel(logging.WARNING)
    logger.propagate = False

    formatter = logging.Formatter(
        fmt=f"%(asctime)s [%(levelname)s] [v{APP_VERSION}] %(message)s",
        datefmt="%Y-%m-%d %H:%M:%S",
    )

    file_handler = _VersionedRotatingFileHandler(
        ERROR_LOG_FILE,
        maxBytes=1_048_576,  # 1 МБ (макс. 2 МБ на диске вместе с .log.1)
        backupCount=1,
        encoding="utf-8",
        delay=True,
    )
    file_handler.setFormatter(formatter)
    logger.addHandler(file_handler)

    stderr_handler = logging.StreamHandler(sys.stderr)
    stderr_handler.setFormatter(formatter)
    logger.addHandler(stderr_handler)
    return logger


ERROR_LOGGER = _setup_error_logger()

# Префиксы ожидаемых пользовательских ошибок валидации, которые не являются багами кода
_EXPECTED_USER_VALUE_ERROR_MARKERS = (
    "Синтаксическая ошибка SQL",
    "Ошибка валидации SQL",
    "Ошибка форматирования SQL",
    "В SELECT должна оставаться",
    "Недопустимая зона сброса",
    "В этом узле нет нескольких веток UNION",
    "Все ветки UNION в этом узле уже вынесены",
    "В секциях FROM / JOIN этого узла нет табличных подзапросов",
    "Фильтр стейджинга не найден",
    "Условие не найдено",
    "Введите условие фильтрации",
    "не завершено: после оператора сравнения",
    "Некорректный синтаксис условия",
    "Вместо условия сравнения введено только имя поля",
    "Неизвестный режим диагностики",
    "не поддерживается в диалекте",
    "поддерживается только в диалекте",
    "Синтаксис DBLink",
    "не найден на графе",
    "Укажите имя колонки для трассировки",
    "не является вычисляемой таблицей",
    "Журнал изменений графа пуст",
    "Шаг не найден в истории",
    "Нельзя перенести в HAVING",
    "В условии не найден подзапрос NOT IN",
    "Quick Fix NOT IN применим только",
)


def _is_expected_user_sql_error(exc: BaseException) -> bool:
    """
    Отделяет штатные ошибки пользовательского ввода SQL и неподдерживаемые диалектные
    конструкции от внутренних багов Python-кода (KeyError, AttributeError, TypeError и др.).
    """
    if isinstance(exc, (sqlglot.errors.SqlglotError, SandboxUnsupportedError, json.JSONDecodeError)):
        return True
    if _DUCKDB_ERR_CLS and isinstance(exc, _DUCKDB_ERR_CLS):
        return True
    if isinstance(exc, ValueError):
        msg = str(exc)
        if any(marker in msg for marker in _EXPECTED_USER_VALUE_ERROR_MARKERS):
            return True
    return False


def _summarize_payload_for_log(payload: Dict[str, Any]) -> str:
    if not isinstance(payload, dict):
        return str(type(payload))
    summary = {}
    for k, v in payload.items():
        if isinstance(v, str) and len(v) > 160:
            summary[k] = f"{v[:160]}... (len={len(v)})"
        elif isinstance(v, (list, dict)) and len(str(v)) > 200:
            summary[k] = f"<{type(v).__name__} len={len(v)}>"
        else:
            summary[k] = v
    try:
        return json.dumps(summary, ensure_ascii=False, default=str)
    except Exception:
        return str(list(payload.keys()))


ENGINE = SQLUntanglerEngine(dialect="postgres", storage_path=WORKSPACE_FILE)

SAVED_PROJECTS_DIR = os.path.join(BASE_DIR, "saved")
PROJECT_MANAGER = ProjectManager(SAVED_PROJECTS_DIR)
ENGINE.project_manager = PROJECT_MANAGER
PROJECT_MANAGER.ensure_initialized(ENGINE)

DETECTIVE = SQLDetectiveEngine(ENGINE)


JS_MAX_SAFE_INT = (1 << 53) - 1  # 9007199254740991


def _sanitize_for_js_json(obj: Any) -> Any:
    """
    Защищает 64-битные целые числа (BIGINT > 2^53-1) и высокоточные Decimal
    от потери младших разрядов при JSON.parse() в браузере.
    """
    if isinstance(obj, bool):
        return obj
    if isinstance(obj, int):
        if obj > JS_MAX_SAFE_INT or obj < -JS_MAX_SAFE_INT:
            return str(obj)
        return obj
    if isinstance(obj, Decimal):
        if len(obj.as_tuple().digits) > 15 or abs(obj) > JS_MAX_SAFE_INT:
            return format(obj, "f")
        return float(obj)
    if isinstance(obj, dict):
        return {k: _sanitize_for_js_json(v) for k, v in obj.items()}
    if isinstance(obj, list):
        return [_sanitize_for_js_json(v) for v in obj]
    if isinstance(obj, tuple):
        return [_sanitize_for_js_json(v) for v in obj]
    return obj


def _json_default(obj: Any) -> Any:
    if isinstance(obj, Decimal):
        if len(obj.as_tuple().digits) > 15 or abs(obj) > JS_MAX_SAFE_INT:
            return format(obj, "f")
        return float(obj)
    if isinstance(obj, (date, datetime)):
        return obj.isoformat()
    if isinstance(obj, set):
        return sorted(str(x) for x in obj)
    return str(obj)


class UntanglerRequestHandler(BaseHTTPRequestHandler):
    def log_message(self, fmt: str, *args: Any) -> None:
        pass

    def _send_json(self, data: Dict[str, Any], status: int = 200) -> None:
        safe_data = _sanitize_for_js_json(data)
        raw = json.dumps(safe_data, ensure_ascii=False, default=_json_default).replace("\\r\\n", "\\n")
        body = raw.encode("utf-8")
        try:
            self.send_response(status)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)
        except (ConnectionResetError, BrokenPipeError):
            pass

    def _serve_static(self, rel_path: str) -> None:
        safe_path = os.path.normpath(rel_path).lstrip("\\/")
        full_path = os.path.join(STATIC_DIR, safe_path)
        if not full_path.startswith(STATIC_DIR) or not os.path.isfile(full_path):
            self.send_error(404, "File Not Found")
            return

        mime_type, _ = mimetypes.guess_type(full_path)
        mime_type = mime_type or "application/octet-stream"
        with open(full_path, "rb") as f:
            content = f.read()

        try:
            self.send_response(200)
            self.send_header("Content-Type", f"{mime_type}; charset=utf-8")
            self.send_header("Content-Length", str(len(content)))
            self.end_headers()
            self.wfile.write(content)
        except (ConnectionResetError, BrokenPipeError):
            pass

    def do_GET(self) -> None:
        path = self.path.split("?", 1)[0]
        if path in ("/", "/index.html"):
            self._serve_static("index.html")
        elif path.startswith("/static/"):
            self._serve_static(path[len("/static/"):])
        else:
            self._serve_static(path.lstrip("/"))

    def do_POST(self) -> None:
        t0 = time.perf_counter()
        payload: Dict[str, Any] = {}
        try:
            length = int(self.headers.get("Content-Length", 0))
            payload = json.loads(self.rfile.read(length).decode("utf-8")) if length > 0 else {}
        except Exception as read_exc:
            ERROR_LOGGER.error(
                f"Ошибка чтения JSON payload в {self.path}: {read_exc}\n{traceback.format_exc()}"
            )
            self._send_json({"error": f"Некорректный JSON запроса: {read_exc}"}, 400)
            return

        try:
            if self.path == "/api/state":
                if payload.get("layout_dir"):
                    ENGINE.layout_dir = payload["layout_dir"]
                self._send_json(ENGINE.build_graph_state())
            elif self.path == "/api/sync_script":
                self._send_json(ENGINE.sync_script_text(payload.get("raw_sql", "")))
            elif self.path == "/api/format_sql":
                self._send_json(
                    ENGINE.format_editor_sql(
                        payload.get("raw_sql", ""),
                        payload.get("config"),
                        bool(payload.get("is_selection", False)),
                    )
                )
            elif self.path == "/api/preview_format":
                self._send_json(
                    ENGINE.preview_format_sql(payload.get("config"), payload.get("sample_sql"))
                )
            elif self.path == "/api/undo_graph":
                self._send_json(ENGINE.undo_graph_action(payload.get("step")))
            elif self.path == "/api/update_node_sql":
                self._send_json(ENGINE.update_node_sql(payload["node_id"], payload["new_sql"]))
            elif self.path == "/api/reorder_outline":
                self._send_json(ENGINE.reorder_outline_blocks(int(payload["from_idx"]), int(payload["to_idx"])))
            elif self.path == "/api/delete_outline_block":
                self._send_json(ENGINE.delete_outline_block(int(payload["idx"])))
            elif self.path == "/api/set_layout_dir":
                self._send_json(ENGINE.set_layout_direction(payload.get("direction", "LR")))
            elif self.path == "/api/set_layout_algo":
                self._send_json(ENGINE.set_layout_algo(payload.get("algo", "boxes")))
            elif self.path == "/api/set_dialect":
                self._send_json(ENGINE.set_sql_dialect(payload.get("dialect", "postgres")))
            elif self.path == "/api/clear_workspace":
                self._send_json(ENGINE.clear_workspace())
            elif self.path == "/api/eval_drop":
                self._send_json(ENGINE.evaluate_all_drop_zones(payload["pred_id"]))
            elif self.path == "/api/move_predicate":
                self._send_json(
                    ENGINE.move_predicate(
                        payload["pred_id"],
                        payload["target_zone"],
                        copy_mode=bool(payload.get("copy_mode", False)),
                    )
                )
            elif self.path == "/api/add_predicate":
                self._send_json(ENGINE.add_predicate(payload["node_id"], payload["zone"], payload["cond_sql"]))
            elif self.path == "/api/update_predicate":
                self._send_json(ENGINE.update_predicate(payload["pred_id"], payload["cond_sql"]))
            elif self.path == "/api/delete_predicate":
                self._send_json(ENGINE.delete_predicate(payload["pred_id"]))
            elif self.path == "/api/change_join_type":
                self._send_json(ENGINE.change_join_type(payload["node_id"], int(payload["join_idx"]), payload["new_join_type"]))
            elif self.path == "/api/update_projection":
                self._send_json(ENGINE.update_projection(payload["node_id"], int(payload["proj_idx"]), payload["expr_sql"]))
            elif self.path == "/api/delete_projection":
                self._send_json(ENGINE.delete_projection(payload["node_id"], int(payload["proj_idx"])))
            elif self.path == "/api/add_projection":
                self._send_json(ENGINE.add_projection(payload["node_id"], payload["expr_sql"]))
            elif self.path == "/api/unroll_cte":
                self._send_json(ENGINE.unroll_cte(payload["owner_table"], payload["cte_name"]))
            elif self.path == "/api/unroll_union":
                self._send_json(ENGINE.unroll_union_branches(payload["node_id"]))
            elif self.path == "/api/toggle_predicate":
                self._send_json(ENGINE.toggle_predicate(payload["pred_id"]))
            elif self.path == "/api/unroll_subqueries":
                self._send_json(ENGINE.unroll_subqueries(payload["node_id"]))
            elif self.path == "/api/expand_star":
                self._send_json(ENGINE.expand_star_projections(payload.get("node_id")))
            elif self.path == "/api/fix_not_in_null":
                self._send_json(ENGINE.fix_not_in_null_trap(payload["pred_id"]))
            elif self.path == "/api/generate_create_from_insert":
                new_script = generate_create_table_for_insert_in_script(ENGINE, payload["table_name"])
                state = ENGINE.sync_script_text(new_script)
                state["last_log"] = f"🪄 CREATE TABLE для '{payload['table_name']}' автоматически создан по INSERT!"
                self._send_json(state)
            elif self.path == "/api/fold_cte":
                self._send_json(ENGINE.fold_table_into_cte(payload["child_table"], payload["parent_table"]))
            elif self.path == "/api/weave_all":
                self._send_json(ENGINE.weave_all_into_root())
            elif self.path == "/api/unroll_all":
                self._send_json(ENGINE.unroll_all_ctes())
            elif self.path == "/api/run_detective":
                tool = payload.get("tool_name") or payload.get("tool") or ""
                self._send_json(DETECTIVE.run_tool(tool, payload))
            elif self.path == "/api/mock_schema":
                self._send_json(inspect_source_tables_schema(ENGINE))
            elif self.path == "/api/mock_generate_rows":
                self._send_json({
                    "rows": generate_random_rows_for_columns(
                        payload.get("columns", []),
                        int(payload.get("count", 5)),
                        int(payload.get("start_offset", 0)),
                        filter_hints=payload.get("filter_hints"),
                    )
                })
            elif self.path == "/api/mock_build_sql":
                self._send_json({
                    "sql": build_sql_for_table_data(
                        payload["table_name"],
                        payload.get("columns", []),
                        payload.get("rows", []),
                        bool(payload.get("include_create", False)),
                    )
                })
            elif self.path == "/api/mock_apply_all":
                updated_sql = apply_all_mock_tables_to_script(
                    ENGINE.raw_script_text,
                    payload.get("tables", []),
                    dialect=ENGINE.dialect,
                )
                state = ENGINE.sync_script_text(updated_sql)
                state["last_log"] = "💾 Данные всех таблиц сохранены в скрипт Вкладки 1!"
                self._send_json(state)
            elif self.path == "/api/mock_reverse_preview":
                self._send_json(
                    preview_reverse_dependencies(
                        ENGINE,
                        payload.get("target_table", ""),
                        payload.get("target_rows", []),
                        payload.get("working_tables") or payload.get("tables", []),
                    )
                )
            elif self.path == "/api/transpile_final":
                self._send_json(
                    ENGINE.transpile_final_script(
                        payload.get("target_dialect"),
                        bool(payload.get("hide_ddl", False)),
                        payload.get("include_drop"),
                    )
                )
            elif self.path == "/api/projects_list":
                self._send_json(PROJECT_MANAGER.build_project_bundle_for_state({}))
            elif self.path == "/api/project_load":
                PROJECT_MANAGER.load_project_into_engine(ENGINE, payload.get("rel_path", ""))
                self._send_json(ENGINE.build_graph_state())
            elif self.path == "/api/project_create":
                PROJECT_MANAGER.create_project(
                    ENGINE,
                    name=payload.get("name", "Новый_проект"),
                    parent_rel_path=payload.get("parent_rel_path", ""),
                    clone_current=bool(payload.get("clone_current", False)),
                    initial_sql=payload.get("initial_sql", ""),
                )
                self._send_json(ENGINE.build_graph_state())
            elif self.path == "/api/project_rename":
                PROJECT_MANAGER.rename_project(
                    ENGINE, payload.get("rel_path", ""), payload.get("new_name", "")
                )
                self._send_json(ENGINE.build_graph_state())
            elif self.path == "/api/project_move":
                PROJECT_MANAGER.move_project(
                    ENGINE, payload.get("rel_path", ""), payload.get("new_parent_rel_path", "")
                )
                self._send_json(ENGINE.build_graph_state())
            elif self.path == "/api/project_delete":
                PROJECT_MANAGER.delete_project(ENGINE, payload.get("rel_path", ""))
                self._send_json(ENGINE.build_graph_state())
            elif self.path == "/api/project_sync_ui":
                PROJECT_MANAGER.save_active_project(
                    ENGINE,
                    ui_state=payload.get("ui_state"),
                    detective_reports=payload.get("detective_reports"),
                    description=payload.get("description"),
                )
                self._send_json({"ok": True, "saved_at": datetime.now().strftime("%H:%M:%S")})
            elif self.path == "/api/trace_column":
                self._send_json(
                    trace_column_lineage(ENGINE, payload["node_id"], payload["column_name"])
                )
            else:
                self._send_json({"error": f"Неизвестный маршрут: {self.path}"}, 404)

            elapsed_ms = (time.perf_counter() - t0) * 1000.0
            if elapsed_ms > SLOW_API_THRESHOLD_MS:
                ERROR_LOGGER.warning(
                    f"[SLOW API] {self.path} выполнялся {elapsed_ms:.1f} мс (> {SLOW_API_THRESHOLD_MS:.0f} мс) | "
                    f"payload={_summarize_payload_for_log(payload)}"
                )
        except Exception as exc:
            elapsed_ms = (time.perf_counter() - t0) * 1000.0
            if not _is_expected_user_sql_error(exc):
                ERROR_LOGGER.error(
                    f"[INTERNAL BUG] {self.path} упал через {elapsed_ms:.1f} мс: "
                    f"{type(exc).__name__}: {exc} | payload={_summarize_payload_for_log(payload)}\n"
                    f"{traceback.format_exc()}"
                )
            self._send_json({"error": str(exc)}, 400)


if __name__ == "__main__":
    os.makedirs(os.path.join(STATIC_DIR, "js"), exist_ok=True)
    port = 8090
    url = f"http://127.0.0.1:{port}"
    print(f"🚀 SQLUntangler v{APP_VERSION} запущен: {url} (sqlglot {SQLGLOT_VERSION}, duckdb {DUCKDB_VERSION})")
    webbrowser.open(url)
    server = ThreadingHTTPServer(("127.0.0.1", port), UntanglerRequestHandler)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print("\n⏹️ Сервер SQLUntangler остановлен.")
        server.server_close()