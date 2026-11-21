# Файл: engine/core/graph_engine.py
# -*- coding: utf-8 -*-
"""
Главный класс ядра SQLUntangler (SQLUntanglerEngine):
Объединяет ASTMutatorMixin, GraphBuilderMixin и DuckDBSandboxMixin,
управляет состоянием рабочей области, историей действий (Undo), блоками оглавления
и переключением входных/выходных диалектов SQL (включая Spark и Trino).
"""

import copy
from datetime import datetime
from typing import Any, Dict, List, Optional, Set, Tuple
import sqlglot
from sqlglot import exp

from engine.core.ast_mutator import ASTMutatorMixin
from engine.core.dialect_adapter import to_duckdb_sql
from engine.core.duckdb_sandbox import DuckDBSandboxMixin
from engine.core.graph_builder import GraphBuilderMixin
from engine.analysis.column_usage import enrich_nodes_with_column_usage_and_suggestions
from engine.core.script_parser import parse_script_to_workspace, split_sql_with_spans
from engine.formatter import (
    CustomSqlFormatter,
    DEFAULT_FMT_CONFIG,
    LIVE_PREVIEW_SAMPLE_SQL,
    check_lossless_ast,
)
from engine.core.workspace_store import load_workspace_from_disk, save_workspace_to_disk
from engine import APP_VERSION

try:
    import duckdb
    HAS_DUCKDB = True
except ImportError:
    HAS_DUCKDB = False

_GLOBAL_FORMAT_CACHE: Dict[Tuple[str, Tuple[Tuple[str, Any], ...], str], str] = {}

SUPPORTED_DIALECTS: Set[str] = {
    "postgres",
    "clickhouse",
    "oracle",
    "snowflake",
    "tsql",
    "bigquery",
    "duckdb",
    "mysql",
    "spark",
    "trino",
}


