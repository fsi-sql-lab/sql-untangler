// Файл: static/js/graph/graph_tab.js
// Отвечает за рендер карточек узлов, пилюль условий (с чекбоксом временного отключения и Ctrl/Alt+Drag копированием),
// цветных ореолов карточек-источников при клике по алиасам, автоаудит рисков запроса,
// кликабельный переход к узлам из верхнего баннера, поповер Quick Fix в 2 клика и журнал истории.
// Защищён от потери графа при сетевых сбоях и ошибках API (_applyGraphStateResponse).

window.GraphTab = {
  zoom: 1.0,
  manualPositions: {},
  collapsedCards: {},
  collapsedClusters: {},
  showAuditHighlights: true,
  focusedSubgraphNodeId: null,
  _isDraggingPred: false,
  _isCopyDrag: false,
  _activeQuickFixActions: [],
  _qfListenersBound: false,

  _isValidGraphState(res) {
    return Boolean(
      res &&
      typeof res === "object" &&
      !res.error &&
      res.nodes &&
      typeof res.nodes === "object" &&
      !Array.isArray(res.nodes)
    );
  },

  _applyGraphStateResponse(res, opts = {}) {
    if (!this._isValidGraphState(res)) {
      const errMsg = (res && res.error) ? res.error : "Не удалось обновить граф (ответ сервера не содержит узлов).";
      App.showToast("⛔ " + errMsg);
      return false;
    }
    this.closeQuickFixPopover();
    if (opts.resetManualPositions) {
      this.manualPositions = {};
    }

    if (window.GraphDetective && GraphDetective.detectiveResult) {
      GraphDetective.detectiveResult = null;
      const detBanner = document.getElementById("graph-det-verdict-banner");
      const detClearBtn = document.getElementById("graph-det-clear-btn");
      if (detBanner) {
        detBanner.classList.remove("is-audit-banner");
        detBanner.style.display = "none";
        detBanner.innerHTML = "";
      }
      if (detClearBtn) detClearBtn.style.display = "none";
    }

    App.state = res;
    if (opts.selectedNodeId && res.nodes[opts.selectedNodeId]) {
      App.selectedNodeId = opts.selectedNodeId;
    }
    if (opts.showLastLog && res.last_log) {
      App.showToast(res.last_log);
    }
    App.renderAll();
    return true;
  },

  focusNodeById(nodeId) {
    const nodes = (App.state && App.state.nodes) ? App.state.nodes : {};
    if (!nodeId || !nodes[nodeId]) return;
    const node = nodes[nodeId];

    // Если это CTE внутри свёрнутого WITH-контейнера, автоматически разворачиваем кластер
    if (node.node_type === "cte" && this.collapsedClusters[node.owner_table]) {
      delete this.collapsedClusters[node.owner_table];
    }

    App.selectedNodeId = nodeId;
    this.render();
    if (window.InspectorTab) InspectorTab.render();

    if (window.GraphCanvas && GraphCanvas.panToNode) {
      GraphCanvas.panToNode(nodeId);
    }

    const cardEl = document.querySelector(`.node-card[data-node-id="${nodeId}"]`);
    if (cardEl) {
      cardEl.classList.remove("node-Locate-pulse");
      void cardEl.offsetWidth;
      cardEl.classList.add("node-Locate-pulse");
      setTimeout(() => cardEl.classList.remove("node-Locate-pulse"), 1100);
    }
  },

  linkifyNodeNamesInText(rawText) {
    if (!rawText) return "";
    const text = String(rawText);
    const nodes = (App.state && App.state.nodes) ? App.state.nodes : {};
    const nodeEntries = Object.entries(nodes);
    if (!nodeEntries.length) return App.esc(text);

    const detBadges =
      window.GraphDetective && GraphDetective.detectiveResult && GraphDetective.detectiveResult.node_badges
        ? GraphDetective.detectiveResult.node_badges
        : {};

    const tokenToNid = new Map();
    // 1. Сначала регистрируем полные node_id (например owner::cte::name и table_name)
    for (const [nid] of nodeEntries) {
      tokenToNid.set(nid.toLowerCase(), nid);
    }
    // 2. Затем короткие title (предпочитая узлы, участвующие в текущем расследовании Сыщика)
    for (const [nid, nObj] of nodeEntries) {
      const titleLow = String(nObj.title || "").trim().toLowerCase();
      if (!titleLow) continue;
      if (!tokenToNid.has(titleLow) || detBadges[nid]) {
        tokenToNid.set(titleLow, nid);
      }
    }

    const keys = Array.from(tokenToNid.keys())
      .filter((k) => k.length >= 2)
      .sort((a, b) => b.length - a.length);
    if (!keys.length) return App.esc(text);

    const escapedAlt = keys.map((k) => k.replace(/[.*+?^${}()|[\]\\]/g, "\\$&")).join("|");
    const rx = new RegExp(`(?<![a-zA-Z0-9_])(${escapedAlt})(?![a-zA-Z0-9_])`, "gi");

    let out = "";
    let lastIdx = 0;
    let m;
    while ((m = rx.exec(text)) !== null) {
      const matchStr = m[0];
      const matchedNid = tokenToNid.get(matchStr.toLowerCase());
      if (!matchedNid) continue;
      if (m.index > lastIdx) {
        out += App.esc(text.slice(lastIdx, m.index));
      }
      const safeNidArg = App.esc(matchedNid).replace(/'/g, "\\'");
      out += `<button type="button" class="banner-node-link" onclick="GraphTab.focusNodeById('${safeNidArg}')" title="Перейти к узлу «${App.esc(matchedNid)}» на графе">🎯 ${App.esc(matchStr)}</button>`;
      lastIdx = m.index + matchStr.length;
    }
    if (lastIdx < text.length) {
      out += App.esc(text.slice(lastIdx));
    }
    return out;
  },

  toggleSubgraphFocus(e, nodeId) {
    if (e) e.stopPropagation();
    this.focusedSubgraphNodeId = this.focusedSubgraphNodeId === nodeId ? null : nodeId;
    App.selectedNodeId = nodeId;
    if (window.GraphDetective) {
      GraphDetective.lockedTargetTable = nodeId;
      const tblSel = document.getElementById("graph-det-table");
      if (tblSel) tblSel.value = nodeId;
      const inp = document.getElementById("graph-det-cond") || document.getElementById("graph-det-input");
      if (inp) inp.value = "";
      GraphDetective.syncBarUI();
    }
    this.render();
    if (window.InspectorTab) InspectorTab.render();
  },

  _computeConnectedSubgraph(startNid, edges) {
    const connected = new Set([startNid]);
    let qUp = [startNid];
    while (qUp.length) {
      const cur = qUp.shift();
      for (const e of edges) {
        if (e.to === cur && !connected.has(e.from)) {
          connected.add(e.from);
          qUp.push(e.from);
        }
      }
    }

    let qDown = [startNid];
    while (qDown.length) {
      const cur = qDown.shift();
      for (const e of edges) {
        if (e.from === cur && !connected.has(e.to)) {
          connected.add(e.to);
          qDown.push(e.to);
        }
      }
    }
    return connected;
  },

  initEvents() {
    GraphCanvas.initEvents(document.getElementById("canvas-wrap"));
  },

  toggleAuditHighlights() {
    this.showAuditHighlights = !this.showAuditHighlights;
    this.render();
  },

  onDetectiveModeChange() { GraphDetective.onModeChange(); },
  onDetectiveTableChange() { GraphDetective.onTableChange(); },
  runGraphDetective() { GraphDetective.run(); },
  clearGraphDetective() { GraphDetective.clear(); },
  zoomGraph(delta) { GraphCanvas.zoomGraph(delta); },
  resetZoom() { GraphCanvas.resetZoom(); },

  toggleCardCollapse(e, nodeId) {
    if (e) e.stopPropagation();
    this.collapsedCards[nodeId] = !this.collapsedCards[nodeId];
    this.render();
  },

  toggleCollapseAllCards() {
    const nodes = (App.state && App.state.nodes) ? App.state.nodes : {};
    const visibleIds = Object.keys(nodes).filter(
      (nid) => !(nodes[nid].node_type === "cte" && this.collapsedClusters[nodes[nid].owner_table])
    );
    const allCollapsed = visibleIds.every((nid) => this.collapsedCards[nid]);
    for (const nid of visibleIds) this.collapsedCards[nid] = !allCollapsed;
    const btn = document.getElementById("btn-collapse-all-cards");
    if (btn) btn.innerText = !allCollapsed ? "🔼 Развернуть карточки" : "🔽 Свернуть карточки";
    this.render();
  },

  toggleClusterCollapse(e, ownerTable) {
    if (e) e.stopPropagation();
    this.collapsedClusters[ownerTable] = !this.collapsedClusters[ownerTable];
    if (
      this.collapsedClusters[ownerTable] &&
      App.selectedNodeId &&
      App.selectedNodeId.startsWith(`${ownerTable}::cte::`)
    ) {
      App.selectedNodeId = ownerTable;
    }
    this.render();
    InspectorTab.render();
  },

  toggleCollapseAllClusters() {
    const nodes = (App.state && App.state.nodes) ? App.state.nodes : {};
    const ownersWithCte = Array.from(
      new Set(Object.values(nodes).filter((n) => n.node_type === "cte").map((n) => n.owner_table))
    );
    if (!ownersWithCte.length) return App.showToast("На графе сейчас нет блоков с внутренними WITH CTE.");
    const allCollapsed = ownersWithCte.every((o) => this.collapsedClusters[o]);
    for (const o of ownersWithCte) this.collapsedClusters[o] = !allCollapsed;
    const btn = document.getElementById("btn-collapse-all-clusters");
    if (btn) btn.innerText = !allCollapsed ? "📦 Развернуть WITH-блоки" : "📦 Свернуть WITH-блоки";
    this.render();
  },

  selectCteChip(e, cteNodeId) {
    if (e) e.stopPropagation();
    App.selectedNodeId = cteNodeId;
    this.render();
    InspectorTab.render();
  },

  render() {
    GraphCanvas.applyZoom();
    if (window.GraphDetective) GraphDetective.syncBarUI();
    const layer = document.getElementById("nodes-layer");
    const clustersLayer = document.getElementById("cte-clusters-layer");
    if (!layer) return;
    layer.innerHTML = "";
    clustersLayer.innerHTML = "";

    const nodes = (App.state && App.state.nodes) ? App.state.nodes : {};
    const nodeIds = Object.keys(nodes);
    if (!nodeIds.length) {
      App.selectedNodeId = null;
      this.manualPositions = {};
      this.collapsedCards = {};
      this.collapsedClusters = {};
      const svgEl = document.getElementById("edges-svg");
      if (svgEl) svgEl.innerHTML = "";
      if (window.GraphDetective) {
        GraphDetective.clear(true);
        GraphDetective.syncBarUI();
      }
      GraphCanvas.renderMinimap();
      this.renderHistoryLog();
      if (window.InspectorTab) InspectorTab.render();
      return;
    }

    if (!App.selectedNodeId || !nodes[App.selectedNodeId]) {
      App.selectedNodeId = nodeIds[nodeIds.length - 1];
    }

    const detRes = window.GraphDetective ? GraphDetective.detectiveResult : null;
    const detBadges = (detRes && detRes.node_badges) ? detRes.node_badges : {};
    const culpritPreds = new Set((detRes && detRes.culprit_preds) ? detRes.culprit_preds : []);
    const culpritJoins = new Set((detRes && detRes.culprit_joins) ? detRes.culprit_joins : []);

    const audit = (App.state && App.state.query_audit) ? App.state.query_audit : null;
    const useAudit = Boolean(!detRes && this.showAuditHighlights && audit && audit.total_issues > 0);
    const auditWarnPreds = new Set(useAudit ? (audit.warn_preds || []) : []);
    const auditWarnJoins = new Set(useAudit ? (audit.warn_joins || []) : []);

    const banner = document.getElementById("graph-det-verdict-banner");
    const compactAuditBtn = document.getElementById("graph-audit-compact-btn");
    if (banner && !detRes) {
      if (audit && audit.total_issues > 0) {
        if (this.showAuditHighlights) {
          banner.classList.add("is-audit-banner");
          banner.style.display = "flex";
          banner.style.justifyContent = "space-between";
          banner.style.alignItems = "center";
          if (compactAuditBtn) compactAuditBtn.style.display = "none";
          const firstIssue = audit.issues[0];
          const issueNodeHtml = this.linkifyNodeNamesInText(firstIssue.node_id || "");
          const issueDetailHtml = this.linkifyNodeNamesInText(firstIssue.detail || "");
          banner.innerHTML = `
            <span>🛡️ <b>Автоаудит запроса (найдено рисков: ${audit.total_issues}):</b> ${App.esc(firstIssue.title)} в узле ${issueNodeHtml} — ${issueDetailHtml}</span>
            <button onclick="GraphTab.toggleAuditHighlights()" style="margin-left:10px; flex-shrink:0; padding:2px 8px; font-size:11px;">🙈 Скрыть подсветку рисков</button>
          `;
        } else {
          banner.classList.remove("is-audit-banner");
          banner.style.display = "none";
          if (compactAuditBtn) {
            compactAuditBtn.style.display = "inline-flex";
            compactAuditBtn.innerHTML = `⚠️ Риски (${audit.total_issues})`;
          }
        }
      } else {
        banner.classList.remove("is-audit-banner");
        banner.style.display = "none";
        if (compactAuditBtn) compactAuditBtn.style.display = "none";
      }
    } else {
      if (banner) banner.classList.remove("is-audit-banner");
      if (compactAuditBtn) compactAuditBtn.style.display = "none";
    }

    const aliasHl =
      window.GraphDetective && GraphDetective.getActiveAliasHighlights
        ? GraphDetective.getActiveAliasHighlights()
        : { nodeHalos: {}, edgeHighlights: {} };
    const nodeHalosMap = aliasHl.nodeHalos || {};

    GraphCanvas.captureBasePositions(nodes);

    for (const [nid, node] of Object.entries(nodes)) {
      const focusSet = (this.focusedSubgraphNodeId && nodes[this.focusedSubgraphNodeId])
        ? this._computeConnectedSubgraph(this.focusedSubgraphNodeId, (App.state && App.state.edges) || [])
        : null;

      if (node.node_type === "cte" && this.collapsedClusters[node.owner_table]) continue;

      if (this.manualPositions[nid]) {
        node.x = this.manualPositions[nid].x;
        node.y = this.manualPositions[nid].y;
      }

      const isCardCollapsed = Boolean(this.collapsedCards[nid]);
      const isSelectedCteInCollapsed = Boolean(
        node.node_type === "table" &&
        this.collapsedClusters[nid] &&
        App.selectedNodeId &&
        App.selectedNodeId.startsWith(`${nid}::cte::`)
      );
      const isSelectedOrCteChild = nid === App.selectedNodeId ? true : isSelectedCteInCollapsed;

      const isCllMode = Boolean(detRes && detRes.mode === "column_lineage");
      let cllClass = "";
      if (isCllMode) {
        cllClass = detBadges[nid] ? " cll-active-card" : " cll-dimmed-card";
      } else if (focusSet) {
        cllClass = focusSet.has(nid) ? " cll-active-card" : " cll-dimmed-card";
      }

      const card = document.createElement("div");
      card.className =
        `node-card type-${node.node_type}` +
        (isSelectedOrCteChild ? " selected" : "") +
        (isCardCollapsed ? " collapsed" : "") +
        cllClass;
      card.style.left = node.x + "px";
      card.style.top = node.y + "px";
      card.dataset.nodeId = nid;

      const activeHalos = nodeHalosMap[nid] || [];
      if (activeHalos.length > 0) {
        const primaryPal = activeHalos[0].pal;
        const ringShadows = activeHalos
          .map((h, i) => `0 0 0 ${(i + 1) * 3.5}px ${h.pal.border}`)
          .join(", ");
        card.style.borderColor = primaryPal.border;
        card.style.boxShadow = `${ringShadows}, 0 0 24px 6px ${primaryPal.bg}, var(--shadow)`;
      }

      card.onclick = (e) => {
        if (["BUTTON", "SELECT", "OPTION", "INPUT"].includes(e.target.tagName)) return;
        App.selectedNodeId = nid;
        this.render();
        InspectorTab.render();
      };

      const execMap = (App.state && App.state.execution) ? App.state.execution : {};
      const ex = execMap[nid] ? execMap[nid] : {};
      const rowCountText = ex.count !== undefined ? `🦆 ${ex.count} стр.` : "🦆 —";
      const rowBadge = ex.error
        ? `<span class="badge-pill badge-err node-meta-pill" title="${App.esc(ex.error)}">⚠️ Ошибка</span>`
        : `<span class="badge-pill node-meta-pill">${rowCountText}</span>`;
      const recBadge = node.is_recursive
        ? `<span class="badge-type node-meta-pill" style="background:var(--yellow-bg);color:var(--yellow);">🔄 REC</span>`
        : "";

      const cteNames = node.cte_names ? node.cte_names : [];
      const withHeaderBadge =
        cteNames.length > 0
          ? `<span class="badge-type node-meta-pill" style="background:var(--purple-bg);color:var(--purple);border:1px solid var(--purple);cursor:pointer;"
                   onclick="GraphTab.toggleClusterCollapse(event, '${node.owner_table}')"
                   title="Кликните, чтобы свернуть или развернуть WITH CTE этой таблицы">
               📦 WITH (${cteNames.length}) ${this.collapsedClusters[node.owner_table] ? "➕" : "➖"}
             </span>`
          : "";

      const aliasSourcePillsHtml = activeHalos
        .map(
          (h) =>
            `<span class="badge-pill node-meta-pill"
                   style="background:${h.pal.color}; color:#ffffff; border:1.5px solid ${h.pal.border}; font-weight:800; font-size:10.5px; padding:1px 6px;"
                   title="Источник активного алиаса [${App.esc(h.alias)}] в узле «${App.esc(h.consumerNid)}»">
               [${App.esc(h.alias)}]
             </span>`
        )
        .join("");

      const header = document.createElement("div");
      header.className = "node-header";
      const isFocusedRoot = this.focusedSubgraphNodeId === nid;
      header.innerHTML = `
        <div class="node-title">
          <button class="btn-collapse-card" onclick="GraphTab.toggleCardCollapse(event, '${nid}')" title="Свернуть / развернуть карточку до шапки">
            ${isCardCollapsed ? "▸" : "▾"}
          </button>
          <button class="btn-collapse-card"
                  style="${isFocusedRoot ? "background:var(--accent);color:#fff;border-color:var(--accent);" : ""}"
                  onclick="GraphTab.toggleSubgraphFocus(event, '${nid}')"
                  title="Подсветить только связанную цепочку (предков и потомков) этого узла">
            🔦
          </button>
          <span class="badge-type node-meta-pill">${node.node_type}</span>
          ${recBadge}
          <span class="node-title-name">${App.esc(node.title)}</span>
          ${aliasSourcePillsHtml}
          ${withHeaderBadge}
        </div>
        ${rowBadge}
      `;
      GraphCanvas.makeDraggableWithAutoExpand(header, card, nid);
      card.appendChild(header);

      const body = document.createElement("div");
      body.className = "node-body";

      const foreignWarnSlot = document.createElement("div");
      foreignWarnSlot.className = "foreign-warn-slot";
      body.appendChild(foreignWarnSlot);

      if (cteNames.length > 0) {
        const isClusterCollapsed = Boolean(this.collapsedClusters[node.owner_table]);
        const withBox = document.createElement("div");
        withBox.className = "with-summary-box";
        const chips = cteNames
          .map((cName) => {
            const cId = `${node.owner_table}::cte::${cName}`;
            const isActCte = App.selectedNodeId === cId;
            return `<span class="with-cte-chip ${isActCte ? "active-cte" : ""}"
                          onclick="GraphTab.selectCteChip(event, '${cId}')">
                      🟣 ${App.esc(cName)}
                    </span>`;
          })
          .join(" ");

        withBox.innerHTML = `
          <div class="card-head-row" style="font-size:11px; font-weight:800; color:var(--purple);">
            <span>📦 Секция WITH (${cteNames.length} CTE):</span>
            <button style="padding:1px 7px; font-size:10.5px;" onclick="GraphTab.toggleClusterCollapse(event, '${node.owner_table}')">
              ${isClusterCollapsed ? "➕ Развернуть CTE на граф" : "➖ Свернуть CTE сюда"}
            </button>
          </div>
          <div style="display:flex; flex-wrap:wrap; gap:5px;">${chips}</div>
        `;
        body.appendChild(withBox);
      }

      if (detBadges[nid]) {
        const db = detBadges[nid];
        const bDiv = document.createElement("div");
        bDiv.className = `det-node-banner status-${db.status}`;
        bDiv.innerHTML = `<div>${App.esc(db.badge)}</div><div style="font-weight:400;font-size:11px;margin-top:2px;">${App.esc(db.detail)}</div>`;
        body.appendChild(bDiv);
      }

      if (useAudit && audit.node_warnings && audit.node_warnings[nid]) {
        for (const wItem of audit.node_warnings[nid]) {
          const wDiv = document.createElement("div");
          wDiv.className = "det-node-banner status-audit_warn";
          wDiv.innerHTML = `<div>${App.esc(wItem.title)}</div><div style="font-weight:400;font-size:11px;margin-top:2px;">${App.esc(wItem.detail)}</div>`;
          body.appendChild(wDiv);
        }
      }

      const unionBranchesCnt = node.union_branches ? node.union_branches : 0;
      if (unionBranchesCnt > 1) {
        const uDiv = document.createElement("div");
        uDiv.className = "linter-hint-badge";
        uDiv.style.display = "flex";
        uDiv.style.justifyContent = "space-between";
        uDiv.style.alignItems = "center";
        const canUnrollU = node.can_unroll_union !== false;
        const uBtnHtml = canUnrollU
          ? `<button style="padding:2px 7px; font-size:10.5px;" onclick="GraphTab.unrollUnion('${nid}')">✂️ Вынести ветки в CTE</button>`
          : `<span class="badge-pill" style="color:var(--green); border-color:var(--green);">✅ Ветки в CTE</span>`;
        uDiv.innerHTML = `
          <span>🔀 <b>UNION (${unionBranchesCnt} ветки)</b></span>
          ${uBtnHtml}
        `;
        body.appendChild(uDiv);
      }

      const sqWarns = node.subquery_warnings ? node.subquery_warnings : [];
      if (sqWarns.length > 0) {
        const sqDiv = document.createElement("div");
        sqDiv.className = "linter-hint-badge";
        sqDiv.style.display = "flex";
        sqDiv.style.justifyContent = "space-between";
        sqDiv.style.alignItems = "center";
        sqDiv.style.gap = "6px";
        const unrollBtnHtml = node.can_unroll_subqueries
          ? `<button style="padding:2px 7px; font-size:10.5px; flex-shrink:0;" onclick="GraphTab.unrollSubqueries('${nid}')" title="Превратить вложенный подзапрос FROM / JOIN в отдельную карточку CTE на графе">✂️ В CTE</button>`
          : "";
        sqDiv.innerHTML = `
          <span style="text-align:left;">📦 Подзапрос (${sqWarns.length}): <code>${App.esc(sqWarns[0])}</code></span>
          ${unrollBtnHtml}
        `;
        body.appendChild(sqDiv);
      }

      if (node.has_select_star && node.node_type !== "staging") {
        const starDiv = document.createElement("div");
        starDiv.className = "linter-hint-badge";
        starDiv.style.display = "flex";
        starDiv.style.justifyContent = "space-between";
        starDiv.style.alignItems = "center";
        const safeStarNid = App.esc(nid).replace(/'/g, "\\'");
        starDiv.innerHTML = `
          <span class="badge-qf-trigger" style="cursor:pointer;" onmousedown="event.stopPropagation()" onclick="GraphTab.openQuickFixPopover(event, '${safeStarNid}', 'star', '${safeStarNid}', false)" title="Нажмите, чтобы увидеть описание риска и действия">🌟 <b>В SELECT используется «*»</b> 💡</span>
          <button style="padding:2px 7px; font-size:10.5px;" onclick="GraphTab.expandStar('${nid}')" title="Заменить * на явный список колонок с алиасами">
            ✂️ Развернуть * в поля
          </button>
        `;
        body.appendChild(starDiv);
      }

      if (node.from_source && node.node_type !== "staging") {
        const fromDiv = document.createElement("div");
        const badgeHtml = GraphDetective.renderAliasBadgeHtml(nid, node.from_source.alias);
        fromDiv.innerHTML = `<b>FROM:</b> <code>${App.esc(node.from_source.table)}</code> ${badgeHtml}`;
        body.appendChild(fromDiv);
      }

      const nodeJoins = node.joins ? node.joins : [];
      for (const j of nodeJoins) {
        const jZoneKey = `${nid}|JOIN_${j.join_idx}`;
        const isCulpritJoin = culpritJoins.has(jZoneKey);
        const isAuditJoin = !isCulpritJoin && auditWarnJoins.has(jZoneKey);
        const jBox = document.createElement("div");
        jBox.className =
          "clause-box drop-zone" +
          (isCulpritJoin ? " culprit-highlight" : isAuditJoin ? " audit-warn-highlight" : "");
        jBox.dataset.zoneKey = jZoneKey;
        const baseType = j.join_type.replace(" LATERAL", "");
        const joinOpts = ["INNER JOIN", "LEFT JOIN", "RIGHT JOIN", "FULL JOIN", "CROSS JOIN"]
          .map((t) => `<option value="${t}" ${baseType === t ? "selected" : ""}>${t}</option>`)
          .join("");
        const latTag = j.is_lateral ? `<span class="moved-tag">🔗 LATERAL</span>` : "";
        const safeJoinNid = App.esc(nid).replace(/'/g, "\\'");
        const safeJoinKey = App.esc(jZoneKey).replace(/'/g, "\\'");
        const culpritJoinTag = isCulpritJoin
          ? `<button type="button" class="badge-pill badge-err badge-qf-trigger" onmousedown="event.stopPropagation()" onclick="GraphTab.openQuickFixPopover(event, '${safeJoinNid}', 'join', '${safeJoinKey}', true)" title="Нажмите, чтобы увидеть диагноз и действия (Quick Fix)">💀 Причина здесь! 💡</button>`
          : isAuditJoin
          ? `<button type="button" class="badge-pill badge-audit badge-qf-trigger" onmousedown="event.stopPropagation()" onclick="GraphTab.openQuickFixPopover(event, '${safeJoinNid}', 'join', '${safeJoinKey}', false)" title="Нажмите, чтобы увидеть описание риска и действия">🛡️ Риск JOIN 💡</button>`
          : "";
        const jAliasBadge = GraphDetective.renderAliasBadgeHtml(nid, j.alias);
        jBox.innerHTML = `
          <div class="clause-title">
            <select class="join-select" onchange="GraphTab.changeJoinType('${nid}', ${j.join_idx}, this.value)">${joinOpts}</select>
            <span>${latTag} <b>${App.esc(j.table)}</b> ${jAliasBadge} ${culpritJoinTag}</span>
            <button class="btn-icon" onclick="GraphTab.promptAddPredicate('${nid}', 'JOIN_${j.join_idx}')" title="Добавить условие ON">➕</button>
          </div>
        `;
        for (const p of j.on_preds) {
          jBox.appendChild(this.createPredPill(nid, p, culpritPreds.has(p.pred_id), auditWarnPreds.has(p.pred_id)));
        }
        jBox.appendChild(this.createVerdictDiv());
        this.bindDropZone(jBox);
        body.appendChild(jBox);
      }

      const wBox = document.createElement("div");
      wBox.className = "clause-box drop-zone";
      wBox.dataset.zoneKey = `${nid}|WHERE`;
      const wTitle =
        node.node_type === "staging"
          ? "🧪 ФИЛЬТР СТЕЙДЖИНГА (только песочница)"
          : "ФИЛЬТРЫ WHERE";
      wBox.innerHTML = `
        <div class="clause-title">
          <span>${wTitle}</span>
          <button class="btn-icon" onclick="GraphTab.promptAddPredicate('${nid}', 'WHERE')">➕ условие</button>
        </div>`;
      const wherePredsList = node.where_preds ? node.where_preds : [];
      for (const p of wherePredsList) {
        wBox.appendChild(this.createPredPill(nid, p, culpritPreds.has(p.pred_id), auditWarnPreds.has(p.pred_id)));
      }
      wBox.appendChild(this.createVerdictDiv());
      this.bindDropZone(wBox);
      body.appendChild(wBox);

      if (node.node_type !== "staging") {
        const groupByList = node.group_by ? node.group_by : [];
        const havingPredsList = node.having_preds ? node.having_preds : [];
        if (groupByList.length + havingPredsList.length > 0) {
          const hBox = document.createElement("div");
          hBox.className = "clause-box drop-zone";
          hBox.dataset.zoneKey = `${nid}|HAVING`;
          const groupByHtml = GraphDetective.highlightAliasRefsInSql(nid, groupByList.join(", "));
          hBox.innerHTML = `<div class="clause-title"><span>GROUP BY (${groupByHtml}) / HAVING</span></div>`;
          for (const p of havingPredsList) {
            hBox.appendChild(this.createPredPill(nid, p, culpritPreds.has(p.pred_id), auditWarnPreds.has(p.pred_id)));
          }
          hBox.appendChild(this.createVerdictDiv());
          this.bindDropZone(hBox);
          body.appendChild(hBox);
        }

        const winExprsList = node.window_exprs ? node.window_exprs : [];
        if (winExprsList.length > 0) {
          const winBox = document.createElement("div");
          winBox.className = "clause-box";
          winBox.innerHTML =
            `<div class="clause-title"><span>📐 ОКОННЫЕ ФУНКЦИИ (${winExprsList.length})</span></div>` +
            winExprsList
              .map((w) => `<div style="font-family:monospace;font-size:11px;margin-top:3px;">• ${GraphDetective.highlightAliasRefsInSql(nid, w)}</div>`)
              .join("");
          body.appendChild(winBox);
        }
      }

      if (node.node_type === "cte") {
        const btn = document.createElement("button");
        btn.innerText = `📤 Вынести CTE '${node.sub_cte}' в таблицу`;
        btn.onclick = () => this.unrollCte(node.owner_table, node.sub_cte);
        body.appendChild(btn);
      } else if (node.node_type === "table" && node.can_fold_into) {
        const consumers = node.fold_consumers ? node.fold_consumers : [node.can_fold_into];
        const btn = document.createElement("button");
        btn.className = "btn-primary";
        btn.innerText =
          consumers.length > 1
            ? `🧶 Вплести в WITH (${consumers.join(", ")})`
            : `🧶 Вплести в WITH (${node.can_fold_into})`;
        btn.onclick = () => this.foldTable(node.node_id, node.can_fold_into);
        body.appendChild(btn);
      }

      card.appendChild(body);
      layer.appendChild(card);
    }

    GraphCanvas.applySpacingToNodes(nodes);
    GraphCanvas.resolveDomCollisions();
    GraphCanvas.autoFitCanvasBounds();
    GraphCanvas.drawCteClusterBoxes();
    GraphCanvas.drawEdges();
    this.renderHistoryLog();
  },

  async expandStar(nodeId) {
    const res = await App.apiPost("/api/expand_star", { node_id: nodeId });
    this._applyGraphStateResponse(res, { showLastLog: true });
  },

  createPredPill(nodeId, pred, isCulprit = false, isAuditWarn = false) {
    const pill = document.createElement("div");
    const hist = pred.history ? pred.history : [];
    const isMoved = hist.length > 0;
    const isDisabled = Boolean(pred.disabled);
    const isAuditOnly = !isCulprit && isAuditWarn;
    pill.className =
      "pred-pill" +
      (isMoved ? " pred-moved" : "") +
      (isCulprit ? " culprit-highlight" : isAuditOnly ? " audit-warn-highlight" : "") +
      (isDisabled ? " pred-disabled" : "");
    pill.draggable = true;
    pill.title = window.I18n
      ? I18n.trText("Перетащите для переноса в другой узел или зону; удерживайте Ctrl (Alt на macOS) для копирования без удаления")
      : "Перетащите для переноса в другой узел или зону; удерживайте Ctrl (Alt на macOS) для копирования без удаления";

    const movedTag = isMoved ? `<span class="moved-tag">✨ изм.</span>` : "";
    const safePredNid = App.esc(nodeId).replace(/'/g, "\\'");
    const safePredKey = App.esc(pred.pred_id).replace(/'/g, "\\'");
    const culpritTag = isCulprit
      ? `<button type="button" class="badge-pill badge-err badge-qf-trigger" onmousedown="event.stopPropagation()" onclick="GraphTab.openQuickFixPopover(event, '${safePredNid}', 'pred', '${safePredKey}', true)" title="Нажмите, чтобы увидеть диагноз и действия (Quick Fix)">💀 Отсекло данные! 💡</button>`
      : isAuditOnly
      ? `<button type="button" class="badge-pill badge-audit badge-qf-trigger" onmousedown="event.stopPropagation()" onclick="GraphTab.openQuickFixPopover(event, '${safePredNid}', 'pred', '${safePredKey}', false)" title="Нажмите, чтобы увидеть описание риска и действия">🛡️ Риск 💡</button>`
      : "";
    const sqlHtml = GraphDetective.highlightAliasRefsInSql(nodeId, pred.sql);
    const safeOldSql = App.esc(pred.sql);
    const chkAttr = isDisabled ? "" : "checked";

    pill.innerHTML = `
      <span style="display:inline-flex; align-items:center; gap:6px; flex-wrap:wrap;">
        <input type="checkbox" ${chkAttr}
               onclick="event.stopPropagation()"
               onchange="GraphTab.togglePredicate('${pred.pred_id}')"
               title="Временно отключить / включить это условие без его удаления"
               style="cursor:pointer; margin:0;" />
        <span class="pred-sql-text">${sqlHtml}</span>${movedTag}${culpritTag}
      </span>
      <span class="pred-actions">
        <button class="btn-icon" data-sql="${safeOldSql}" onclick="GraphTab.promptEditPredicate('${pred.pred_id}', this.getAttribute('data-sql'))">✏️</button>
        <button class="btn-icon" onclick="GraphTab.deletePredicate('${pred.pred_id}')">✖</button>
      </span>
    `;

    if (isMoved) {
      pill.addEventListener("mouseenter", (e) => this.showPredHistoryTooltip(e, hist));
      pill.addEventListener("mousemove", (e) => this.movePredHistoryTooltip(e));
      pill.addEventListener("mouseleave", () => this.hidePredHistoryTooltip());
    }

    pill.addEventListener("dragstart", async (e) => {
      e.stopPropagation();
      this.hidePredHistoryTooltip();
      this.closeQuickFixPopover();
      if (e.dataTransfer) {
        e.dataTransfer.effectAllowed = "copyMove";
        e.dataTransfer.setData("text/plain", pred.pred_id);
      }
      this._isDraggingPred = true;
      this._isCopyDrag = Boolean(e.ctrlKey || e.altKey);
      const evalMap = await App.apiPost("/api/eval_drop", { pred_id: pred.pred_id });
      if (evalMap && !evalMap.error && this._isDraggingPred) {
        this.highlightDropZones(evalMap);
      }
    });
    pill.addEventListener("dragend", () => {
      this._isDraggingPred = false;
      this._isCopyDrag = false;
      this.clearDropZones();
    });
    return pill;
  },

  async togglePredicate(predId) {
    const res = await App.apiPost("/api/toggle_predicate", { pred_id: predId });
    this._applyGraphStateResponse(res, { showLastLog: true });
  },

  async unrollSubqueries(nodeId) {
    const res = await App.apiPost("/api/unroll_subqueries", { node_id: nodeId });
    this._applyGraphStateResponse(res, { resetManualPositions: true, showLastLog: true });
  },

  showPredHistoryTooltip(e, historyList) {
    const tip = document.getElementById("pred-history-tooltip");
    if (!tip) return;
    tip.innerHTML = `
      <div style="font-weight:800; color:var(--yellow); margin-bottom:6px;">📜 История изменения условия:</div>
      ${historyList.map((step, i) => `<div style="margin-bottom:4px; font-family:monospace;"><b>${i + 1}.</b> ${App.esc(step)}</div>`).join("")}
    `;
    tip.style.display = "block";
    this.movePredHistoryTooltip(e);
  },

  movePredHistoryTooltip(e) {
    const tip = document.getElementById("pred-history-tooltip");
    if (!tip || tip.style.display === "none") return;
    tip.style.left = `${Math.min(window.innerWidth - 450, e.clientX + 14)}px`;
    tip.style.top = `${Math.min(window.innerHeight - 160, e.clientY + 14)}px`;
  },

  hidePredHistoryTooltip() {
    const tip = document.getElementById("pred-history-tooltip");
    if (tip) tip.style.display = "none";
  },

  renderHistoryLog() {
    const host = document.getElementById("graph-history-list");
    if (!host) return;
    const hist = (App.state && App.state.graph_history) ? App.state.graph_history : [];
    if (!hist.length) {
      host.innerHTML = `<div class="muted-note">Пока нет действий на графе. Перетащите любое условие WHERE / JOIN или снимите галочку фильтра — вся цепочка превращений запишется сюда.</div>`;
      return;
    }
    host.innerHTML = hist
      .map(
        (h) => `
      <div class="hist-row">
        <span><b>#${h.step}</b> <span class="muted-note">[${h.time}]</span> ${App.esc(h.description)}</span>
        <button onclick="GraphTab.undoToStep(${h.step})">↩️ Откатить сюда</button>
      </div>`
      )
      .join("");
  },

  async undoLastAction() {
    const res = await App.apiPost("/api/undo_graph", {});
    this._applyGraphStateResponse(res, { showLastLog: true });
  },

  async undoToStep(stepNum) {
    const res = await App.apiPost("/api/undo_graph", { step: stepNum });
    this._applyGraphStateResponse(res, { showLastLog: true });
  },

  createVerdictDiv() {
    const d = document.createElement("div");
    d.className = "zone-verdict";
    return d;
  },

  promptAddPredicate(nodeId, zone) {
    GraphDetective.openConditionDialog({
      title: `➕ Новое условие для «${nodeId}» (${zone})`,
      initialValue: "",
      nodeId: nodeId,
      onSubmit: async (sql) => {
        const res = await App.apiPost("/api/add_predicate", { node_id: nodeId, zone, cond_sql: sql });
        this._applyGraphStateResponse(res, { showLastLog: true });
      },
    });
  },

  promptEditPredicate(predId, oldSql) {
    const nodeId = predId.split("|")[0];
    GraphDetective.openConditionDialog({
      title: `✏️ Изменить условие в «${nodeId}»`,
      initialValue: oldSql,
      nodeId: nodeId,
      onSubmit: async (sql) => {
        if (sql === oldSql) return;
        const res = await App.apiPost("/api/update_predicate", { pred_id: predId, cond_sql: sql });
        this._applyGraphStateResponse(res, { showLastLog: true });
      },
    });
  },

  async deletePredicate(predId) {
    const res = await App.apiPost("/api/delete_predicate", { pred_id: predId });
    this._applyGraphStateResponse(res, { showLastLog: true });
  },

  _updateDropZoneCopyVisual(zoneEl, isCopy, leaving = false) {
    const vEl = zoneEl.querySelector(".zone-verdict");
    const isActionable =
      zoneEl.classList.contains("drop-allowed") ||
      zoneEl.classList.contains("drop-warning");
    if (!isActionable || leaving || !isCopy) {
      zoneEl.classList.remove("drop-copy-mode");
      zoneEl.style.outline = "";
      if (vEl && vEl.dataset.baseReason !== undefined) {
        vEl.innerText = vEl.dataset.baseReason;
      }
      return;
    }
    zoneEl.classList.add("drop-copy-mode");
    zoneEl.style.outline = "2px solid var(--accent)";
    if (vEl && vEl.dataset.baseReason) {
      const copyPrefix = window.I18n
        ? I18n.trText("📋 Копирование (Ctrl/Alt): ")
        : "📋 Копирование (Ctrl/Alt): ";
      vEl.innerText = copyPrefix + vEl.dataset.baseReason;
    }
  },

  bindDropZone(zoneEl) {
    zoneEl.addEventListener("dragover", (e) => {
      e.preventDefault();
      const isCopy = Boolean(e.ctrlKey || e.altKey);
      if (e.dataTransfer) {
        e.dataTransfer.dropEffect = isCopy ? "copy" : "move";
      }
      this._isCopyDrag = isCopy;
      this._updateDropZoneCopyVisual(zoneEl, isCopy);
    });
    zoneEl.addEventListener("dragleave", () => {
      this._updateDropZoneCopyVisual(zoneEl, false, true);
    });
    zoneEl.addEventListener("drop", async (e) => {
      e.preventDefault();
      e.stopPropagation();
      const predId = e.dataTransfer.getData("text/plain");
      const targetZone = zoneEl.dataset.zoneKey;
      const copyMode = Boolean(e.ctrlKey || e.altKey);
      this._isDraggingPred = false;
      this._isCopyDrag = false;
      this.clearDropZones();
      if (!predId || !targetZone) return;
      const res = await App.apiPost("/api/move_predicate", {
        pred_id: predId,
        target_zone: targetZone,
        copy_mode: copyMode,
      });
      this._applyGraphStateResponse(res, {
        selectedNodeId: targetZone.split("|")[0],
        showLastLog: true,
      });
    });
  },

  highlightDropZones(evalMap) {
    document.querySelectorAll(".drop-zone").forEach((el) => {
      const info = evalMap[el.dataset.zoneKey];
      const vEl = el.querySelector(".zone-verdict");
      el.classList.remove("drop-allowed", "drop-warning", "drop-forbidden", "drop-copy-mode");
      el.style.outline = "";
      if (!info || info.status === "SAME") {
        if (vEl) delete vEl.dataset.baseReason;
        return;
      }
      if (info.status === "ALLOWED") el.classList.add("drop-allowed");
      if (info.status === "WARNING") el.classList.add("drop-warning");
      if (info.status === "FORBIDDEN") el.classList.add("drop-forbidden");
      if (vEl) {
        const reasonTxt = window.I18n ? I18n.trText(info.reason) : info.reason;
        vEl.dataset.baseReason = reasonTxt;
        vEl.innerText = reasonTxt;
      }
    });
  },

  clearDropZones() {
    document.querySelectorAll(".drop-zone").forEach((el) => {
      el.classList.remove("drop-allowed", "drop-warning", "drop-forbidden", "drop-copy-mode");
      el.style.outline = "";
      const vEl = el.querySelector(".zone-verdict");
      if (vEl) {
        vEl.innerText = "";
        delete vEl.dataset.baseReason;
      }
    });
  },

  async changeJoinType(nodeId, joinIdx, newType) {
    const res = await App.apiPost("/api/change_join_type", {
      node_id: nodeId,
      join_idx: joinIdx,
      new_join_type: newType,
    });
    this._applyGraphStateResponse(res, { showLastLog: true });
  },

  async unrollUnion(nodeId) {
    const res = await App.apiPost("/api/unroll_union", { node_id: nodeId });
    this._applyGraphStateResponse(res, { resetManualPositions: true, showLastLog: true });
  },

  async unrollCte(ownerTable, cteName) {
    const res = await App.apiPost("/api/unroll_cte", { owner_table: ownerTable, cte_name: cteName });
    this._applyGraphStateResponse(res, {
      resetManualPositions: true,
      selectedNodeId: cteName,
      showLastLog: true,
    });
  },

  async foldTable(childTable, parentTable) {
    const res = await App.apiPost("/api/fold_cte", { child_table: childTable, parent_table: parentTable });
    this._applyGraphStateResponse(res, {
      resetManualPositions: true,
      selectedNodeId: parentTable,
      showLastLog: true,
    });
  },

  async weaveAll() {
    const res = await App.apiPost("/api/weave_all");
    this._applyGraphStateResponse(res, { resetManualPositions: true, showLastLog: true });
  },

  async unrollAll() {
    const res = await App.apiPost("/api/unroll_all");
    this._applyGraphStateResponse(res, { resetManualPositions: true, showLastLog: true });
  },

  beautifyLayout() {
    this.manualPositions = {};
    this.render();
    if (window.GraphCanvas) {
      setTimeout(() => GraphCanvas.centerViewOnNodes(), 30);
    }
    if (window.ProjectSidebar) {
      ProjectSidebar.scheduleUiStateSave(true);
    }
    App.showToast("✨ Автоматическая укладка графа восстановлена!");
  },

  _ensureQuickFixPopoverEl() {
    let pop = document.getElementById("quick-fix-popover");
    if (!pop) {
      pop = document.createElement("div");
      pop.id = "quick-fix-popover";
      pop.className = "quick-fix-popover";
      pop.addEventListener("mousedown", (e) => e.stopPropagation());
      pop.addEventListener("click", (e) => e.stopPropagation());
      document.body.appendChild(pop);
    }
    if (!this._qfListenersBound) {
      this._qfListenersBound = true;
      document.addEventListener("mousedown", (e) => {
        if (!e.target.closest("#quick-fix-popover") && !e.target.closest(".badge-qf-trigger")) {
          this.closeQuickFixPopover();
        }
      });
      document.addEventListener("keydown", (e) => {
        if (e.key === "Escape") this.closeQuickFixPopover();
      });
    }
    return pop;
  },

  closeQuickFixPopover() {
    const pop = document.getElementById("quick-fix-popover");
    if (pop) {
      pop.style.display = "none";
      pop.innerHTML = "";
    }
    this._activeQuickFixActions = [];
  },

  _resolveCulpritTableNodeId(nodeId, kind, targetKey, rawTableHint) {
    const nodes = (App.state && App.state.nodes) ? App.state.nodes : {};
    if (rawTableHint && nodes[rawTableHint]) return rawTableHint;
    if (rawTableHint && window.GraphDetective && GraphDetective._resolveSourceNodeId) {
      const resolved = GraphDetective._resolveSourceNodeId(nodeId, rawTableHint);
      if (resolved && nodes[resolved]) return resolved;
    }
    if (kind === "join" && nodes[nodeId]) {
      const jIdx = parseInt(String(targetKey || "").split("JOIN_")[1], 10);
      const jInfo = (nodes[nodeId].joins || []).find((j) => j.join_idx === jIdx);
      if (jInfo && jInfo.table && window.GraphDetective && GraphDetective._resolveSourceNodeId) {
        const resolved = GraphDetective._resolveSourceNodeId(nodeId, jInfo.table);
        if (resolved && nodes[resolved]) return resolved;
      }
    }
    return nodes[nodeId] ? nodeId : null;
  },

  _buildQuickFixContext(nodeId, kind, targetKey, isDetective) {
    const nodes = (App.state && App.state.nodes) ? App.state.nodes : {};
    const node = nodes[nodeId] || {};
    const detRes = window.GraphDetective ? GraphDetective.detectiveResult : null;
    const detDetails = (detRes && detRes.culprit_details) ? detRes.culprit_details : {};
    const detDetail = isDetective ? (detDetails[targetKey] || null) : null;
    const audit = (App.state && App.state.query_audit) ? App.state.query_audit : null;
    const auditIssues = (audit && Array.isArray(audit.issues)) ? audit.issues : [];

    const matchingAudit = auditIssues.find((it) => {
      if (kind === "star") return it.node_id === nodeId && it.fix_kind === "expand_star";
      if (kind === "pred") return it.pred_id === targetKey;
      if (kind === "join") return it.join_key === targetKey;
      return false;
    }) || null;

    let diagTitle = isDetective ? "💡 Диагноз Сыщика" : "💡 Автоаудит (Линтер)";
    let diagText = "";
    if (detDetail && detDetail.reason) {
      diagText = detDetail.reason;
    } else if (matchingAudit && matchingAudit.detail) {
      diagTitle = matchingAudit.title || diagTitle;
      diagText = matchingAudit.detail;
    } else if (isDetective && detRes && detRes.node_badges && detRes.node_badges[nodeId]) {
      diagText = detRes.node_badges[nodeId].detail || detRes.node_badges[nodeId].badge || detRes.verdict || "";
    } else if (kind === "star") {
      diagTitle = "🌟 В SELECT используется «*»";
      diagText = "Звёздочка «*» скрывает явный список колонок и мешает трассировке полей (CLL).";
    } else {
      diagText = `Проблемная точка в узле «${node.title || nodeId}».`;
    }

    const actions = [];
    const seenIds = new Set();
    const pushAction = (act) => {
      if (!act || seenIds.has(act.id)) return;
      seenIds.add(act.id);
      actions.push(act);
    };

    const fixKind = (detDetail && detDetail.fix_kind) || (matchingAudit && matchingAudit.fix_kind) || "";
    const fixTarget = (detDetail && detDetail.fix_target) || (matchingAudit && matchingAudit.fix_target) || "";

    // 1. Однозначные автофиксы
    if (fixKind === "move_to_left_join_on" && fixTarget) {
      const predForMove = kind === "pred" ? targetKey : (matchingAudit && matchingAudit.pred_id) || "";
      if (predForMove) {
        pushAction({
          id: "move_to_left_join_on",
          type: "autofix",
          label: "🧲 Перенести фильтр в ON LEFT JOIN",
          predId: predForMove,
          targetZone: fixTarget,
          nodeId,
        });
      }
    }

    if (fixKind === "add_not_in_not_null" && (fixTarget || kind === "pred")) {
      pushAction({
        id: "add_not_in_not_null",
        type: "autofix",
        label: "🛡️ Добавить IS NOT NULL в подзапрос",
        predId: fixTarget || targetKey,
        nodeId,
      });
    }

    if (kind === "star" || (node.has_select_star && node.node_type !== "staging")) {
      pushAction({
        id: "expand_star",
        type: "autofix",
        label: "✂️ Развернуть * в явные колонки",
        nodeId,
      });
    }

    // 2. Навигация для неоднозначных причин (без угадывания бизнес-логики)
    const hasAutoFix = actions.length > 0;
    const rawCulpritTbl = (detDetail && detDetail.culprit_table) || "";
    const dataTargetNid = this._resolveCulpritTableNodeId(nodeId, kind, targetKey, rawCulpritTbl);
    const dataTargetTitle = (dataTargetNid && nodes[dataTargetNid]) ? nodes[dataTargetNid].title : (node.title || nodeId);

    if (!hasAutoFix && dataTargetNid) {
      pushAction({
        id: "open_culprit_data",
        type: "nav",
        label: `📊 Открыть данные таблицы-виновника (${dataTargetTitle})`,
        targetNodeId: dataTargetNid,
      });
    }

    pushAction({
      id: "open_node_sql",
      type: "nav",
      label: "✏️ Перейти к SQL узла",
      targetNodeId: nodeId,
    });

    return { diagTitle, diagText, actions };
  },

  openQuickFixPopover(e, nodeId, kind, targetKey, isDetective) {
    if (e) {
      e.preventDefault();
      e.stopPropagation();
    }
    const anchorEl = e && e.currentTarget ? e.currentTarget : null;
    const pop = this._ensureQuickFixPopoverEl();
    const ctx = this._buildQuickFixContext(nodeId, kind, targetKey, Boolean(isDetective));
    this._activeQuickFixActions = ctx.actions;

    const tr = (s) => (window.I18n ? I18n.trText(String(s || "")) : String(s || ""));
    const buttonsHtml = ctx.actions
      .map((act, idx) => {
        const cls = act.type === "autofix" ? "qf-action-btn qf-autofix" : "qf-action-btn qf-nav";
        return `<button type="button" class="${cls}" onclick="GraphTab.applyQuickFixAction(${idx})"><span>${App.esc(tr(act.label))}</span></button>`;
      })
      .join("");

    pop.innerHTML = `
      <div class="qf-header">
        <span>${App.esc(tr(ctx.diagTitle))}</span>
        <button type="button" class="btn-icon" onclick="GraphTab.closeQuickFixPopover()" title="Закрыть (Esc)">✖</button>
      </div>
      <div class="qf-diag-text">${App.esc(tr(ctx.diagText))}</div>
      <div class="qf-actions-list">${buttonsHtml}</div>
    `;

    pop.style.display = "flex";
    const popW = 340;
    const popH = Math.min(280, pop.offsetHeight || 190);
    let left = 40;
    let top = 80;
    if (anchorEl) {
      const rect = anchorEl.getBoundingClientRect();
      left = Math.max(12, Math.min(window.innerWidth - popW - 14, rect.left));
      top = rect.bottom + 6;
      if (top + popH > window.innerHeight - 12) {
        top = Math.max(12, rect.top - popH - 6);
      }
    }
    pop.style.left = `${Math.round(left)}px`;
    pop.style.top = `${Math.round(top)}px`;
  },

  async applyQuickFixAction(actionIdx) {
    const list = this._activeQuickFixActions || [];
    const act = list[actionIdx];
    this.closeQuickFixPopover();
    if (!act) return;

    if (act.id === "move_to_left_join_on") {
      const res = await App.apiPost("/api/move_predicate", {
        pred_id: act.predId,
        target_zone: act.targetZone,
        copy_mode: false,
      });
      this._applyGraphStateResponse(res, { selectedNodeId: act.nodeId, showLastLog: true });
      return;
    }

    if (act.id === "add_not_in_not_null") {
      const res = await App.apiPost("/api/fix_not_in_null", { pred_id: act.predId });
      this._applyGraphStateResponse(res, { selectedNodeId: act.nodeId, showLastLog: true });
      return;
    }

    if (act.id === "expand_star") {
      await this.expandStar(act.nodeId);
      return;
    }

    if (act.id === "open_culprit_data") {
      this.focusNodeById(act.targetNodeId);
      if (window.InspectorTab) {
        InspectorTab.setDataView("table");
        const gridEl = document.getElementById("insp-data-grid");
        if (gridEl) {
          gridEl.scrollIntoView({ behavior: "smooth", block: "nearest" });
          gridEl.style.outline = "2px solid var(--accent)";
          setTimeout(() => { gridEl.style.outline = ""; }, 1200);
        }
      }
      return;
    }

    if (act.id === "open_node_sql") {
      this.focusNodeById(act.targetNodeId);
      if (window.InspectorTab) {
        InspectorTab.setMode("sql");
        setTimeout(() => {
          const ta = document.getElementById("insp-direct-sql-editor");
          if (ta) ta.focus();
        }, 30);
      }
    }
  },
};