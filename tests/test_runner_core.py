# Файл: tests/test_runner_core.py
# -*- coding: utf-8 -*-
"""
Ядро автономного тестового раннера (Test Runner Core).
Собирает в единый реестр:
1) Все мультидиалектные проверки форматера из tests/test_sql_formatter_lossless.py (по каждому кейсу и пресету отдельно);
2) Все остальные unittest-тесты проекта из папки tests/ (или корневые test_*.py).
Извлекает исходный Python-код каждого теста (python_code) для просмотра в UI.
"""

import importlib
import inspect
import io
import os
import sys
import time
import traceback
import unittest
from typing import Any, Dict, List, Optional, Tuple

ROOT_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT_DIR not in sys.path:
    sys.path.insert(0, ROOT_DIR)

from engine.formatter import (
    CustomSqlFormatter,
    FMT_PRESETS,
    assert_lossless_ast,
)
import tests.test_sql_formatter_lossless as fmt_test_mod


def _discover_formatter_corpora() -> List[Tuple[str, str, List[Tuple[str, str]]]]:
    """
    Динамически находит все списки *_CORPUS в tests/test_sql_formatter_lossless.py.
    """
    importlib.reload(fmt_test_mod)
    dialect_map = {
        "POSTGRES_CORPUS": ("postgres", "Formatter: postgres"),
        "CLICKHOUSE_CORPUS": ("clickhouse", "Formatter: clickhouse"),
        "ORACLE_CORPUS": ("oracle", "Formatter: oracle"),
        "SNOWFLAKE_CORPUS": ("snowflake", "Formatter: snowflake"),
        "TSQL_CORPUS": ("tsql", "Formatter: tsql"),
        "BIGQUERY_CORPUS": ("bigquery", "Formatter: bigquery"),
        "SPARK_CORPUS": ("spark", "Formatter: spark"),
        "TRINO_CORPUS": ("trino", "Formatter: trino"),
        "DUCKDB_CORPUS": ("duckdb", "Formatter: duckdb"),
    }
    found: List[Tuple[str, str, List[Tuple[str, str]]]] = []
    for attr_name, (dialect_code, group_label) in dialect_map.items():
        corpus = getattr(fmt_test_mod, attr_name, None)
        if isinstance(corpus, list) and corpus:
            found.append((dialect_code, group_label, corpus))
    return found


def _build_formatter_case_python_code(dialect: str, case_name: str, preset: str) -> str:
    return (
        f"# Проверка кейса '{case_name}' (dialect='{dialect}', preset='{preset}')\n"
        f"fmt = CustomSqlFormatter(dialect={dialect!r}, config={{'preset': {preset!r}}})\n"
        f"formatted_once = fmt.format_script(raw_sql)\n"
        f"assert_lossless_ast(raw_sql, formatted_once, dialect={dialect!r})\n\n"
        f"# Проверка идемпотентности (PASS 1 == PASS 2)\n"
        f"formatted_twice = fmt.format_script(formatted_once)\n"
        f"assert_lossless_ast(raw_sql, formatted_twice, dialect={dialect!r})\n"
        f"assert formatted_once == formatted_twice"
    )


def _extract_method_source(cls_obj: Any, meth_name: str) -> str:
    try:
        meth = getattr(cls_obj, meth_name, None)
        if meth is not None:
            return inspect.getsource(meth).rstrip()
    except Exception:
        pass
    return ""


