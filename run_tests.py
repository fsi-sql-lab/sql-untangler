# Файл: run_tests.py
# -*- coding: utf-8 -*-
"""
Единый запуск всех юнит-тестов ядра SQLUntangler.
Запуск из терминала или PyCharm: python run_tests.py
"""

import sys
import time
import unittest


def main() -> int:
    print("=" * 72)
    print("🧪 ЗАПУСК РЕГРЕССИОННЫХ ЮНИТ-ТЕСТОВ ЯДРА SQLUNTANGLER")
    print("=" * 72)

    start_ts = time.perf_counter()
    loader = unittest.TestLoader()
    suite = loader.discover(start_dir="tests", pattern="test_*.py")

    runner = unittest.TextTestRunner(verbosity=2)
    result = runner.run(suite)
    elapsed = (time.perf_counter() - start_ts) * 1000.0

    print("-" * 72)
    total = result.testsRun
    failed = len(result.failures) + len(result.errors)
    passed = total - failed
    print(f"⏱️ Время выполнения: {elapsed:.0f} мс | Всего проверок: {total} | ✅ PASS: {passed} | ❌ FAIL: {failed}")
    print("=" * 72)
    return 0 if result.wasSuccessful() else 1


if __name__ == "__main__":
    sys.exit(main())