class SQLUntanglerEngine(ASTMutatorMixin, GraphBuilderMixin, DuckDBSandboxMixin):
    def __init__(self, dialect: str = "postgres", storage_path: Optional[str] = None) -> None:
        self.dialect = dialect
        self.storage_path = storage_path
        self.raw_script_text: str = ""
        self.script_outline: List[Dict[str, Any]] = []
        self.queries: Dict[str, str] = {}
        self.baseline_queries: Dict[str, str] = {}
        self.staging_ddl: Dict[str, str] = {}
        self.staging_inserts: Dict[str, List[str]] = {}
        self.staging_filters: Dict[str, List[str]] = {}
        self.disabled_preds: Set[str] = set()
        self.auto_added_cols: Dict[str, Set[str]] = {}
        self.pred_lineage: Dict[str, List[str]] = {}
        self.graph_history: List[Dict[str, Any]] = []
        self.fmt_config: Dict[str, Any] = dict(DEFAULT_FMT_CONFIG)
        self.layout_dir: str = "LR"
        self.layout_algo: str = "boxes"
        self._cached_base_sig: Optional[str] = None
        self._cached_base_exec: Dict[str, Any] = {}
        self._exec_cache: Dict[Any, Any] = {}
        self.last_action_log: str = "Вставьте SQL-код в левое окно на вкладке «1. Скрипт и содержание»."
        if self.storage_path:
            load_workspace_from_disk(self, self.storage_path)

    @staticmethod
    def _normalize_comma_joins(ast: exp.Expression) -> exp.Expression:
        """Превращает запятые во фразе FROM (FROM a, b) в явный валидный CROSS JOIN."""
        for j in ast.find_all(exp.Join):
            side = (j.side or "").upper()
            kind = (j.kind or "").upper()
            is_lat = isinstance(j.this, exp.Lateral) or bool(j.args.get("method"))
            if not side and not kind and not j.args.get("on") and not j.args.get("using") and not is_lat:
                j.set("kind", "CROSS")
        return ast

    def _format_ast(self, ast: exp.Expression) -> str:
        """
        Форматирует выражение или запрос через CustomSqlFormatter со строгой проверкой check_lossless_ast
        и глобальным кэшированием проверенных результатов.
        """
        self._normalize_comma_joins(ast)
        baseline_sql = ast.sql(self.dialect)
        cfg_key = tuple(sorted(self.fmt_config.items()))
        cache_key = (self.dialect, cfg_key, baseline_sql)

        cached_fmt = _GLOBAL_FORMAT_CACHE.get(cache_key)
        if cached_fmt is not None:
            return cached_fmt

        formatted_sql = CustomSqlFormatter(dialect=self.dialect, config=self.fmt_config).format_statement(ast)
        diffs = check_lossless_ast(baseline_sql, formatted_sql, dialect=self.dialect)
        if diffs:
            diff_err = "; ".join(str(d) for d in diffs) if isinstance(diffs, (list, tuple)) else str(diffs)
            raise ValueError(
                f"Ошибка форматирования SQL (конструкция не поддерживается или искажена форматером): {diff_err}"
            )

        if len(_GLOBAL_FORMAT_CACHE) >= 2048:
            _GLOBAL_FORMAT_CACHE.clear()
        _GLOBAL_FORMAT_CACHE[cache_key] = formatted_sql
        return formatted_sql

    def _record_graph_action(self, description: str, snapshot_before: Dict[str, Any]) -> None:
        self.graph_history.append({
            "step": len(self.graph_history) + 1,
            "time": datetime.now().strftime("%H:%M:%S"),
            "description": description,
            "snapshot": snapshot_before,
        })
        if len(self.graph_history) > 50:
            self.graph_history.pop(0)

    def _take_snapshot(self) -> Dict[str, Any]:
        return {
            "queries": copy.deepcopy(self.queries),
            "auto_added_cols": copy.deepcopy(self.auto_added_cols),
            "pred_lineage": copy.deepcopy(self.pred_lineage),
            "staging_filters": copy.deepcopy(self.staging_filters),
            "disabled_preds": copy.deepcopy(self.disabled_preds),
        }

    def undo_graph_action(self, target_step: Optional[int] = None) -> Dict[str, Any]:
        if not self.graph_history:
            raise ValueError("Журнал изменений графа пуст — нечего отменять.")
        if target_step is not None:
            idx = next((i for i, h in enumerate(self.graph_history) if h["step"] == target_step), -1)
            if idx == -1:
                raise ValueError("Шаг не найден в истории.")
            entry = self.graph_history[idx]
            self.graph_history = self.graph_history[:idx]
        else:
            entry = self.graph_history.pop()

        snap = entry["snapshot"]
        self.queries = snap["queries"]
        self.auto_added_cols = snap["auto_added_cols"]
        self.pred_lineage = snap["pred_lineage"]
        self.staging_filters = snap.get("staging_filters", {})
        self.disabled_preds = snap.get("disabled_preds", set())
        self.last_action_log = f"↩️ Отменено действие: {entry['description']}"
        return self.build_graph_state()

    def format_editor_sql(
        self,
        raw_sql: str,
        new_config: Optional[Dict[str, Any]] = None,
        is_selection: bool = False,
    ) -> Dict[str, Any]:
        if new_config:
            self.fmt_config.update(new_config)
            for q_dict in (self.queries, self.baseline_queries):
                for k, v in list(q_dict.items()):
                    q_ast = sqlglot.parse_one(v, read=self.dialect)
                    q_dict[k] = self._format_ast(q_ast)

        formatter = CustomSqlFormatter(dialect=self.dialect, config=self.fmt_config)
        formatted_snippet = ""
        if raw_sql.strip():
            formatted_snippet = formatter.format_script(raw_sql, preserve_semicolon=is_selection)
            spans = split_sql_with_spans(raw_sql)
            if len(spans) <= 1:
                try:
                    raw_ast = sqlglot.parse_one(raw_sql.rstrip(";").strip(), read=self.dialect)
                    self._normalize_comma_joins(raw_ast)
                    diffs = check_lossless_ast(
                        raw_ast.sql(self.dialect),
                        formatted_snippet.rstrip(";").strip(),
                        dialect=self.dialect,
                    )
                except Exception as parse_ex:
                    diffs = [str(parse_ex)]
                if diffs:
                    diff_err = "; ".join(str(d) for d in diffs) if isinstance(diffs, (list, tuple)) else str(diffs)
                    raise ValueError(
                        f"Ошибка форматирования SQL (конструкция не поддерживается или искажена): {diff_err}"
                    )

        self.last_action_log = "✨ Настройки форматирования SQL применены."
        state = self.build_graph_state()
        state["formatted_snippet"] = formatted_snippet
        return state

    def preview_format_sql(
        self, config: Optional[Dict[str, Any]] = None, sample_sql: Optional[str] = None
    ) -> Dict[str, Any]:
        cfg = dict(self.fmt_config)
        if config:
            cfg.update(config)
        formatter = CustomSqlFormatter(dialect=self.dialect, config=cfg)
        raw = (sample_sql or LIVE_PREVIEW_SAMPLE_SQL).strip()
        return {
            "preview_sql": formatter.format_script(raw),
            "config": cfg,
        }

    def set_layout_direction(self, direction: str) -> Dict[str, Any]:
        self.layout_dir = "TB" if direction.upper() == "TB" else "LR"
        self.last_action_log = f"🧭 Направление графа: {'Сверху ➔ Вниз' if self.layout_dir == 'TB' else 'Слева ➔ Направо'}."
        return self.build_graph_state()

    def set_layout_algo(self, algo: str) -> Dict[str, Any]:
        clean = (algo or "boxes").lower()
        self.layout_algo = clean if clean in ("boxes", "lanes", "sugiyama") else "boxes"
        names = {"boxes": "📦 Изолированные блоки", "lanes": "🛤️ Дорожки (Swimlanes)", "sugiyama": "🕸️ Сугияма"}
        self.last_action_log = f"📐 Алгоритм укладки графа: {names.get(self.layout_algo, self.layout_algo)}."
        return self.build_graph_state()

    def set_sql_dialect(self, new_dialect: str) -> Dict[str, Any]:
        clean = (new_dialect or "postgres").lower()
        self.dialect = clean if clean in SUPPORTED_DIALECTS else "postgres"
        self._exec_cache.clear()
        if self.raw_script_text.strip():
            state = self.sync_script_text(self.raw_script_text)
            self.last_action_log = f"🌐 Диалект входного SQL переключён на: {self.dialect.upper()} (исполнение в DuckDB)."
            state["last_log"] = self.last_action_log
            return state
        self.last_action_log = f"🌐 Диалект входного SQL: {self.dialect.upper()}."
        return self.build_graph_state()

    def clear_workspace(self) -> Dict[str, Any]:
        self.raw_script_text = ""
        self.script_outline.clear()
        self.queries.clear()
        self.baseline_queries.clear()
        self.staging_ddl.clear()
        self.staging_inserts.clear()
        self.staging_filters.clear()
        self.disabled_preds.clear()
        self.auto_added_cols.clear()
        self.pred_lineage.clear()
        self.graph_history.clear()
        self._cached_base_sig = None
        self._cached_base_exec = {}
        self._exec_cache.clear()
        self.last_action_log = "🗑️ Рабочая область полностью очищена."
        return self.build_graph_state()

    @staticmethod
    def _split_sql_with_spans(raw_sql: str) -> List[Tuple[int, int, str]]:
        return split_sql_with_spans(raw_sql)

    def reorder_outline_blocks(self, from_idx: int, to_idx: int) -> Dict[str, Any]:
        spans = self._split_sql_with_spans(self.raw_script_text)
        if not (0 <= from_idx < len(spans)) or not (0 <= to_idx < len(spans)) or from_idx == to_idx:
            return self.build_graph_state()
        chunks = [c if c.endswith(";") else c + ";" for _, _, c in spans]
        moved = chunks.pop(from_idx)
        chunks.insert(to_idx, moved)
        state = self.sync_script_text("\n\n".join(chunks))
        self.last_action_log = f"↕️ Блок #{from_idx + 1} перемещён на позицию #{to_idx + 1}."
        state["last_log"] = self.last_action_log
        state["moved_to_idx"] = to_idx
        return state

    def delete_outline_block(self, idx: int) -> Dict[str, Any]:
        spans = self._split_sql_with_spans(self.raw_script_text)
        if not (0 <= idx < len(spans)):
            return self.build_graph_state()
        s_char, e_char, _ = spans[idx]
        before, after = self.raw_script_text[:s_char].rstrip(), self.raw_script_text[e_char:].lstrip()
        new_script = (before + "\n\n" + after).strip() if (before and after) else (before or after)
        state = self.sync_script_text(new_script)
        self.last_action_log = f"🗑️ Блок #{idx + 1} удалён из скрипта."
        state["last_log"] = self.last_action_log
        return state

    def sync_script_text(self, raw_sql: str) -> Dict[str, Any]:
        self.raw_script_text = raw_sql
        self.auto_added_cols.clear()
        self.pred_lineage.clear()
        self.staging_filters.clear()
        self.disabled_preds.clear()
        self.graph_history.clear()
        self._cached_base_sig = None
        self._exec_cache.clear()

        parsed = parse_script_to_workspace(raw_sql, dialect=self.dialect)
        self.script_outline = parsed["outline"]
        self.staging_ddl = parsed["staging_ddl"]
        self.staging_inserts = parsed["staging_inserts"]

        formatted_q: Dict[str, str] = {}
        for k, v in parsed["queries"].items():
            q_ast = sqlglot.parse_one(v, read=self.dialect)
            formatted_q[k] = self._format_ast(q_ast)

        self.baseline_queries = copy.deepcopy(formatted_q)
        self.queries = copy.deepcopy(formatted_q)

        dups = [it["table_name"] for it in self.script_outline if it.get("duplicate_create_count", 0) > 1]
        dup_warn = f" ⚠️ Найдены дубли CREATE: {', '.join(sorted(set(dups)))}!" if dups else ""
        ins_over = parsed.get("insert_limit_exceeded") or {}
        ins_warn = (
            f" ⚠️ Превышен лимит 100 INSERT на таблицу ({', '.join(f'{t}: +{c} проп.' for t, c in sorted(ins_over.items()))})!"
            if ins_over
            else ""
        )
        self.last_action_log = (
            f"✅ Скрипт разобран: блоков — {len(self.script_outline)} "
            f"(расчётных таблиц: {len(self.queries)}).{dup_warn}{ins_warn}"
        )
        return self.build_graph_state()

    def _verify_staging_ddl_and_inserts(self, execution: Dict[str, Any]) -> None:
        if not HAS_DUCKDB:
            return
        all_stg = set(self.staging_ddl.keys()) | set(self.staging_inserts.keys())
        if not all_stg:
            return

        unchecked_stg = [t for t in sorted(all_stg) if t not in execution]
        if unchecked_stg:
            con = duckdb.connect(":memory:")
            try:
                for tbl in unchecked_stg:
                    ins_list = self.staging_inserts.get(tbl) or []
                    ddl_sql = self.staging_ddl.get(tbl)
                    if not ddl_sql and not ins_list:
                        continue
                    try:
                        if "." in tbl:
                            con.execute(f"CREATE SCHEMA IF NOT EXISTS {tbl.split('.')[0]}")
                        if ddl_sql:
                            con.execute(to_duckdb_sql(ddl_sql, self.dialect))
                        for ins_sql in ins_list:
                            con.execute(to_duckdb_sql(ins_sql, self.dialect))
                    except Exception as stg_err:
                        err_msg = str(stg_err).splitlines()[0] if str(stg_err) else str(stg_err)
                        execution[tbl] = {
                            "count": 0,
                            "rows": [],
                            "truncated": False,
                            "error": err_msg,
                        }
            finally:
                con.close()

        for tbl in all_stg:
            err_msg = (execution.get(tbl) or {}).get("error")
            if err_msg:
                for item in self.script_outline:
                    if (item.get("table_name") or "").lower() == tbl and item.get("kind") in ("ddl", "dml", "insert"):
                        item["badge"] = "⚠️ ОШИБКА DUCKDB"
                        item["subtitle"] = f"⚠️ Ошибка в DuckDB: {err_msg}"

    def build_graph_state(self) -> Dict[str, Any]:
        self.queries = self._sort_queries_topologically(self.queries)
        nodes, edges = self._build_nodes_and_edges(self.queries)
        eff_queries = self._get_effective_queries(self.queries, apply_disabled=True)
        execution, audit_report = self._execute_in_duckdb_with_audit(
            nodes, edges, eff_queries, apply_staging_filters=True
        )
        self._verify_staging_ddl_and_inserts(execution)
        enrich_nodes_with_column_usage_and_suggestions(
            nodes, edges, self.queries, self.staging_ddl, execution, self.dialect
        )

        base_sig = repr(sorted(self.baseline_queries.items()))
        if getattr(self, "_cached_base_sig", None) != base_sig:
            if self.queries == self.baseline_queries and not self.staging_filters and not self.disabled_preds:
                self._cached_base_exec = copy.deepcopy(execution)
            else:
                base_nodes, base_edges = self._build_nodes_and_edges(self.baseline_queries)
                self._cached_base_exec = self._execute_in_duckdb(
                    base_nodes, base_edges, self.baseline_queries, apply_staging_filters=False
                )
                self._verify_staging_ddl_and_inserts(self._cached_base_exec)
            self._cached_base_sig = base_sig

        base_exec = getattr(self, "_cached_base_exec", execution)

        if self.storage_path or getattr(self, "project_manager", None) is not None:
            save_workspace_to_disk(self, self.storage_path)

        state_dict = {
            "nodes": nodes,
            "edges": edges,
            "queries": eff_queries,
            "baseline_queries": self.baseline_queries,
            "ddl_blocks": self._build_ddl_and_insert_blocks(),
            "raw_script_text": self.raw_script_text,
            "script_outline": self.script_outline,
            "layout_dir": self.layout_dir,
            "layout_algo": getattr(self, "layout_algo", "boxes"),
            "dialect": self.dialect,
            "execution": execution,
            "baseline_execution": base_exec,
            "query_audit": audit_report,
            "graph_history": [
                {"step": h["step"], "time": h["time"], "description": h["description"]}
                for h in reversed(self.graph_history)
            ],
            "fmt_config": self.fmt_config,
            "last_log": self.last_action_log,
            "app_version": APP_VERSION,
            "runtime_versions": {
                "app": APP_VERSION,
                "sqlglot": getattr(sqlglot, "__version__", "unknown"),
                "duckdb": getattr(duckdb, "__version__", "not installed") if HAS_DUCKDB else "not installed",
            },
        }

        if getattr(self, "project_manager", None) is not None:
            self.project_manager.build_project_bundle_for_state(state_dict)
        return state_dict