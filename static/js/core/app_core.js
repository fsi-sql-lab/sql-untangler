// Файл: static/js/core/app_core.js
window.App = {
  state: null,
  selectedNodeId: null,
  theme: localStorage.getItem("sqluntangler_theme") || "light",
  layoutDir: localStorage.getItem("sqluntangler_layout_dir") || "LR",
  detectiveReports: JSON.parse(localStorage.getItem("sqlu_det_reports") || "[]"),
  synthReports: JSON.parse(localStorage.getItem("sqlu_synth_reports") || "[]"),
  _loadingCount: 0,
  _loadingTimer: null,

  _isValidState(res) {
    return Boolean(
      res &&
      typeof res === "object" &&
      !res.error &&
      res.nodes &&
      typeof res.nodes === "object" &&
      !Array.isArray(res.nodes)
    );
  },

  showLoading(msg = "⏳ Выполнение запроса и пересчёт графа...") {
    this._loadingCount++;
    const ov = document.getElementById("loading-overlay");
    const txt = document.getElementById("loading-overlay-text");
    if (txt) txt.innerText = window.I18n ? I18n.trText(msg) : msg;
    clearTimeout(this._loadingTimer);
    this._loadingTimer = setTimeout(() => {
      if (this._loadingCount > 0 && ov) {
        ov.style.display = "flex";
      }
    }, 120);
  },

  hideLoading(forceReset = false) {
    if (forceReset) {
      this._loadingCount = 0;
    } else {
      this._loadingCount = Math.max(0, this._loadingCount - 1);
    }
    if (this._loadingCount === 0) {
      clearTimeout(this._loadingTimer);
      const ov = document.getElementById("loading-overlay");
      if (ov) ov.style.display = "none";
    }
  },

  async apiPost(path, payload = {}) {
    const skipOverlay =
      path === "/api/eval_drop" ||
      path === "/api/preview_format" ||
      Boolean(payload && payload._silent);
    if (!skipOverlay) {
      const msg =
        path === "/api/sync_script"
          ? "⏳ Разбор SQL, построение графа и расчёт данных в DuckDB..."
          : path === "/api/run_detective"
          ? "🕵️ Сыщик анализирует трассу данных в DuckDB..."
          : "⏳ Пересчёт графа и обновление состояния...";
      this.showLoading(msg);
    }
    try {
      const res = await fetch(path, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify(payload),
      });
      if (!res.ok) {
        let errData = null;
        try {
          errData = await res.json();
        } catch (e) {}
        const errMsg =
          errData && errData.error
            ? errData.error
            : `Ошибка сервера (${res.status} ${res.statusText})`;
        if (!skipOverlay) {
          this.showToast("⛔ " + errMsg);
        }
        return errData && errData.error
          ? errData
          : { error: errMsg, _http_error: true, status: res.status };
      }
      return await res.json();
    } catch (err) {
      const netMsg =
        "🔌 Нет связи с сервером SQLUntangler (:8090). Проверьте, что запущен python server.py!";
      if (!skipOverlay) {
        this.showToast(netMsg);
      }
      return { error: netMsg, _network_error: true };
    } finally {
      if (!skipOverlay) {
        this.hideLoading();
      }
    }
  },

  async init() {
    if (window.I18n) I18n.init();
    this.applySavedTheme();
    this.updateDirButtonsUI();
    this.setupSplitters();
    GraphTab.initEvents();
    EditorTab.initMultiCursorEvents();
    if (window.ProjectSidebar) ProjectSidebar.init();
    const initState = await this.apiPost("/api/state", { layout_dir: this.layoutDir });
    if (this._isValidState(initState)) {
      this.state = initState;
    } else {
      this.state = { nodes: {}, edges: [], queries: {}, script_outline: [], execution: {} };
    }
    if (window.ProjectSidebar && this.state.active_project) ProjectSidebar.applyLoadedProjectContext(this.state);
    const savedFmt = localStorage.getItem("sqlu_fmt_config");
    if (savedFmt) {
      try {
        const parsedFmt = JSON.parse(savedFmt);
        if (parsedFmt && typeof parsedFmt === "object") {
          this.state.fmt_config = Object.assign({}, this.state.fmt_config || {}, parsedFmt);
        }
      } catch (e) {}
    }
    EditorTab.initFromState();
    this.updateReportsBadge();
    this.renderAll();

    document.addEventListener("click", (e) => {
      if (!e.target.closest("#col-autocomplete-popup") && !e.target.closest(".ac-trigger-input")) {
        this.hideAutocomplete();
      }
      if (!e.target.closest(".graph-gear-wrap")) {
        const pop = document.getElementById("graph-gear-popover");
        if (pop) pop.style.display = "none";
      }
    });
  },

  toggleGraphGearMenu(e) {
    if (e) e.stopPropagation();
    const pop = document.getElementById("graph-gear-popover");
    if (!pop) return;
    pop.style.display = pop.style.display === "flex" ? "none" : "flex";
  },

  saveReportsToStorage() {
    try {
      localStorage.setItem("sqlu_det_reports", JSON.stringify(this.detectiveReports));
    } catch (e) {}
    this.updateReportsBadge();
    if (window.ProjectSidebar) {
      ProjectSidebar.scheduleUiStateSave(true);
    }
  },

  saveSynthReportsToStorage() {
    try {
      localStorage.setItem("sqlu_synth_reports", JSON.stringify(this.synthReports || []));
    } catch (e) {}
    this.updateSynthReportsBadge();
    if (window.ProjectSidebar) {
      ProjectSidebar.scheduleUiStateSave(true);
    }
  },

  updateSynthReportsBadge() {
    const cnt = Array.isArray(this.synthReports) ? this.synthReports.length : 0;
    const b = document.getElementById("synth-reports-count-badge");
    if (b) b.innerText = String(cnt);
  },

  updateReportsBadge() {
    const b = document.getElementById("diff-reports-count-badge");
    if (b) b.innerText = String(this.detectiveReports.length);
  },

  showToast(msg) {
    const box = document.getElementById("toast-box");
    if (!box) return;
    box.innerText = window.I18n ? I18n.trText(msg) : msg;
    box.classList.remove("toast-hidden");
    clearTimeout(this._toastTimer);
    this._toastTimer = setTimeout(() => box.classList.add("toast-hidden"), 3600);
  },

  toast(msg) {
    this.showToast(msg);
  },

  applySavedTheme() {
    document.documentElement.setAttribute("data-theme", this.theme);
    const btn = document.getElementById("theme-btn");
    if (btn) btn.innerText = this.theme === "light" ? "🌙 Тёмная тема" : "☀️ Светлая тема";
  },

  toggleTheme() {
    this.theme = this.theme === "light" ? "dark" : "light";
    localStorage.setItem("sqluntangler_theme", this.theme);
    this.applySavedTheme();
  },

  updateDirButtonsUI() {
    const lr = document.getElementById("dir-btn-LR");
    const tb = document.getElementById("dir-btn-TB");
    if (lr) lr.classList.toggle("active", this.layoutDir === "LR");
    if (tb) tb.classList.toggle("active", this.layoutDir === "TB");
  },

  async setLayoutDir(dir) {
    const nextDir = dir === "TB" ? "TB" : "LR";
    const res = await this.apiPost("/api/set_layout_dir", { direction: nextDir });
    if (!this._isValidState(res)) return;
    this.layoutDir = nextDir;
    localStorage.setItem("sqluntangler_layout_dir", this.layoutDir);
    GraphTab.manualPositions = {};
    this.updateDirButtonsUI();
    this.state = res;
    this.renderAll();
  },

  async changeDialect(newDialect) {
    if (window.EditorTab && EditorTab.isReadOnly) {
      this.renderAll();
      return this.showToast("🔒 Диалект входного SQL зафиксирован (Read-Only). Нажмите «✏️ Редактировать начальное условие».");
    }
    const res = await this.apiPost("/api/set_dialect", { dialect: newDialect });
    if (!this._isValidState(res)) {
      this.renderAll();
      return;
    }
    GraphTab.manualPositions = {};
    if (window.DiffTab && DiffTab.resetTargetDialect) {
      DiffTab.resetTargetDialect();
    }
    this.state = res;
    this.renderAll();
    this.showToast(this.state.last_log || `🌐 Диалект: ${newDialect}`);
  },

  async setLayoutAlgo(algo) {
    const res = await this.apiPost("/api/set_layout_algo", { algo });
    const pop = document.getElementById("graph-gear-popover");
    if (pop) pop.style.display = "none";
    if (!this._isValidState(res)) return;
    GraphTab.manualPositions = {};
    this.state = res;
    this.renderAll();
    if (window.GraphCanvas) {
      setTimeout(() => GraphCanvas.centerViewOnNodes(), 30);
    }
  },

  switchTab(tabId) {
    if (window.GraphDetective && GraphDetective.hideSuggestionsDropdown) {
      GraphDetective.hideSuggestionsDropdown();
    }
    if (window.ProjectSidebar && ProjectSidebar.closeNotePopover) {
      ProjectSidebar.closeNotePopover();
    }
    if ((tabId === "graph" || tabId === "diff") && window.EditorTab && !EditorTab.isReadOnly) {
      return this.showToast("🔒 Сначала нажмите «🧶 Применить и перейти к Графу ➔», чтобы зафиксировать скрипт.");
    }
    document.querySelectorAll(".tab-btn").forEach((b) => b.classList.remove("active"));
    document.querySelectorAll(".tab-pane").forEach((p) => p.classList.remove("active"));
    document.getElementById(`tab-btn-${tabId}`).classList.add("active");
    document.getElementById(`pane-${tabId}`).classList.add("active");
    this.renderAll();

    if (window.ProjectSidebar) {
      ProjectSidebar.render();
      ProjectSidebar.scheduleUiStateSave();
    }
  },

  renderAll() {
    if (!this.state) return;
    const el = document.getElementById("status-text");
    if (el) el.innerText = this.state.last_log || "";
    this.updateReportsBadge();
    this.updateSynthReportsBadge();

    const verBadge = document.getElementById("app-version-badge");
    if (verBadge && this.state && this.state.app_version) {
      const rv = this.state.runtime_versions || {};
      verBadge.innerText = `v${this.state.app_version}`;
      verBadge.title = `SQLUntangler v${this.state.app_version} • sqlglot ${rv.sqlglot || "?"} • duckdb ${rv.duckdb || "?"}`;
    }

    const curAlgo = (this.state && this.state.layout_algo) || "boxes";
    const algoSel = document.getElementById("layout-algo-select");
    if (algoSel) algoSel.value = curAlgo;

    const dSel = document.getElementById("top-dialect-select");
    if (dSel && this.state && this.state.dialect) {
      dSel.value = this.state.dialect;
      if (window.EditorTab) {
        dSel.disabled = EditorTab.isReadOnly;
      }
    }

    EditorTab.renderOutline();
    GraphTab.render();
    InspectorTab.render();
    DiffTab.render();
    if (window.DetectiveTab) DetectiveTab.render();
    if (window.I18n) I18n.applyToPage();

    if (window.ProjectSidebar) {
      ProjectSidebar.render();
      ProjectSidebar.scheduleUiStateSave();
    }
  },

  async clearWorkspace() {
    const res = await this.apiPost("/api/clear_workspace");
    if (!this._isValidState(res)) return;
    GraphTab.manualPositions = {};
    GraphTab.collapsedCards = {};
    GraphTab.collapsedClusters = {};
    this.selectedNodeId = null;
    this.detectiveReports = [];
    this.saveReportsToStorage();
    this.synthReports = [];
    this.saveSynthReportsToStorage();

    if (window.DiffTab && DiffTab.resetTargetDialect) {
      DiffTab.resetTargetDialect();
    }
    if (window.GraphDetective) {
      GraphDetective.clear(true);
    }
    EditorTab.setReadOnly(false);
    EditorTab.setCodeText("", false);
    this.state = res;
    if (window.GraphCanvas) {
      GraphCanvas.renderMinimap();
    }
    this.switchTab("task");
    this.renderAll();
    this.showToast("🗑️ Рабочая область, граф и отчёты полностью очищены.");
  },

  FMT_PRESETS: {
    river: {
      preset: "river",
      align_mode: "right_column",
      keyword_case: "lower",
      identifier_case: "lower",
      comma_style: "trailing",
      select_wrap_mode: "smart",
      select_first_col_newline: false,
      join_on_align: "under_join",
      case_style: "staircase",
      group_order_align: "under_cols",
      logic_op_style: "leading",
      cte_indent: 6,
      max_line_len: 100,
    },
    classic_ide: {
      preset: "classic_ide",
      align_mode: "left_standard",
      keyword_case: "upper",
      identifier_case: "preserve",
      comma_style: "trailing",
      select_wrap_mode: "always_newline",
      select_first_col_newline: true,
      join_on_align: "indent_4",
      case_style: "flat",
      group_order_align: "indent_4",
      logic_op_style: "leading",
      cte_indent: 4,
      max_line_len: 100,
    },
    dbt_leading: {
      preset: "dbt_leading",
      align_mode: "left_standard",
      keyword_case: "lower",
      identifier_case: "lower",
      comma_style: "leading",
      select_wrap_mode: "always_newline",
      select_first_col_newline: true,
      join_on_align: "indent_4",
      case_style: "flat",
      group_order_align: "indent_4",
      logic_op_style: "leading",
      cte_indent: 4,
      max_line_len: 100,
    },
    compact: {
      preset: "compact",
      align_mode: "left_standard",
      keyword_case: "upper",
      identifier_case: "lower",
      comma_style: "trailing",
      select_wrap_mode: "smart",
      select_first_col_newline: false,
      join_on_align: "inline",
      case_style: "flat",
      group_order_align: "under_cols",
      logic_op_style: "leading",
      cte_indent: 2,
      max_line_len: 180,
    },
  },

  _populateFormatModalControls(cfg) {
    const c = Object.assign({}, this.FMT_PRESETS.river, cfg || {});
    const setVal = (id, val) => {
      const el = document.getElementById(id);
      if (el) el.value = String(val);
    };
    setVal("fmt-align-mode", c.align_mode || "right_column");
    setVal("fmt-kw-case", c.keyword_case || "lower");
    setVal("fmt-ident-case", c.identifier_case || "lower");
    setVal("fmt-comma-style", c.comma_style || "trailing");
    setVal("fmt-select-wrap", c.select_wrap_mode || "smart");
    setVal("fmt-select-first-nl", c.select_first_col_newline ? "newline" : "same_line");
    setVal("fmt-join-on-align", c.join_on_align || "under_join");
    setVal("fmt-case-style", c.case_style || "staircase");
    setVal("fmt-group-order-align", c.group_order_align || "under_cols");
    setVal("fmt-logic-op-style", c.logic_op_style || "leading");
    setVal("fmt-cte-indent", c.cte_indent || 6);
    setVal("fmt-max-len", c.max_line_len || 100);
    this._highlightActivePresetBtn(c.preset || "custom");
  },

  _readFormatModalControls() {
    const getVal = (id, defVal) => {
      const el = document.getElementById(id);
      return el && el.value !== undefined && el.value !== "" ? el.value : defVal;
    };
    const cfg = {
      align_mode: getVal("fmt-align-mode", "right_column"),
      keyword_case: getVal("fmt-kw-case", "lower"),
      identifier_case: getVal("fmt-ident-case", "lower"),
      comma_style: getVal("fmt-comma-style", "trailing"),
      select_wrap_mode: getVal("fmt-select-wrap", "smart"),
      select_first_col_newline: getVal("fmt-select-first-nl", "same_line") === "newline",
      join_on_align: getVal("fmt-join-on-align", "under_join"),
      case_style: getVal("fmt-case-style", "staircase"),
      group_order_align: getVal("fmt-group-order-align", "under_cols"),
      logic_op_style: getVal("fmt-logic-op-style", "leading"),
      cte_indent: parseInt(getVal("fmt-cte-indent", "6"), 10) || 6,
      max_line_len: Math.max(80, Math.min(200, parseInt(getVal("fmt-max-len", "100"), 10) || 100)),
    };
    cfg.preset = this._detectMatchingPreset(cfg);
    return cfg;
  },

  _detectMatchingPreset(cfg) {
    const keys = [
      "align_mode", "keyword_case", "identifier_case", "comma_style",
      "select_wrap_mode", "select_first_col_newline", "join_on_align",
      "case_style", "group_order_align", "logic_op_style", "cte_indent", "max_line_len",
    ];
    for (const [pName, pObj] of Object.entries(this.FMT_PRESETS)) {
      if (keys.every((k) => pObj[k] === cfg[k])) {
        return pName;
      }
    }
    return "custom";
  },

  _highlightActivePresetBtn(presetName) {
    ["river", "classic_ide", "dbt_leading", "compact"].forEach((p) => {
      const btn = document.getElementById(`fmt-preset-btn-${p}`);
      if (btn) btn.classList.toggle("active", p === presetName);
    });
    const labels = {
      river: "🌊 Река",
      classic_ide: "📐 Классический IDE",
      dbt_leading: "🧱 Стиль dbt",
      compact: "🗜️ Компактный",
      custom: "🎛️ Пользовательский",
    };
    const badge = document.getElementById("fmt-preview-preset-badge");
    if (badge) badge.innerText = labels[presetName] || labels.custom;
  },

  selectFormatPreset(presetName) {
    const pObj = this.FMT_PRESETS[presetName];
    if (!pObj) return;
    this._populateFormatModalControls(pObj);
    this.updateFormatLivePreview();
  },

  onFormatControlChange() {
    const cfg = this._readFormatModalControls();
    this._highlightActivePresetBtn(cfg.preset);
    this.updateFormatLivePreview();
  },

  async updateFormatLivePreview() {
    const box = document.getElementById("fmt-live-preview-box");
    if (!box) return;
    const cfg = this._readFormatModalControls();
    try {
      const res = await this.apiPost("/api/preview_format", { config: cfg });
      if (res && res.preview_sql) {
        box.innerHTML = window.EditorTab ? EditorTab.colorizeSql(res.preview_sql) : this.esc(res.preview_sql);
      }
    } catch (e) {}
  },

  openFormatModal() {
    let savedCfg = null;
    try {
      savedCfg = JSON.parse(localStorage.getItem("sqlu_fmt_config") || "null");
    } catch (e) {}
    const cfg = Object.assign(
      {},
      this.FMT_PRESETS.river,
      (this.state && this.state.fmt_config) || {},
      savedCfg || {}
    );
    this._populateFormatModalControls(cfg);
    document.getElementById("fmt-modal-backdrop").style.display = "flex";
    this.updateFormatLivePreview();
  },

  closeFormatModal() {
    document.getElementById("fmt-modal-backdrop").style.display = "none";
  },

  async applyFormatSettings() {
    const cfg = this._readFormatModalControls();
    try {
      localStorage.setItem("sqlu_fmt_config", JSON.stringify(cfg));
    } catch (e) {}
    this.closeFormatModal();
    await EditorTab.formatSql(cfg);
  },

  getColumnType(tableOrNodeId, colName, ownerTable = "") {
    if (!colName || !this.state || !this.state.execution) return "";
    const execMap = this.state.execution;
    const cLow = String(colName).toLowerCase();
    const tRaw = String(tableOrNodeId || "").trim();
    const tLow = tRaw.toLowerCase();
    const candidates = [tRaw, tLow];
    if (ownerTable && tLow && !tLow.includes("::cte::")) {
      candidates.unshift(`${ownerTable}::cte::${tLow}`);
    }
    for (const key of candidates) {
      const ex = execMap[key];
      const typesMap = ex && ex.column_types;
      if (!typesMap) continue;
      if (typesMap[colName]) return String(typesMap[colName]);
      for (const [k, v] of Object.entries(typesMap)) {
        if (k.toLowerCase() === cLow) return String(v);
      }
    }
    return "";
  },

  formatShortType(rawType) {
    if (!rawType) return "";
    const up = String(rawType).toUpperCase().trim();
    if (up === "INTEGER") return "INT";
    if (up === "BOOLEAN") return "BOOL";
    if (up === "DOUBLE") return "DOUBLE";
    if (up === "TIMESTAMP WITH TIME ZONE") return "TIMESTAMPTZ";
    if (up.startsWith("VARCHAR")) return "VARCHAR";
    return up;
  },

  bindColumnAutocomplete(inputEl, nodeId, useOutputCols = false) {
    if (!inputEl) return;
    inputEl.setAttribute("autocomplete", "off");
    inputEl.setAttribute("autocorrect", "off");
    inputEl.setAttribute("autocapitalize", "off");
    inputEl.setAttribute("spellcheck", "false");
    const showPopup = () => {
      const popup = document.getElementById("col-autocomplete-popup");
      const node = (this.state && this.state.nodes && this.state.nodes[nodeId]) ? this.state.nodes[nodeId] : null;
      if (!popup || !node) return;

      const sourceList = useOutputCols
        ? (node.output_columns ? node.output_columns : [])
        : (node.available_columns ? node.available_columns : []);
      if (!sourceList.length) {
        popup.style.display = "none";
        return;
      }

      const val = inputEl.value;
      const caret = inputEl.selectionStart !== null ? inputEl.selectionStart : val.length;
      const beforeCaret = val.slice(0, caret);
      const tokenMatch = beforeCaret.match(/([a-zA-Z0-9_.]*)$/);
      const token = tokenMatch ? tokenMatch[1].toLowerCase() : "";

      const filtered = sourceList.filter(
        (c) => c.expr.toLowerCase().includes(token) || c.column.toLowerCase().includes(token)
      );
      if (!filtered.length) {
        popup.style.display = "none";
        return;
      }

      const rect = inputEl.getBoundingClientRect();
      popup.style.left = `${rect.left}px`;
      popup.style.top = `${Math.min(window.innerHeight - 220, rect.bottom + 4)}px`;
      popup.style.display = "block";

      const ownerTbl = node.owner_table || "";
      popup.innerHTML = filtered
        .slice(0, 18)
        .map((c) => {
          const fullT = this.getColumnType(useOutputCols ? nodeId : c.source_table, c.column, ownerTbl);
          const shortT = this.formatShortType(fullT);
          const typeHtml = shortT
            ? `<span class="col-type-badge" title="${this.esc(fullT)}">${this.esc(shortT)}</span>`
            : "";
          return `
        <div class="ac-item" data-expr="${this.esc(c.expr)}" onmousedown="event.preventDefault(); App.applyAutocompleteItem(this.getAttribute('data-expr'))">
          <span><b>${this.esc(c.expr)}</b> ${typeHtml}</span>
          <span class="muted-note">${this.esc(c.source_table)}</span>
        </div>`;
        })
        .join("");
      this._acTargetInput = inputEl;
      this._acTokenLen = token.length;
    };

    inputEl.addEventListener("input", showPopup);
    inputEl.addEventListener("focus", showPopup);
    inputEl.addEventListener("blur", () => {
      setTimeout(() => {
        const popup = document.getElementById("col-autocomplete-popup");
        if (popup) popup.style.display = "none";
      }, 180);
    });
  },

  applyAutocompleteItem(expr) {
    const inp = this._acTargetInput;
    if (!inp || !expr) return;
    const val = inp.value;
    const caret = inp.selectionStart !== null ? inp.selectionStart : val.length;
    const tokLen = this._acTokenLen || 0;
    const before = val.slice(0, Math.max(0, caret - tokLen));
    const after = val.slice(caret);
    inp.value = before + expr + after;
    const newPos = before.length + expr.length;
    inp.focus();
    inp.setSelectionRange(newPos, newPos);
    this.hideAutocomplete();
  },

  hideAutocomplete() {
    const pop = document.getElementById("col-autocomplete-popup");
    if (pop) pop.style.display = "none";
  },

  setupSplitters() {
    const vSplit = document.getElementById("graph-splitter");
    const insp = document.getElementById("inspector-panel");
    const savedW = localStorage.getItem("sqluntangler_insp_w");
    if (savedW && insp) insp.style.width = savedW + "px";

    if (vSplit && insp) {
      let dragV = false;
      vSplit.onmousedown = (e) => { e.preventDefault(); dragV = true; };
      window.addEventListener("mousemove", (e) => {
        if (!dragV) return;
        const w = Math.min(window.innerWidth * 0.72, Math.max(310, window.innerWidth - e.clientX));
        insp.style.width = `${Math.round(w)}px`;
        localStorage.setItem("sqluntangler_insp_w", Math.round(w));
      });
      window.addEventListener("mouseup", () => { dragV = false; });
    }

    const hSplit = document.getElementById("insp-h-splitter");
    const topSec = document.getElementById("inspector-top-sec");
    if (hSplit && topSec && insp) {
      let dragH = false;
      hSplit.onmousedown = (e) => { e.preventDefault(); dragH = true; };
      window.addEventListener("mousemove", (e) => {
        if (!dragH) return;
        const rect = insp.getBoundingClientRect();
        topSec.style.height = `${Math.min(rect.height - 140, Math.max(140, e.clientY - rect.top))}px`;
      });
      window.addEventListener("mouseup", () => { dragH = false; });
    }

    const logSplit = document.getElementById("graph-log-splitter");
    const logPanel = document.getElementById("graph-log-panel");
    const leftCol = document.getElementById("graph-left-col");
    if (logSplit && logPanel && leftCol) {
      let dragLog = false;
      logSplit.onmousedown = (e) => { e.preventDefault(); dragLog = true; };
      window.addEventListener("mousemove", (e) => {
        if (!dragLog) return;
        const rect = leftCol.getBoundingClientRect();
        const newH = Math.min(rect.height * 0.55, Math.max(70, rect.bottom - e.clientY));
        logPanel.style.height = `${Math.round(newH)}px`;
        if (window.GraphCanvas) GraphCanvas.adjustDockPositionAboveHistory();
      });
      window.addEventListener("mouseup", () => { dragLog = false; });
    }
  },

  esc(s) {
    return String(s)
      .replace(/&/g, "&amp;")
      .replace(/</g, "&lt;")
      .replace(/>/g, "&gt;")
      .replace(/"/g, "&quot;");
  },
};

window.addEventListener("DOMContentLoaded", () => App.init());