def discover_all_tests() -> List[Dict[str, Any]]:
    """
    Возвращает плоский список всех доступных тестов для дерева и таблицы в UI.
    """
    items: List[Dict[str, Any]] = []
    presets = list(FMT_PRESETS.keys())

    # 1. Мультидиалектные корпуса форматера (каждый кейс × 4 пресета)
    for dialect_code, group_label, corpus in _discover_formatter_corpora():
        for case_name, raw_sql in corpus:
            clean_raw = raw_sql.strip()
            for preset_name in presets:
                t_id = f"fmt::{dialect_code}::{case_name}::{preset_name}"
                items.append(
                    {
                        "id": t_id,
                        "kind": "formatter_case",
                        "category": "formatter",
                        "group": group_label,
                        "dialect": dialect_code,
                        "name": case_name,
                        "preset": preset_name,
                        "raw_sql": clean_raw,
                        "python_code": _build_formatter_case_python_code(
                            dialect_code, case_name, preset_name
                        ),
                    }
                )

    # 2. Базовые unit-тесты самого форматера (test_01_..., test_02_...)
    fmt_cls = getattr(fmt_test_mod, "TestSqlFormatterLosslessPostgres", None)
    if fmt_cls is not None:
        for m_name in sorted(dir(fmt_cls)):
            if m_name.startswith("test_") and not m_name.endswith("_corpus_all_presets"):
                t_id = f"unit::tests.test_sql_formatter_lossless.TestSqlFormatterLosslessPostgres.{m_name}"
                items.append(
                    {
                        "id": t_id,
                        "kind": "unittest",
                        "category": "formatter",
                        "group": "Formatter: Guard",
                        "dialect": "postgres",
                        "name": m_name,
                        "preset": "—",
                        "raw_sql": "",
                        "python_code": _extract_method_source(fmt_cls, m_name),
                    }
                )

    # 3. Все остальные unittest-файлы из папки tests/
    tests_dir = os.path.join(ROOT_DIR, "tests")
    loader = unittest.TestLoader()
    if os.path.isdir(tests_dir):
        for fname in sorted(os.listdir(tests_dir)):
            if not (fname.startswith("test_") and fname.endswith(".py")):
                continue
            if fname in ("test_sql_formatter_lossless.py", "test_runner_core.py"):
                continue
            mod_name = f"tests.{fname[:-3]}"
            try:
                mod = importlib.import_module(mod_name)
                importlib.reload(mod)
                suite = loader.loadTestsFromModule(mod)
                for test_case in _iter_suite_cases(suite):
                    cls_obj = test_case.__class__
                    cls_name = cls_obj.__name__
                    meth_name = test_case._testMethodName
                    full_path = f"{mod_name}.{cls_name}.{meth_name}"
                    short_group = f"Core: {fname[5:-3]}"
                    items.append(
                        {
                            "id": f"unit::{full_path}",
                            "kind": "unittest",
                            "category": "core",
                            "group": short_group,
                            "dialect": "—",
                            "name": f"{cls_name}.{meth_name}",
                            "preset": "—",
                            "raw_sql": "",
                            "python_code": _extract_method_source(cls_obj, meth_name),
                        }
                    )
            except Exception as ex:
                items.append(
                    {
                        "id": f"unit_err::{mod_name}",
                        "kind": "unittest",
                        "category": "core",
                        "group": f"Core: {fname[5:-3]}",
                        "dialect": "—",
                        "name": f"ImportError ({fname})",
                        "preset": "—",
                        "raw_sql": "",
                        "python_code": str(ex),
                    }
                )

    return items


def _iter_suite_cases(suite: unittest.TestSuite):
    for item in suite:
        if isinstance(item, unittest.TestSuite):
            yield from _iter_suite_cases(item)
        else:
            yield item


def _run_single_formatter_case(meta: Dict[str, Any]) -> Dict[str, Any]:
    dialect = meta["dialect"]
    preset = meta["preset"]
    raw_sql = meta["raw_sql"]

    t0 = time.perf_counter()
    formatted_once = ""
    formatted_twice = ""
    try:
        fmt = CustomSqlFormatter(dialect=dialect, config={"preset": preset})
        formatted_once = fmt.format_script(raw_sql)
        assert_lossless_ast(raw_sql, formatted_once, dialect=dialect)

        formatted_twice = fmt.format_script(formatted_once)
        assert_lossless_ast(raw_sql, formatted_twice, dialect=dialect)
        if formatted_once != formatted_twice:
            raise AssertionError(
                f"Нарушена идемпотентность (PASS 1 != PASS 2):\n"
                f"--- PASS 1 ---\n{formatted_once}\n"
                f"--- PASS 2 ---\n{formatted_twice}"
            )
        elapsed_ms = round((time.perf_counter() - t0) * 1000, 1)
        return {
            "id": meta["id"],
            "status": "PASS",
            "duration_ms": elapsed_ms,
            "raw_sql": raw_sql,
            "formatted_sql": formatted_once,
            "python_code": meta.get("python_code", ""),
            "error": "",
        }
    except Exception as ex:
        elapsed_ms = round((time.perf_counter() - t0) * 1000, 1)
        err_msg = str(ex) if isinstance(ex, AssertionError) else traceback.format_exc()
        return {
            "id": meta["id"],
            "status": "FAIL",
            "duration_ms": elapsed_ms,
            "raw_sql": raw_sql,
            "formatted_sql": formatted_once or formatted_twice,
            "python_code": meta.get("python_code", ""),
            "error": err_msg.strip(),
        }


