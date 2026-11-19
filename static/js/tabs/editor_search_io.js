// Файл: static/js/tabs/editor_search_io.js
// Модуль поиска и замены (RegEx), файлового ввода-вывода и синхронизации с бэкендом (EditorTab):
// - Поиск по коду с подсветкой всех совпадений, навигацией ◀/▶ и заменой (replaceCurrent / replaceAll).
// - Экспорт и загрузка тестовых SQL-скриптов (.sql / .txt).
// - Синхронизация скрипта с сервером (syncWithBackend) и переход на вкладку Графа с фокусом на финальной витрине.

Object.assign(window.EditorTab, {
  saveTestToFile() {
    const ta = document.getElementById("inp-batch-sql");
    const raw = ta ? ta.value.trim() : "";
    if (!raw) {
      return App.showToast("⚠️ В редакторе пока нет SQL-кода для сохранения.");
    }
    const defaultName = "sql_test_case.sql";
    const fileName = prompt("Имя файла для сохранения теста (.sql):", defaultName);
    if (!fileName) return;
    const cleanName = fileName.endsWith(".sql") ? fileName : `${fileName}.sql`;

    const blob = new Blob([raw + "\n"], { type: "text/sql;charset=utf-8" });
    const url = URL.createObjectURL(blob);
    const a = document.createElement("a");
    a.href = url;
    a.download = cleanName;
    document.body.appendChild(a);
    a.click();
    document.body.removeChild(a);
    URL.revokeObjectURL(url);
    App.showToast(`💾 Тест сохранён в файл «${cleanName}»!`);
  },

  triggerLoadTestFile() {
    const fileInp = document.getElementById("inp-load-test-file");
    if (fileInp) {
      fileInp.value = "";
      fileInp.click();
    }
  },

  onTestFileSelected(ev) {
    const file = ev.target.files && ev.target.files[0];
    if (!file) return;
    const reader = new FileReader();
    reader.onload = async (e) => {
      const content = String(e.target.result || "");
      this.setReadOnly(false);
      this.setCodeText(content, true, `📂 Загрузка файла ${file.name}`);
      await this.syncWithBackend(false);
      App.showToast(`📂 Загружен тест из файла «${file.name}»!`);
    };
    reader.readAsText(file, "utf-8");
  },

  onSearchQueryChange() {
    this.recomputeSearchMatches(true);
    this.updateHighlight();
    if (this.currentMatchIdx >= 0) this.scrollToActiveMatch();
  },

  recomputeSearchMatches(resetIndex = false) {
    const ta = document.getElementById("inp-batch-sql");
    const raw = ta ? ta.value : "";
    const findInp = document.getElementById("ed-find-inp");
    const findVal = (findInp && findInp.value) ? findInp.value.trim() : "";
    const regexChk = document.getElementById("ed-regex-chk");
    const useRegex = regexChk ? regexChk.checked : false;
    const countBadge = document.getElementById("ed-match-count");

    this.searchMatches = [];
    if (!findVal) {
      this.currentMatchIdx = -1;
      if (countBadge) countBadge.innerText = "0 / 0";
      return;
    }

    try {
      const pattern = useRegex ? findVal : findVal.replace(/[.*+?^${}()|[\]\\]/g, "\\$&");
      const rx = new RegExp(pattern, "gi");
      let m;
      while ((m = rx.exec(raw)) !== null) {
        if (m[0].length === 0) {
          rx.lastIndex++;
          continue;
        }
        this.searchMatches.push({ start: m.index, end: m.index + m[0].length });
      }
      if (!this.searchMatches.length) {
        this.currentMatchIdx = -1;
        if (countBadge) countBadge.innerText = "0 / 0";
      } else {
        if (resetIndex || this.currentMatchIdx < 0 || this.currentMatchIdx >= this.searchMatches.length) {
          this.currentMatchIdx = 0;
        }
        if (countBadge) countBadge.innerText = `${this.currentMatchIdx + 1} / ${this.searchMatches.length}`;
      }
    } catch (err) {
      this.currentMatchIdx = -1;
      if (countBadge) countBadge.innerText = "⚠️ RegEx";
    }
  },

  stepSearch(delta) {
    if (!this.searchMatches.length) this.recomputeSearchMatches(true);
    if (!this.searchMatches.length) return;
    const n = this.searchMatches.length;
    this.currentMatchIdx = (this.currentMatchIdx + delta + n) % n;
    const countBadge = document.getElementById("ed-match-count");
    if (countBadge) countBadge.innerText = `${this.currentMatchIdx + 1} / ${n}`;
    this.updateHighlight();
    this.scrollToActiveMatch();
  },

  scrollToActiveMatch() {
    if (this.currentMatchIdx < 0 || this.currentMatchIdx >= this.searchMatches.length) return;
    const hit = this.searchMatches[this.currentMatchIdx];
    const ta = document.getElementById("inp-batch-sql");
    if (!ta) return;
    const lineNum = ta.value.slice(0, hit.start).split("\n").length;
    ta.scrollTo({ top: Math.max(0, (lineNum - 5) * 20), behavior: "smooth" });
    this.syncBackdropScroll();
  },

  replaceCurrent() {
    if (this.isReadOnly) return;
    if (!this.searchMatches.length) this.recomputeSearchMatches(true);
    if (this.currentMatchIdx < 0 || this.currentMatchIdx >= this.searchMatches.length) return;

    const hit = this.searchMatches[this.currentMatchIdx];
    const r = document.getElementById("ed-replace-inp").value;
    const ta = document.getElementById("inp-batch-sql");
    const val = ta.value;
    const nextIdx = this.currentMatchIdx;

    this.setCodeText(val.slice(0, hit.start) + r + val.slice(hit.end), true, "🔍 Замена в коде");
    if (this.searchMatches.length > 0) {
      this.currentMatchIdx = nextIdx % this.searchMatches.length;
      const countBadge = document.getElementById("ed-match-count");
      if (countBadge) countBadge.innerText = `${this.currentMatchIdx + 1} / ${this.searchMatches.length}`;
      this.updateHighlight();
      this.scrollToActiveMatch();
    }
    this.syncWithBackend(false);
  },

  replaceAll() {
    if (this.isReadOnly) return;
    const q = document.getElementById("ed-find-inp").value;
    const r = document.getElementById("ed-replace-inp").value;
    const regexChk = document.getElementById("ed-regex-chk");
    const useRegex = regexChk ? regexChk.checked : false;
    if (!q) return;
    const ta = document.getElementById("inp-batch-sql");
    try {
      const pattern = useRegex ? q : q.replace(/[.*+?^${}()|[\]\\]/g, "\\$&");
      const rx = new RegExp(pattern, "gi");
      this.setCodeText(ta.value.replace(rx, r), true, "🔍 Замена всех совпадений");
      this.syncWithBackend(false);
    } catch (err) {
      alert("Ошибка регулярного выражения: " + err.message);
    }
  },

  focusFinalMartOnGraph() {
    const nodes = (App.state && App.state.nodes) ? App.state.nodes : {};
    const edges = (App.state && App.state.edges) ? App.state.edges : [];
    const allIds = Object.keys(nodes);
    if (!allIds.length) return;

    const tableIds = allIds.filter((id) => nodes[id].node_type === "table");
    const hasOutgoingToOtherTable = new Set(
      edges
        .filter((e) => nodes[e.from] && nodes[e.to] && nodes[e.from].owner_table !== nodes[e.to].owner_table)
        .map((e) => nodes[e.from].owner_table)
    );
    const sinkMarts = tableIds.filter((id) => !hasOutgoingToOtherTable.has(id));
    const finalMartId = sinkMarts.length
      ? sinkMarts[sinkMarts.length - 1]
      : (tableIds.length ? tableIds[tableIds.length - 1] : allIds[allIds.length - 1]);

    App.selectedNodeId = finalMartId;
    if (window.GraphDetective) {
      GraphDetective.lockedTargetTable = finalMartId;
      GraphDetective.syncBarUI();
    }
    GraphTab.render();
    InspectorTab.render();
    if (window.GraphCanvas) {
      GraphCanvas.panToNode(finalMartId);
    }
  },

  async syncWithBackend(switchToGraph = false) {
    clearTimeout(this._syncTimer);
    this._syncTimer = null;
    const ta = document.getElementById("inp-batch-sql");
    const raw = ta ? ta.value : "";
    const dialect =
      document.getElementById("top-dialect-select")?.value ||
      document.getElementById("global-sql-dialect")?.value ||
      "postgres";
    const res = await App.apiPost("/api/sync_script", {
      raw_sql: raw,
      dialect: dialect,
      _silent: !switchToGraph,
    });
    if (res.error) {
      if (switchToGraph) App.showToast("⛔ " + res.error);
      return;
    }

    App.state = res;
    if (!switchToGraph) {
      this.updateHighlight();
      const outlineEl = document.getElementById("workspace-outline-list");
      const prevScroll = outlineEl ? outlineEl.scrollTop : 0;
      if (this.renderOutline) this.renderOutline();
      if (outlineEl) outlineEl.scrollTop = prevScroll;
      if (window.ProjectSidebar) ProjectSidebar.render();
      return;
    }

    const errs = (res.script_outline || []).filter((x) => x.kind === "error");
    if (errs.length > 0) {
      if (this.renderOutline) this.renderOutline();
      App.showToast(`⛔ В скрипте синтаксическая ошибка (${errs.length} шт.). Исправьте её перед переходом к графу.`);
      return;
    }

    const nodes = res.nodes || {};
    const nodeIds = Object.keys(nodes);
    if (nodeIds.length > 0) {
      const calcIds = nodeIds.filter((id) => nodes[id].node_type !== "staging");
      App.selectedNodeId = calcIds.length > 0 ? calcIds[calcIds.length - 1] : nodeIds[nodeIds.length - 1];
      if (window.GraphDetective) {
        GraphDetective.lockedTargetTable = App.selectedNodeId;
      }
    }
    if (window.GraphTab) {
      GraphTab.manualPositions = {};
    }

    this.setReadOnly(true);
    App.switchTab("graph");

    setTimeout(() => {
      if (window.GraphCanvas && App.selectedNodeId) {
        GraphCanvas.panToNode(App.selectedNodeId);
      }
    }, 40);
  },

  async syncAndGoToGraph() {
    if (window.DiffTab && DiffTab.resetTargetDialect) {
      DiffTab.resetTargetDialect();
    }
    if (this.isReadOnly) {
      App.switchTab("graph");
      setTimeout(() => this.focusFinalMartOnGraph(), 50);
      return;
    }
    await this.syncWithBackend(true);
  },

  async _writeClipboardText(text) {
    try {
      await navigator.clipboard.writeText(text);
    } catch (err) {
      const ta = document.createElement("textarea");
      ta.value = text;
      document.body.appendChild(ta);
      ta.select();
      document.execCommand("copy");
      document.body.removeChild(ta);
    }
  },
});