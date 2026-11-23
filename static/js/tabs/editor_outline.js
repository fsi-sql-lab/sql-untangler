// Файл: static/js/tabs/editor_outline.js
// Панель «🧭 Содержание», массовые операции с блоками и «📐 Структура скрипта» (EditorTab):
// - Быстрый выбор категорий блоков чипсами (Все / DDL / INSERT / Запросы) и Shift+Клик по чекбоксам.
// - Массовое копирование в буфер, перенос в начало/конец, групповой Drag & Drop и пакетное удаление.
// - Умная организация структуры скрипта («📐 Структура ▾» / Pretty Script) с топологической сортировкой CTAS по DAG.

Object.assign(window.EditorTab, {
  hideFloatingDeleteBtn() {
    const btn = document.getElementById("floating-del-stmt-btn");
    if (btn) btn.style.display = "none";
  },

  clearOutlineSelection() {
    this.activeOutlineIdx = null;
    this.hideFloatingDeleteBtn();
    document.querySelectorAll(".outline-item.active").forEach((el) => el.classList.remove("active"));
  },

  async copyOutlineError(e, idx) {
    if (e) e.stopPropagation();
    const outline = (App.state && App.state.script_outline) ? App.state.script_outline : [];
    const exec = (App.state && App.state.execution) ? App.state.execution : {};
    const item = outline.find((x) => x.idx === idx);
    if (!item) return;

    const exInfo = item.table_name ? exec[item.table_name] : null;
    const parts = [];
    if (item.kind === "error" && item.subtitle) {
      parts.push(item.subtitle);
    }
    if (exInfo && exInfo.error) {
      parts.push(exInfo.error);
    }
    if (item.duplicate_create_count > 1) {
      parts.push(`Дубль CREATE для объекта '${item.table_name}' (${item.duplicate_create_count} раза)`);
    }
    const errText = parts.join("\n").trim() || item.subtitle || item.title;

    await this._writeClipboardText(errText);
    App.showToast("📋 Текст ошибки скопирован в буфер обмена!");
  },

  _ensureOutlineHeaderControls() {
    const panel = document.getElementById("outline-sidebar-panel");
    const listEl = document.getElementById("workspace-outline-list");
    if (!panel || !listEl) return;

    const headRow = panel.querySelector(".card-head-row");
    if (headRow && !document.getElementById("pretty-script-wrap")) {
      const rightGroup = document.createElement("div");
      rightGroup.style.display = "flex";
      rightGroup.style.alignItems = "center";
      rightGroup.style.gap = "6px";

      const badge = document.getElementById("outline-count-badge");
      if (badge) rightGroup.appendChild(badge);

      const prettyWrap = document.createElement("div");
      prettyWrap.id = "pretty-script-wrap";
      prettyWrap.className = "pretty-script-wrap";
      prettyWrap.innerHTML = `
        <button type="button" id="btn-pretty-script-menu" class="ed-mut-btn"
                style="padding:3px 9px; font-size:11.5px; font-weight:700; border-color:var(--accent); color:var(--accent);"
                onclick="EditorTab.togglePrettyScriptPopover(event)"
                title="Упорядочить структуру скрипта (порядок CREATE TABLE, INSERT и хронология CTAS)">
          📐 Структура ▾
        </button>
        <div id="pretty-script-popover" class="pretty-script-popover" onclick="event.stopPropagation()"></div>
      `;
      rightGroup.appendChild(prettyWrap);
      headRow.appendChild(rightGroup);
    }

    if (!document.getElementById("outline-tools-bar")) {
      const toolsBar = document.createElement("div");
      toolsBar.id = "outline-tools-bar";
      toolsBar.className = "outline-tools-bar";
      toolsBar.style.display = "none";
      panel.insertBefore(toolsBar, listEl);
    }
  },

  togglePrettyScriptPopover(e) {
    if (e) e.stopPropagation();
    if (this.isReadOnly) {
      return App.showToast("🔒 Нажмите «✏️ Редактировать начальное условие», чтобы менять структуру скрипта.");
    }
    const pop = document.getElementById("pretty-script-popover");
    if (!pop) return;
    const isOpening = pop.style.display !== "flex";
    if (isOpening) {
      this._renderPrettyScriptPopover(pop);
      pop.style.display = "flex";
    } else {
      pop.style.display = "none";
    }
  },

  _renderPrettyScriptPopover(pop) {
    const m = this.prettyLayoutMode || "layered";
    pop.innerHTML = `
      <div style="font-weight:800; font-size:12.5px; border-bottom:1px solid var(--border); padding-bottom:6px;">
        📐 Организация структуры скрипта
      </div>

      <label class="pretty-radio-opt">
        <input type="radio" name="pretty-mode-rad" value="layered" ${m === "layered" ? "checked" : ""}
               onchange="EditorTab.setPrettyOption('mode', 'layered')" />
        <div>
          <div style="font-weight:800;">🧱 Слоями (CREATE ➔ все INSERT ➔ Запросы)</div>
          <div class="muted-note" style="font-size:11px;">Сначала все CREATE TABLE, затем все INSERT одним блоком, затем расчёт витрин.</div>
        </div>
      </label>

      <label class="pretty-radio-opt">
        <input type="radio" name="pretty-mode-rad" value="paired" ${m === "paired" ? "checked" : ""}
               onchange="EditorTab.setPrettyOption('mode', 'paired')" />
        <div>
          <div style="font-weight:800;">🔗 Потаблично (CREATE + INSERT парами)</div>
          <div class="muted-note" style="font-size:11px;">После каждого CREATE TABLE сразу идут его INSERT, а ниже — расчёт витрин.</div>
        </div>
      </label>

      <label class="pretty-radio-opt">
        <input type="radio" name="pretty-mode-rad" value="inserts_bottom" ${m === "inserts_bottom" ? "checked" : ""}
               onchange="EditorTab.setPrettyOption('mode', 'inserts_bottom')" />
        <div>
          <div style="font-weight:800;">📦 Все INSERT в самом конце скрипта</div>
          <div class="muted-note" style="font-size:11px;">Сначала CREATE TABLE и запросы витрин, а все тестовые INSERT — в подвале.</div>
        </div>
      </label>

      <label style="display:flex; align-items:center; gap:7px; cursor:pointer; margin-top:2px;">
        <input type="checkbox" ${this.prettyTopoSort ? "checked" : ""}
               onchange="EditorTab.setPrettyOption('topo', this.checked)" />
        <span>Выстроить запросы (CTAS) по хронологии зависимостей</span>
      </label>

      <label style="display:flex; align-items:center; gap:7px; cursor:pointer;">
        <input type="checkbox" ${this.prettySectionHeaders ? "checked" : ""}
               onchange="EditorTab.setPrettyOption('headers', this.checked)" />
        <span>Добавить комментарии-разделители секций</span>
      </label>

      <div style="display:flex; justify-content:flex-end; gap:6px; border-top:1px solid var(--border); padding-top:8px; margin-top:2px;">
        <button onclick="document.getElementById('pretty-script-popover').style.display='none'">Закрыть</button>
        <button class="btn-primary" onclick="EditorTab.applyPrettyScriptOrganization()">✨ Применить порядок</button>
      </div>
    `;
  },

  setPrettyOption(key, val) {
    if (key === "mode") {
      this.prettyLayoutMode = String(val);
      localStorage.setItem("sqlu_pretty_mode", this.prettyLayoutMode);
    } else if (key === "topo") {
      this.prettyTopoSort = Boolean(val);
      localStorage.setItem("sqlu_pretty_topo", this.prettyTopoSort ? "1" : "0");
    } else if (key === "headers") {
      this.prettySectionHeaders = Boolean(val);
      localStorage.setItem("sqlu_pretty_headers", this.prettySectionHeaders ? "1" : "0");
    }
  },

  _getOutlineItemCategory(item) {
    if (!item) return "other";
    if (item.kind === "ddl" || item.kind === "create_table") return "ddl";
    if (item.kind === "insert") return "insert";
    if (item.kind === "mart" || item.kind === "ctas" || item.kind === "query" || item.kind === "view") return "query";
    return "other";
  },

  _extractBlockCleanSql(rawText, item) {
    const chunk = rawText.slice(item.start_char, item.end_char).trim();
    return chunk.replace(/^(?:--\s*===\s*.*?\s*===\s*\r?\n)+/gi, "").trim();
  },

  async applyPrettyScriptOrganization() {
    if (this.isReadOnly) return;
    if (this._syncTimer) {
      await this.syncWithBackend(false);
    }
    const pop = document.getElementById("pretty-script-popover");
    if (pop) pop.style.display = "none";

    const ta = document.getElementById("inp-batch-sql");
    const raw = ta ? ta.value : "";
    const outline = (App.state && App.state.script_outline) ? App.state.script_outline : [];
    if (!outline.length) return;

    const ddlBlocks = [];
    const insertBlocks = [];
    const queryBlocks = [];
    const otherBlocks = [];

    for (const item of outline) {
      const sql = this._extractBlockCleanSql(raw, item);
      if (!sql) continue;
      const entry = { item, sql, table: (item.table_name || "").toLowerCase() };
      const cat = this._getOutlineItemCategory(item);
      if (cat === "ddl") ddlBlocks.push(entry);
      else if (cat === "insert") insertBlocks.push(entry);
      else if (cat === "query") queryBlocks.push(entry);
      else otherBlocks.push(entry);
    }

    let orderedQueries = queryBlocks.slice();
    if (this.prettyTopoSort && orderedQueries.length > 1) {
      const edges = (App.state && App.state.edges) || [];
      const nodes = (App.state && App.state.nodes) || {};
      const depsByTable = new Map();
      orderedQueries.forEach((q) => {
        if (q.table) depsByTable.set(q.table, new Set());
      });

      edges.forEach((e) => {
        const fromOwner = (nodes[e.from] && nodes[e.from].owner_table) || e.from;
        const toOwner = (nodes[e.to] && nodes[e.to].owner_table) || e.to;
        if (fromOwner && toOwner && fromOwner !== toOwner && depsByTable.has(toOwner) && depsByTable.has(fromOwner)) {
          depsByTable.get(toOwner).add(fromOwner);
        }
      });

      const resolved = new Set();
      const sorted = [];
      const remaining = orderedQueries.slice();
      let guard = remaining.length * 2 + 2;

      while (remaining.length > 0 && guard-- > 0) {
        const readyIdx = remaining.findIndex((q) => {
          if (!q.table || !depsByTable.has(q.table)) return true;
          const deps = depsByTable.get(q.table);
          for (const d of deps) {
            if (!resolved.has(d)) return false;
          }
          return true;
        });
        const pick = readyIdx >= 0 ? remaining.splice(readyIdx, 1)[0] : remaining.shift();
        sorted.push(pick);
        if (pick.table) resolved.add(pick.table);
      }
      orderedQueries = sorted;
    }

    const sections = [];
    const addSec = (headerComment, entries) => {
      if (!entries.length) return;
      const body = entries.map((x) => x.sql).join("\n\n");
      if (this.prettySectionHeaders && headerComment) {
        sections.push(`-- === ${headerComment} ===\n${body}`);
      } else {
        sections.push(body);
      }
    };

    if (this.prettyLayoutMode === "paired") {
      const pairedEntries = [];
      const usedInsIdxs = new Set();
      for (const d of ddlBlocks) {
        pairedEntries.push(d);
        insertBlocks.forEach((ins, iIdx) => {
          if (!usedInsIdxs.has(iIdx) && ins.table && ins.table === d.table) {
            pairedEntries.push(ins);
            usedInsIdxs.add(iIdx);
          }
        });
      }
      insertBlocks.forEach((ins, iIdx) => {
        if (!usedInsIdxs.has(iIdx)) pairedEntries.push(ins);
      });
      addSec("1. Входные таблицы и данные (CREATE + INSERT)", pairedEntries);
      addSec("2. Расчёт витрин и запросы (CTAS / SELECT)", orderedQueries);
    } else if (this.prettyLayoutMode === "inserts_bottom") {
      addSec("1. Структура входных таблиц (CREATE TABLE)", ddlBlocks);
      addSec("2. Расчёт витрин и запросы (CTAS / SELECT)", orderedQueries);
      addSec("3. Тестовые данные (INSERT INTO)", insertBlocks);
    } else {
      addSec("1. Структура входных таблиц (CREATE TABLE)", ddlBlocks);
      addSec("2. Тестовые данные (INSERT INTO)", insertBlocks);
      addSec("3. Расчёт витрин и запросы (CTAS / SELECT)", orderedQueries);
    }

    if (otherBlocks.length) {
      addSec("Прочие блоки", otherBlocks);
    }

    const newScript = sections.join("\n\n").trim();
    if (!newScript || newScript === raw.trim()) {
      return App.showToast("✅ Скрипт уже выстроен в выбранном порядке!");
    }

    this.selectedOutlineIdxs.clear();
    this.setCodeText(newScript, true, "📐 Упорядочивание структуры скрипта");
    await this.syncWithBackend(false);
    App.showToast("📐 Структура скрипта успешно упорядочена (Ctrl+Z для отката)!");
  },

  toggleOutlineCategorySelection(category) {
    const outline = (App.state && App.state.script_outline) ? App.state.script_outline : [];
    if (!outline.length) return;

    const matchingIdxs =
      category === "all"
        ? outline.map((x) => x.idx)
        : outline.filter((x) => this._getOutlineItemCategory(x) === category).map((x) => x.idx);

    if (!matchingIdxs.length) return;
    const allAlreadySelected = matchingIdxs.every((idx) => this.selectedOutlineIdxs.has(idx));

    if (allAlreadySelected) {
      matchingIdxs.forEach((idx) => this.selectedOutlineIdxs.delete(idx));
    } else {
      if (category !== "all") {
        this.selectedOutlineIdxs.clear();
      }
      matchingIdxs.forEach((idx) => this.selectedOutlineIdxs.add(idx));
    }
    this.renderOutline();
  },

  onOutlineCheckboxClick(e, idx) {
    e.stopPropagation();
    const outline = (App.state && App.state.script_outline) ? App.state.script_outline : [];
    const isChecked = this.selectedOutlineIdxs.has(idx);
    const nextState = !isChecked;

    if (e.shiftKey && this._lastClickedCheckboxIdx !== null) {
      const minI = Math.min(this._lastClickedCheckboxIdx, idx);
      const maxI = Math.max(this._lastClickedCheckboxIdx, idx);
      outline.forEach((it) => {
        if (it.idx >= minI && it.idx <= maxI) {
          if (nextState) this.selectedOutlineIdxs.add(it.idx);
          else this.selectedOutlineIdxs.delete(it.idx);
        }
      });
    } else {
      if (nextState) this.selectedOutlineIdxs.add(idx);
      else this.selectedOutlineIdxs.delete(idx);
    }

    this._lastClickedCheckboxIdx = idx;
    this.renderOutline();
  },

  async copySelectedOutlineBlocks() {
    if (this._syncTimer) {
      await this.syncWithBackend(false);
    }
    const ta = document.getElementById("inp-batch-sql");
    const raw = ta ? ta.value : "";
    const outline = (App.state && App.state.script_outline) ? App.state.script_outline : [];
    const chosen = outline.filter((x) => this.selectedOutlineIdxs.has(x.idx));
    if (!chosen.length) return;

    const combinedSql = chosen
      .map((item) => raw.slice(item.start_char, item.end_char).trim())
      .filter(Boolean)
      .join("\n\n");

    await this._writeClipboardText(combinedSql);
    App.showToast(`📋 Скопировано блоков в буфер обмена: ${chosen.length} шт.!`);
  },

  async moveSelectedOutlineBlocks(direction) {
    if (this.isReadOnly) return;
    if (this._syncTimer) {
      await this.syncWithBackend(false);
    }
    const ta = document.getElementById("inp-batch-sql");
    const raw = ta ? ta.value : "";
    const outline = (App.state && App.state.script_outline) ? App.state.script_outline : [];
    if (outline.length <= 1 || !this.selectedOutlineIdxs.size) return;

    const selectedItems = outline.filter((x) => this.selectedOutlineIdxs.has(x.idx));
    const unselectedItems = outline.filter((x) => !this.selectedOutlineIdxs.has(x.idx));
    if (!selectedItems.length || !unselectedItems.length) return;

    const newOrder =
      direction === "top"
        ? [...selectedItems, ...unselectedItems]
        : [...unselectedItems, ...selectedItems];

    const newSql = newOrder
      .map((item) => raw.slice(item.start_char, item.end_char).trim())
      .filter(Boolean)
      .join("\n\n");

    const newSelectedSet = new Set();
    if (direction === "top") {
      for (let i = 0; i < selectedItems.length; i++) newSelectedSet.add(i);
    } else {
      for (let i = unselectedItems.length; i < newOrder.length; i++) newSelectedSet.add(i);
    }
    this.selectedOutlineIdxs = newSelectedSet;

    const label = direction === "top" ? "⬆️ Перенос блоков в начало" : "⬇️ Перенос блоков в конец";
    this.setCodeText(newSql, true, label);
    await this.syncWithBackend(false);
    App.showToast(`${label} (${selectedItems.length} шт.) выполнен!`);
  },

  async deleteSelectedOutlineBlocks() {
    if (this.isReadOnly) return;
    if (this._syncTimer) {
      await this.syncWithBackend(false);
    }
    const ta = document.getElementById("inp-batch-sql");
    const raw = ta ? ta.value : "";
    const outline = (App.state && App.state.script_outline) ? App.state.script_outline : [];
    const delCount = this.selectedOutlineIdxs.size;
    if (!delCount) return;

    const keptItems = outline.filter((x) => !this.selectedOutlineIdxs.has(x.idx));
    const newSql = keptItems
      .map((item) => raw.slice(item.start_char, item.end_char).trim())
      .filter(Boolean)
      .join("\n\n");

    this.selectedOutlineIdxs.clear();
    this.clearOutlineSelection();
    this.setCodeText(newSql, true, `🗑️ Удаление блоков (${delCount} шт.)`);
    await this.syncWithBackend(false);
    App.showToast(`🗑️ Удалено выбранных блоков: ${delCount} шт. (Ctrl+Z для отката)`);
  },

  _renderOutlineToolsBar(outline) {
    const toolsBar = document.getElementById("outline-tools-bar");
    if (!toolsBar) return;
    if (!outline.length) {
      toolsBar.style.display = "none";
      return;
    }

    const validIdxSet = new Set(outline.map((x) => x.idx));
    Array.from(this.selectedOutlineIdxs).forEach((idx) => {
      if (!validIdxSet.has(idx)) this.selectedOutlineIdxs.delete(idx);
    });

    const ddlIdxs = outline.filter((x) => this._getOutlineItemCategory(x) === "ddl").map((x) => x.idx);
    const insIdxs = outline.filter((x) => this._getOutlineItemCategory(x) === "insert").map((x) => x.idx);
    const qryIdxs = outline.filter((x) => this._getOutlineItemCategory(x) === "query").map((x) => x.idx);

    const allSelected = outline.length > 0 && outline.every((x) => this.selectedOutlineIdxs.has(x.idx));
    const ddlSelected = ddlIdxs.length > 0 && ddlIdxs.every((i) => this.selectedOutlineIdxs.has(i));
    const insSelected = insIdxs.length > 0 && insIdxs.every((i) => this.selectedOutlineIdxs.has(i));
    const qrySelected = qryIdxs.length > 0 && qryIdxs.every((i) => this.selectedOutlineIdxs.has(i));
    const selCnt = this.selectedOutlineIdxs.size;

    const batchRowHtml =
      selCnt > 0
        ? `<div class="outline-batch-actions">
             <span style="font-size:11.5px; font-weight:800; color:var(--accent);">
               Выбрано: ${selCnt}
             </span>
             <div style="display:flex; gap:4px; flex-wrap:wrap;">
               <button type="button" class="btn-primary" style="padding:2px 8px; font-size:11px;"
                       onclick="EditorTab.copySelectedOutlineBlocks()"
                       title="Скопировать SQL-код всех отмеченных блоков в буфер обмена">
                 📋 Копировать (${selCnt})
               </button>
               ${
                 !this.isReadOnly
                   ? `<button type="button" style="padding:2px 6px; font-size:11px;"
                              onclick="EditorTab.moveSelectedOutlineBlocks('top')"
                              title="Переместить отмеченные блоки в самое начало скрипта">
                        ⬆️ Вверх
                      </button>
                      <button type="button" style="padding:2px 6px; font-size:11px;"
                              onclick="EditorTab.moveSelectedOutlineBlocks('bottom')"
                              title="Переместить отмеченные блоки в самый конец скрипта">
                        ⬇️ В конец
                      </button>
                      <button type="button" class="btn-danger" style="padding:2px 7px; font-size:11px;"
                              onclick="EditorTab.deleteSelectedOutlineBlocks()"
                              title="Удалить все отмеченные блоки (откатывается через Ctrl+Z)">
                        🗑️ (${selCnt})
                      </button>`
                   : ""
               }
             </div>
           </div>`
        : "";

    toolsBar.style.display = "flex";
    toolsBar.innerHTML = `
      <div class="outline-filter-chips">
        <span class="muted-note" style="font-size:11px; font-weight:700;">Выбрать:</span>
        <button type="button" class="outline-chip-btn ${allSelected ? "active" : ""}"
                onclick="EditorTab.toggleOutlineCategorySelection('all')"
                title="Выделить или снять выделение со всех блоков">
          ${allSelected ? "☑️" : "⬜"} Все (${outline.length})
        </button>
        ${
          ddlIdxs.length
            ? `<button type="button" class="outline-chip-btn ${ddlSelected ? "active" : ""}"
                       onclick="EditorTab.toggleOutlineCategorySelection('ddl')"
                       title="Выбрать только блоки CREATE TABLE">
                 🟩 DDL (${ddlIdxs.length})
               </button>`
            : ""
        }
        ${
          insIdxs.length
            ? `<button type="button" class="outline-chip-btn ${insSelected ? "active" : ""}"
                       onclick="EditorTab.toggleOutlineCategorySelection('insert')"
                       title="Выбрать только блоки INSERT INTO">
                 🟨 INSERT (${insIdxs.length})
               </button>`
            : ""
        }
        ${
          qryIdxs.length
            ? `<button type="button" class="outline-chip-btn ${qrySelected ? "active" : ""}"
                       onclick="EditorTab.toggleOutlineCategorySelection('query')"
                       title="Выбрать только запросы CTAS / SELECT">
                 🟦 Запросы (${qryIdxs.length})
               </button>`
            : ""
        }
      </div>
      ${batchRowHtml}
    `;
  },

  renderOutline() {
    this._ensureOutlineHeaderControls();
    const listEl = document.getElementById("workspace-outline-list");
    const badgeEl = document.getElementById("outline-count-badge");
    const outline = (App.state && App.state.script_outline) ? App.state.script_outline : [];
    const exec = (App.state && App.state.execution) ? App.state.execution : {};
    if (badgeEl) badgeEl.innerText = `${outline.length} блоков`;

    this._renderOutlineToolsBar(outline);

    if (!outline.length) {
      this.selectedOutlineIdxs.clear();
      listEl.innerHTML = `<p class="muted-note">Вставьте SQL-код слева — здесь появится интерактивное содержание.</p>`;
      return;
    }

    listEl.innerHTML = "";
    for (const item of outline) {
      const targetTblName = item.table_name || (item.kind === "query" ? "result_query" : "");
      const exInfo = targetTblName ? exec[targetTblName] : null;
      const isUnsupSandbox = Boolean(exInfo && exInfo.unsupported_sandbox);
      const dupCnt = item.duplicate_create_count ? item.duplicate_create_count : 0;
      const hasErr = Boolean(
        (exInfo && exInfo.error && !isUnsupSandbox) ? true : (item.kind === "error" ? true : dupCnt > 1)
      );
      const isChecked = this.selectedOutlineIdxs.has(item.idx);

      const dupPill = dupCnt > 1
        ? `<span class="badge-pill badge-err" title="Объект создаётся через CREATE ${dupCnt} раза в скрипте!">⚠️ ДУБЛЬ CREATE (${dupCnt})</span>`
        : "";

      let statusPill = "";
      if (isUnsupSandbox) {
        statusPill = `<span class="badge-pill" style="background:var(--yellow-bg); color:var(--yellow); border-color:var(--yellow); font-weight:700;" title="${App.esc(exInfo.error)}">🚫 Не поддерживается DuckDB</span>`;
      } else if (exInfo && exInfo.error) {
        statusPill = `<span class="badge-pill badge-err" title="${App.esc(exInfo.error)}">⚠️ Ошибка SQL</span>`;
      } else if (exInfo && exInfo.count !== undefined) {
        statusPill = `<button type="button"
                              class="badge-pill btn-outline-data-preview"
                              style="cursor:pointer; border-color:var(--accent); color:var(--accent); background:var(--bg-panel); font-weight:800;"
                              onclick="event.stopPropagation(); MockGenModal.openOutlineDataModal('${App.esc(targetTblName)}', event)"
                              title="Посмотреть строки и INSERT таблицы прямо здесь (без перехода на Граф)">
                        👁️ 🦆 ${exInfo.count} стр.
                      </button>`;
      }

      const hasCreateForTbl = outline.some((x) => x.kind === "ddl" && x.table_name === item.table_name);
      const genCreateBtn = (item.kind === "insert" && item.table_name && !hasCreateForTbl && !this.isReadOnly)
        ? `<button class="btn-primary" style="padding:1px 7px; font-size:10.5px;" onclick="event.stopPropagation(); EditorTab.generateCreateFromInsert('${App.esc(item.table_name)}')" title="Автоматически создать CREATE TABLE по данным этого INSERT и запросам">🪄 Создать CREATE TABLE</button>`
        : "";

      const copyErrBtn = (hasErr || isUnsupSandbox)
        ? `<button class="btn-icon"
                   style="padding:1px 6px; font-size:12px; border:1px solid var(--red); background:var(--red-bg); color:var(--red); border-radius:5px;"
                   onclick="EditorTab.copyOutlineError(event, ${item.idx})"
                   title="Скопировать полный текст сообщения в буфер обмена">
             📋
           </button>`
        : "";

      const errSub = (exInfo && exInfo.error)
        ? `<div onmousedown="event.stopPropagation()" style="color:${isUnsupSandbox ? 'var(--yellow)' : 'var(--red)'}; font-size:11px; margin-top:3px; font-family:monospace; user-select:text; cursor:text;">${isUnsupSandbox ? 'ℹ️' : '⛔'} ${App.esc(exInfo.error.split("\n")[0])}</div>`
        : "";

      const card = document.createElement("div");
      card.className =
        `outline-item kind-${item.kind}` +
        (this.activeOutlineIdx === item.idx ? " active" : "") +
        (isChecked ? " checked-block" : "") +
        (hasErr ? " has-runtime-error" : "");
      card.draggable = !this.isReadOnly;
      card.dataset.idx = item.idx;
      card.innerHTML = `
        <div class="card-head-row">
          <div style="display:flex; align-items:center; gap:7px; min-width:0;">
            <input type="checkbox" class="outline-chk"
                   ${isChecked ? "checked" : ""}
                   onclick="EditorTab.onOutlineCheckboxClick(event, ${item.idx})"
                   title="Отметить блок для массового копирования, переноса или удаления (Shift+Клик — диапазон)" />
            <strong style="overflow:hidden; text-overflow:ellipsis; white-space:nowrap;">⠿ ${App.esc(item.title)}</strong>
          </div>
          <div style="display:flex; gap:5px; align-items:center; flex-wrap:wrap;">
            ${genCreateBtn}
            ${dupPill}
            ${statusPill}
            ${copyErrBtn}
            <span class="badge-pill">${App.esc(item.badge)}</span>
          </div>
        </div>
        <div onmousedown="${item.kind === 'error' ? 'event.stopPropagation()' : ''}"
             style="margin-top:3px; ${item.kind === 'error' ? 'user-select:text; cursor:text;' : ''}"
             class="muted-note">${App.esc(item.subtitle)}</div>
        ${errSub}
      `;
      card.onclick = () => this.jumpToCodeBlock(item.idx);
      card.ondragstart = (e) => {
        if (this.isReadOnly) {
          e.preventDefault();
          return;
        }
        card.classList.add("dragging-card");
        if (e.dataTransfer) {
          e.dataTransfer.effectAllowed = "move";
          e.dataTransfer.setData("text/plain", String(item.idx));
        }
      };
      card.ondragend = () => {
        card.classList.remove("dragging-card");
        document.querySelectorAll(".outline-item.drop-insert-before, .outline-item.drop-insert-after").forEach((el) => {
          el.classList.remove("drop-insert-before", "drop-insert-after");
        });
      };
      card.ondragover = (e) => {
        e.preventDefault();
        if (this.isReadOnly) return;
        if (e.dataTransfer) e.dataTransfer.dropEffect = "move";
        const rect = card.getBoundingClientRect();
        const isUpperHalf = e.clientY < rect.top + rect.height / 2;
        card.classList.toggle("drop-insert-before", isUpperHalf);
        card.classList.toggle("drop-insert-after", !isUpperHalf);
      };
      card.ondragleave = () => {
        card.classList.remove("drop-insert-before", "drop-insert-after");
      };
      card.ondrop = (e) => {
        e.preventDefault();
        const insertBefore = card.classList.contains("drop-insert-before");
        document.querySelectorAll(".outline-item.drop-insert-before, .outline-item.drop-insert-after").forEach((el) => {
          el.classList.remove("drop-insert-before", "drop-insert-after");
        });
        if (this.isReadOnly) return;
        const fromIdx = parseInt(e.dataTransfer ? e.dataTransfer.getData("text/plain") : "", 10);
        if (isNaN(fromIdx) || fromIdx === item.idx) return;

        const targetItemIdx = item.idx;
        setTimeout(async () => {
          if (this.selectedOutlineIdxs.has(fromIdx) && this.selectedOutlineIdxs.size > 1) {
            if (this.selectedOutlineIdxs.has(targetItemIdx)) return;
            if (this._syncTimer) await this.syncWithBackend(false);
            const ta = document.getElementById("inp-batch-sql");
            const raw = ta ? ta.value : "";
            const freshOutline = (App.state && App.state.script_outline) ? App.state.script_outline : outline;
            const movingGroup = freshOutline.filter((x) => this.selectedOutlineIdxs.has(x.idx));
            const rest = freshOutline.filter((x) => !this.selectedOutlineIdxs.has(x.idx));
            const anchorPos = rest.findIndex((x) => x.idx === targetItemIdx);
            if (anchorPos === -1) return;
            const insPos = insertBefore ? anchorPos : anchorPos + 1;
            const merged = [...rest.slice(0, insPos), ...movingGroup, ...rest.slice(insPos)];
            const newSql = merged
              .map((it) => raw.slice(it.start_char, it.end_char).trim())
              .filter(Boolean)
              .join("\n\n");
            const newSel = new Set();
            for (let i = insPos; i < insPos + movingGroup.length; i++) newSel.add(i);
            this.selectedOutlineIdxs = newSel;
            this.setCodeText(newSql, true, `🧭 Перемещение группы блоков (${movingGroup.length} шт.)`);
            await this.syncWithBackend(false);
            return;
          }

          let targetIdx = targetItemIdx;
          if (fromIdx < targetItemIdx && insertBefore) {
            targetIdx = Math.max(0, targetItemIdx - 1);
          } else if (fromIdx > targetItemIdx && !insertBefore) {
            targetIdx = Math.min(outline.length - 1, targetItemIdx + 1);
          }
          if (fromIdx === targetIdx) return;

          const res = await App.apiPost("/api/reorder_outline", { from_idx: fromIdx, to_idx: targetIdx });
          App.state = res;
          this.setCodeText(res.raw_script_text ? res.raw_script_text : "", true, "🧭 Перестановка блока в Содержании");
          App.renderAll();
          if (res.moved_to_idx !== undefined) this.jumpToCodeBlock(res.moved_to_idx);
        }, 0);
      };
      listEl.appendChild(card);
    }
  },

  jumpToCodeBlock(idx) {
    const outline = (App.state && App.state.script_outline) ? App.state.script_outline : [];
    const item = outline.find((x) => x.idx === idx);
    if (!item) return;

    this.activeOutlineIdx = idx;
    this.renderOutline();

    const ta = document.getElementById("inp-batch-sql");
    if (!ta) return;

    const LINE_H = 20;
    const PAD_TOP = 12;
    const firstLineY = PAD_TOP + (item.line_start - 1) * LINE_H;
    const blockH = Math.max(1, item.line_end - item.line_start + 1) * LINE_H;
    const viewportH = ta.clientHeight;

    const targetScroll = blockH <= viewportH - 40
      ? Math.max(0, firstLineY - (viewportH - blockH) / 2)
      : Math.max(0, firstLineY - 4 * LINE_H);

    ta.focus({ preventScroll: true });
    ta.setSelectionRange(item.start_char, item.end_char);
    ta.scrollTop = Math.round(targetScroll);
    this.syncBackdropScroll();

    const delBtn = document.getElementById("floating-del-stmt-btn");
    if (delBtn && !this.isReadOnly) {
      const btnY = Math.max(8, Math.min(viewportH - 42, firstLineY - targetScroll));
      delBtn.style.top = `${Math.round(btnY)}px`;
      delBtn.style.display = "block";
    }

    if (item.kind === "error" && item.error_line) {
      const lines = ta.value.split("\n");
      const targetLn = Math.max(1, Math.min(lines.length, item.error_line));
      const charStart = lines.slice(0, targetLn - 1).join("\n").length + (targetLn > 1 ? 1 : 0);
      const charEnd = charStart + (lines[targetLn - 1] ? lines[targetLn - 1].length : 0);
      ta.focus({ preventScroll: true });
      ta.setSelectionRange(charStart, charEnd);
      ta.scrollTop = Math.max(0, (targetLn - 5) * LINE_H);
      this.syncBackdropScroll();
      return;
    }
  },

  async deleteActiveOutlineBlock(e) {
    if (e) e.stopPropagation();
    if (this.isReadOnly || this.activeOutlineIdx === null) return;
    const idx = this.activeOutlineIdx;
    this.clearOutlineSelection();
    const res = await App.apiPost("/api/delete_outline_block", { idx });
    App.state = res;
    this.setCodeText(res.raw_script_text ? res.raw_script_text : "", true, "🗑️ Удаление блока");
    App.showToast(res.last_log);
    App.renderAll();
  },
});