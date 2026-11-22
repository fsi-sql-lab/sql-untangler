// Файл: static/js/graph/graph_quickfix.js
// Миксин к window.GraphTab: поповер Quick Fix в два клика по диагностическим бейджам (💀 / 🛡️ / 🌟).
// Правило UX: Клик №1 только открывает диагноз и кнопки, SQL меняется исключительно на Клике №2.

Object.assign(window.GraphTab, {
  _activeQuickFixActions: [],
  _qfListenersBound: false,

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
});