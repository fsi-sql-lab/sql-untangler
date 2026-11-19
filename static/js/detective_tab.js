// Файл: static/js/detective_tab.js
window.DetectiveTab = {
  lastResult: null,
  activeTool: "audit_graph_anomalies",

  init() {
    this.populateTargetNodes();
  },

  populateTargetNodes() {
    const sel = document.getElementById("det-target-node");
    if (!sel || !App.state) return;
    const prevVal = sel.value;
    const nodes = App.state.nodes || {};
    const calcNodes = Object.values(nodes).filter((n) => n.node_type !== "staging");

    sel.innerHTML =
      `<option value="">🌐 Весь граф (все расчётные таблицы и CTE)</option>` +
      calcNodes
        .map((n) => `<option value="${App.esc(n.node_id)}">${App.esc(n.title)} (${n.node_type.toUpperCase()})</option>`)
        .join("");

    if (prevVal && nodes[prevVal]) sel.value = prevVal;
  },

  selectTool(toolName) {
    this.activeTool = toolName;
    ["audit_graph_anomalies", "detect_join_fanout", "trace_why_row_dropped"].forEach((t) => {
      const btn = document.getElementById(`det-btn-${t}`);
      if (btn) btn.classList.toggle("active", t === toolName);
    });
    const filterBox = document.getElementById("det-row-filter-wrap");
    if (filterBox) {
      filterBox.style.display = toolName === "trace_why_row_dropped" ? "flex" : "none";
    }
  },

  setQuickFilter(expr) {
    this.selectTool("trace_why_row_dropped");
    const inp = document.getElementById("det-row-filter");
    if (inp) inp.value = expr;
    this.runSelectedTool();
  },

  async runSelectedTool() {
    const targetNode = document.getElementById("det-target-node")?.value || "";
    const rowFilter = document.getElementById("det-row-filter")?.value || "";

    const res = await App.apiPost("/api/run_detective", {
      tool_name: this.activeTool,
      params: { target_node: targetNode, row_filter: rowFilter },
    });
    if (res.error) return alert("Ошибка Сыщика:\n" + res.error);

    this.lastResult = res;
    this.renderReport();
  },

  jumpToNodeOnGraph(nodeId) {
    if (!nodeId) return;
    App.selectedNodeId = nodeId;
    App.switchTab("graph");
    const card = document.querySelector(`.node-card[data-node-id="${nodeId}"]`);
    if (card) {
      card.scrollIntoView({ behavior: "smooth", block: "center", inline: "center" });
    }
  },

  render() {
    this.populateTargetNodes();
    this.renderReport();
  },

  renderReport() {
    const findingsHost = document.getElementById("det-findings-host");
    const stepsHost = document.getElementById("det-steps-host");
    const jsonHost = document.getElementById("det-json-protocol");
    if (!findingsHost || !stepsHost) return;

    if (!this.lastResult) {
      findingsHost.innerHTML = `<p class="muted-note">Выберите алгоритм сверху и нажмите <b>«🚀 Запустить расследование»</b> — Сыщик проверит весь граф в DuckDB.</p>`;
      stepsHost.innerHTML = `<p class="muted-note">Здесь появится пошаговая трассировка строк по узлам и JOIN-ам.</p>`;
      return;
    }

    const rep = this.lastResult.report || {};
    const findings = rep.findings || [];
    const steps = rep.steps || [];

    // 1. Рендер карточек найденных проблем и диагнозов
    let fHtml = `<div style="font-weight:800; margin-bottom:10px; padding:8px 12px; border-radius:6px; background:var(--accent-soft); color:var(--accent);">📡 Итог: ${App.esc(rep.summary || "")}</div>`;

    if (findings.length === 0) {
      fHtml += `<div class="muted-note">Никаких аномалий или потерь по заданным условиям не обнаружено.</div>`;
    } else {
      fHtml += findings
        .map((f) => {
          const borderCol = f.severity === "high" ? "var(--red)" : "var(--yellow)";
          const bgCol = f.severity === "high" ? "var(--red-bg)" : "var(--yellow-bg)";
          return `
          <div style="border:1px solid ${borderCol}; border-left:5px solid ${borderCol}; background:${bgCol}; border-radius:8px; padding:10px 12px; margin-bottom:10px;">
            <div class="card-head-row">
              <strong>${App.esc(f.title)}</strong>
              <button onclick="DetectiveTab.jumpToNodeOnGraph('${App.esc(f.node_id)}')">🧶 Показать на графе ➔</button>
            </div>
            <div style="margin-top:6px; font-size:12.5px; line-height:1.45;">${App.esc(f.explanation)}</div>
            <div style="margin-top:6px; font-size:11.5px; color:var(--text-muted);">💡 <b>Рекомендация:</b> ${App.esc(f.suggestion)}</div>
          </div>`;
        })
        .join("");
    }
    findingsHost.innerHTML = fHtml;

    // 2. Рендер пошагового графа выполнения (трассировки строк)
    if (steps.length === 0) {
      stepsHost.innerHTML = `<div class="muted-note">Нет детальных шагов трассировки.</div>`;
    } else if (steps[0].trace) {
      // Формат пошагового разбора JOIN внутри каждого узла
      stepsHost.innerHTML = steps
        .map(
          (nodeStep) => `
        <div style="border:1px solid var(--border); border-radius:8px; padding:10px; margin-bottom:10px; background:var(--bg-subtle);">
          <div class="card-head-row" style="margin-bottom:6px;">
            <strong>🟦 Узел: ${App.esc(nodeStep.title)}</strong>
            <button onclick="DetectiveTab.jumpToNodeOnGraph('${App.esc(nodeStep.node_id)}')">К узлу</button>
          </div>
          ${nodeStep.trace
            .map((t) => {
              const col = t.status === "fanout" ? "var(--red)" : t.status === "filtered" ? "var(--yellow)" : "var(--green)";
              return `
              <div style="padding:5px 8px; border-left:3px solid ${col}; background:var(--bg-panel); margin-bottom:4px; border-radius:4px; font-size:12px;">
                <div style="display:flex; justify-content:space-between;">
                  <code>${App.esc(t.stage)}</code>
                  <span class="badge-pill">${t.rows_before} ➔ <b>${t.rows_after} стр.</b></span>
                </div>
                <div class="muted-note" style="margin-top:2px;">${App.esc(t.detail)}</div>
              </div>`;
            })
            .join("")}
        </div>`
        )
        .join("");
    } else {
      // Формат трассировки конкретной записи (trace_why_row_dropped)
      stepsHost.innerHTML = steps
        .map((s) => {
          const col = s.status === "alive" ? "var(--green)" : s.status === "dropped_here" ? "var(--red)" : "var(--border)";
          return `
          <div style="padding:8px 10px; border:1px solid var(--border); border-left:4px solid ${col}; border-radius:6px; margin-bottom:6px; background:var(--bg-subtle);">
            <div class="card-head-row">
              <strong>${App.esc(s.title)}</strong>
              <button onclick="DetectiveTab.jumpToNodeOnGraph('${App.esc(s.node_id)}')">Открыть на графе</button>
            </div>
            <div style="margin-top:4px; font-size:12px;">${App.esc(s.detail)}</div>
          </div>`;
        })
        .join("");
    }

    if (jsonHost) {
      jsonHost.innerText = JSON.stringify(this.lastResult, null, 2);
    }
  },
};