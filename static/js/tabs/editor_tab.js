// Файл: static/js/tabs/editor_tab.js
// Ядро редактора Вкладки 1:
// - Инициализация, режим Read-Only, ввод текста, отступы Tab/Shift+Tab и комментирование строк.
// - Подсветка синтаксиса SQL, номеров строк и ошибок парсинга.
// - Глобальный именованный стек Undo/Redo (Ctrl+Z / Ctrl+Y / Ctrl+Shift+Z в любой раскладке RU/EN).
// - Поиск/замена и файловый ввод-вывод выделены в static/js/tabs/editor_search_io.js.
// - Панель «🧭 Содержание» и «📐 Структура» выделены в static/js/tabs/editor_outline.js.

window.EditorTab = {
  activeOutlineIdx: null,
  selectedOutlineIdxs: new Set(),
  _lastClickedCheckboxIdx: null,
  undoStack: [],
  redoStack: [],
  _historyByProject: {},
  _activeProjectKey: "__default__",
  _lastTypingPushTs: 0,
  _syncTimer: null,
  searchMatches: [],
  currentMatchIdx: -1,
  isReadOnly: localStorage.getItem("sqlu_editor_readonly") === "1",
  prettyLayoutMode: localStorage.getItem("sqlu_pretty_mode") || "layered",
  prettyTopoSort: localStorage.getItem("sqlu_pretty_topo") !== "0",
  prettySectionHeaders: localStorage.getItem("sqlu_pretty_headers") === "1",
  _lastTypingPushTs: 0,
  _syncTimer: null,
  _isTypingDirty: false,
  SYNTAX_DEBOUNCE_MS: 1100,

  initFromState() {
    this._bindGlobalUndoRedoShortcuts();
    if (this._ensureOutlineHeaderControls) {
      this._ensureOutlineHeaderControls();
    }
    const ta = document.getElementById("inp-batch-sql");
    if (ta && App.state && App.state.raw_script_text && !ta.value) {
      this.setCodeText(App.state.raw_script_text, false);
    } else {
      this.updateHighlight();
    }
    this._lastVal = ta ? ta.value : "";
    if (!ta || !ta.value.trim()) {
      this.setReadOnly(false);
    } else {
      this.setReadOnly(this.isReadOnly);
    }
    this._updateUndoRedoButtonsUI();
  },

  switchProjectHistory(projectKey) {
    const key = String(projectKey || "__default__");
    if (this._activeProjectKey) {
      this._historyByProject[this._activeProjectKey] = {
        undoStack: this.undoStack.slice(),
        redoStack: this.redoStack.slice(),
      };
    }
    this._activeProjectKey = key;
    const saved = this._historyByProject[key];
    this.undoStack = saved ? saved.undoStack.slice() : [];
    this.redoStack = saved ? saved.redoStack.slice() : [];
    this.selectedOutlineIdxs.clear();
    this._updateUndoRedoButtonsUI();
  },

  _bindGlobalUndoRedoShortcuts() {
    if (this._globalShortcutsBound) return;
    this._globalShortcutsBound = true;

    window.addEventListener("keydown", (e) => {
      const taskPane = document.getElementById("pane-task");
      if (!taskPane || !taskPane.classList.contains("active")) return;
      if (this.isReadOnly) return;

      const anyModalOpen = Array.from(document.querySelectorAll(".modal-backdrop")).some(
        (m) => m.style.display && m.style.display !== "none"
      );
      if (anyModalOpen) return;

      const activeEl = document.activeElement;
      if (
        activeEl &&
        (activeEl.tagName === "INPUT" || activeEl.tagName === "TEXTAREA") &&
        activeEl.id !== "inp-batch-sql"
      ) {
        return;
      }

      if (e.ctrlKey || e.metaKey) {
        const code = e.code || "";
        const keyLow = (e.key || "").toLowerCase();
        const isZ = code === "KeyZ" || keyLow === "z" || keyLow === "я";
        const isY = code === "KeyY" || keyLow === "y" || keyLow === "н";

        if (isZ && !e.shiftKey && !e.altKey) {
          e.preventDefault();
          e.stopPropagation();
          this.undo();
        } else if ((isY && !e.altKey) || (isZ && e.shiftKey && !e.altKey)) {
          e.preventDefault();
          e.stopPropagation();
          this.redo();
        }
      }
    }, true);

    document.addEventListener("click", (e) => {
      if (!e.target.closest("#pretty-script-wrap")) {
        const pop = document.getElementById("pretty-script-popover");
        if (pop) pop.style.display = "none";
      }
    });
  },

  _pushUndoSnapshot(prevText, label = "⌨️ Редактирование кода", mergeTyping = false) {
    if (prevText === undefined || prevText === null) return;
    const now = Date.now();
    if (
      mergeTyping &&
      this.undoStack.length > 0 &&
      this.undoStack[this.undoStack.length - 1].label === label &&
      now - this._lastTypingPushTs < 850
    ) {
      this._lastTypingPushTs = now;
      this.redoStack = [];
      this._updateUndoRedoButtonsUI();
      return;
    }

    if (this.undoStack.length > 0 && this.undoStack[this.undoStack.length - 1].text === prevText) {
      this.undoStack[this.undoStack.length - 1].label = label;
    } else {
      this.undoStack.push({ text: String(prevText), label: String(label) });
      if (this.undoStack.length > 80) this.undoStack.shift();
    }
    this._lastTypingPushTs = now;
    this.redoStack = [];
    this._updateUndoRedoButtonsUI();
  },

  _updateUndoRedoButtonsUI() {
    const toolbar = document.getElementById("editor-edit-toolbar");
    if (!toolbar) return;
    const undoBtn = toolbar.querySelector('button[onclick*="EditorTab.undo"]');
    const redoBtn = toolbar.querySelector('button[onclick*="EditorTab.redo"]');

    if (undoBtn) {
      const topUndo = this.undoStack.length ? this.undoStack[this.undoStack.length - 1] : null;
      undoBtn.disabled = this.isReadOnly || !topUndo;
      undoBtn.style.opacity = undoBtn.disabled ? "0.45" : "1";
      undoBtn.title = topUndo
        ? `Отменить: ${topUndo.label} (Ctrl+Z, в стеке: ${this.undoStack.length})`
        : "Нет действий для отмены (Ctrl+Z)";
    }
    if (redoBtn) {
      const topRedo = this.redoStack.length ? this.redoStack[this.redoStack.length - 1] : null;
      redoBtn.disabled = this.isReadOnly || !topRedo;
      redoBtn.style.opacity = redoBtn.disabled ? "0.45" : "1";
      redoBtn.title = topRedo
        ? `Повторить: ${topRedo.label} (Ctrl+Y / Ctrl+Shift+Z, в стеке: ${this.redoStack.length})`
        : "Нет действий для повтора (Ctrl+Y)";
    }
  },

  setReadOnly(locked) {
    this.isReadOnly = Boolean(locked);
    localStorage.setItem("sqlu_editor_readonly", this.isReadOnly ? "1" : "0");

    const ta = document.getElementById("inp-batch-sql");
    if (ta) {
      ta.readOnly = this.isReadOnly;
      ta.style.cursor = this.isReadOnly ? "default" : "text";
    }
    const mainPanel = document.getElementById("editor-main-panel");
    if (mainPanel) {
      mainPanel.classList.toggle("editor-readonly-mode", this.isReadOnly);
    }

    const topDialectSel = document.getElementById("top-dialect-select");
    if (topDialectSel) {
      topDialectSel.disabled = this.isReadOnly;
      topDialectSel.style.opacity = this.isReadOnly ? "0.55" : "1";
      topDialectSel.style.cursor = this.isReadOnly ? "not-allowed" : "pointer";
    }

    ["tab-btn-graph", "tab-btn-diff"].forEach((btnId) => {
      const tabBtn = document.getElementById(btnId);
      if (tabBtn) {
        tabBtn.disabled = !this.isReadOnly;
        tabBtn.style.opacity = !this.isReadOnly ? "0.45" : "1";
        tabBtn.style.cursor = !this.isReadOnly ? "not-allowed" : "pointer";
        tabBtn.title = !this.isReadOnly
          ? "Нажмите «🧶 Применить и перейти к Графу ➔», чтобы зафиксировать скрипт и открыть вкладку"
          : "";
      }
    });

    const badge = document.getElementById("editor-readonly-badge");
    const btnEditInit = document.getElementById("btn-edit-initial-sql");
    const btnClearAll = document.getElementById("btn-clear-all-task");
    const btnApply = document.getElementById("btn-apply-go-graph");

    if (badge) badge.style.display = this.isReadOnly ? "inline-flex" : "none";
    if (btnEditInit) btnEditInit.style.display = this.isReadOnly ? "inline-flex" : "none";
    if (btnClearAll) btnClearAll.style.display = "none";
    document.querySelectorAll('#pane-task button[onclick*="clearWorkspace"]').forEach((b) => {
      b.style.display = "none";
    });
    if (btnApply) {
      btnApply.innerText = this.isReadOnly
        ? "🧶 Перейти к Графу ➔"
        : "🧶 Применить и перейти к Графу ➔";
    }

    document.querySelectorAll(".ed-mut-btn, .ed-mut-inp").forEach((el) => {
      el.disabled = this.isReadOnly;
      el.style.opacity = this.isReadOnly ? "0.45" : "1";
    });

    if (this.isReadOnly) {
      if (this.hideFloatingDeleteBtn) this.hideFloatingDeleteBtn();
      if (window.MultiCursor && MultiCursor.isActive()) MultiCursor.clear();
    }
    this._updateUndoRedoButtonsUI();
    if (this.renderOutline) this.renderOutline();
  },

  async unlockAndResetGraph() {
    this.setReadOnly(false);
    const ta = document.getElementById("inp-batch-sql");
    const rawSql = ta ? ta.value : "";

    GraphTab.manualPositions = {};
    GraphTab.collapsedCards = {};
    GraphTab.collapsedClusters = {};
    App.selectedNodeId = null;
    App.detectiveReports = [];
    App.saveReportsToStorage();

    if (window.DiffTab && DiffTab.resetTargetDialect) {
      DiffTab.resetTargetDialect();
    }

    if (window.GraphDetective) {
      GraphDetective.clear(true);
    }

    const res = await App.apiPost("/api/sync_script", { raw_sql: rawSql });
    if (!res.error) {
      App.state = res;
    }
    this.updateHighlight();
    App.renderAll();
    if (ta) ta.focus();
    App.showToast("✏️ Режим редактирования включён (граф и проверки сброшены к начальному SQL).");
  },

  openMockModalGuard() {
    if (this.isReadOnly) {
      return App.showToast("🔒 Нажмите «✏️ Редактировать начальное условие», чтобы менять входные данные.");
    }
    MockGenModal.open();
  },

  async generateCreateFromInsert(tableName) {
    if (this.isReadOnly) return;
    const res = await App.apiPost("/api/generate_create_from_insert", { table_name: tableName });
    if (res.error) return alert(res.error);
    App.state = res;
    this.setCodeText(res.raw_script_text || "", true, `🪄 Создание CREATE TABLE для ${tableName}`);
    App.renderAll();
    App.showToast(`🪄 CREATE TABLE для «${tableName}» успешно создан по INSERT!`);
  },

  initMultiCursorEvents() {
    const ta = document.getElementById("inp-batch-sql");
    if (window.MultiCursor) MultiCursor.initEvents(ta);
  },

  fillMultiCursorSequence() {
    if (this.isReadOnly) return;
    if (window.MultiCursor) MultiCursor.fillSequence();
  },

  scheduleBackendSync() {
    clearTimeout(this._syncTimer);
    this._syncTimer = setTimeout(() => this.syncWithBackend(false), 380);
  },

  setCodeText(text, recordHistory = true, actionLabel = "✏️ Изменение SQL") {
    const ta = document.getElementById("inp-batch-sql");
    if (!ta) return;
    const newStr = String(text ?? "");
    if (recordHistory && ta.value !== newStr) {
      this._pushUndoSnapshot(ta.value, actionLabel, false);
    }
    ta.value = newStr;
    this._lastVal = newStr;
    this._isTypingDirty = false;
    if (this.recomputeSearchMatches) this.recomputeSearchMatches(false);
    this.updateHighlight();
    this._updateUndoRedoButtonsUI();
  },

  onInput() {
    if (this.isReadOnly) return;
    if (window.InspectorTab && InspectorTab._clearStaleDetectiveHighlight) {
      InspectorTab._clearStaleDetectiveHighlight();
    }
    const ta = document.getElementById("inp-batch-sql");
    const prevVal = this._lastVal !== undefined ? this._lastVal : "";
    if (ta.value !== prevVal) {
      this._pushUndoSnapshot(prevVal, "⌨️ Редактирование кода", true);
    }
    this._lastVal = ta.value;
    this._isTypingDirty = true;
    if (this.hideFloatingDeleteBtn) this.hideFloatingDeleteBtn();
    if (this.recomputeSearchMatches) this.recomputeSearchMatches(false);
    this.updateHighlight();

    clearTimeout(this._syncTimer);
    this._syncTimer = setTimeout(async () => {
      this._syncTimer = null;
      await this.syncWithBackend(false);
      this._isTypingDirty = false;
      this.updateHighlight();
      this.syncOutlineHighlightByCursor();
    }, this.SYNTAX_DEBOUNCE_MS);
  },

  syncOutlineHighlightByCursor() {
    const ta = document.getElementById("inp-batch-sql");
    if (!ta) return;
    const pos = ta.selectionStart ? ta.selectionStart : 0;
    const outline = (App.state && App.state.script_outline) ? App.state.script_outline : [];
    const found = outline.find((item) => pos >= item.start_char && pos <= item.end_char);
    const newIdx = found ? found.idx : null;

    if (newIdx !== this.activeOutlineIdx) {
      this.activeOutlineIdx = newIdx;
      document.querySelectorAll("#workspace-outline-list .outline-item").forEach((el) => {
        const elIdx = parseInt(el.dataset.idx, 10);
        const isAct = elIdx === newIdx;
        el.classList.toggle("active", isAct);
        if (isAct) el.scrollIntoView({ block: "nearest", behavior: "smooth" });
      });
    }
  },

  handleTabIndent(shiftKey) {
    if (this.isReadOnly) return;
    const ta = document.getElementById("inp-batch-sql");
    if (!ta) return;

    if (window.MultiCursor && MultiCursor.isActive()) {
      const lines = ta.value.split("\n");
      for (const c of MultiCursor.cursors) {
        const ln = lines[c.line] ? lines[c.line] : "";
        if (!shiftKey) {
          lines[c.line] = "  " + ln;
          c.col += 2;
          c.anchorCol += 2;
        } else {
          const removed = ln.startsWith("  ") ? 2 : ln.startsWith(" ") ? 1 : 0;
          lines[c.line] = ln.slice(removed);
          c.col = Math.max(0, c.col - removed);
          c.anchorCol = Math.max(0, c.anchorCol - removed);
        }
      }
      this.setCodeText(lines.join("\n"), true, "⇥ Отступ Tab");
      this.syncWithBackend(false);
      return;
    }

    const val = ta.value;
    const start = ta.selectionStart;
    const end = ta.selectionEnd;
    const lineStart = val.lastIndexOf("\n", Math.max(0, start - 1)) + 1;
    let lineEnd = val.indexOf("\n", end);
    if (lineEnd === -1) lineEnd = val.length;
    if (end > start && val[end - 1] === "\n") lineEnd = end - 1;

    if (start === end && !shiftKey) {
      this.setCodeText(val.slice(0, start) + "  " + val.slice(end), true, "⇥ Отступ Tab");
      ta.setSelectionRange(start + 2, start + 2);
      this.syncWithBackend(false);
      return;
    }

    const lines = val.slice(lineStart, lineEnd).split("\n");
    let firstLineDelta = 0;
    let totalDelta = 0;
    const updatedLines = lines.map((ln, idx) => {
      if (!shiftKey) {
        if (idx === 0) firstLineDelta = 2;
        totalDelta += 2;
        return "  " + ln;
      } else {
        const rem = ln.startsWith("  ") ? 2 : ln.startsWith(" ") ? 1 : 0;
        if (idx === 0) firstLineDelta = -rem;
        totalDelta -= rem;
        return ln.slice(rem);
      }
    });

    const newBlock = updatedLines.join("\n");
    this.setCodeText(val.slice(0, lineStart) + newBlock + val.slice(lineEnd), true, "⇥ Отступ Tab");
    ta.setSelectionRange(
      Math.max(lineStart, start + firstLineDelta),
      Math.max(lineStart, end + totalDelta)
    );
    this.syncWithBackend(false);
  },

  onKeyDown(e) {
    if (this.isReadOnly) {
      if (
        [
          "Control", "Meta", "Shift", "Alt", "CapsLock", "Escape", "Tab",
          "F1", "F2", "F3", "F4", "F5", "F6", "F7", "F8", "F9", "F10", "F11", "F12",
        ].includes(e.key)
      ) {
        return;
      }
      if (
        ["ArrowLeft", "ArrowRight", "ArrowUp", "ArrowDown", "PageUp", "PageDown", "Home", "End", "Insert"].includes(
          e.key
        )
      ) {
        return;
      }
      if (e.ctrlKey || e.metaKey) {
        const code = e.code || "";
        const keyLow = (e.key || "").toLowerCase();
        if (
          ["KeyC", "KeyA", "KeyF", "Insert"].includes(code) ||
          ["c", "a", "f", "с", "ф", "а", "insert"].includes(keyLow)
        ) {
          return;
        }
      }
      e.preventDefault();
      App.showToast("🔒 Скрипт зафиксирован (Read-Only). Нажмите «✏️ Редактировать начальное условие».");
      return;
    }

    const ta = document.getElementById("inp-batch-sql");
    if (e.key === "Tab") {
      e.preventDefault();
      this.handleTabIndent(e.shiftKey);
      return;
    }

    if (e.ctrlKey && e.altKey && (e.key === "ArrowDown" || e.key === "ArrowUp")) {
      e.preventDefault();
      if (window.MultiCursor) MultiCursor.addVerticalCursor(ta, e.key);
      return;
    }

    if (e.key === "Escape" && window.MultiCursor && MultiCursor.isActive()) {
      e.preventDefault();
      MultiCursor.clear();
      return;
    }

    if (window.MultiCursor && MultiCursor.isActive()) {
      if (["ArrowLeft", "ArrowRight", "ArrowUp", "ArrowDown", "Home", "End"].includes(e.key)) {
        e.preventDefault();
        MultiCursor.moveCursors(e.key, Boolean(e.ctrlKey || e.metaKey), e.altKey, e.shiftKey);
        return;
      }
      if (e.key === "Enter") {
        e.preventDefault();
        MultiCursor.applyTextEdit("enter");
        return;
      }
      if (e.key === "Backspace") {
        e.preventDefault();
        MultiCursor.applyTextEdit("backspace");
        return;
      }
      if (e.key === "Delete") {
        e.preventDefault();
        MultiCursor.applyTextEdit("delete");
        return;
      }
      if (e.key.length === 1 && !e.ctrlKey && !e.metaKey && !e.altKey) {
        e.preventDefault();
        MultiCursor.applyTextEdit("insert", e.key);
        return;
      }
    }

    if ((e.ctrlKey || e.metaKey) && e.key === "/") {
      e.preventDefault();
      this.toggleComment();
    }
  },

  _ensureLineNumbersGutter(ta) {
    let gutter = document.getElementById("sql-line-numbers");
    if (!gutter && ta && ta.parentElement) {
      gutter = document.createElement("div");
      gutter.id = "sql-line-numbers";
      gutter.className = "sql-line-numbers";
      ta.parentElement.classList.add("has-line-numbers");
      ta.parentElement.insertBefore(gutter, ta.parentElement.firstChild);
    }
    return gutter;
  },

  updateHighlight() {
    const ta = document.getElementById("inp-batch-sql");
    const bd = document.getElementById("sql-highlight-backdrop");
    if (!ta || !bd) return;
    this._lastVal = ta.value;

    const gutter = this._ensureLineNumbersGutter(ta);
    const raw = ta.value;
    let html = "";

    if (window.MultiCursor && MultiCursor.isActive()) {
      html = MultiCursor.renderBackdropHtml(raw);
    } else if (this.searchMatches.length > 0) {
      let out = "";
      let lastPos = 0;
      this.searchMatches.forEach((hit, idx) => {
        out += this.colorizeSql(raw.slice(lastPos, hit.start));
        const activeCls = idx === this.currentMatchIdx ? " active-hit" : "";
        out += `<mark class="search-hl${activeCls}">${App.esc(raw.slice(hit.start, hit.end))}</mark>`;
        lastPos = hit.end;
      });
      out += this.colorizeSql(raw.slice(lastPos));
      html = out;
    } else {
      html = this.colorizeSql(raw);
    }

    const outline = (App.state && App.state.script_outline) ? App.state.script_outline : [];
    const errLines = this._isTypingDirty
      ? new Set()
      : new Set(outline.filter((it) => it.kind === "error" && it.error_line).map((it) => it.error_line));
    const rawLinesCount = Math.max(1, raw.split("\n").length);

    if (errLines.size > 0) {
      html = html
        .split("\n")
        .map((lnHtml, i) => (errLines.has(i + 1) ? `<span class="sql-err-line-hl">${lnHtml}</span>` : lnHtml))
        .join("\n");
    }

    if (gutter) {
      const nums = [];
      for (let i = 1; i <= rawLinesCount; i++) {
        const errCls = errLines.has(i) ? " err-ln" : "";
        nums.push(`<div class="ln-row${errCls}">${i}</div>`);
      }
      gutter.innerHTML = nums.join("");
    }

    bd.innerHTML = html + "\n";
    this.syncBackdropScroll();
  },

  syncBackdropScroll() {
    const ta = document.getElementById("inp-batch-sql");
    const bd = document.getElementById("sql-highlight-backdrop");
    const gutter = document.getElementById("sql-line-numbers");
    if (ta && bd) {
      bd.scrollTop = ta.scrollTop;
      bd.scrollLeft = ta.scrollLeft;
    }
    if (ta && gutter) {
      gutter.scrollTop = ta.scrollTop;
    }
  },

  colorizeSql(raw) {
    if (!raw) return "";
    const tokenRe = /(--[^\n]*|\/\*[\s\S]*?\*\/|'[^']*'|\b(?:SELECT|FROM|WHERE|JOIN|LEFT|RIGHT|INNER|FULL|CROSS|LATERAL|ON|USING|WITH|RECURSIVE|AS|AND|OR|NOT|IN|IS|NULL|CREATE|REPLACE|TABLE|TEMP|VIEW|INSERT|INTO|VALUES|GROUP|BY|ORDER|PARTITION|OVER|WINDOW|HAVING|QUALIFY|PREWHERE|LIMIT|OFFSET|FETCH|FIRST|ROWS|ONLY|TOP|CASE|WHEN|THEN|ELSE|END|COALESCE|NVL|NVL2|DECODE|IIF|IFF|IFNULL|ROW_NUMBER|COUNT|SUM|AVG|MIN|MAX|DISTINCT|UNION|INTERSECT|EXCEPT|ALL|INT|INTEGER|VARCHAR|DECIMAL|DATE|TIMESTAMP|BOOLEAN|JSON|JSONB)\b|\b\d+(?:\.\d+)?\b)/gi;
    let out = "";
    let lastIdx = 0;
    let m;
    while ((m = tokenRe.exec(raw)) !== null) {
      if (m.index > lastIdx) {
        out += App.esc(raw.slice(lastIdx, m.index));
      }
      const tok = m[0];
      const escTok = App.esc(tok);
      if (tok.startsWith("--") || tok.startsWith("/*")) {
        out += `<span class="hl-com">${escTok}</span>`;
      } else if (tok.startsWith("'")) {
        out += `<span class="hl-str">${escTok}</span>`;
      } else if (/^\d/.test(tok)) {
        out += `<span class="hl-num">${escTok}</span>`;
      } else {
        out += `<span class="hl-kw">${escTok}</span>`;
      }
      lastIdx = m.index + tok.length;
    }
    if (lastIdx < raw.length) {
      out += App.esc(raw.slice(lastIdx));
    }
    return out;
  },

  undo() {
    if (this.isReadOnly) return;
    if (!this.undoStack.length) {
      return App.showToast("ℹ️ Нет действий для отмены.");
    }
    const ta = document.getElementById("inp-batch-sql");
    const popped = this.undoStack.pop();
    const prevText = typeof popped === "string" ? popped : popped.text;
    const label = (popped && popped.label) ? popped.label : "действие";

    this.redoStack.push({ text: ta.value, label });
    ta.value = prevText;
    this._lastVal = prevText;
    if (this.recomputeSearchMatches) this.recomputeSearchMatches(false);
    this.updateHighlight();
    this._updateUndoRedoButtonsUI();
    this.syncWithBackend(false);
    App.showToast(`↩️ Отменено: ${label}`);
  },

  redo() {
    if (this.isReadOnly) return;
    if (!this.redoStack.length) {
      return App.showToast("ℹ️ Нет действий для повтора.");
    }
    const ta = document.getElementById("inp-batch-sql");
    const popped = this.redoStack.pop();
    const nextText = typeof popped === "string" ? popped : popped.text;
    const label = (popped && popped.label) ? popped.label : "действие";

    this.undoStack.push({ text: ta.value, label });
    ta.value = nextText;
    this._lastVal = nextText;
    if (this.recomputeSearchMatches) this.recomputeSearchMatches(false);
    this.updateHighlight();
    this._updateUndoRedoButtonsUI();
    this.syncWithBackend(false);
    App.showToast(`↪️ Возвращено: ${label}`);
  },

  async formatSql(customCfg = null) {
    if (this.isReadOnly && !customCfg) return;
    const ta = document.getElementById("inp-batch-sql");
    const s = ta ? ta.selectionStart : 0;
    const e = ta ? ta.selectionEnd : 0;

    if (s === e && !customCfg) {
      App.showToast("💡 Выделите фрагмент кода для форматирования (или нажмите Ctrl+A для всего скрипта)");
      if (ta) ta.focus();
      return;
    }

    const formatFull = (s === e && Boolean(customCfg)) || (ta && s === 0 && e === ta.value.length);
    const isSelection = !formatFull;
    const targetText = ta ? (formatFull ? ta.value : ta.value.slice(s, e)) : "";
    const res = await App.apiPost("/api/format_sql", {
      raw_sql: targetText,
      config: customCfg,
      is_selection: isSelection,
    });
    if (res.error) return App.showToast("⛔ " + res.error);

    App.state = res;
    if (ta && !this.isReadOnly && targetText.trim()) {
      let formattedChunk = res.formatted_snippet ? res.formatted_snippet : targetText;
      if (formatFull) {
        this.setCodeText(formattedChunk, true, "✨ Форматирование SQL");
      } else {
        // Сохраняем отступ при форматировании выделенного фрагмента (например тела CTE)
        const lineStartPos = ta.value.lastIndexOf("\n", Math.max(0, s - 1)) + 1;
        const prefixBeforeSel = ta.value.slice(lineStartPos, s);
        if (prefixBeforeSel.length === 0) {
          const firstNonEmpty = targetText.split("\n").find((ln) => ln.trim().length > 0) || "";
          const leadMatch = firstNonEmpty.match(/^[ \t]*/);
          const leadPad = (leadMatch ? leadMatch[0] : "").replace(/\t/g, "    ");
          if (leadPad) {
            formattedChunk = formattedChunk
              .split("\n")
              .map((ln) => (ln.trim() ? leadPad + ln : ln))
              .join("\n");
          }
        } else {
          const basePad =
            prefixBeforeSel.trim().length === 0
              ? prefixBeforeSel.replace(/\t/g, "    ")
              : (prefixBeforeSel.match(/^[ \t]*/) || [""])[0].replace(/\t/g, "    ");
          if (basePad) {
            const fLines = formattedChunk.split("\n");
            formattedChunk = [
              fLines[0],
              ...fLines.slice(1).map((ln) => (ln.trim() ? basePad + ln : ln)),
            ].join("\n");
          }
        }
        this.setCodeText(ta.value.slice(0, s) + formattedChunk + ta.value.slice(e), true, "✨ Форматирование SQL");
        ta.focus();
        ta.setSelectionRange(s, s + formattedChunk.length);
      }
      await this.syncWithBackend(false);
    } else {
      App.renderAll();
    }
    App.showToast("✨ Форматирование SQL применено!");
  },

  toggleComment() {
    if (this.isReadOnly) return;
    const ta = document.getElementById("inp-batch-sql");
    const start = ta.selectionStart;
    const end = ta.selectionEnd;
    const val = ta.value;

    const lineStart = val.lastIndexOf("\n", Math.max(0, start - 1)) + 1;
    let lineEnd = val.indexOf("\n", end);
    if (lineEnd === -1) lineEnd = val.length;

    const lines = val.slice(lineStart, lineEnd).split("\n");
    const allCommented = lines.every((l) => l.trim().startsWith("--"));
    const toggled = lines
      .map((l) => (allCommented ? l.replace(/^(\s*)--\s?/, "$1") : `-- ${l}`))
      .join("\n");

    this.setCodeText(val.slice(0, lineStart) + toggled + val.slice(lineEnd), true, "💬 Комментирование строк");
    ta.focus();
    ta.setSelectionRange(lineStart, lineStart + toggled.length);
    this.syncWithBackend(false);
  },
};