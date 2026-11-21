# Файл: run_tests_ui.py
# -*- coding: utf-8 -*-
"""
Автономный веб-пульт для запуска и отладки тестов (Test Runner UI).
- Безопасная горячая перезагрузка модулей engine.* и tests.* с диска без перезапуска процесса (_hot_reload_project_modules).
- Дерево навигации и быстрого запуска слева (Все / Форматер целиком или по БД / Core целиком или по модулям).
- Прогресс-бар выполнения батчами в реальном времени.
- В деталях каждого теста: 1-я колонка слева — 🐍 Код Python-проверки, у каждого блока своя кнопка «📋 Копировать».
- Светлая (по умолчанию) и Тёмная темы.
Запуск:
    python run_tests_ui.py
"""

import importlib
import json
import os
import socket
import sys
import threading
import traceback
import webbrowser
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any, Dict

ROOT_DIR = os.path.dirname(os.path.abspath(__file__))
if ROOT_DIR not in sys.path:
    sys.path.insert(0, ROOT_DIR)

_RELOAD_LOCK = threading.Lock()


def _hot_reload_project_modules() -> Any:
    """
    Потокобезопасно сбрасывает кэш модулей engine.* и tests.* из sys.modules
    и заново импортирует tests.test_runner_core с диска.
    """
    with _RELOAD_LOCK:
        importlib.invalidate_caches()
        stale_modules = [
            mod_name
            for mod_name in list(sys.modules.keys())
            if mod_name == "engine"
               or mod_name.startswith("engine.")
               or mod_name == "tests"
               or mod_name.startswith("tests.")
               or mod_name == "server"
        ]
        for mod_name in stale_modules:
            sys.modules.pop(mod_name, None)

        return importlib.import_module("tests.test_runner_core")


