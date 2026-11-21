// Файл: static/js/graph/graph_detective.js
// Панель Сыщика:
// - Разноцветная независимая подсветка алиасов таблиц ([o], [c], [ch]) на карточках узлов + ореол карточек-источников и линий связи
// - Поддержка всех 4 режимов Сыщика (включая 4-й статический режим без данных)
// - Полное подавление нативного автокомплита браузера на полях условий
// - Копируемый баннер ошибок вместо блокирующего alert()
// - Мгновенная вставка подсказок по клику (data-val) и сохранение отчётов.

window.GraphDetective = {
  detectiveResult: null,
  activeAliasesByNode: {},
  lockedTargetTable: null,
  lastRunParams: null,
  lastErrorText: "",

  ALIAS_PALETTE: [
    { idx: 0, color: "#2563eb", bg: "rgba(37, 99, 235, 0.16)", border: "#3b82f6" }, // Синий (FROM)
    { idx: 1, color: "#059669", bg: "rgba(5, 150, 105, 0.18)", border: "#10b981" }, // Изумрудный (JOIN 1)
    { idx: 2, color: "#7c3aed", bg: "rgba(124, 58, 237, 0.18)", border: "#8b5cf6" }, // Фиолетовый (JOIN 2)
    { idx: 3, color: "#d97706", bg: "rgba(217, 119, 6, 0.20)", border: "#f59e0b" }, // Янтарный (JOIN 3)
    { idx: 4, color: "#e11d48", bg: "rgba(225, 29, 72, 0.18)", border: "#f43f5e" }, // Малиновый (JOIN 4)
    { idx: 5, color: "#0891b2", bg: "rgba(8, 145, 178, 0.18)", border: "#06b6d4" }, // Бирюзовый (JOIN 5)
  ],

  _disableNativeAutocomplete(inputEl) {
    if (!inputEl) return;
    inputEl.setAttribute("autocomplete", "off");
    inputEl.setAttribute("autocorrect", "off");
    inputEl.setAttribute("autocapitalize", "off");
    inputEl.setAttribute("spellcheck", "false");
  },

  _getAliasColorObj(nodeId, alias) {
    if (!alias) return this.ALIAS_PALETTE[0];
    const alLow = alias.toLowerCase();
    const nodes = (App.state && App.state.nodes) ? App.state.nodes : {};
    const node = nodes[nodeId];
    const orderedAliases = [];
    if (node) {
      if (node.from_source && node.from_source.alias) {
        orderedAliases.push(node.from_source.alias.toLowerCase());
      }
      for (const j of node.joins || []) {
        if (j.alias && !orderedAliases.includes(j.alias.toLowerCase())) {
          orderedAliases.push(j.alias.toLowerCase());
        }
      }
    }
    let idx = orderedAliases.indexOf(alLow);
    if (idx === -1) {
      let hash = 0;
      for (let i = 0; i < alLow.length; i++) hash = (hash * 31 + alLow.charCodeAt(i)) % 997;
      idx = hash;
    }
    return this.ALIAS_PALETTE[idx % this.ALIAS_PALETTE.length];
  },

  _resolveSourceNodeId(consumerNodeId, rawTableName) {
    if (!rawTableName) return null;
    const nodes = (App.state && App.state.nodes) ? App.state.nodes : {};
    const edges = (App.state && App.state.edges) ? App.state.edges : [];
    const cleanRaw = String(rawTableName).replace(/["`[\]]/g, "").trim();
    const tLow = cleanRaw.toLowerCase();
    const tShort = tLow.includes(".") ? tLow.split(".").pop() : tLow;

    const consumerNode = nodes[consumerNodeId];
    if (consumerNode && consumerNode.owner_table) {
      const cteCandidate1 = `${consumerNode.owner_table}::cte::${tLow}`;
      if (nodes[cteCandidate1]) return cteCandidate1;
      const cteCandidate2 = `${consumerNode.owner_table}::cte::${tShort}`;
      if (nodes[cteCandidate2]) return cteCandidate2;
    }

    if (nodes[cleanRaw]) return cleanRaw;
    if (nodes[tLow]) return tLow;
    if (nodes[tShort]) return tShort;

    for (const e of edges) {
      if (e.to === consumerNodeId && nodes[e.from]) {
        const srcNode = nodes[e.from];
        const srcTitleLow = String(srcNode.title || "").toLowerCase();
        const srcIdLow = e.from.toLowerCase();
        if (
          srcIdLow === tLow ||
          srcIdLow === tShort ||
          srcTitleLow === tLow ||
          srcTitleLow === tShort ||
          srcIdLow.endsWith(`::cte::${tShort}`)
        ) {
          return e.from;
        }
      }
    }

    for (const [nid, nObj] of Object.entries(nodes)) {
      const nidLow = nid.toLowerCase();
      const titleLow = String(nObj.title || "").toLowerCase();
      if (nidLow === tLow || nidLow === tShort || titleLow === tLow || titleLow === tShort) {
        return nid;
      }
    }
    return null;
  },

  getActiveAliasHighlights() {
    const nodeHalos = {};
    const edgeHighlights = {};
    const nodes = (App.state && App.state.nodes) ? App.state.nodes : {};
    const collapsedClusters = (window.GraphTab && GraphTab.collapsedClusters) ? GraphTab.collapsedClusters : {};

    const resolveVisibleId = (nid) => {
      const n = nodes[nid];
      if (!n) return nid;
      if (n.node_type === "cte" && collapsedClusters[n.owner_table]) {
        return n.owner_table;
      }
      return nid;
    };

    for (const [consumerNid, aliasMap] of Object.entries(this.activeAliasesByNode || {})) {
      const consumerNode = nodes[consumerNid];
      if (!consumerNode || !aliasMap) continue;

      const bindings = [];
      if (consumerNode.from_source && consumerNode.from_source.alias) {
        const fromTables =
          Array.isArray(consumerNode.from_source.source_tables) && consumerNode.from_source.source_tables.length
            ? consumerNode.from_source.source_tables
            : consumerNode.from_source.table
            ? [consumerNode.from_source.table]
            : [];
        bindings.push({
          aliasLow: consumerNode.from_source.alias.toLowerCase(),
          aliasDisp: consumerNode.from_source.alias,
          tables: fromTables,
        });
      }
      for (const j of consumerNode.joins || []) {
        if (j.alias) {
          const jTables =
            Array.isArray(j.source_tables) && j.source_tables.length
              ? j.source_tables
              : j.table
              ? [j.table]
              : [];
          bindings.push({
            aliasLow: j.alias.toLowerCase(),
            aliasDisp: j.alias,
            tables: jTables,
          });
        }
      }

      for (const b of bindings) {
        if (!aliasMap[b.aliasLow]) continue;
        const pal = this._getAliasColorObj(consumerNid, b.aliasLow);
        for (const rawTbl of b.tables) {
          const srcNid = this._resolveSourceNodeId(consumerNid, rawTbl);
          if (!srcNid) continue;

          const visSrcId = resolveVisibleId(srcNid);
          const visDstId = resolveVisibleId(consumerNid);

          if (!nodeHalos[visSrcId]) nodeHalos[visSrcId] = [];
          if (!nodeHalos[visSrcId].some((h) => h.aliasLow === b.aliasLow && h.consumerNid === consumerNid)) {
            nodeHalos[visSrcId].push({
              aliasLow: b.aliasLow,
              alias: b.aliasDisp,
              consumerNid,
              pal,
            });
          }

          if (visSrcId !== visDstId) {
            const pairKey = `${visSrcId}->${visDstId}`;
            if (!edgeHighlights[pairKey]) {
              edgeHighlights[pairKey] = [];
            }
            if (!edgeHighlights[pairKey].some((eh) => eh.aliasLow === b.aliasLow)) {
              edgeHighlights[pairKey].push({
                aliasLow: b.aliasLow,
                alias: b.aliasDisp,
                pal,
              });
            }
          }
        }
      }
    }

    return { nodeHalos, edgeHighlights };
  },

  _els() {
    const modeSel = document.getElementById("graph-det-mode");
    const tblSel = document.getElementById("graph-det-table");
    const lbl =
      document.getElementById("graph-det-cond-label") ||
      document.getElementById("graph-det-param-label");
    const inp =
      document.getElementById("graph-det-cond") ||
      document.getElementById("graph-det-input");

    if (inp) {
      this._disableNativeAutocomplete(inp);
    }

    let menu = document.getElementById("det-autocomplete-menu");
    if (!menu && inp && inp.parentElement) {
      if (getComputedStyle(inp.parentElement).position === "static") {
        inp.parentElement.style.position = "relative";
      }
      menu = document.createElement("div");
      menu.id = "det-autocomplete-menu";
      menu.className = "det-autocomplete-menu";
      menu.style.display = "none";
      inp.parentElement.appendChild(menu);
    }
    return { modeSel, tblSel, lbl, inp, menu };
  },

  _getSuggestionsForNode(nodeId) {
    const nodes = (App.state && App.state.nodes) ? App.state.nodes : {};
    const execMap = (App.state && App.state.execution) ? App.state.execution : {};
    const node = nodes[nodeId];
    if (!node) return { pk_candidates: ["id"], sample_conditions: ["id = 1"] };

    const backendSugg = node.detective_suggestions || {};
    let pkList = backendSugg.pk_candidates ? [...backendSugg.pk_candidates] : [];
    let condList = backendSugg.sample_conditions ? [...backendSugg.sample_conditions] : [];

    const ex = execMap[nodeId] || {};
    const rows = ex.rows || [];
    const colsFromRows = rows.length > 0 ? Object.keys(rows[0]) : [];
    const colsFromProjs = (node.projections || []).map((p) => p.alias).filter(Boolean);
    const colsFromAvail = (node.available_columns || []).map((c) => c.column || c.expr).filter(Boolean);
    const allCols = Array.from(new Set([...colsFromRows, ...colsFromProjs, ...colsFromAvail]));

    if (pkList.length === 0 && allCols.length > 0) {
      const idCols = allCols.filter((c) => c === "id" || c.endsWith("_id") || c.endsWith("_key") || c.endsWith("_code"));
      pkList = idCols.length > 0 ? idCols.slice(0, 6) : allCols.slice(0, 5);
    }

    if (condList.length === 0) {
      for (const r of rows.slice(0, 4)) {
        for (const col of allCols.slice(0, 4)) {
          const val = r[col];
          if (val !== null && val !== undefined && String(val).trim() !== "") {
            const condStr =
              typeof val === "number" || /^-?\d+(\.\d+)?$/.test(String(val))
                ? `${col} = ${val}`
                : `${col} = '${String(val).replace(/'/g, "''")}'`;
            if (!condList.includes(condStr)) condList.push(condStr);
          }
        }
      }
      for (const wp of node.where_preds || []) {
        if (wp.sql && !condList.includes(wp.sql)) condList.push(wp.sql);
      }
      if (condList.length === 0 && allCols.length > 0) {
        allCols.slice(0, 5).forEach((c) => condList.push(`${c} = 1`));
      }
    }

    return {
      pk_candidates: pkList.slice(0, 10),
      sample_conditions: condList.slice(0, 12),
    };
  },

  syncBarUI() {
    const { modeSel, tblSel, lbl, inp } = this._els();
    if (!tblSel || !modeSel || !inp) return;

    const nodes = (App.state && App.state.nodes) ? App.state.nodes : {};
    const allIds = Object.keys(nodes);
    if (!allIds.length) {
      this.lockedTargetTable = null;
      tblSel.innerHTML = `<option value="">-- Нет таблиц --</option>`;
      inp.value = "";
      inp.placeholder = "";
      return;
    }

    if (!this.lockedTargetTable || !nodes[this.lockedTargetTable]) {
      const calcIds = allIds.filter((id) => nodes[id].node_type !== "staging");
      this.lockedTargetTable = calcIds.length ? calcIds[calcIds.length - 1] : allIds[0];
    }

    tblSel.innerHTML = allIds
      .map((id) => {
        const n = nodes[id];
        const isSel = id === this.lockedTargetTable ? "selected" : "";
        return `<option value="${App.esc(id)}" ${isSel}>${App.esc(n.title)} (${n.node_type})</option>`;
      })
      .join("");
    tblSel.value = this.lockedTargetTable;

    const mode = modeSel.value;
    const sugg = this._getSuggestionsForNode(this.lockedTargetTable);

    if (mode === "why_duplicates") {
      if (lbl) lbl.innerText = window.I18n ? I18n.trText("для поля PK:") : "для поля PK:";
      const pkEx = sugg.pk_candidates.length > 0 ? sugg.pk_candidates.slice(0, 2).join(" или ") : "id";
      inp.placeholder = window.I18n ? I18n.trText(`например: ${pkEx}`) : `например: ${pkEx}`;
    } else if (mode === "static_bottlenecks") {
      if (lbl) lbl.innerText = window.I18n ? I18n.trText("для колонки (опц.):") : "для колонки (опц.):";
      const colEx = sugg.pk_candidates.length > 0 ? sugg.pk_candidates[0] : "id";
      inp.placeholder = window.I18n
        ? I18n.trText(`например: ${colEx} (или пусто для всех)`)
        : `например: ${colEx} (или пусто для всех)`;
    } else {
      if (lbl) lbl.innerText = window.I18n ? I18n.trText("для условия:") : "для условия:";
      const sampleEx = sugg.sample_conditions.length > 0 ? sugg.sample_conditions[0] : "id = 1";
      inp.placeholder = window.I18n ? I18n.trText(`например: ${sampleEx}`) : `например: ${sampleEx}`;
    }

    this.bindAutocompleteEvents(inp, tblSel);
  },

  bindAutocompleteEvents(inp, tblSel) {
    this._disableNativeAutocomplete(inp);
    if (inp.dataset.boundAuto !== "1") {
      inp.dataset.boundAuto = "1";
      inp.addEventListener("focus", () => {
        if (this._suppressNextFocusPopup) {
          this._suppressNextFocusPopup = false;
          return;
        }
        this.showSuggestionsDropdown();
      });
      inp.addEventListener("click", () => this.showSuggestionsDropdown());
      inp.addEventListener("input", () => this.showSuggestionsDropdown());
      inp.addEventListener("keydown", (e) => {
        if (e.key === "Escape") this.hideSuggestionsDropdown();
      });
      inp.addEventListener("blur", () => {
        setTimeout(() => this.hideSuggestionsDropdown(), 180);
      });
    }
    if (tblSel && tblSel.dataset.boundSync !== "1") {
      tblSel.dataset.boundSync = "1";
      tblSel.addEventListener("mousedown", () => {
        this.hideSuggestionsDropdown();
        if (!tblSel.options.length || !tblSel.value) this.syncBarUI();
      });
    }
    if (!this._outsideClickBound) {
      this._outsideClickBound = true;
      document.addEventListener("mousedown", (e) => {
        if (!e.target.closest("#det-autocomplete-menu") && !e.target.closest("#graph-det-cond") && !e.target.closest("#graph-det-input")) {
          this.hideSuggestionsDropdown();
        }
      });
    }
  },

  showSuggestionsDropdown() {
    const { modeSel, tblSel, inp, menu } = this._els();
    if (!tblSel || !modeSel || !inp || !menu) return;

    const graphPane = document.getElementById("pane-graph");
    if (!graphPane || !graphPane.classList.contains("active") || document.activeElement !== inp) {
      menu.style.display = "none";
      return;
    }

    const nodes = (App.state && App.state.nodes) ? App.state.nodes : {};
    const activeTblId = tblSel.value || this.lockedTargetTable || Object.keys(nodes)[0];
    const targetNode = nodes[activeTblId];
    if (!targetNode) {
      menu.style.display = "none";
      return;
    }

    const mode = modeSel.value;
    const sugg = this._getSuggestionsForNode(activeTblId);
    const items =
      mode === "why_duplicates" || mode === "static_bottlenecks"
        ? sugg.pk_candidates
        : sugg.sample_conditions;

    if (!items.length) {
      menu.style.display = "none";
      return;
    }

    const headerTitle =
      mode === "why_duplicates" || mode === "static_bottlenecks"
        ? `🔑 Доступные поля в «${targetNode.title}» (кликните для подстановки):`
        : `🎯 Примеры условий для «${targetNode.title}» (кликните для подстановки):`;

    const rect = inp.getBoundingClientRect();
    const parentRect = inp.parentElement.getBoundingClientRect();
    menu.style.left = `${Math.max(0, rect.left - parentRect.left)}px`;
    menu.style.top = `${rect.bottom - parentRect.top + 3}px`;
    menu.style.minWidth = `${Math.max(260, rect.width)}px`;

    menu.innerHTML =
      `<div class="det-auto-header">${App.esc(window.I18n ? I18n.trText(headerTitle) : headerTitle)}</div>` +
      items
        .map(
          (val) => `
          <div class="det-auto-item"
               data-val="${App.esc(val)}"
               onmousedown="event.preventDefault(); event.stopPropagation(); GraphDetective.pickSuggestionFromEl(this)">
            <code>${App.esc(val)}</code>
          </div>`
        )
        .join("");

    menu.style.display = "block";
  },

  hideSuggestionsDropdown() {
    const { menu } = this._els();
    if (menu) menu.style.display = "none";
  },

  pickSuggestionFromEl(el) {
    if (!el) return;
    const val = el.getAttribute("data-val") || "";
    const { inp } = this._els();
    if (inp) {
      inp.value = val;
      this._suppressNextFocusPopup = true;
      inp.focus();
    }
    this.hideSuggestionsDropdown();
  },

  onModeChange() {
    const { inp } = this._els();
    if (inp) inp.value = "";
    this.hideSuggestionsDropdown();
    this.syncBarUI();
  },

  onTableChange() {
    const { tblSel, inp } = this._els();
    this.hideSuggestionsDropdown();
    if (tblSel && tblSel.value) {
      this.lockedTargetTable = tblSel.value;
      App.selectedNodeId = tblSel.value;
      if (inp) inp.value = "";
      GraphTab.render();
      InspectorTab.render();
      if (window.GraphCanvas) GraphCanvas.panToNode(tblSel.value);
    }
  },

  _renderVerdictBannerWithSaveBtn(verdictText) {
    const banner = document.getElementById("graph-det-verdict-banner");
    const clearBtn = document.getElementById("graph-det-clear-btn");
    if (!banner) return;
    const trVerdict = window.I18n ? I18n.trText(verdictText) : verdictText;
    const linkedHtml =
      window.GraphTab && GraphTab.linkifyNodeNamesInText
        ? GraphTab.linkifyNodeNamesInText(trVerdict)
        : App.esc(trVerdict);
    const saveLbl = window.I18n ? I18n.trText("💾 Сохранить отчёт") : "💾 Сохранить отчёт";
    banner.classList.remove("is-audit-banner");
    banner.style.display = "flex";
    banner.style.justifyContent = "space-between";
    banner.style.alignItems = "center";
    banner.style.gap = "12px";
    banner.style.borderColor = "";
    banner.style.background = "";
    banner.style.color = "";
    banner.innerHTML = `
      <span style="flex:1; user-select:text; cursor:text;">${linkedHtml}</span>
      <button class="btn-primary"
              onclick="GraphDetective.saveCurrentReport()"
              title="Сохранить этот отчёт Сыщика (вместе с текущим финальным SQL) во вкладку «3. Diff и Финал ➔ Отчёты сыщика»"
              style="flex-shrink:0; padding:3px 10px; font-size:11.5px;">
        ${App.esc(saveLbl)}
      </button>
    `;
    if (clearBtn) clearBtn.style.display = "inline-block";
  },

  _renderErrorBannerWithCopyBtn(errorText) {
    const banner = document.getElementById("graph-det-verdict-banner");
    const clearBtn = document.getElementById("graph-det-clear-btn");
    this.lastErrorText = String(errorText || "Неизвестная ошибка");
    if (!banner) return;
    banner.style.display = "flex";
    banner.style.justifyContent = "space-between";
    banner.style.alignItems = "center";
    banner.style.gap = "12px";
    banner.style.background = "var(--red-bg)";
    banner.style.borderColor = "var(--red)";
    banner.style.color = "var(--red)";
    banner.innerHTML = `
      <span style="flex:1; user-select:text; cursor:text; font-family:Consolas,monospace; font-size:12.5px; white-space:pre-wrap;">⛔ ${App.esc(this.lastErrorText)}</span>
      <button onclick="GraphDetective.copyLastError()"
              title="Скопировать полный текст ошибки в буфер обмена"
              style="flex-shrink:0; padding:3px 10px; font-size:11.5px; border:1px solid var(--red); background:var(--bg-panel); color:var(--red); font-weight:700; cursor:pointer; border-radius:6px;">
        📋 Скопировать ошибку
      </button>
    `;
    if (clearBtn) clearBtn.style.display = "inline-block";
  },

  async copyLastError() {
    const txt = this.lastErrorText || "";
    if (!txt) return;
    try {
      await navigator.clipboard.writeText(txt);
      App.showToast("📋 Текст ошибки скопирован в буфер обмена!");
    } catch (e) {
      const ta = document.createElement("textarea");
      ta.value = txt;
      document.body.appendChild(ta);
      ta.select();
      document.execCommand("copy");
      document.body.removeChild(ta);
      App.showToast("📋 Текст ошибки скопирован в буфер обмена!");
    }
  },

  async run() {
    const { modeSel, tblSel, inp } = this._els();
    if (!modeSel || !tblSel) return;
    const mode = modeSel.value;
    const targetNode = tblSel.value || this.lockedTargetTable;
    const rawInput = inp ? inp.value.trim() : "";
    if (!targetNode) return;
    this.lockedTargetTable = targetNode;

    const paramVal = rawInput ? rawInput : (mode === "why_duplicates" ? "id" : "1=1");
    const innerParams =
      mode === "why_duplicates"
        ? { target_node: targetNode, pk_cols: paramVal }
        : { target_node: targetNode, condition: paramVal };

    this.lastRunParams = { mode, targetNode, queryParam: paramVal };

    const payload = {
      tool: mode,
      tool_name: mode,
      ...innerParams,
      params: innerParams,
    };

    const res = await App.apiPost("/api/run_detective", payload);
    if (res.error) {
      this._renderErrorBannerWithCopyBtn(res.error);
      return;
    }

    this.detectiveResult = res;
    this._renderVerdictBannerWithSaveBtn(res.verdict || "");
    GraphTab.render();
    if (window.I18n) I18n.applyToPage();
  },

  async traceColumn(nodeId, colName) {
    if (!nodeId || !colName) return;
    if (
      this.detectiveResult &&
      this.detectiveResult.mode === "column_lineage" &&
      this.detectiveResult.target_node === nodeId &&
      this.detectiveResult.target_column === colName.toLowerCase()
    ) {
      this.clear();
      if (window.InspectorTab) InspectorTab.render();
      return;
    }

    const res = await App.apiPost("/api/trace_column", {
      node_id: nodeId,
      column_name: colName,
    });
    if (res.error) {
      this._renderErrorBannerWithCopyBtn(res.error);
      return;
    }

    this.lastRunParams = {
      mode: "column_lineage",
      targetNode: nodeId,
      queryParam: `Поле: ${colName}`,
    };
    this.detectiveResult = res;
    this._renderVerdictBannerWithSaveBtn(res.verdict || "");
    GraphTab.render();
    if (window.InspectorTab) InspectorTab.render();
    if (window.I18n) I18n.applyToPage();
  },

  saveCurrentReport() {
    if (!this.detectiveResult || !App.state) return;
    const res = this.detectiveResult;
    const nodes = App.state.nodes || {};
    const execMap = App.state.execution || {};
    const queries = App.state.queries || {};
    const hist = App.state.graph_history || [];

    const modeNames = {
      why_no_data: "1. Почему нет данных",
      why_duplicates: "2. Почему дубли по PK",
      why_row_present: "3. Почему запись прошла",
      static_bottlenecks: "4. Статический поиск узких мест (без данных)",
      column_lineage: "🧬 Трассировка поля (CLL)",
    };

    const mode = res.mode || (this.lastRunParams && this.lastRunParams.mode) || "why_no_data";
    const targetNid = res.target_node || (this.lastRunParams && this.lastRunParams.targetNode) || "";
    const targetTitle = (nodes[targetNid] && nodes[targetNid].title) || targetNid;
    const condStr =
      (this.lastRunParams && this.lastRunParams.queryParam) ||
      (res.target_column ? `Поле: ${res.target_column}` : "");

    const sqlParts = [];
    for (const [tbl, qSql] of Object.entries(queries)) {
      sqlParts.push(`-- Расчётная таблица / запрос: ${tbl}\nCREATE OR REPLACE TABLE ${tbl} AS\n${qSql.trim()};`);
    }
    const finalSqlSnapshot = sqlParts.join("\n\n");

    const badgeRows = [];
    for (const [nid, bInfo] of Object.entries(res.node_badges || {})) {
      const nObj = nodes[nid] || {};
      const exObj = execMap[nid] || {};
      badgeRows.push({
        node_id: nid,
        node_title: nObj.title || nid,
        node_type: nObj.node_type || "table",
        total_rows: exObj.count !== undefined ? exObj.count : null,
        status: bInfo.status || "",
        badge: bInfo.badge || "",
        detail: bInfo.detail || "",
      });
    }

    const now = new Date();
    const timeStr = now.toLocaleTimeString("ru-RU");
    const targetCount =
      execMap[targetNid] && execMap[targetNid].count !== undefined
        ? execMap[targetNid].count
        : "—";

    const reportItem = {
      id: Date.now() + "_" + Math.floor(Math.random() * 1000),
      seq: App.detectiveReports.length + 1,
      timestamp: timeStr,
      mode: mode,
      mode_title: modeNames[mode] || mode,
      target_node: targetNid,
      target_title: targetTitle,
      condition: condStr,
      verdict: res.verdict || "",
      target_rows_count: targetCount,
      graph_step_count: hist.length,
      last_graph_action: hist.length > 0 ? hist[0].description : "Исходная структура запроса (шаг #0)",
      node_badges: badgeRows,
      final_sql_snapshot: finalSqlSnapshot,
      created_iso: new Date().toISOString(),
    };

    App.detectiveReports.push(reportItem);
    App.saveReportsToStorage();
    if (window.DiffTab && DiffTab.mode === "reports") {
      DiffTab.render();
    }
    App.showToast(`💾 Отчёт #${reportItem.seq} сохранён (доступен во вкладке «3. Diff и Финал ➔ Отчёты сыщика»)!`);
  },

  clear(fullReset = false) {
    this.detectiveResult = null;
    if (fullReset) {
      this.lockedTargetTable = null;
      this.activeAliasesByNode = {};
      this.lastRunParams = null;
      const { inp } = this._els();
      if (inp) inp.value = "";
    }
    const banner = document.getElementById("graph-det-verdict-banner");
    const clearBtn = document.getElementById("graph-det-clear-btn");
    if (banner) {
      banner.style.display = "none";
      banner.innerHTML = "";
    }
    if (clearBtn) clearBtn.style.display = "none";
    if (!fullReset) GraphTab.render();
  },

  openConditionDialog({ title, initialValue = "", nodeId, onSubmit }) {
    let modal = document.getElementById("cond-helper-modal");
    if (!modal) {
      modal = document.createElement("div");
      modal.id = "cond-helper-modal";
      modal.className = "modal-backdrop";
      modal.style.zIndex = "9999";
      document.body.appendChild(modal);
    }

    const node = (App.state && App.state.nodes && App.state.nodes[nodeId]) ? App.state.nodes[nodeId] : null;
    const sugg = this._getSuggestionsForNode(nodeId);
    const suggConds = sugg.sample_conditions || [];
    const availCols = (node && node.available_columns) ? node.available_columns : [];

    const condChipsHtml = suggConds
      .map(
        (c) => `
        <span class="with-cte-chip"
              style="cursor:pointer;"
              data-val="${App.esc(c)}"
              onmousedown="event.preventDefault(); event.stopPropagation(); GraphDetective.insertIntoCondModalFromEl(this, true)">
          🎯 <code>${App.esc(c)}</code>
        </span>`
      )
      .join(" ");

    const ownerTbl = (node && node.owner_table) ? node.owner_table : "";
    const colChipsHtml = availCols
      .map((c) => {
        const expr = (c.expr || c.column) + " = ";
        const fullT = App.getColumnType(c.source_table, c.column, ownerTbl);
        const shortT = App.formatShortType(fullT);
        const tTag = shortT ? ` <span class="col-type-badge">${App.esc(shortT)}</span>` : "";
        return `
        <span class="badge-pill"
              style="cursor:pointer;"
              title="${App.esc(fullT ? `Тип: ${fullT} (${c.source_table})` : (c.source_table || ""))}"
              data-val="${App.esc(expr)}"
              onmousedown="event.preventDefault(); event.stopPropagation(); GraphDetective.insertIntoCondModalFromEl(this, false)">
          ➕ <code>${App.esc(c.expr || c.column)}</code>${tTag}
        </span>`;
      })
      .join(" ");

    modal.innerHTML = `
      <div class="modal-card" style="max-width:560px; width:92%; padding:16px;">
        <div class="card-head-row" style="margin-bottom:10px;">
          <strong style="font-size:14px;">${App.esc(title)}</strong>
          <button class="btn-icon" onclick="document.getElementById('cond-helper-modal').style.display='none'">✖</button>
        </div>
        <input id="cond-helper-input"
               autocomplete="off" autocorrect="off" autocapitalize="off" spellcheck="false"
               value="${App.esc(initialValue)}"
               placeholder="Например: o.amount > 100 или status = 'paid'"
               style="width:100%; padding:8px 10px; font-family:Consolas,monospace; font-size:13px; border:1.5px solid var(--accent); border-radius:6px; background:var(--bg-panel); color:var(--text-main); margin-bottom:10px;" />
        ${
          condChipsHtml
            ? `<div style="margin-bottom:8px;">
                 <div class="muted-note" style="margin-bottom:4px; font-size:11.5px;">💡 Готовые примеры условий по данным этого узла (кликните для подстановки):</div>
                 <div style="display:flex; flex-wrap:wrap; gap:5px;">${condChipsHtml}</div>
               </div>`
            : ""
        }
        ${
          colChipsHtml
            ? `<div style="margin-bottom:12px;">
                 <div class="muted-note" style="margin-bottom:4px; font-size:11.5px;">📋 Доступные поля узла (кликните для вставки в поле ввода):</div>
                 <div style="display:flex; flex-wrap:wrap; gap:5px; max-height:110px; overflow:auto;">${colChipsHtml}</div>
               </div>`
            : ""
        }
        <div style="display:flex; justify-content:flex-end; gap:8px;">
          <button onclick="document.getElementById('cond-helper-modal').style.display='none'">Отмена</button>
          <button class="btn-primary" id="cond-helper-submit-btn">✅ Применить условие</button>
        </div>
      </div>
    `;

    modal.style.display = "flex";
    const inp = document.getElementById("cond-helper-input");
    this._disableNativeAutocomplete(inp);
    const submitBtn = document.getElementById("cond-helper-submit-btn");

    const doConfirm = () => {
      const val = inp.value.trim();
      modal.style.display = "none";
      if (val && onSubmit) onSubmit(val);
    };

    submitBtn.onclick = doConfirm;
    inp.onkeydown = (ev) => {
      if (ev.key === "Enter") {
        ev.preventDefault();
        doConfirm();
      } else if (ev.key === "Escape") {
        modal.style.display = "none";
      }
    };
    setTimeout(() => inp.focus(), 20);
  },

  insertIntoCondModalFromEl(el, replaceAll) {
    if (!el) return;
    const str = el.getAttribute("data-val") || "";
    const inp = document.getElementById("cond-helper-input");
    if (!inp) return;
    if (replaceAll || !inp.value.trim()) {
      inp.value = str;
    } else {
      inp.value = inp.value.trimEnd() + " " + str;
    }
    inp.focus();
  },

  toggleAliasHighlight(e, nodeId, alias) {
    if (e) {
      e.preventDefault();
      e.stopPropagation();
    }
    if (!nodeId || !alias) return;
    const alLow = alias.toLowerCase();
    if (!this.activeAliasesByNode[nodeId]) {
      this.activeAliasesByNode[nodeId] = {};
    }
    if (this.activeAliasesByNode[nodeId][alLow]) {
      delete this.activeAliasesByNode[nodeId][alLow];
    } else {
      this.activeAliasesByNode[nodeId][alLow] = true;
    }
    GraphTab.render();
    if (window.I18n) I18n.applyToPage();
  },

  renderAliasBadgeHtml(nodeId, alias) {
    if (!alias) return "";
    const alLow = alias.toLowerCase();
    const isAct = Boolean(this.activeAliasesByNode[nodeId] && this.activeAliasesByNode[nodeId][alLow]);
    const pal = this._getAliasColorObj(nodeId, alLow);

    const badgeStyle = isAct
      ? `background:${pal.color}; color:#ffffff; border:1.5px solid ${pal.color}; box-shadow:0 0 0 2px ${pal.bg}; font-weight:800; padding:1px 6px; border-radius:5px; cursor:pointer;`
      : `background:${pal.bg}; color:${pal.color}; border:1.5px solid ${pal.border}; font-weight:800; padding:1px 6px; border-radius:5px; cursor:pointer;`;

    return `<span class="alias-badge ${isAct ? "active-alias" : ""}"
                  style="${badgeStyle}"
                  onmousedown="event.stopPropagation()"
                  onclick="GraphDetective.toggleAliasHighlight(event, '${App.esc(nodeId)}', '${App.esc(alLow)}')"
                  title="Кликните, чтобы подсветить все поля '${App.esc(alias)}.*', карточку таблицы-источника и линию связи своим цветом">
              [${App.esc(alias)}]
            </span>`;
  },

  highlightAliasRefsInSql(nodeId, rawSql) {
    let html = App.esc(rawSql);
    const activeMap = this.activeAliasesByNode[nodeId];
    if (!activeMap) return html;
    const activeList = Object.keys(activeMap).filter((k) => activeMap[k]);
    if (!activeList.length) return html;

    for (const alLow of activeList) {
      const pal = this._getAliasColorObj(nodeId, alLow);
      const safeAl = alLow.replace(/[.*+?^${}()|[\]\\]/g, "\\$&");
      const rx = new RegExp(`\\b(${safeAl}\\.[a-zA-Z0-9_]+)\\b`, "gi");
      html = html.replace(
        rx,
        `<span class="alias-ref-hl" style="background:${pal.bg}; color:${pal.color}; border:1px solid ${pal.border}; padding:0 4px; border-radius:4px; font-weight:800;">$1</span>`
      );
    }
    return html;
  },
};