def _run_single_unittest_case(meta: Dict[str, Any]) -> Dict[str, Any]:
    t_id = meta["id"]
    if t_id.startswith("unit_err::"):
        return {
            "id": t_id,
            "status": "FAIL",
            "duration_ms": 0.0,
            "raw_sql": "",
            "formatted_sql": "",
            "python_code": meta.get("python_code", ""),
            "error": meta.get("python_code", "Import error"),
        }

    dotted_path = t_id.split("unit::", 1)[1]
    parts = dotted_path.split(".")
    mod_name = ".".join(parts[:-2])
    cls_name = parts[-2]
    meth_name = parts[-1]

    t0 = time.perf_counter()
    try:
        mod = importlib.import_module(mod_name)
        cls = getattr(mod, cls_name)
        case_inst = cls(meth_name)
        stream = io.StringIO()
        runner = unittest.TextTestRunner(stream=stream, verbosity=0)
        res = runner.run(case_inst)
        elapsed_ms = round((time.perf_counter() - t0) * 1000, 1)

        if res.wasSuccessful():
            return {
                "id": t_id,
                "status": "PASS",
                "duration_ms": elapsed_ms,
                "raw_sql": "",
                "formatted_sql": stream.getvalue().strip() or "✅ Unittest прошёл успешно (OK)",
                "python_code": meta.get("python_code", ""),
                "error": "",
            }

        err_blocks = [tb for _, tb in (res.failures + res.errors)]
        return {
            "id": t_id,
            "status": "FAIL",
            "duration_ms": elapsed_ms,
            "raw_sql": "",
            "formatted_sql": stream.getvalue().strip(),
            "python_code": meta.get("python_code", ""),
            "error": "\n".join(err_blocks).strip(),
        }
    except Exception:
        elapsed_ms = round((time.perf_counter() - t0) * 1000, 1)
        return {
            "id": t_id,
            "status": "FAIL",
            "duration_ms": elapsed_ms,
            "raw_sql": "",
            "formatted_sql": "",
            "python_code": meta.get("python_code", ""),
            "error": traceback.format_exc().strip(),
        }


def run_selected_tests(test_ids: Optional[List[str]] = None) -> Dict[str, Any]:
    """
    Запускает выбранные test_ids и возвращает результаты.
    """
    all_meta = discover_all_tests()
    if test_ids is None:
        target_metas = all_meta
    else:
        wanted = set(test_ids)
        target_metas = [m for m in all_meta if m["id"] in wanted]

    t_start = time.perf_counter()
    results: List[Dict[str, Any]] = []
    group_stats: Dict[str, Dict[str, int]] = {}
    failed_logs: List[str] = []

    for meta in target_metas:
        grp = meta["group"]
        if grp not in group_stats:
            group_stats[grp] = {"total": 0, "passed": 0, "failed": 0}
        group_stats[grp]["total"] += 1

        if meta["kind"] == "formatter_case":
            r = _run_single_formatter_case(meta)
        else:
            r = _run_single_unittest_case(meta)

        r["group"] = grp
        r["name"] = meta["name"]
        r["preset"] = meta["preset"]
        r["dialect"] = meta["dialect"]
        results.append(r)

        if r["status"] == "PASS":
            group_stats[grp]["passed"] += 1
        else:
            group_stats[grp]["failed"] += 1
            header = f"❌ FAIL [{grp}] {meta['name']}" + (
                f" (preset={meta['preset']})" if meta["preset"] != "—" else ""
            )
            failed_logs.append(f"{header}\n{r['error']}")

    total_ms = round((time.perf_counter() - t_start) * 1000, 1)
    total_cnt = len(results)
    pass_cnt = sum(1 for r in results if r["status"] == "PASS")
    fail_cnt = total_cnt - pass_cnt

    summary_lines = [
        "=" * 74,
        f"📊 СВОДНЫЙ ОТЧЁТ ТЕСТОВ: Прошло {pass_cnt} из {total_cnt} (✅ PASS: {pass_cnt} | ❌ FAIL: {fail_cnt} | ⏱️ {total_ms} мс)",
        "-" * 74,
    ]
    for grp, st in group_stats.items():
        icon = "✅" if st["failed"] == 0 else "❌"
        summary_lines.append(
            f"  {icon} {grp:<24}: {st['passed']}/{st['total']} PASS"
            + (f" ({st['failed']} FAIL)" if st["failed"] else "")
        )
    summary_lines.append("=" * 74)

    if failed_logs:
        summary_lines.append("\n🔥 ДЕТАЛИ ОШИБОК (ТОЛЬКО УПАВШИЕ ТЕСТЫ):\n")
        summary_lines.append("\n\n" + ("\n" + "-" * 74 + "\n").join(failed_logs))
    else:
        summary_lines.append("\n🎉 Все выбранные тесты прошли без ошибок!")

    return {
        "total": total_cnt,
        "passed": pass_cnt,
        "failed": fail_cnt,
        "duration_ms": total_ms,
        "results": results,
        "summary_report": "\n".join(summary_lines),
    }