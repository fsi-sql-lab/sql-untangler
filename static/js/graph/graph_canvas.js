// Файл: static/js/graph/graph_canvas.js
// Стабильная геометрия холста Вкладки 2:
// - Увеличенный запас пространства слева (PAD_X = 1100) и автоцентрирование на финальной витрине
// - Миникарта располагается строго НАД панелью журнала изменений графа (и поддерживает перетаскивание за шапку)
// - Всплывающие подсказки переходов полей на голубых стрелках Column-Level Lineage
// - Цветная подсветка стрелок и ореолов при клике по алиасам таблиц.

window.GraphCanvas = {
  PAD_X: 1100,
  PAD_Y: 450,
  MARGIN_RIGHT: 1100,
  MARGIN_BOTTOM: 800,
  spacingX: 1.0,
  spacingY: 1.0,
  minimapCollapsed: false,
  _lastNodesSignature: "",
  _dockCustomPos: false,

  edgeStyle: localStorage.getItem("sqlu_edge_style") || "orthogonal",

  setEdgeStyle(style) {
    this.edgeStyle = style || "orthogonal";
    localStorage.setItem("sqlu_edge_style", this.edgeStyle);
    this.drawEdges();
  },

  initEvents(wrap) {
    if (!wrap) return;

    wrap.addEventListener(
      "wheel",
      (e) => {
        if (e.ctrlKey || e.metaKey) {
          e.preventDefault();
          const step = GraphTab.zoom <= 0.35 ? 0.05 : 0.08;
          const delta = e.deltaY < 0 ? step : -step;
          this.zoomGraph(delta, e.clientX, e.clientY);
        }
      },
      { passive: false }
    );

    wrap.addEventListener("scroll", () => this.updateMinimapViewport());

    let panning = false, sx = 0, sy = 0, sl = 0, st = 0;
    wrap.addEventListener("mousedown", (e) => {
      if (e.target.closest(".node-card, .floating-toolbar, .cte-cluster-label, .graph-minimap-dock")) return;
      panning = true;
      wrap.classList.add("panning");
      sx = e.clientX;
      sy = e.clientY;
      sl = wrap.scrollLeft;
      st = wrap.scrollTop;
    });
    window.addEventListener("mousemove", (e) => {
      if (!panning) return;
      wrap.scrollLeft = sl - (e.clientX - sx);
      wrap.scrollTop = st - (e.clientY - sy);
      this.updateMinimapViewport();
    });
    window.addEventListener("mouseup", () => {
      panning = false;
      wrap.classList.remove("panning");
    });

    this.ensureBottomRightDock(wrap);
  },

  adjustDockPositionAboveHistory() {
    const dock = document.getElementById("graph-minimap-dock");
    if (!dock || this._dockCustomPos) return;
    const histList = document.getElementById("graph-history-list");
    const histPanel = histList ? (histList.closest(".graph-history-panel, .history-box, div") || histList) : null;
    let bottomOffset = 175;
    if (histPanel && histPanel.offsetHeight > 20) {
      bottomOffset = histPanel.offsetHeight + 24;
    }
    dock.style.bottom = `${bottomOffset}px`;
    dock.style.right = "20px";
  },

  ensureBottomRightDock(wrap) {
    if (!wrap) return;
    if (document.getElementById("graph-minimap-dock")) {
      this.adjustDockPositionAboveHistory();
      return;
    }

    const hostContainer = wrap.parentElement || wrap;
    if (getComputedStyle(hostContainer).position === "static") {
      hostContainer.style.position = "relative";
    }

    const dock = document.createElement("div");
    dock.id = "graph-minimap-dock";
    dock.className = "graph-minimap-dock";
    dock.innerHTML = `
      <div class="minimap-header" id="minimap-drag-handle" style="cursor:grab;" title="Потяните за шапку, чтобы переместить миникарту в любое место">
        <span style="font-weight:800; font-size:11.5px;">🗺️ Миникарта</span>
        <div style="display:flex; gap:4px; align-items:center;">
          <button class="btn-icon" onclick="GraphCanvas.copyLayoutSnapshot()" title="Скопировать слепок координат (Авто vs Ручная правка) в буфер обмена" style="display:none; font-size:10.5px; padding:1px 5px;">📐</button>
          <button class="btn-icon" onclick="GraphCanvas.centerViewOnNodes()" title="Центрировать экран на финальной витрине" style="font-size:10.5px; padding:1px 5px;">🎯</button>
          <button class="btn-icon" onclick="GraphCanvas.resetSpacing()" title="Сбросить ползунки расстояния в середину (1.0x)" style="display:none; font-size:10.5px; padding:1px 5px;">1x</button>
          <button class="btn-icon" id="btn-toggle-minimap" onclick="GraphCanvas.toggleMinimap()" title="Свернуть / развернуть миникарту" style="font-size:11px; padding:1px 5px;">▾</button>
        </div>
      </div>

      <div class="spacing-sliders-row" style="display:none;">
        <label class="spacing-slider-lbl" title="Горизонтальное расстояние между таблицами">
          <span>↔ X</span>
          <input type="range" id="rng-space-x" min="0.4" max="2.2" step="0.05" value="1.0"
                 oninput="GraphCanvas.onSpacingChange('x', this.value)" />
        </label>
        <label class="spacing-slider-lbl" title="Вертикальное расстояние между таблицами">
          <span>↕ Y</span>
          <input type="range" id="rng-space-y" min="0.4" max="2.2" step="0.05" value="1.0"
                 oninput="GraphCanvas.onSpacingChange('y', this.value)" />
        </label>
      </div>

      <div id="minimap-body" class="minimap-body">
        <svg id="minimap-svg" class="minimap-svg" viewBox="0 0 4200 2600" preserveAspectRatio="xMidYMid meet"></svg>
      </div>
    `;
    hostContainer.appendChild(dock);
    this.adjustDockPositionAboveHistory();

    const dragHdr = dock.querySelector("#minimap-drag-handle");
    dragHdr.addEventListener("mousedown", (e) => {
      if (e.target.tagName === "BUTTON") return;
      e.stopPropagation();
      const hostRect = hostContainer.getBoundingClientRect();
      const dockRect = dock.getBoundingClientRect();
      const startX = e.clientX, startY = e.clientY;
      const startLeft = dockRect.left - hostRect.left;
      const startTop = dockRect.top - hostRect.top;

      const onMove = (ev) => {
        this._dockCustomPos = true;
        dock.style.bottom = "auto";
        dock.style.right = "auto";
        dock.style.left = `${Math.max(8, Math.min(hostRect.width - dock.offsetWidth - 8, startLeft + (ev.clientX - startX)))}px`;
        dock.style.top = `${Math.max(8, Math.min(hostRect.height - dock.offsetHeight - 8, startTop + (ev.clientY - startY)))}px`;
      };
      const onUp = () => {
        window.removeEventListener("mousemove", onMove);
        window.removeEventListener("mouseup", onUp);
      };
      window.addEventListener("mousemove", onMove);
      window.addEventListener("mouseup", onUp);
    });

    const mmBody = dock.querySelector("#minimap-body");
    let mmDragging = false;
    const jumpFromMinimapEvent = (ev) => {
      const svg = document.getElementById("minimap-svg");
      if (!svg) return;
      const rect = svg.getBoundingClientRect();
      const vb = (svg.getAttribute("viewBox") || "0 0 4200 2600").split(" ").map(Number);
      const vbX = vb[0] || 0, vbY = vb[1] || 0, vbW = vb[2] || 4200, vbH = vb[3] || 2600;

      const relX = Math.max(0, Math.min(1, (ev.clientX - rect.left) / Math.max(1, rect.width)));
      const relY = Math.max(0, Math.min(1, (ev.clientY - rect.top) / Math.max(1, rect.height)));
      const targetCanvasX = vbX + relX * vbW;
      const targetCanvasY = vbY + relY * vbH;

      const z = GraphTab.zoom || 1.0;
      wrap.scrollLeft = Math.max(0, Math.round(targetCanvasX * z - wrap.clientWidth / 2));
      wrap.scrollTop = Math.max(0, Math.round(targetCanvasY * z - wrap.clientHeight / 2));
      this.updateMinimapViewport();
    };

    mmBody.addEventListener("mousedown", (e) => {
      e.stopPropagation();
      mmDragging = true;
      jumpFromMinimapEvent(e);
    });
    window.addEventListener("mousemove", (e) => {
      if (mmDragging) jumpFromMinimapEvent(e);
    });
    window.addEventListener("mouseup", () => {
      mmDragging = false;
    });
  },

  toggleMinimap() {
    this.minimapCollapsed = !this.minimapCollapsed;
    const body = document.getElementById("minimap-body");
    const btn = document.getElementById("btn-toggle-minimap");
    if (body) body.style.display = this.minimapCollapsed ? "none" : "block";
    if (btn) btn.innerText = this.minimapCollapsed ? "▴" : "▾";
  },

  onSpacingChange(axis, val) {
    const num = parseFloat(val);
    if (isNaN(num)) return;
    if (axis === "x") this.spacingX = num;
    if (axis === "y") this.spacingY = num;
    this.applySpacingAndReflow();
  },

  resetSpacing() {
    this.spacingX = 1.0;
    this.spacingY = 1.0;
    const rx = document.getElementById("rng-space-x");
    const ry = document.getElementById("rng-space-y");
    if (rx) rx.value = "1.0";
    if (ry) ry.value = "1.0";
    this.applySpacingAndReflow();
  },

  captureBasePositions(nodes) {
    for (const n of Object.values(nodes)) {
      if (n.layout_x === undefined) n.layout_x = n.x !== undefined ? n.x : this.PAD_X;
      if (n.layout_y === undefined) n.layout_y = n.y !== undefined ? n.y : this.PAD_Y;
    }
  },

  applySpacingToNodes(nodes) {
    this.captureBasePositions(nodes);
    for (const [nid, n] of Object.entries(nodes)) {
      if (GraphTab.manualPositions[nid]) {
        n.x = GraphTab.manualPositions[nid].x;
        n.y = GraphTab.manualPositions[nid].y;
      } else {
        n.x = Math.round(this.PAD_X + (n.layout_x - this.PAD_X) * this.spacingX);
        n.y = Math.round(this.PAD_Y + (n.layout_y - this.PAD_Y) * this.spacingY);
      }
      const el = document.querySelector(`.node-card[data-node-id="${nid}"]`);
      if (el) {
        el.style.left = `${n.x}px`;
        el.style.top = `${n.y}px`;
      }
    }
  },

  applySpacingAndReflow() {
    const nodes = (App.state && App.state.nodes) ? App.state.nodes : {};
    this.applySpacingToNodes(nodes);
    this.resolveDomCollisions();
    this.autoFitCanvasBounds();
    this.drawCteClusterBoxes();
    this.drawEdges();
    this.renderMinimap();
  },

  async copyLayoutSnapshot() {
    const state = App.state || {};
    const nodes = state.nodes || {};
    const edges = state.edges || [];
    const cardsMap = {};
    document.querySelectorAll(".node-card").forEach((el) => {
      cardsMap[el.dataset.nodeId] = el;
    });

    const nodesReport = [];
    for (const [nid, n] of Object.entries(nodes)) {
      const isHiddenCte = Boolean(n.node_type === "cte" && GraphTab.collapsedClusters[n.owner_table]);
      if (isHiddenCte) continue;
      const el = cardsMap[nid];
      const w = el && el.offsetWidth ? el.offsetWidth : 360;
      const h = el && el.offsetHeight ? el.offsetHeight : 80;
      const autoX = n.auto_dom_x !== undefined ? n.auto_dom_x : (n.layout_x || n.x || 0);
      const autoY = n.auto_dom_y !== undefined ? n.auto_dom_y : (n.layout_y || n.y || 0);
      const curX = n.x || 0;
      const curY = n.y || 0;
      const isMoved = Boolean(GraphTab.manualPositions[nid]);

      nodesReport.push({
        id: nid,
        type: n.node_type,
        owner: n.owner_table,
        level: n.level,
        from_tbl: n.from_source ? n.from_source.table : null,
        join_tbls: (n.joins || []).map((j) => `${j.join_type}:${j.table}`),
        w,
        h,
        auto: { x: autoX, y: autoY },
        current: { x: curX, y: curY },
        delta: { dx: curX - autoX, dy: curY - autoY },
        manually_moved: isMoved,
      });
    }

    const payload = {
      layout_algo: state.layout_algo || "boxes",
      layout_dir: state.layout_dir || "LR",
      spacing: { x: this.spacingX, y: this.spacingY },
      zoom: GraphTab.zoom,
      collapsed_clusters: GraphTab.collapsedClusters,
      collapsed_cards: GraphTab.collapsedCards,
      edges,
      nodes: nodesReport,
    };

    const jsonStr = JSON.stringify(payload, null, 2);
    try {
      await navigator.clipboard.writeText(jsonStr);
      App.showToast("📐 Слепок укладки (Авто vs Ручная) скопирован в буфер обмена!");
    } catch (e) {
      const ta = document.createElement("textarea");
      ta.value = jsonStr;
      document.body.appendChild(ta);
      ta.select();
      document.execCommand("copy");
      document.body.removeChild(ta);
      App.showToast("📐 Слепок укладки скопирован в буфер обмена!");
    }
  },

  centerViewOnNodes() {
    const wrap = document.getElementById("canvas-wrap");
    const nodes = (App.state && App.state.nodes) ? App.state.nodes : {};
    const list = Object.values(nodes).filter(
      (n) => !(n.node_type === "cte" && GraphTab.collapsedClusters[n.owner_table])
    );
    if (!wrap || !list.length) return;

    const tableNodes = list.filter((n) => n.node_type === "table");
    let targetNode = tableNodes.length ? tableNodes[tableNodes.length - 1] : list[list.length - 1];
    for (const tn of tableNodes) {
      if ((tn.x || 0) >= (targetNode.x || 0)) targetNode = tn;
    }

    const z = GraphTab.zoom || 1.0;
    const cardW = 380, cardH = 240;
    const focusX = (targetNode.x + cardW / 2) * z;
    const focusY = (targetNode.y + cardH / 2) * z;

    wrap.scrollLeft = Math.max(0, Math.round(focusX - wrap.clientWidth * 0.58));
    wrap.scrollTop = Math.max(0, Math.round(focusY - wrap.clientHeight * 0.45));
    this.updateMinimapViewport();
  },

  panToNode(nodeId) {
    const wrap = document.getElementById("canvas-wrap");
    if (!wrap || !nodeId) return;
    let card = document.querySelector(`.node-card[data-node-id="${nodeId}"]`);
    if (!card && nodeId.includes("::cte::")) {
      const owner = nodeId.split("::cte::")[0];
      card = document.querySelector(`.node-card[data-node-id="${owner}"]`);
    }
    if (!card) return;

    const x = parseFloat(card.style.left) || 0;
    const y = parseFloat(card.style.top) || 0;
    const w = card.offsetWidth || 365;
    const h = card.offsetHeight || 160;
    const cx = x + w / 2;
    const cy = y + h / 2;

    wrap.scrollTo({
      left: Math.max(0, Math.round(cx * GraphTab.zoom - wrap.clientWidth / 2)),
      top: Math.max(0, Math.round(cy * GraphTab.zoom - wrap.clientHeight / 2)),
      behavior: "smooth",
    });
    setTimeout(() => this.renderMinimap(), 260);
  },

  zoomGraph(delta, clientX = null, clientY = null) {
    const wrap = document.getElementById("canvas-wrap");
    const oldZoom = GraphTab.zoom;
    const effectiveDelta =
      oldZoom <= 0.30 && Math.abs(delta) > 0.06
        ? (delta > 0 ? 0.05 : -0.05)
        : delta;
    const newZoom = Math.min(2.2, Math.max(0.10, +(oldZoom + effectiveDelta).toFixed(2)));
    if (newZoom === oldZoom) return;

    if (wrap) {
      const rect = wrap.getBoundingClientRect();
      const cx = clientX !== null ? clientX - rect.left : wrap.clientWidth / 2;
      const cy = clientY !== null ? clientY - rect.top : wrap.clientHeight / 2;
      const worldX = (wrap.scrollLeft + cx) / oldZoom;
      const worldY = (wrap.scrollTop + cy) / oldZoom;

      GraphTab.zoom = newZoom;
      this.applyZoom();

      wrap.scrollLeft = Math.max(0, Math.round(worldX * newZoom - cx));
      wrap.scrollTop = Math.max(0, Math.round(worldY * newZoom - cy));
    } else {
      GraphTab.zoom = newZoom;
      this.applyZoom();
    }
    this.renderMinimap();
  },

  zoomAtPoint(delta, clientX, clientY) {
    const wrap = document.getElementById("canvas-wrap");
    if (!wrap) return;
    const oldZoom = GraphTab.zoom;
    const newZoom = Math.min(2.2, Math.max(0.3, +(oldZoom + delta).toFixed(2)));
    if (newZoom === oldZoom) return;

    const rect = wrap.getBoundingClientRect();
    const mouseX = clientX !== undefined ? clientX - rect.left : rect.width / 2;
    const mouseY = clientY !== undefined ? clientY - rect.top : rect.height / 2;
    const canvasX = (wrap.scrollLeft + mouseX) / oldZoom;
    const canvasY = (wrap.scrollTop + mouseY) / oldZoom;

    GraphTab.zoom = newZoom;
    this.applyZoom();

    wrap.scrollLeft = Math.max(0, Math.round(canvasX * newZoom - mouseX));
    wrap.scrollTop = Math.max(0, Math.round(canvasY * newZoom - mouseY));
    this.updateMinimapViewport();
  },

  resetZoom() {
    GraphTab.zoom = 1.0;
    this.applyZoom();
    this.centerViewOnNodes();
  },

  applyZoom() {
    const z = GraphTab.zoom;
    const inner = document.getElementById("canvas-inner");
    if (inner) {
      inner.style.transform = `scale(${z})`;
      const invScale = z < 1.0 ? Math.min(2.6, +(1 / z).toFixed(2)) : 1.0;
      inner.style.setProperty("--title-inv-scale", String(invScale));
      inner.classList.toggle("is-zoomed-out", z < 0.78);
    }
    const lbl = document.getElementById("zoom-label");
    if (lbl) lbl.innerText = `${Math.round(z * 100)}%`;
  },

  makeDraggableWithAutoExpand(handle, card, nid) {
    let sx = 0, sy = 0, il = 0, it = 0, moved = false;
    handle.onmousedown = (e) => {
      if (["BUTTON", "SELECT", "INPUT"].includes(e.target.tagName)) return;
      e.stopPropagation();
      sx = e.clientX;
      sy = e.clientY;
      moved = false;
      const parsedL = parseInt(card.style.left, 10);
      const parsedT = parseInt(card.style.top, 10);
      il = isNaN(parsedL) ? 0 : parsedL;
      it = isNaN(parsedT) ? 0 : parsedT;

      document.onmousemove = (ev) => {
        if (Math.abs(ev.clientX - sx) < 3 && Math.abs(ev.clientY - sy) < 3 && !moved) return;
        moved = true;
        let nx = Math.max(60, Math.round(il + (ev.clientX - sx) / GraphTab.zoom));
        let ny = Math.max(60, Math.round(it + (ev.clientY - sy) / GraphTab.zoom));
        const nodes = App.state.nodes;
        card.style.left = nx + "px";
        card.style.top = ny + "px";
        nodes[nid].x = nx;
        nodes[nid].y = ny;
        GraphTab.manualPositions[nid] = { x: nx, y: ny };
        this.autoFitCanvasBounds();
        this.drawCteClusterBoxes();
        this.drawEdges();
      };
      document.onmouseup = () => {
        document.onmousemove = null;
        document.onmouseup = null;
      };
    };
  },

  resolveDomCollisions() {
    const nodes = (App.state && App.state.nodes) ? App.state.nodes : {};
    const cards = Array.from(document.querySelectorAll(".node-card"));
    if (cards.length < 2) return;

    const isTB = App.layoutDir === "TB";
    if (isTB) return;

    const byOwnerAndCol = {};
    for (const el of cards) {
      const nid = el.dataset.nodeId;
      if (GraphTab.manualPositions[nid]) continue;
      const n = nodes[nid];
      if (!n) continue;
      const ownerKey = n.node_type === "staging" ? "__staging__" : (n.owner_table || nid);
      const colKey = `${ownerKey}|${n.level || 0}`;
      if (!byOwnerAndCol[colKey]) byOwnerAndCol[colKey] = [];
      byOwnerAndCol[colKey].push({ nid, n, el });
    }

    for (const list of Object.values(byOwnerAndCol)) {
      list.sort((a, b) => a.n.y - b.n.y);
      for (let i = 1; i < list.length; i++) {
        const prev = list[i - 1];
        const curr = list[i];
        const gap = Math.round(75 * this.spacingY);
        const prevH = prev.el.offsetHeight ? prev.el.offsetHeight : 65;
        const minTop = prev.n.y + prevH + gap;
        if (curr.n.y < minTop) {
          curr.n.y = minTop;
          curr.el.style.top = `${curr.n.y}px`;
        }
      }
    }

    const algo = (App.state && App.state.layout_algo) || "boxes";
    if (algo === "boxes" || algo === "lanes") {
      const ownerBoxes = {};
      for (const el of cards) {
        const nid = el.dataset.nodeId;
        const n = nodes[nid];
        if (!n || n.node_type === "staging") continue;
        const owner = n.owner_table || nid;
        const w = el.offsetWidth ? el.offsetWidth : 365;
        const h = el.offsetHeight ? el.offsetHeight : 70;
        if (!ownerBoxes[owner]) {
          ownerBoxes[owner] = { owner, minX: n.x, maxX: n.x + w, minY: n.y, maxY: n.y + h, items: [] };
        } else {
          ownerBoxes[owner].minX = Math.min(ownerBoxes[owner].minX, n.x);
          ownerBoxes[owner].maxX = Math.max(ownerBoxes[owner].maxX, n.x + w);
          ownerBoxes[owner].minY = Math.min(ownerBoxes[owner].minY, n.y);
          ownerBoxes[owner].maxY = Math.max(ownerBoxes[owner].maxY, n.y + h);
        }
        ownerBoxes[owner].items.push({ nid, n, el });
      }

      const boxList = Object.values(ownerBoxes).sort((a, b) => a.minY - b.minY);
      const containerGapY = Math.round(110 * this.spacingY);
      for (let i = 0; i < boxList.length; i++) {
        for (let j = i + 1; j < boxList.length; j++) {
          const upper = boxList[i];
          const lower = boxList[j];
          const horizOverlap = !(upper.maxX + 40 < lower.minX || lower.maxX + 40 < upper.minX);
          if (horizOverlap && lower.minY < upper.maxY + containerGapY) {
            const deltaY = upper.maxY + containerGapY - lower.minY;
            lower.minY += deltaY;
            lower.maxY += deltaY;
            for (const item of lower.items) {
              if (GraphTab.manualPositions[item.nid]) continue;
              item.n.y += deltaY;
              item.el.style.top = `${item.n.y}px`;
            }
          }
        }
      }
    }

    for (const el of cards) {
      const nid = el.dataset.nodeId;
      const n = nodes[nid];
      if (!n) continue;
      if (!GraphTab.manualPositions[nid]) {
        n.auto_dom_x = n.x;
        n.auto_dom_y = n.y;
      }
    }
  },

  autoFitCanvasBounds() {
    const inner = document.getElementById("canvas-inner");
    if (!inner) return;
    const nodes = (App.state && App.state.nodes) ? App.state.nodes : {};
    let maxX = 4200, maxY = 2600;
    for (const n of Object.values(nodes)) {
      const nx = n.x ? n.x : 0;
      const ny = n.y ? n.y : 0;
      maxX = Math.max(maxX, nx + 380 + this.MARGIN_RIGHT);
      maxY = Math.max(maxY, ny + 320 + this.MARGIN_BOTTOM);
    }
    inner.style.width = `${Math.round(maxX)}px`;
    inner.style.height = `${Math.round(maxY)}px`;

    const sig = Object.keys(nodes).sort().join("|");
    if (sig && sig !== this._lastNodesSignature) {
      this._lastNodesSignature = sig;
      setTimeout(() => this.centerViewOnNodes(), 35);
    } else if (!sig) {
      this._lastNodesSignature = "";
    }
  },

  drawCteClusterBoxes() {
    const host = document.getElementById("cte-clusters-layer");
    if (!host) return;
    host.innerHTML = "";

    document.querySelectorAll(".node-card").forEach((el) => {
      el.classList.remove("outside-cluster-warn");
      const slot = el.querySelector(".foreign-warn-slot");
      if (slot) slot.innerHTML = "";
    });

    const chk = document.getElementById("chk-group-cte-box");
    if (!chk || !chk.checked) return;

    const nodes = (App.state && App.state.nodes) ? App.state.nodes : {};
    const byOwner = {};
    for (const [nid, n] of Object.entries(nodes)) {
      if (GraphTab.collapsedClusters[n.owner_table]) continue;
      if (n.node_type === "cte" ? true : n.node_type === "table") {
        if (!byOwner[n.owner_table]) byOwner[n.owner_table] = [];
        byOwner[n.owner_table].push(nid);
      }
    }

    for (const [owner, nids] of Object.entries(byOwner)) {
      if (nids.length < 2) continue;
      const memberSet = new Set(nids);
      let minX = Infinity, minY = Infinity, maxX = -Infinity, maxY = -Infinity;
      for (const nid of nids) {
        const el = document.querySelector(`.node-card[data-node-id="${nid}"]`);
        if (!el) continue;
        const n = nodes[nid];
        const w = el.offsetWidth ? el.offsetWidth : 360;
        const h = el.offsetHeight ? el.offsetHeight : 60;
        minX = Math.min(minX, n.x);
        minY = Math.min(minY, n.y);
        maxX = Math.max(maxX, n.x + w);
        maxY = Math.max(maxY, n.y + h);
      }
      if (minX === Infinity) continue;

      const boxLeft = minX - 18, boxTop = minY - 24;
      const boxRight = maxX + 18, boxBottom = maxY + 16;

      for (const [otherId, otherNode] of Object.entries(nodes)) {
        if (memberSet.has(otherId)) continue;
        const oEl = document.querySelector(`.node-card[data-node-id="${otherId}"]`);
        if (!oEl) continue;
        const oW = oEl.offsetWidth ? oEl.offsetWidth : 360;
        const oH = oEl.offsetHeight ? oEl.offsetHeight : 60;
        const cx = otherNode.x + oW / 2, cy = otherNode.y + oH / 2;
        if (cx >= boxLeft && cx <= boxRight && cy >= boxTop && cy <= boxBottom) {
          oEl.classList.add("outside-cluster-warn");
          const slot = oEl.querySelector(".foreign-warn-slot");
          if (slot) {
            slot.innerHTML = `<div class="foreign-cluster-badge">🌐 Внешняя таблица (НЕ входит в WITH ${App.esc(owner)})</div>`;
          }
        }
      }

      const box = document.createElement("div");
      box.className = "cte-cluster-box";
      box.style.left = `${boxLeft}px`;
      box.style.top = `${boxTop}px`;
      box.style.width = `${boxRight - boxLeft}px`;
      box.style.height = `${boxBottom - boxTop}px`;

      const label = document.createElement("span");
      label.className = "cte-cluster-label";
      label.innerHTML = `✋ 📦 Контейнер: <b>${App.esc(owner)}</b> <button style="margin-left:6px;padding:0 6px;font-size:10.5px;" onclick="GraphTab.toggleClusterCollapse(event, '${App.esc(owner)}')">➖ Свернуть в таблицу</button>`;
      this.makeClusterDraggable(label, nids);

      box.appendChild(label);
      host.appendChild(box);
    }
  },

  makeClusterDraggable(labelEl, memberIds) {
    labelEl.onmousedown = (e) => {
      if (e.target.tagName === "BUTTON") return;
      e.stopPropagation();
      const startX = e.clientX;
      const startY = e.clientY;
      const nodes = (App.state && App.state.nodes) ? App.state.nodes : {};
      const initCoords = {};
      for (const nid of memberIds) {
        if (nodes[nid]) initCoords[nid] = { x: nodes[nid].x, y: nodes[nid].y };
      }

      document.onmousemove = (ev) => {
        const dx = (ev.clientX - startX) / GraphTab.zoom;
        const dy = (ev.clientY - startY) / GraphTab.zoom;
        for (const nid of memberIds) {
          const base = initCoords[nid];
          if (!base || !nodes[nid]) continue;
          const nx = Math.max(60, Math.round(base.x + dx));
          const ny = Math.max(60, Math.round(base.y + dy));
          nodes[nid].x = nx;
          nodes[nid].y = ny;
          GraphTab.manualPositions[nid] = { x: nx, y: ny };
          const cardEl = document.querySelector(`.node-card[data-node-id="${nid}"]`);
          if (cardEl) {
            cardEl.style.left = `${nx}px`;
            cardEl.style.top = `${ny}px`;
          }
        }
        this.autoFitCanvasBounds();
        this.drawCteClusterBoxes();
        this.drawEdges();
      };

      document.onmouseup = () => {
        document.onmousemove = null;
        document.onmouseup = null;
      };
    };
  },

  _buildEdgeSvgPath(x1, y1, x2, y2, trackOffset = 0, isTB = false, obstacleRects = []) {
    const style = this.edgeStyle || "orthogonal";
    const selEl = document.getElementById("edge-style-select");
    if (selEl && selEl.value !== style) selEl.value = style;

    if (style === "bezier" || isTB) {
      if (isTB) {
        const dy = Math.max(45, Math.abs(y2 - y1) * 0.45);
        return `M ${x1} ${y1} C ${x1} ${y1 + dy}, ${x2} ${y2 - dy}, ${x2} ${y2}`;
      }
      const dx = Math.max(55, Math.abs(x2 - x1) * 0.45);
      return `M ${x1} ${y1} C ${x1 + dx} ${y1}, ${x2 - dx} ${y2}, ${x2} ${y2}`;
    }

    if (x2 > x1 + 28) {
      const spanX = x2 - x1;
      const baseMidX = spanX > 260 ? (x2 - 48 + trackOffset) : ((x1 + x2) / 2 + trackOffset);
      const midX = Math.max(x1 + 20, Math.min(x2 - 20, Math.round(baseMidX)));

      const hitBox = (obstacleRects || []).find(
        (b) => b.right > x1 + 12 && b.left < midX - 12 && y1 >= b.top - 8 && y1 <= b.bottom + 8
      );
      if (hitBox) {
        const exitX = Math.max(x1 + 18, Math.min(midX - 18, hitBox.left - 24 + Math.round(trackOffset * 0.5)));
        const detourTop = hitBox.top - 22;
        const detourBot = hitBox.bottom + 22;
        const safeY = Math.abs(y2 - detourTop) <= Math.abs(y2 - detourBot) ? detourTop : detourBot;
        const r = 8;
        const sy1 = safeY > y1 ? 1 : -1;
        const sy2 = y2 > safeY ? 1 : -1;
        return [
          `M ${x1} ${y1}`,
          `L ${exitX - r} ${y1}`,
          `Q ${exitX} ${y1} ${exitX} ${y1 + sy1 * r}`,
          `L ${exitX} ${safeY - sy1 * r}`,
          `Q ${exitX} ${safeY} ${exitX + r} ${safeY}`,
          `L ${midX - r} ${safeY}`,
          `Q ${midX} ${safeY} ${midX} ${safeY + sy2 * r}`,
          `L ${midX} ${y2 - sy2 * r}`,
          `Q ${midX} ${y2} ${midX + r} ${y2}`,
          `L ${x2} ${y2}`,
        ].join(" ");
      }

      const dy = y2 - y1;
      const absDy = Math.abs(dy);
      if (absDy < 2) {
        return `M ${x1} ${y1} L ${x2} ${y2}`;
      }

      const signY = dy > 0 ? 1 : -1;
      if (style === "metro") {
        const bevel = Math.min(22, absDy / 2, (midX - x1) / 2, (x2 - midX) / 2);
        return [
          `M ${x1} ${y1}`,
          `L ${midX - bevel} ${y1}`,
          `L ${midX} ${y1 + signY * bevel}`,
          `L ${midX} ${y2 - signY * bevel}`,
          `L ${midX + bevel} ${y2}`,
          `L ${x2} ${y2}`,
        ].join(" ");
      }

      const r = Math.min(10, absDy / 2, (midX - x1) / 2, (x2 - midX) / 2);
      return [
        `M ${x1} ${y1}`,
        `L ${midX - r} ${y1}`,
        `Q ${midX} ${y1} ${midX} ${y1 + signY * r}`,
        `L ${midX} ${y2 - signY * r}`,
        `Q ${midX} ${y2} ${midX + r} ${y2}`,
        `L ${x2} ${y2}`,
      ].join(" ");
    }

    const stepOut = 26;
    const detourY = y2 >= y1 ? Math.max(y1, y2) + 90 + trackOffset : Math.min(y1, y2) - 90 + trackOffset;
    const r = 10;
    const sy1 = detourY > y1 ? 1 : -1;
    const sy2 = y2 > detourY ? 1 : -1;
    return [
      `M ${x1} ${y1}`,
      `L ${x1 + stepOut - r} ${y1}`,
      `Q ${x1 + stepOut} ${y1} ${x1 + stepOut} ${y1 + sy1 * r}`,
      `L ${x1 + stepOut} ${detourY - sy1 * r}`,
      `Q ${x1 + stepOut} ${detourY} ${x1 + stepOut - r} ${detourY}`,
      `L ${x2 - stepOut + r} ${detourY}`,
      `Q ${x2 - stepOut} ${detourY} ${x2 - stepOut} ${detourY + sy2 * r}`,
      `L ${x2 - stepOut} ${y2 - sy2 * r}`,
      `Q ${x2 - stepOut} ${y2} ${x2 - stepOut + r} ${y2}`,
      `L ${x2} ${y2}`,
    ].join(" ");
  },

  drawEdges() {
    const svg = document.getElementById("edges-svg");
    if (!svg) return;

    const palette = (window.GraphDetective && GraphDetective.ALIAS_PALETTE) || [];
    const aliasMarkersSvg = palette
      .map(
        (pal, idx) => `
        <marker id="arr-alias-${idx}" viewBox="0 0 10 10" refX="8" refY="5" markerWidth="6" markerHeight="6" orient="auto-start-reverse">
          <path d="M 0 1 L 10 5 L 0 9 z" fill="${pal.color}"/>
        </marker>`
      )
      .join("");

    svg.innerHTML = `
      <defs>
        <marker id="arr" viewBox="0 0 10 10" refX="8" refY="5" markerWidth="6" markerHeight="6" orient="auto-start-reverse">
          <path d="M 0 1 L 10 5 L 0 9 z" fill="#64748b"/>
        </marker>
        <marker id="arr-cll" viewBox="0 0 10 10" refX="8" refY="5" markerWidth="6" markerHeight="6" orient="auto-start-reverse">
          <path d="M 0 1 L 10 5 L 0 9 z" fill="#06b6d4"/>
        </marker>
        ${aliasMarkersSvg}
      </defs>`;

    const nodes = (App.state && App.state.nodes) ? App.state.nodes : {};
    const edgesList = (App.state && App.state.edges) ? App.state.edges : [];
    const isTB = App.layoutDir === "TB";
    const drawnPairs = new Set();

    const detRes = window.GraphDetective ? GraphDetective.detectiveResult : null;
    const isCllMode = Boolean(detRes && detRes.mode === "column_lineage");
    const cllEdgeMap = {};

    const aliasHl =
      window.GraphDetective && GraphDetective.getActiveAliasHighlights
        ? GraphDetective.getActiveAliasHighlights()
        : { nodeHalos: {}, edgeHighlights: {} };
    const aliasEdgeMap = aliasHl.edgeHighlights || {};

    const resolveVisibleId = (nid) => {
      const n = nodes[nid];
      if (!n) return nid;
      if (n.node_type === "cte" && GraphTab.collapsedClusters[n.owner_table]) {
        return n.owner_table;
      }
      return nid;
    };

    if (isCllMode && detRes.active_edges) {
      for (const ae of detRes.active_edges) {
        const fId = resolveVisibleId(ae.from);
        const tId = resolveVisibleId(ae.to);
        if (fId !== tId) {
          const pk = `${fId}->${tId}`;
          if (!cllEdgeMap[pk]) {
            cllEdgeMap[pk] = {
              from_title: (nodes[fId] && nodes[fId].title) || ae.from_title || fId,
              to_title: (nodes[tId] && nodes[tId].title) || ae.to_title || tId,
              transitions: [],
            };
          }
          const trList = ae.transitions && ae.transitions.length
            ? ae.transitions
            : [{ src_col: ae.via_col || "", dst_col: ae.via_col || "", expr: "", clauses: ["SELECT"] }];
          cllEdgeMap[pk].transitions.push(...trList);
        }
      }
    }

    const allCardRects = [];
    document.querySelectorAll(".node-card").forEach((el) => {
      const nid = el.dataset.nodeId;
      const n = nodes[nid];
      if (!n) return;
      const w = el.offsetWidth ? el.offsetWidth : 360;
      const h = el.offsetHeight ? el.offsetHeight : 80;
      allCardRects.push({ nid, left: n.x, right: n.x + w, top: n.y, bottom: n.y + h });
    });

    const validEdges = [];
    const outByNode = {};
    const inByNode = {};

    for (const e of edgesList) {
      const fromId = resolveVisibleId(e.from);
      const toId = resolveVisibleId(e.to);
      if (fromId === toId) continue;
      const pairKey = `${fromId}->${toId}`;
      if (drawnPairs.has(pairKey)) continue;
      const u = nodes[fromId], v = nodes[toId];
      if (!u || !v) continue;
      const uEl = document.querySelector(`.node-card[data-node-id="${fromId}"]`);
      const vEl = document.querySelector(`.node-card[data-node-id="${toId}"]`);
      if (!uEl || !vEl) continue;

      drawnPairs.add(pairKey);
      const item = { fromId, toId, pairKey, u, v, uEl, vEl };
      validEdges.push(item);
      (outByNode[fromId] = outByNode[fromId] || []).push(item);
      (inByNode[toId] = inByNode[toId] || []).push(item);
    }

    for (const list of Object.values(outByNode)) {
      list.sort((a, b) => (a.v.y - b.v.y) || (a.v.x - b.v.x));
      list.forEach((it, idx) => {
        it.outSlot = idx;
        it.outTotal = list.length;
      });
    }
    for (const list of Object.values(inByNode)) {
      list.sort((a, b) => (a.u.y - b.u.y) || (a.u.x - b.u.x));
      list.forEach((it, idx) => {
        it.inSlot = idx;
        it.inTotal = list.length;
      });
    }

    const corridorGroups = {};
    for (const it of validEdges) {
      const corKey = `${Math.round(it.v.x / 200)}`;
      (corridorGroups[corKey] = corridorGroups[corKey] || []).push(it);
    }
    for (const list of Object.values(corridorGroups)) {
      list.sort((a, b) => (a.u.y + a.v.y) - (b.u.y + b.v.y));
      list.forEach((it, idx) => {
        const mid = (list.length - 1) / 2;
        it.trackOffset = Math.round((idx - mid) * 11);
      });
    }

    for (const it of validEdges) {
      const { fromId, toId, u, v, uEl, vEl, pairKey, outSlot, outTotal, inSlot, inTotal, trackOffset } = it;
      const uW = uEl.offsetWidth ? uEl.offsetWidth : 360;
      const uH = uEl.offsetHeight ? uEl.offsetHeight : 54;
      const vW = vEl.offsetWidth ? vEl.offsetWidth : 360;
      const vH = vEl.offsetHeight ? vEl.offsetHeight : 54;

      let x1, y1, x2, y2;
      if (isTB) {
        x1 = u.x + uW / 2;
        y1 = u.y + uH;
        x2 = v.x + vW / 2;
        y2 = v.y;
      } else {
        const outStep = Math.min(22, Math.max(8, (uH - 28) / Math.max(1, outTotal)));
        const inStep = Math.min(24, Math.max(8, (vH - 32) / Math.max(1, inTotal)));
        const outOffsetY = Math.round((outSlot - (outTotal - 1) / 2) * outStep);
        const inOffsetY = Math.round((inSlot - (inTotal - 1) / 2) * inStep);

        x1 = u.x + uW;
        y1 = Math.round(u.y + uH / 2 + outOffsetY);
        x2 = v.x;
        y2 = Math.round(v.y + vH / 2 + inOffsetY);
      }

      const obstacles = allCardRects.filter((r) => r.nid !== fromId && r.nid !== toId);
      const dPath = this._buildEdgeSvgPath(x1, y1, x2, y2, trackOffset || 0, isTB, obstacles);
      const cllInfo = cllEdgeMap[pairKey];
      const isHighlighted = Boolean(cllInfo);
      const aliasMatches = aliasEdgeMap[pairKey] || [];
      const activeAliasEdge = aliasMatches.length > 0 ? aliasMatches[0] : null;

      // Если на линии включена подсветка алиаса — рисуем мягкий фоновый ореол под основной стрелкой
      if (activeAliasEdge && !isHighlighted) {
        const glowPath = document.createElementNS("http://www.w3.org/2000/svg", "path");
        glowPath.setAttribute("d", dPath);
        glowPath.setAttribute("fill", "none");
        glowPath.setAttribute("stroke", activeAliasEdge.pal.border);
        glowPath.setAttribute("stroke-width", "9");
        glowPath.setAttribute("opacity", "0.26");
        glowPath.style.pointerEvents = "none";
        svg.appendChild(glowPath);
      }

      const p = document.createElementNS("http://www.w3.org/2000/svg", "path");
      p.setAttribute("d", dPath);
      p.setAttribute("fill", "none");

      if (isHighlighted) {
        p.setAttribute("stroke", "#06b6d4");
        p.setAttribute("stroke-width", "3.5");
        p.setAttribute("marker-end", "url(#arr-cll)");
      } else if (activeAliasEdge) {
        const pal = activeAliasEdge.pal;
        const palIdx = pal.idx !== undefined ? pal.idx : 0;
        p.setAttribute("stroke", pal.color);
        p.setAttribute("stroke-width", "3.6");
        p.setAttribute("marker-end", `url(#arr-alias-${palIdx})`);
      } else {
        p.setAttribute("stroke", "#64748b");
        p.setAttribute("stroke-width", "2.1");
        p.setAttribute("marker-end", "url(#arr)");
      }

      p.style.pointerEvents = "none";
      if (isCllMode && !isHighlighted) {
        p.setAttribute("opacity", "0.20");
      }
      svg.appendChild(p);

      if (isHighlighted) {
        const hitPath = document.createElementNS("http://www.w3.org/2000/svg", "path");
        hitPath.setAttribute("d", dPath);
        hitPath.setAttribute("fill", "none");
        hitPath.setAttribute("stroke", "transparent");
        hitPath.setAttribute("stroke-width", "18");
        hitPath.style.pointerEvents = "stroke";
        hitPath.style.cursor = "pointer";

        hitPath.addEventListener("mouseenter", (ev) => {
          p.setAttribute("stroke-width", "5.0");
          p.setAttribute("stroke", "#22d3ee");
          const tip = document.getElementById("pred-history-tooltip");
          if (!tip) return;
          const rowsHtml = cllInfo.transitions
            .map((tr) => {
              const clsBadge = tr.clauses && tr.clauses.length ? ` <span class="badge-pill">[${App.esc(tr.clauses.join(", "))}]</span>` : "";
              const exprLine = tr.expr ? `<div style="font-size:11px; color:var(--text-muted); margin-top:2px;">Формула: <code>${App.esc(tr.expr)}</code></div>` : "";
              return `<div style="margin-bottom:5px; font-family:monospace;">
                        • <b>${App.esc(cllInfo.from_title)}.${App.esc(tr.src_col)}</b> ➔ <b>${App.esc(cllInfo.to_title)}.${App.esc(tr.dst_col)}</b>${clsBadge}
                        ${exprLine}
                      </div>`;
            })
            .join("");
          tip.innerHTML = `
            <div style="font-weight:800; color:#06b6d4; margin-bottom:6px;">
              🧬 Переход поля: ${App.esc(cllInfo.from_title)} ➔ ${App.esc(cllInfo.to_title)}
            </div>
            ${rowsHtml}
          `;
          tip.style.display = "block";
          GraphTab.movePredHistoryTooltip(ev);
        });

        hitPath.addEventListener("mousemove", (ev) => {
          GraphTab.movePredHistoryTooltip(ev);
        });

        hitPath.addEventListener("mouseleave", () => {
          p.setAttribute("stroke-width", "3.5");
          p.setAttribute("stroke", "#06b6d4");
          GraphTab.hidePredHistoryTooltip();
        });

        svg.appendChild(hitPath);
      }
    }

    this.renderMinimap();
  },

  renderMinimap() {
    const wrap = document.getElementById("canvas-wrap");
    this.ensureBottomRightDock(wrap);
    const mmSvg = document.getElementById("minimap-svg");
    const inner = document.getElementById("canvas-inner");
    if (!mmSvg || !inner) return;

    const nodes = (App.state && App.state.nodes) ? App.state.nodes : {};
    if (Object.keys(nodes).length === 0) {
      mmSvg.innerHTML = "";
      return;
    }

    const baseW = parseFloat(inner.style.width) || 4200;
    const baseH = parseFloat(inner.style.height) || 2600;
    mmSvg.setAttribute("viewBox", `0 0 ${Math.round(baseW)} ${Math.round(baseH)}`);

    const aliasHl =
      window.GraphDetective && GraphDetective.getActiveAliasHighlights
        ? GraphDetective.getActiveAliasHighlights()
        : { nodeHalos: {}, edgeHighlights: {} };
    const nodeHalosMap = aliasHl.nodeHalos || {};

    const edges = (App.state && App.state.edges) ? App.state.edges : [];
    const parts = [];

    for (const e of edges) {
      const u = nodes[e.from], v = nodes[e.to];
      if (!u || !v) continue;
      if (u.node_type === "cte" && GraphTab.collapsedClusters[u.owner_table]) continue;
      if (v.node_type === "cte" && GraphTab.collapsedClusters[v.owner_table]) continue;
      parts.push(
        `<line x1="${u.x + 180}" y1="${u.y + 50}" x2="${v.x + 180}" y2="${v.y + 50}" stroke="#94a3b8" stroke-width="12" opacity="0.6" />`
      );
    }

    for (const [nid, n] of Object.entries(nodes)) {
      if (n.node_type === "cte" && GraphTab.collapsedClusters[n.owner_table]) continue;
      const el = document.querySelector(`.node-card[data-node-id="${nid}"]`);
      const w = (el && el.offsetWidth) ? el.offsetWidth : 360;
      const h = (el && el.offsetHeight) ? el.offsetHeight : 110;
      const color =
        n.node_type === "staging" ? "#10b981" : n.node_type === "cte" ? "#8b5cf6" : "#3b82f6";
      const activeHalos = nodeHalosMap[nid] || [];
      const stroke =
        activeHalos.length > 0
          ? activeHalos[0].pal.border
          : nid === App.selectedNodeId
          ? "#f59e0b"
          : "#ffffff";
      const sw = activeHalos.length > 0 || nid === App.selectedNodeId ? 22 : 8;
      parts.push(
        `<rect x="${n.x}" y="${n.y}" width="${w}" height="${h}" rx="18" fill="${color}" stroke="${stroke}" stroke-width="${sw}" opacity="0.9" />`
      );
    }

    parts.push(
      `<rect id="minimap-vp-rect" x="0" y="0" width="400" height="300" fill="rgba(59,130,246,0.14)" stroke="#2563eb" stroke-width="18" rx="14" />`
    );
    mmSvg.innerHTML = parts.join("");
    this.updateMinimapViewport();
  },

  updateMinimapViewport() {
    const vp = document.getElementById("minimap-vp-rect");
    const wrap = document.getElementById("canvas-wrap");
    if (!vp || !wrap) return;

    const z = GraphTab.zoom || 1.0;
    const vpX = Math.round(wrap.scrollLeft / z);
    const vpY = Math.round(wrap.scrollTop / z);
    const vpW = Math.round(wrap.clientWidth / z);
    const vpH = Math.round(wrap.clientHeight / z);

    vp.setAttribute("x", String(vpX));
    vp.setAttribute("y", String(vpY));
    vp.setAttribute("width", String(vpW));
    vp.setAttribute("height", String(vpH));
  },
};