HTML_PAGE = r"""<!DOCTYPE html>
<html lang="ru">
<head>
<meta charset="UTF-8">
<title>🧪 SQLUntangler — Test Runner UI</title>
<style>
  /* Светлая тема (по умолчанию) */
  :root {
    --bg: #f8fafc;
    --panel: #ffffff;
    --panel-alt: #f1f5f9;
    --border: #cbd5e1;
    --row-border: #e2e8f0;
    --row-hover: rgba(2, 132, 199, 0.06);
    --table-hdr: #f1f5f9;
    --text: #0f172a;
    --muted: #64748b;
    --accent: #0284c7;
    --accent-soft: rgba(2, 132, 199, 0.12);
    --pass: #16a34a;
    --fail: #dc2626;
    --code-bg: #f8fafc;
    --code-hdr: #f1f5f9;
    --code-text: #1e293b;
    --details-bg: #f1f5f9;
    --pill-bg: #f8fafc;
    --st-idle-bg: #e2e8f0;
    --st-idle-txt: #475569;
    --st-run-bg: #fef08a;
    --st-run-txt: #854d0e;
    --st-pass-bg: #dcfce7;
    --st-pass-txt: #15803d;
    --st-pass-brd: #86efac;
    --st-fail-bg: #fee2e2;
    --st-fail-txt: #b91c1c;
    --st-fail-brd: #fca5a5;
    --err-text: #b91c1c;
  }

  /* Тёмная тема */
  [data-theme="dark"] {
    --bg: #0f172a;
    --panel: #1e293b;
    --panel-alt: #273549;
    --border: #334155;
    --row-border: #263348;
    --row-hover: rgba(56, 189, 248, 0.06);
    --table-hdr: #162032;
    --text: #f1f5f9;
    --muted: #94a3b8;
    --accent: #38bdf8;
    --accent-soft: rgba(56, 189, 248, 0.16);
    --pass: #22c55e;
    --fail: #ef4444;
    --code-bg: #090d16;
    --code-hdr: #1e293b;
    --code-text: #e2e8f0;
    --details-bg: #0b1120;
    --pill-bg: #0f172a;
    --st-idle-bg: #334155;
    --st-idle-txt: #cbd5e1;
    --st-run-bg: #854d0e;
    --st-run-txt: #fef08a;
    --st-pass-bg: rgba(34, 197, 94, 0.18);
    --st-pass-txt: #4ade80;
    --st-pass-brd: rgba(34, 197, 94, 0.35);
    --st-fail-bg: rgba(239, 68, 68, 0.2);
    --st-fail-txt: #f87171;
    --st-fail-brd: rgba(239, 68, 68, 0.4);
    --err-text: #fca5a5;
  }

  * { box-sizing: border-box; }
  body {
    margin: 0;
    padding: 14px 20px;
    font-family: -apple-system, BlinkMacSystemFont, "Segoe UI", Roboto, sans-serif;
    background: var(--bg);
    color: var(--text);
    font-size: 13px;
  }
  .top-header {
    display: flex;
    justify-content: space-between;
    align-items: center;
    gap: 14px;
    margin-bottom: 10px;
    flex-wrap: wrap;
  }
  .title-wrap h1 {
    margin: 0;
    font-size: 18px;
    display: flex;
    align-items: center;
    gap: 8px;
  }
  .kpi-bar {
    display: flex;
    gap: 8px;
    flex-wrap: wrap;
    align-items: center;
  }
  .kpi-card {
    background: var(--panel);
    border: 1px solid var(--border);
    border-radius: 6px;
    padding: 5px 11px;
    font-weight: 600;
    display: flex;
    align-items: center;
    gap: 5px;
  }
  .kpi-pass { color: var(--pass); }
  .kpi-fail { color: var(--fail); }
  .kpi-time { color: var(--accent); }

  .progress-wrap {
    display: none;
    background: var(--panel);
    border: 1px solid var(--accent);
    border-radius: 7px;
    padding: 7px 12px;
    margin-bottom: 10px;
    align-items: center;
    gap: 12px;
  }
  .progress-wrap.active {
    display: flex;
  }
  .progress-track {
    flex: 1;
    height: 8px;
    background: var(--panel-alt);
    border-radius: 4px;
    overflow: hidden;
  }
  .progress-fill {
    height: 100%;
    background: var(--accent);
    width: 0%;
    transition: width 0.15s ease;
  }
  .progress-label {
    font-weight: 600;
    font-size: 12px;
    color: var(--accent);
    min-width: 220px;
  }

  .workspace {
    display: grid;
    grid-template-columns: 270px 1fr;
    gap: 12px;
    align-items: start;
  }

  .sidebar-tree {
    background: var(--panel);
    border: 1px solid var(--border);
    border-radius: 8px;
    padding: 10px;
    max-height: calc(100vh - 95px);
    overflow-y: auto;
    position: sticky;
    top: 10px;
  }
  .sidebar-hdr {
    font-weight: 700;
    font-size: 12px;
    color: var(--muted);
    text-transform: uppercase;
    letter-spacing: 0.4px;
    margin-bottom: 8px;
    display: flex;
    justify-content: space-between;
    align-items: center;
  }
  .tree-node {
    display: flex;
    align-items: center;
    justify-content: space-between;
    padding: 5px 7px;
    border-radius: 5px;
    cursor: pointer;
    user-select: none;
    margin-bottom: 2px;
    gap: 6px;
  }
  .tree-node:hover {
    background: var(--row-hover);
  }
  .tree-node.active {
    background: var(--accent-soft);
    font-weight: 600;
    color: var(--accent);
  }
  .tree-node.child-node {
    padding-left: 22px;
    font-size: 12px;
  }
  .tree-label {
    flex: 1;
    overflow: hidden;
    text-overflow: ellipsis;
    white-space: nowrap;
  }
  .tree-meta {
    display: flex;
    align-items: center;
    gap: 4px;
  }
  .tree-cnt {
    font-size: 11px;
    color: var(--muted);
    font-family: monospace;
  }
  .tree-run-btn {
    padding: 2px 6px;
    font-size: 11px;
    border-radius: 4px;
    line-height: 1.1;
  }

  .main-pane {
    display: flex;
    flex-direction: column;
    min-width: 0;
  }

  .toolbar {
    background: var(--panel);
    border: 1px solid var(--border);
    border-radius: 8px;
    padding: 9px 12px;
    margin-bottom: 10px;
    display: flex;
    justify-content: space-between;
    flex-wrap: wrap;
    gap: 8px;
    align-items: center;
  }
  .btn-row, .filter-row {
    display: flex;
    gap: 8px;
    flex-wrap: wrap;
    align-items: center;
  }
  button {
    background: var(--panel-alt);
    color: var(--text);
    border: 1px solid var(--border);
    border-radius: 5px;
    padding: 5px 10px;
    font-size: 12px;
    cursor: pointer;
    font-weight: 500;
    transition: all 0.12s;
  }
  button:hover:not(:disabled) {
    border-color: var(--accent);
  }
  button:disabled {
    opacity: 0.5;
    cursor: not-allowed;
  }
  .btn-primary {
    background: #0284c7;
    border-color: #0369a1;
    color: #fff;
    font-weight: 600;
  }
  .btn-primary:hover:not(:disabled) {
    background: #0369a1;
  }
  .btn-danger {
    background: #dc2626;
    border-color: #b91c1c;
    color: #fff;
    font-weight: 600;
  }
  select, input[type="text"] {
    background: var(--panel);
    color: var(--text);
    border: 1px solid var(--border);
    border-radius: 5px;
    padding: 5px 9px;
    font-size: 12px;
  }
  input[type="text"] {
    min-width: 210px;
  }

  .table-container {
    background: var(--panel);
    border: 1px solid var(--border);
    border-radius: 8px;
    max-height: 50vh;
    overflow-y: auto;
    margin-bottom: 12px;
  }
  table {
    width: 100%;
    border-collapse: collapse;
    text-align: left;
  }
  thead th {
    position: sticky;
    top: 0;
    background: var(--table-hdr);
    border-bottom: 1px solid var(--border);
    padding: 8px 10px;
    font-size: 12px;
    color: var(--muted);
    z-index: 2;
  }
  tbody tr.main-row {
    border-bottom: 1px solid var(--row-border);
  }
  tbody tr.main-row:hover {
    background: var(--row-hover);
  }
  td {
    padding: 6px 10px;
    vertical-align: middle;
  }
  .badge {
    display: inline-block;
    padding: 2px 7px;
    border-radius: 4px;
    font-size: 11px;
    font-weight: 600;
  }
  .st-IDLE { background: var(--st-idle-bg); color: var(--st-idle-txt); }
  .st-RUN  { background: var(--st-run-bg);  color: var(--st-run-txt); }
  .st-PASS { background: var(--st-pass-bg); color: var(--st-pass-txt); border: 1px solid var(--st-pass-brd); }
  .st-FAIL { background: var(--st-fail-bg); color: var(--st-fail-txt); border: 1px solid var(--st-fail-brd); }

  .preset-pill {
    background: var(--pill-bg);
    border: 1px solid var(--border);
    padding: 1px 6px;
    border-radius: 4px;
    font-family: monospace;
    font-size: 11px;
    color: var(--text);
  }
  .details-row {
    background: var(--details-bg);
    border-bottom: 2px solid var(--border);
  }
  .details-grid {
    display: grid;
    grid-template-columns: repeat(auto-fit, minmax(280px, 1fr));
    gap: 10px;
    padding: 10px;
  }
  .code-box {
    background: var(--code-bg);
    border: 1px solid var(--border);
    border-radius: 6px;
    display: flex;
    flex-direction: column;
  }
  .code-box-hdr {
    padding: 4px 10px;
    font-size: 11px;
    font-weight: 600;
    color: var(--muted);
    border-bottom: 1px solid var(--border);
    background: var(--code-hdr);
    display: flex;
    justify-content: space-between;
    align-items: center;
    gap: 6px;
  }
  .copy-mini-btn {
    padding: 2px 7px;
    font-size: 11px;
    border-radius: 4px;
  }
  .code-box pre {
    margin: 0;
    padding: 8px 10px;
    font-family: Consolas, "Courier New", monospace;
    font-size: 12px;
    white-space: pre-wrap;
    word-break: break-word;
    max-height: 250px;
    overflow-y: auto;
    color: var(--code-text);
  }
  .code-box.err-box pre {
    color: var(--err-text);
  }

  .bottom-dock {
    background: var(--panel);
    border: 1px solid var(--border);
    border-radius: 8px;
    padding: 10px 12px;
  }
  .dock-header {
    display: flex;
    justify-content: space-between;
    align-items: center;
    margin-bottom: 8px;
  }
  .dock-header span {
    font-weight: 600;
    color: var(--muted);
  }
  #summaryLog {
    width: 100%;
    height: 185px;
    background: var(--code-bg);
    color: var(--code-text);
    border: 1px solid var(--border);
    border-radius: 6px;
    padding: 10px;
    font-family: Consolas, "Courier New", monospace;
    font-size: 12px;
    resize: vertical;
  }
</style>
</head>
<body>

<div class="top-header">
  <div class="title-wrap">
    <h1>🧪 SQLUntangler — Пульт управления тестами</h1>
  </div>
  <div class="kpi-bar">
    <div class="kpi-card">Всего: <span id="kpiTotal">0</span></div>
    <div class="kpi-card kpi-pass">✅ Прошло: <span id="kpiPass">0</span></div>
    <div class="kpi-card kpi-fail">❌ Упало: <span id="kpiFail">0</span></div>
    <div class="kpi-card kpi-time">⏱️ Время: <span id="kpiTime">0 мс</span></div>
    <button id="themeToggleBtn" onclick="toggleTheme()">🌙 Тёмная</button>
  </div>
</div>

<div class="progress-wrap" id="progressBanner">
  <span class="progress-label" id="progressText">⏳ Выполняется: 0 / 0...</span>
  <div class="progress-track">
    <div class="progress-fill" id="progressBarFill"></div>
  </div>
</div>

<div class="workspace">
  <aside class="sidebar-tree">
    <div class="sidebar-hdr">
      <span>📂 Дерево тестовых блоков</span>
      <button id="btnReloadRegistry" onclick="reloadTestRegistry(true)" title="Перезагрузить модули engine/ и tests/ с диска" style="padding:2px 7px;">🔃 Обновить</button>
    </div>
    <div id="treeContainer"></div>
  </aside>

  <main class="main-pane">
    <div class="toolbar">
      <div class="btn-row">
        <button class="btn-primary" id="btnRunFiltered" onclick="runAllFiltered()">▶️ Запустить отображаемые</button>
        <button onclick="runSelectedCheckboxes()">☑️ Запустить отмеченные</button>
        <button class="btn-danger" id="btnRunFailed" onclick="runOnlyFailed()" disabled>🔄 Перезапустить упавшие (0)</button>
      </div>

      <div class="filter-row">
        <label>Статус:</label>
        <select id="fltStatus" onchange="renderTable()">
          <option value="ALL">Все статусы</option>
          <option value="FAIL">Только ❌ FAIL</option>
          <option value="PASS">Только ✅ PASS</option>
          <option value="IDLE">Не запускались</option>
        </select>

        <label>Пресет:</label>
        <select id="fltPreset" onchange="renderTable()">
          <option value="ALL">Все пресеты</option>
          <option value="river">river</option>
          <option value="classic_ide">classic_ide</option>
          <option value="dbt_leading">dbt_leading</option>
          <option value="compact">compact</option>
          <option value="—">Без пресета (Core)</option>
        </select>

        <label>Сортировка:</label>
        <select id="fltSort" onchange="onSortSelectChange(this.value)">
          <option value="default:asc">По умолчанию (порядок модулей)</option>
          <option value="duration_ms:desc">⏱️ Время: сначала долгие (убыв.)</option>
          <option value="duration_ms:asc">⏱️ Время: сначала быстрые (возр.)</option>
          <option value="status:asc">🚦 Статус (FAIL ➔ PASS)</option>
          <option value="group:asc">📂 Группа / Диалект (А ➔ Я)</option>
          <option value="group:desc">📂 Группа / Диалект (Я ➔ А)</option>
          <option value="name:asc">🔤 Имя кейса (А ➔ Я)</option>
          <option value="name:desc">🔤 Имя кейса (Я ➔ А)</option>
          <option value="preset:asc">🎛️ Пресет (А ➔ Я)</option>
        </select>

        <input type="text" id="fltSearch" placeholder="🔎 Поиск по имени или SQL..." oninput="renderTable()">
      </div>
    </div>

    <div class="table-container">
      <table>
        <thead>
          <tr>
            <th style="width:32px;"><input type="checkbox" id="chkAll" onchange="toggleSelectAll(this.checked)"></th>
            <th style="width:95px; cursor:pointer; user-select:none;" onclick="toggleSort('status')" title="Сортировать по статусу">
              Статус <span id="sortIcon-status">↕</span>
            </th>
            <th style="width:165px; cursor:pointer; user-select:none;" onclick="toggleSort('group')" title="Сортировать по группе / диалекту">
              Группа / Диалект <span id="sortIcon-group">↕</span>
            </th>
            <th style="cursor:pointer; user-select:none;" onclick="toggleSort('name')" title="Сортировать по имени теста">
              Имя кейса <span id="sortIcon-name">↕</span>
            </th>
            <th style="width:105px; cursor:pointer; user-select:none;" onclick="toggleSort('preset')" title="Сортировать по пресету">
              Пресет <span id="sortIcon-preset">↕</span>
            </th>
            <th style="width:95px; cursor:pointer; user-select:none;" onclick="toggleSort('duration_ms')" title="Сортировать по времени выполнения (1-й клик — самые долгие наверху)">
              Время <span id="sortIcon-duration_ms">↕</span>
            </th>
            <th style="width:170px;">Действия</th>
          </tr>
        </thead>
        <tbody id="testTableBody"></tbody>
      </table>
    </div>

    <div class="bottom-dock">
      <div class="dock-header">
        <span>📋 Консоль ошибок и сводный отчёт</span>
        <div style="display:flex; gap:8px;">
          <button class="btn-primary" onclick="copyReport(this)">📋 Скопировать отчёт</button>
          <button onclick="document.getElementById('summaryLog').value=''">Очистить</button>
        </div>
      </div>
      <textarea id="summaryLog" readonly placeholder="Запустите любой узел в дереве слева или тест в таблице — здесь появится сводный отчёт и дифф только по упавшим проверкам..."></textarea>
    </div>
  </main>
</div>

<script>
let ALL_TESTS = [];
let TEST_STATE = {};
let SELECTED_TREE_FILTER = 'ALL';
let IS_RUNNING = false;
let SORT_FIELD = 'default';
let SORT_DIR = 'asc';

function applyTheme(theme) {
  if (theme === 'dark') {
    document.documentElement.setAttribute('data-theme', 'dark');
    document.getElementById('themeToggleBtn').textContent = '☀️ Светлая';
  } else {
    document.documentElement.removeAttribute('data-theme');
    document.getElementById('themeToggleBtn').textContent = '🌙 Тёмная';
  }
  localStorage.setItem('sqlu_test_ui_theme', theme);
}

function toggleTheme() {
  const cur = document.documentElement.getAttribute('data-theme') === 'dark' ? 'dark' : 'light';
  applyTheme(cur === 'dark' ? 'light' : 'dark');
}

async function reloadTestRegistry(manualClick = false) {
  const btn = document.getElementById('btnReloadRegistry');
  if (manualClick && btn) {
    btn.textContent = '⏳ Чтение...';
    btn.disabled = true;
  }

  try {
    const res = await fetch('/api/tests/list?ts=' + Date.now(), { cache: 'no-store' });
    const data = await res.json();
    if (data.error) {
      document.getElementById('summaryLog').value = '⛔ Ошибка при перезагрузке модулей:\n' + data.error;
      if (manualClick && btn) btn.textContent = '❌ Ошибка';
      return;
    }

    ALL_TESTS = data.tests || [];

    // Полностью сбрасываем статусы всех тестов (включая зелёные PASS и упавшие FAIL) в ожидание (IDLE)
    TEST_STATE = {};
    for (const t of ALL_TESTS) {
      TEST_STATE[t.id] = {
        status: 'IDLE',
        duration_ms: null,
        raw_sql: t.raw_sql || '',
        formatted_sql: '',
        python_code: t.python_code || '',
        error: '',
        expanded: false,
        checked: false
      };
    }

    if (manualClick) {
      const fltSt = document.getElementById('fltStatus');
      if (fltSt && (fltSt.value === 'PASS' || fltSt.value === 'FAIL')) {
        fltSt.value = 'ALL';
      }
      document.getElementById('summaryLog').value = '';
    }

    renderSidebarTree();
    updateKpi(0);
    renderTable();

    if (manualClick && btn) {
      btn.textContent = `✅ (${ALL_TESTS.length})`;
      setTimeout(() => { btn.textContent = '🔃 Обновить'; }, 1200);
    }
  } catch (err) {
    document.getElementById('summaryLog').value =
      '🔌 Не удалось связаться с сервером тестов (проверьте окно терминала python run_tests_ui.py):\n' + String(err);
    if (manualClick && btn) {
      btn.textContent = '🔌 Ошибка';
      setTimeout(() => { btn.textContent = '🔃 Обновить'; }, 1500);
    }
  } finally {
    if (manualClick && btn) {
      btn.disabled = false;
    }
  }
}

function getIdsForTreeKey(treeKey) {
  if (treeKey === 'ALL') return ALL_TESTS.map(t => t.id);
  if (treeKey === 'CAT::formatter') return ALL_TESTS.filter(t => t.category === 'formatter').map(t => t.id);
  if (treeKey === 'CAT::core') return ALL_TESTS.filter(t => t.category === 'core').map(t => t.id);
  if (treeKey.startsWith('GRP::')) {
    const grp = treeKey.slice(5);
    return ALL_TESTS.filter(t => t.group === grp).map(t => t.id);
  }
  return [];
}

function formatTreeStats(ids) {
  let pass = 0, fail = 0;
  for (const id of ids) {
    const st = TEST_STATE[id]?.status;
    if (st === 'PASS') pass++;
    if (st === 'FAIL') fail++;
  }
  if (fail > 0) return `<span style="color:var(--fail);font-weight:700;">${pass}/${ids.length} ❌</span>`;
  if (pass === ids.length && ids.length > 0) return `<span style="color:var(--pass);font-weight:700;">${pass}/${ids.length} ✅</span>`;
  if (pass > 0) return `${pass}/${ids.length}`;
  return `${ids.length}`;
}

function renderSidebarTree() {
  const box = document.getElementById('treeContainer');
  const fmtGroups = [...new Set(ALL_TESTS.filter(t => t.category === 'formatter').map(t => t.group))];
  const coreGroups = [...new Set(ALL_TESTS.filter(t => t.category === 'core').map(t => t.group))];

  const html = [];

  function addNode(treeKey, label, isChild = false) {
    const ids = getIdsForTreeKey(treeKey);
    const activeCls = SELECTED_TREE_FILTER === treeKey ? 'active' : '';
    const childCls = isChild ? 'child-node' : '';
    const safeKey = treeKey.replace(/'/g, "\\'");
    html.push(`
      <div class="tree-node ${activeCls} ${childCls}" onclick="selectTreeFilter('${safeKey}')">
        <span class="tree-label" title="${escapeHtml(label)}">${escapeHtml(label)}</span>
        <span class="tree-meta">
          <span class="tree-cnt">${formatTreeStats(ids)}</span>
          <button class="tree-run-btn" onclick="event.stopPropagation(); runTreeKey('${safeKey}')" title="Запустить всю эту ветку">▶️</button>
        </span>
      </div>
    `);
  }

  addNode('ALL', '🌐 Все тесты проекта', false);

  if (fmtGroups.length > 0) {
    addNode('CAT::formatter', '🎨 Форматер SQL (Все БД)', false);
    for (const g of fmtGroups) {
      const shortLbl = '🗄️ ' + g.replace('Formatter: ', '');
      addNode(`GRP::${g}`, shortLbl, true);
    }
  }

  if (coreGroups.length > 0) {
    addNode('CAT::core', '⚙️ Core (Все модули ядра)', false);
    for (const g of coreGroups) {
      const shortLbl = '📄 ' + g.replace('Core: ', '');
      addNode(`GRP::${g}`, shortLbl, true);
    }
  }

  box.innerHTML = html.join('');
}

function selectTreeFilter(treeKey) {
  SELECTED_TREE_FILTER = treeKey;
  renderSidebarTree();
  renderTable();
}

function runTreeKey(treeKey) {
  SELECTED_TREE_FILTER = treeKey;
  renderSidebarTree();
  renderTable();
  const ids = getIdsForTreeKey(treeKey);
  executeTestIds(ids);
}

function onSortSelectChange(val) {
  const parts = String(val || 'default:asc').split(':');
  SORT_FIELD = parts[0] || 'default';
  SORT_DIR = parts[1] || 'asc';
  updateSortHeaderIcons();
  renderTable();
}

function toggleSort(field) {
  if (SORT_FIELD === field) {
    SORT_DIR = SORT_DIR === 'desc' ? 'asc' : 'desc';
  } else {
    SORT_FIELD = field;
    SORT_DIR = field === 'duration_ms' ? 'desc' : 'asc';
  }
  const sel = document.getElementById('fltSort');
  if (sel) {
    const candidate = `${SORT_FIELD}:${SORT_DIR}`;
    if ([...sel.options].some(o => o.value === candidate)) {
      sel.value = candidate;
    }
  }
  updateSortHeaderIcons();
  renderTable();
}

function updateSortHeaderIcons() {
  const fields = ['status', 'group', 'name', 'preset', 'duration_ms'];
  for (const f of fields) {
    const el = document.getElementById(`sortIcon-${f}`);
    if (!el) continue;
    if (SORT_FIELD === f) {
      el.textContent = SORT_DIR === 'desc' ? '↓' : '↑';
      el.style.color = 'var(--accent)';
    } else {
      el.textContent = '↕';
      el.style.color = 'var(--muted)';
    }
  }
}

function getFilteredTests() {
  const st = document.getElementById('fltStatus').value;
  const pr = document.getElementById('fltPreset').value;
  const q = document.getElementById('fltSearch').value.trim().toLowerCase();

  const filtered = ALL_TESTS.filter(t => {
    if (SELECTED_TREE_FILTER === 'CAT::formatter' && t.category !== 'formatter') return false;
    if (SELECTED_TREE_FILTER === 'CAT::core' && t.category !== 'core') return false;
    if (SELECTED_TREE_FILTER.startsWith('GRP::') && t.group !== SELECTED_TREE_FILTER.slice(5)) return false;

    const s = TEST_STATE[t.id] || {status: 'IDLE'};
    if (st !== 'ALL' && s.status !== st) return false;
    if (pr !== 'ALL' && t.preset !== pr) return false;
    if (q) {
      const hay = `${t.group} ${t.name} ${t.preset} ${t.raw_sql || ''} ${t.python_code || ''}`.toLowerCase();
      if (!hay.includes(q)) return false;
    }
    return true;
  });

  if (SORT_FIELD === 'default') {
    return filtered;
  }

  const statusRank = { FAIL: 0, RUN: 1, PASS: 2, IDLE: 3 };
  const dirMult = SORT_DIR === 'desc' ? -1 : 1;

  return [...filtered].sort((a, b) => {
    const sa = TEST_STATE[a.id] || { status: 'IDLE', duration_ms: null };
    const sb = TEST_STATE[b.id] || { status: 'IDLE', duration_ms: null };

    if (SORT_FIELD === 'duration_ms') {
      const da = sa.duration_ms;
      const db = sb.duration_ms;
      if (da === null && db === null) return 0;
      if (da === null) return 1;
      if (db === null) return -1;
      if (da !== db) return (da - db) * dirMult;
      return a.name.localeCompare(b.name);
    }

    if (SORT_FIELD === 'status') {
      const ra = statusRank[sa.status] ?? 9;
      const rb = statusRank[sb.status] ?? 9;
      if (ra !== rb) return (ra - rb) * dirMult;
      return (sb.duration_ms || 0) - (sa.duration_ms || 0);
    }

    const va = String(a[SORT_FIELD] || '').toLowerCase();
    const vb = String(b[SORT_FIELD] || '').toLowerCase();
    const cmp = va.localeCompare(vb);
    return cmp !== 0 ? cmp * dirMult : a.name.localeCompare(b.name);
  });
}

function escapeHtml(str) {
  return String(str || '')
    .replace(/&/g, '&amp;')
    .replace(/</g, '&lt;')
    .replace(/>/g, '&gt;');
}

async function copyBoxPre(btn) {
  const box = btn.closest('.code-box');
  const pre = box ? box.querySelector('pre') : null;
  if (!pre) return;
  await navigator.clipboard.writeText(pre.textContent || '');
  const old = btn.textContent;
  btn.textContent = '✅ Скопировано';
  setTimeout(() => { btn.textContent = old; }, 1300);
}

function renderTable() {
  const tbody = document.getElementById('testTableBody');
  const filtered = getFilteredTests();
  document.getElementById('btnRunFiltered').textContent = `▶️ Запустить отображаемые (${filtered.length})`;

  const rowsHtml = [];
  for (const t of filtered) {
    const st = TEST_STATE[t.id];
    const badgeLabel = st.status === 'IDLE' ? '⚪ Ожидание'
                     : st.status === 'RUN'  ? '⏳ В работе...'
                     : st.status === 'PASS' ? '✅ PASS'
                     : '❌ FAIL';
    const timeStr = st.duration_ms !== null ? `${st.duration_ms} мс` : '—';
    const safeId = t.id.replace(/'/g, "\\'");

    rowsHtml.push(`
      <tr class="main-row">
        <td><input type="checkbox" ${st.checked ? 'checked' : ''} onchange="toggleRowCheck('${safeId}', this.checked)"></td>
        <td><span class="badge st-${st.status}">${badgeLabel}</span></td>
        <td>${escapeHtml(t.group)}</td>
        <td style="font-weight:500;">${escapeHtml(t.name)}</td>
        <td><span class="preset-pill">${escapeHtml(t.preset)}</span></td>
        <td style="color:var(--muted);">${timeStr}</td>
        <td>
          <button onclick="executeTestIds(['${safeId}'])" title="Запустить только этот тест">▶️ Старт</button>
          <button onclick="toggleExpand('${safeId}')">${st.expanded ? '🔼 Скрыть' : '🔍 Детали'}</button>
        </td>
      </tr>
    `);

    if (st.expanded) {
      const isFormatter = t.kind === 'formatter_case';
      rowsHtml.push(`
        <tr class="details-row">
          <td colspan="7">
            <div class="details-grid">
              <div class="code-box">
                <div class="code-box-hdr">
                  <span>🐍 Код Python-проверки</span>
                  <button class="copy-mini-btn" onclick="copyBoxPre(this)">📋 Копировать</button>
                </div>
                <pre>${escapeHtml(st.python_code || '# Код проверки недоступен')}</pre>
              </div>
              ${isFormatter ? `
              <div class="code-box">
                <div class="code-box-hdr">
                  <span>📥 Исходный SQL (raw_sql)</span>
                  <button class="copy-mini-btn" onclick="copyBoxPre(this)">📋 Копировать</button>
                </div>
                <pre>${escapeHtml(st.raw_sql)}</pre>
              </div>
              <div class="code-box">
                <div class="code-box-hdr">
                  <span>✨ Отформатированный SQL (formatted_sql)</span>
                  <button class="copy-mini-btn" onclick="copyBoxPre(this)">📋 Копировать</button>
                </div>
                <pre>${escapeHtml(st.formatted_sql || '(нажмите ▶️ Старт, чтобы увидеть отформатированный SQL)')}</pre>
              </div>
              ` : `
              <div class="code-box">
                <div class="code-box-hdr">
                  <span>📤 Результат выполнения (Unittest)</span>
                  <button class="copy-mini-btn" onclick="copyBoxPre(this)">📋 Копировать</button>
                </div>
                <pre>${escapeHtml(st.formatted_sql || '(нажмите ▶️ Старт для запуска теста)')}</pre>
              </div>
              `}
              ${st.error ? `
              <div class="code-box err-box">
                <div class="code-box-hdr" style="color:var(--fail);">
                  <span>❌ Диагностика ошибки / Diff</span>
                  <button class="copy-mini-btn" onclick="copyBoxPre(this)">📋 Копировать</button>
                </div>
                <pre>${escapeHtml(st.error)}</pre>
              </div>` : ''}
            </div>
          </td>
        </tr>
      `);
    }
  }

  tbody.innerHTML = rowsHtml.join('');
}

function toggleRowCheck(id, val) {
  if (TEST_STATE[id]) TEST_STATE[id].checked = val;
}

function toggleSelectAll(val) {
  for (const t of getFilteredTests()) {
    if (TEST_STATE[t.id]) TEST_STATE[t.id].checked = val;
  }
  renderTable();
}

function toggleExpand(id) {
  if (TEST_STATE[id]) {
    TEST_STATE[id].expanded = !TEST_STATE[id].expanded;
    renderTable();
  }
}

function buildClientSummaryReport(executedIds, totalMs) {
  const groupStats = {};
  const failedLogs = [];
  let passCnt = 0, failCnt = 0;

  const metaById = {};
  for (const t of ALL_TESTS) metaById[t.id] = t;

  for (const id of executedIds) {
    const meta = metaById[id];
    const st = TEST_STATE[id];
    if (!meta || !st) continue;
    const grp = meta.group;
    if (!groupStats[grp]) groupStats[grp] = {total: 0, passed: 0, failed: 0};
    groupStats[grp].total++;

    if (st.status === 'PASS') {
      groupStats[grp].passed++;
      passCnt++;
    } else if (st.status === 'FAIL') {
      groupStats[grp].failed++;
      failCnt++;
      const hdr = `❌ FAIL [${grp}] ${meta.name}` + (meta.preset !== '—' ? ` (preset=${meta.preset})` : '');
      failedLogs.push(`${hdr}\n${st.error}`);
    }
  }

  const totalCnt = passCnt + failCnt;
  const lines = [
    '='.repeat(74),
    `📊 СВОДНЫЙ ОТЧЁТ ТЕСТОВ: Прошло ${passCnt} из ${totalCnt} (✅ PASS: ${passCnt} | ❌ FAIL: ${failCnt} | ⏱️ ${totalMs} мс)`,
    '-'.repeat(74)
  ];
  for (const [grp, gs] of Object.entries(groupStats)) {
    const icon = gs.failed === 0 ? '✅' : '❌';
    const failSfx = gs.failed ? ` (${gs.failed} FAIL)` : '';
    lines.push(`  ${icon} ${grp.padEnd(24, ' ')}: ${gs.passed}/${gs.total} PASS${failSfx}`);
  }
  lines.push('='.repeat(74));

  const timedList = executedIds
    .map(id => ({ meta: metaById[id], st: TEST_STATE[id] }))
    .filter(x => x.meta && x.st && typeof x.st.duration_ms === 'number')
    .sort((a, b) => b.st.duration_ms - a.st.duration_ms)
    .slice(0, 10);

  if (timedList.length > 0) {
    lines.push('\n🐢 ТОП-10 САМЫХ ДОЛГИХ ТЕСТОВ:');
    timedList.forEach((item, idx) => {
      const msStr = `${item.st.duration_ms} мс`.padStart(9, ' ');
      lines.push(`  ${String(idx + 1).padStart(2, ' ')}. ${msStr} | [${item.meta.group}] ${item.meta.name}`);
    });
  }

  if (failedLogs.length > 0) {
    lines.push('\n🔥 ДЕТАЛИ ОШИБОК (ТОЛЬКО УПАВШИЕ ТЕСТЫ):\n');
    lines.push(failedLogs.join('\n' + '-'.repeat(74) + '\n'));
  } else {
    lines.push('\n🎉 Все выбранные тесты прошли без ошибок!');
  }
  return lines.join('\n');
}

async function executeTestIds(ids) {
  if (!ids || ids.length === 0 || IS_RUNNING) return;
  IS_RUNNING = true;

  for (const id of ids) {
    if (TEST_STATE[id]) TEST_STATE[id].status = 'RUN';
  }
  renderTable();

  const banner = document.getElementById('progressBanner');
  const pText = document.getElementById('progressText');
  const pFill = document.getElementById('progressBarFill');
  banner.classList.add('active');

  const BATCH_SIZE = ids.length <= 24 ? ids.length : 80;
  let done = 0;
  let totalElapsedMs = 0;

  try {
    for (let i = 0; i < ids.length; i += BATCH_SIZE) {
      const chunk = ids.slice(i, i + BATCH_SIZE);
      pText.textContent = `⏳ Выполняется: ${done} из ${ids.length}...`;
      pFill.style.width = `${Math.round((done / ids.length) * 100)}%`;

      const res = await fetch('/api/tests/run', {
        method: 'POST',
        headers: {'Content-Type': 'application/json'},
        body: JSON.stringify({test_ids: chunk, reload_first: i === 0})
      });
      const data = await res.json();
      if (data.error) {
        document.getElementById('summaryLog').value = '⛔ Ошибка при выполнении тестов:\n' + data.error;
        break;
      }

      totalElapsedMs += (data.duration_ms || 0);

      for (const r of (data.results || [])) {
        if (TEST_STATE[r.id]) {
          TEST_STATE[r.id].status = r.status;
          TEST_STATE[r.id].duration_ms = r.duration_ms;
          if (r.raw_sql) TEST_STATE[r.id].raw_sql = r.raw_sql;
          TEST_STATE[r.id].formatted_sql = r.formatted_sql || '';
          if (r.python_code) TEST_STATE[r.id].python_code = r.python_code;
          TEST_STATE[r.id].error = r.error || '';
          if (r.status === 'FAIL') {
            TEST_STATE[r.id].expanded = true;
          }
        }
      }

      done += chunk.length;
      pText.textContent = `⏳ Выполняется: ${done} из ${ids.length}...`;
      pFill.style.width = `${Math.round((done / ids.length) * 100)}%`;
      updateKpi(Math.round(totalElapsedMs));
      renderSidebarTree();
      renderTable();
    }

    document.getElementById('summaryLog').value = buildClientSummaryReport(ids, Math.round(totalElapsedMs));
  } catch (err) {
    document.getElementById('summaryLog').value =
      '🔌 Ошибка связи с сервером тестов при выполнении батча:\n' + String(err);
  } finally {
    IS_RUNNING = false;
    setTimeout(() => { banner.classList.remove('active'); }, 400);
  }
}

function runAllFiltered() {
  const ids = getFilteredTests().map(t => t.id);
  executeTestIds(ids);
}

function runSelectedCheckboxes() {
  const ids = ALL_TESTS.filter(t => TEST_STATE[t.id] && TEST_STATE[t.id].checked).map(t => t.id);
  if (ids.length === 0) {
    alert('Отметьте галочками хотя бы один тест в таблице!');
    return;
  }
  executeTestIds(ids);
}

function runOnlyFailed() {
  const ids = ALL_TESTS.filter(t => TEST_STATE[t.id] && TEST_STATE[t.id].status === 'FAIL').map(t => t.id);
  executeTestIds(ids);
}

function updateKpi(lastDurationMs) {
  let pass = 0, fail = 0;
  for (const t of ALL_TESTS) {
    const st = TEST_STATE[t.id]?.status;
    if (st === 'PASS') pass++;
    if (st === 'FAIL') fail++;
  }
  document.getElementById('kpiTotal').textContent = ALL_TESTS.length;
  document.getElementById('kpiPass').textContent = pass;
  document.getElementById('kpiFail').textContent = fail;
  if (lastDurationMs !== undefined) {
    document.getElementById('kpiTime').textContent = `${lastDurationMs} мс`;
  }

  const btnFail = document.getElementById('btnRunFailed');
  btnFail.textContent = `🔄 Перезапустить упавшие (${fail})`;
  btnFail.disabled = fail === 0;
}

async function copyReport(btn) {
  const el = document.getElementById('summaryLog');
  if (!el.value.trim()) return;
  await navigator.clipboard.writeText(el.value);
  const oldText = btn.textContent;
  btn.textContent = '✅ Скопировано!';
  setTimeout(() => { btn.textContent = oldText; }, 1500);
}

window.addEventListener('DOMContentLoaded', () => {
  const savedTheme = localStorage.getItem('sqlu_test_ui_theme') || 'light';
  applyTheme(savedTheme);
  reloadTestRegistry();
});
</script>
</body>
</html>
"""


