# Файл: run_tests.py
# -*- coding: utf-8 -*-
"""
Единый запуск всех юнит-тестов ядра SQLUntangler (параллельно по ядрам CPU).
Запуск из терминала или PyCharm:
    python run_tests.py
    python run_tests.py --seq          # последовательный режим для отладки
    python run_tests.py --workers 4    # явное число процессов
"""

import argparse
from concurrent.futures import ProcessPoolExecutor, as_completed
import contextlib
import io
import os
import sys
import time
from typing import Any, Dict, List, Tuple
import unittest


ROOT_DIR = os.path.dirname(os.path.abspath(__file__))
if ROOT_DIR not in sys.path:
    sys.path.insert(0, ROOT_DIR)

# Модули, которые выгодно делить по отдельным методам для равномерной загрузки ядер
SPLIT_BY_METHOD_MODULES = {"test_sql_formatter_lossless"}


class _TimedResult(unittest.TestResult):
    def __init__(self) -> None:
        super().__init__()
        self._starts: Dict[str, float] = {}
        self.records: List[Dict[str, Any]] = []

    def startTest(self, test: unittest.TestCase) -> None:
        super().startTest(test)
        self._starts[test.id()] = time.perf_counter()

    def _finish(self, test: unittest.TestCase, status: str, trace: str = "") -> None:
        tid = test.id()
        elapsed_ms = (time.perf_counter() - self._starts.pop(tid, time.perf_counter())) * 1000.0
        self.records.append(
            {
                "id": tid,
                "status": status,
                "ms": elapsed_ms,
                "trace": trace,
            }
        )

    def addSuccess(self, test: unittest.TestCase) -> None:
        super().addSuccess(test)
        self._finish(test, "PASS")

    def addFailure(self, test: unittest.TestCase, err: Any) -> None:
        super().addFailure(test, err)
        self._finish(test, "FAIL", self._exc_info_to_string(err, test))

    def addError(self, test: unittest.TestCase, err: Any) -> None:
        super().addError(test, err)
        self._finish(test, "ERROR", self._exc_info_to_string(err, test))

    def addSkip(self, test: unittest.TestCase, reason: str) -> None:
        super().addSkip(test, reason)
        self._finish(test, "SKIP", reason)


def _run_test_unit(unit_label: str, test_ids: List[str]) -> Tuple[str, List[Dict[str, Any]]]:
    """Точка входа воркера (совместима с Windows spawn multiprocessing)."""
    if ROOT_DIR not in sys.path:
        sys.path.insert(0, ROOT_DIR)
    loader = unittest.TestLoader()
    suite = unittest.TestSuite()
    for tid in test_ids:
        suite.addTest(loader.loadTestsFromName(tid))

    res = _TimedResult()
    sink = io.StringIO()
    with contextlib.redirect_stdout(sink):
        suite.run(res)
    return unit_label, res.records


def _iter_test_cases(suite: unittest.TestSuite) -> List[unittest.TestCase]:
    cases: List[unittest.TestCase] = []
    for item in suite:
        if isinstance(item, unittest.TestSuite):
            cases.extend(_iter_test_cases(item))
        else:
            cases.append(item)
    return cases


def _build_units() -> List[Tuple[str, List[str]]]:
    loader = unittest.TestLoader()
    discovered = loader.discover(start_dir=os.path.join(ROOT_DIR, "tests"), pattern="test_*.py", top_level_dir=ROOT_DIR)
    all_cases = _iter_test_cases(discovered)

    by_module: Dict[str, List[str]] = {}
    for tc in all_cases:
        tid = tc.id()
        parts = tid.split(".")
        mod_short = parts[1] if (len(parts) >= 2 and parts[0] == "tests") else parts[0]
        by_module.setdefault(mod_short, []).append(tid)

    units: List[Tuple[str, List[str]]] = []
    for mod_short in sorted(by_module.keys()):
        tids = by_module[mod_short]
        if mod_short in SPLIT_BY_METHOD_MODULES:
            for tid in tids:
                units.append((mod_short, [tid]))
        else:
            units.append((mod_short, tids))
    return units


def main() -> int:
    parser = argparse.ArgumentParser(description="Запуск регрессионных тестов SQLUntangler")
    parser.add_argument("--seq", action="store_true", help="Запустить последовательно в одном процессе")
    parser.add_argument("--workers", type=int, default=0, help="Количество параллельных процессов")
    args = parser.parse_args()

    units = _build_units()
    max_workers = 1 if args.seq else (args.workers if args.workers > 0 else min(os.cpu_count() or 4, 8, max(1, len(units))))
    mode_lbl = "последовательно" if max_workers == 1 else f"параллельно ({max_workers} проц.)"

    print("=" * 74)
    print(f"🧪 ЗАПУСК РЕГРЕССИОННЫХ ЮНИТ-ТЕСТОВ ЯДРА SQLUNTANGLER [{mode_lbl}]")
    print("=" * 74)

    start_ts = time.perf_counter()
    records_by_mod: Dict[str, List[Dict[str, Any]]] = {}

    if max_workers == 1:
        for mod_short, tids in units:
            _, recs = _run_test_unit(mod_short, tids)
            records_by_mod.setdefault(mod_short, []).extend(recs)
    else:
        with ProcessPoolExecutor(max_workers=max_workers) as pool:
            futs = [pool.submit(_run_test_unit, mod_short, tids) for mod_short, tids in units]
            for fut in as_completed(futs):
                mod_short, recs = fut.result()
                records_by_mod.setdefault(mod_short, []).extend(recs)

    elapsed_ms = (time.perf_counter() - start_ts) * 1000.0
    all_records = [r for mod in sorted(records_by_mod) for r in records_by_mod[mod]]
    total = len(all_records)
    failed_recs = [r for r in all_records if r["status"] in ("FAIL", "ERROR")]
    passed = total - len(failed_recs)

    for mod_short in sorted(records_by_mod.keys()):
        m_recs = records_by_mod[mod_short]
        m_fail = sum(1 for r in m_recs if r["status"] in ("FAIL", "ERROR"))
        m_pass = len(m_recs) - m_fail
        m_ms = sum(r["ms"] for r in m_recs)
        icon = "✅" if m_fail == 0 else "❌"
        fail_sfx = f" ({m_fail} FAIL)" if m_fail else ""
        print(f"  {icon} {mod_short:<32} : {m_pass}/{len(m_recs)} PASS{fail_sfx}  [{m_ms:6.0f} мс CPU]")

    print("-" * 74)
    print(f"📊 ИТОГ: Прошло {passed} из {total} (✅ PASS: {passed} | ❌ FAIL: {len(failed_recs)} | ⏱️ {elapsed_ms:.0f} мс)")
    print("=" * 74)

    slowest = sorted(all_records, key=lambda r: r["ms"], reverse=True)[:10]
    if slowest:
        print("\n🐢 ТОП-10 САМЫХ ДОЛГИХ ТЕСТОВ:")
        for idx, rec in enumerate(slowest, start=1):
            print(f"{idx:2d}. {rec['ms']:6.1f} мс | {rec['id']}")

    if failed_recs:
        print("\n🔥 ДЕТАЛИ ОШИБОК:")
        for rec in failed_recs:
            print("-" * 74)
            print(f"❌ {rec['status']} {rec['id']}\n{rec['trace']}")

    return 0 if not failed_recs else 1


if __name__ == "__main__":
    sys.exit(main())