class TestRunnerHandler(BaseHTTPRequestHandler):
    def log_message(self, format: str, *args: Any) -> None:
        pass

    def _send_json(self, payload: Dict[str, Any], status: int = 200) -> None:
        raw = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Cache-Control", "no-store")
        self.send_header("Content-Length", str(len(raw)))
        self.end_headers()
        self.wfile.write(raw)

    def do_GET(self) -> None:
        if self.path == "/" or self.path.startswith("/index"):
            raw = HTML_PAGE.encode("utf-8")
            self.send_response(200)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.send_header("Content-Length", str(len(raw)))
            self.end_headers()
            self.wfile.write(raw)
            return

        if self.path.startswith("/api/tests/list"):
            try:
                rc = _hot_reload_project_modules()
                tests = rc.discover_all_tests()
                self._send_json({"tests": tests})
            except Exception:
                self._send_json({"tests": [], "error": traceback.format_exc()})
            return

        self.send_error(404, "Not Found")

    def do_POST(self) -> None:
        if self.path.startswith("/api/tests/run"):
            length = int(self.headers.get("Content-Length", "0"))
            body_bytes = self.rfile.read(length) if length > 0 else b"{}"
            try:
                req_data = json.loads(body_bytes.decode("utf-8"))
            except Exception:
                req_data = {}
            try:
                if req_data.get("reload_first", True):
                    rc = _hot_reload_project_modules()
                else:
                    rc = importlib.import_module("tests.test_runner_core")
                test_ids = req_data.get("test_ids")
                report = rc.run_selected_tests(test_ids=test_ids)
                self._send_json(report)
            except Exception:
                self._send_json({"results": [], "duration_ms": 0, "error": traceback.format_exc()})
            return

        self.send_error(404, "Not Found")


def _find_free_port(start_port: int = 5055) -> int:
    for port in range(start_port, start_port + 50):
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
            if s.connect_ex(("127.0.0.1", port)) != 0:
                return port
    return start_port


if __name__ == "__main__":
    port = _find_free_port(5055)
    url = f"http://127.0.0.1:{port}"
    server = ThreadingHTTPServer(("127.0.0.1", port), TestRunnerHandler)
    print("=" * 68)
    print(f"🧪 Пульт управления тестами SQLUntangler запущен: {url}")
    print("   (Работает автономно от server.py. Для остановки нажмите Ctrl+C)")
    print("=" * 68)
    try:
        webbrowser.open(url)
    except Exception:
        pass
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print("\n⏹️ Пульт тестов остановлен.")
        server.server_close()