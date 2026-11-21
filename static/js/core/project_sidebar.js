// Файл: static/js/core/project_sidebar.js
// Каркас боковых панелей, сплиттеры, компактный поповер Заметки в шапке (доступен на Вкладках 1, 2 и 3)
// и автосохранение UI-контекста проекта:
// - Левый сплиттер проектов ('<' скрыть влево / '>' раскрыть вправо)
// - Правый сплиттер содержания ('>' скрыть вправо / '<' раскрыть влево)
// - Операции дерева проектов (CRUD, Drag&Drop, рендер) выделены в static/js/core/project_tree_ops.js.

window.ProjectSidebar = {
  collapsed: localStorage.getItem("sqlu_proj_sidebar_collapsed") === "1",
  width: parseInt(localStorage.getItem("sqlu_proj_sidebar_w") || "260", 10),
  outlineCollapsed: localStorage.getItem("sqlu_outline_collapsed") === "1",
  outlineWidth: parseInt(localStorage.getItem("sqlu_outline_w") || "380", 10),
  searchFilter: "",
  expandedPaths: {},
  editingRelPath: null,
  movingRelPath: null,
  _uiSyncTimer: null,
  _restoringContext: false,

  init() {
    this.ensureDomStructure();
    this.applySidebarCollapseState();
    this.applyOutlineCollapseState();
    this.bindSplitterEvents();

    document.addEventListener("click", (e) => {
      if (!e.target.closest("#top-project-switcher-wrap")) {
        const dd = document.getElementById("top-project-dropdown");
        if (dd) dd.style.display = "none";
      }
      if (!e.target.closest("#top-note-wrap")) {
        this.closeNotePopover();
      }
    });
  },

  ensureDomStructure() {
    const brand = document.querySelector(".topbar .brand");
    if (brand && !document.getElementById("top-project-switcher-wrap")) {
      const wrap = document.createElement("div");
      wrap.id = "top-project-switcher-wrap";
      wrap.className = "top-project-switcher-wrap";
      wrap.innerHTML = `
        <button type="button" id="top-project-pill-btn" class="top-project-pill-btn"
                onclick="ProjectSidebar.toggleTopDropdown(event)"
                title="Активный проект (кликните для быстрого переключения или создания нового проекта с любой вкладки)">
          <span>📁</span>
          <span id="top-project-name-lbl">Стартовый проект</span>
          <span style="opacity:0.7; font-size:10px;">▾</span>
        </button>
        <div id="top-note-wrap" class="top-note-wrap">
          <button type="button" id="top-note-btn" class="top-note-btn"
                  onclick="ProjectSidebar.toggleNotePopover(event)"
                  title="Заметка к проекту (доступна на всех вкладках)">
            <span>📝</span>
            <span class="top-note-dot"></span>
          </button>
          <div id="top-note-popover" class="top-note-popover" onclick="event.stopPropagation()">
            <div class="card-head-row" style="padding-bottom:6px; border-bottom:1px solid var(--border);">
              <strong style="font-size:12.5px; color:var(--purple);">📝 Заметка к проекту</strong>
              <button type="button" class="btn-icon" onclick="ProjectSidebar.closeNotePopover()" title="Закрыть (Esc)">✖</button>
            </div>
            <textarea id="top-note-textarea"
                      class="top-note-textarea"
                      placeholder="Короткое описание задачи, гипотезы, контекст инцидента..."
                      oninput="ProjectSidebar.onDescriptionInput(this.value)"
                      onkeydown="if(event.key==='Escape'){ProjectSidebar.closeNotePopover();}"></textarea>
            <div style="display:flex; justify-content:space-between; align-items:center;">
              <span class="muted-note" style="font-size:11px;">Автосохранение в project.json</span>
              <button type="button" class="btn-primary" style="padding:3px 10px; font-size:11.5px;" onclick="ProjectSidebar.closeNotePopover()">Готово</button>
            </div>
          </div>
        </div>
        <span id="top-autosave-badge" class="top-autosave-badge" title="Все изменения автоматически сохраняются в папку saved/">
          ✓ Сохранено
        </span>
        <div id="top-project-dropdown" class="top-project-dropdown" style="display:none;" onclick="event.stopPropagation()"></div>
      `;
      brand.appendChild(wrap);
    }

    const taskGrid = document.querySelector("#pane-task .task-grid");
    if (taskGrid && !document.getElementById("project-sidebar-panel")) {
      taskGrid.classList.add("with-project-sidebar");

      const sidebar = document.createElement("aside");
      sidebar.id = "project-sidebar-panel";
      sidebar.className = "panel-card project-sidebar-panel";
      sidebar.style.width = `${this.width}px`;
      sidebar.innerHTML = `
        <div class="card-head-row" style="padding-bottom:6px; border-bottom:1px solid var(--border);">
          <strong style="font-size:13.5px; display:flex; align-items:center; gap:6px; cursor:pointer; user-select:none;"
                  ondblclick="ProjectSidebar.toggleExpandAllNodes()"
                  title="Двойной клик — свернуть или развернуть все вложенные папки">
            <span>📁 Проекты</span>
            <span class="badge-pill" id="proj-total-count-badge">1</span>
          </strong>
          <div style="display:flex; gap:4px;">
            <button class="btn-primary" style="padding:3px 8px; font-size:11.5px;"
                    onclick="ProjectSidebar.createNewProject('', false)"
                    title="Создать новый корневой проект в папке saved/">
              ➕ Новый
            </button>
            <button style="padding:3px 7px; font-size:11.5px;"
                    onclick="ProjectSidebar.forkActiveProject()"
                    title="Создать вложенный подпроект-копию внутри текущего проекта">
              🌿 Ветка
            </button>
          </div>
        </div>

        <div style="display:flex; gap:4px; align-items:center;">
          <input id="proj-search-inp"
                 placeholder="🔎 Поиск по проектам..."
                 autocomplete="off" spellcheck="false"
                 oninput="ProjectSidebar.onSearchInput(this.value)"
                 style="flex:1; min-width:0; padding:5px 8px; font-size:12px; border:1px solid var(--border); border-radius:6px; background:var(--bg-subtle); color:var(--text-main);" />
          <button class="btn-icon" id="proj-search-clear-btn" style="display:none;"
                  onclick="ProjectSidebar.onSearchInput('')" title="Очистить поиск">✖</button>
          <button type="button" id="proj-expand-all-btn"
                  style="display:none; padding:4px 7px; font-size:12px; font-weight:800; line-height:1;"
                  onclick="ProjectSidebar.toggleExpandAllNodes()"
                  title="Свернуть все вложенные папки">
            ⊟
          </button>
        </div>

        <div id="proj-root-dropzone" class="proj-root-dropzone"
             ondragover="event.preventDefault(); this.classList.add('drag-over')"
             ondragleave="this.classList.remove('drag-over')"
             ondrop="ProjectSidebar.onDropToRoot(event)">
          🏠 Отпустите здесь, чтобы вынести проект на верхний уровень
        </div>

        <div id="project-tree-host" class="project-tree-host"></div>
      `;

      const splitter = document.createElement("div");
      splitter.id = "project-sidebar-splitter";
      splitter.className = "v-splitter project-sidebar-splitter";
      splitter.innerHTML = `
        <button type="button" id="proj-splitter-toggle-btn" class="proj-splitter-toggle-btn"
                onclick="ProjectSidebar.toggleCollapse(event)"
                title="Скрыть панель проектов влево">
          &lt;
        </button>
      `;

      taskGrid.insertBefore(splitter, taskGrid.firstChild);
      taskGrid.insertBefore(sidebar, splitter);
    }

    if (!document.getElementById("proj-move-modal-backdrop")) {
      const modal = document.createElement("div");
      modal.id = "proj-move-modal-backdrop";
      modal.className = "modal-backdrop";
      modal.style.display = "none";
      modal.style.zIndex = "3500";
      document.body.appendChild(modal);
    }
  },

  bindSplitterEvents() {
    const splitEl = document.getElementById("project-sidebar-splitter");
    const panelEl = document.getElementById("project-sidebar-panel");
    if (splitEl && panelEl) {
      let draggingLeft = false;
      splitEl.addEventListener("mousedown", (e) => {
        if (e.target.closest("#proj-splitter-toggle-btn") || this.collapsed) return;
        e.preventDefault();
        draggingLeft = true;
      });
      window.addEventListener("mousemove", (e) => {
        if (!draggingLeft || this.collapsed) return;
        const newW = Math.max(200, Math.min(480, e.clientX - 14));
        this.width = Math.round(newW);
        panelEl.style.width = `${this.width}px`;
        localStorage.setItem("sqlu_proj_sidebar_w", String(this.width));
      });
      window.addEventListener("mouseup", () => {
        draggingLeft = false;
      });
    }

    const outSplitEl = document.getElementById("outline-sidebar-splitter");
    const outPanelEl = document.getElementById("outline-sidebar-panel");
    if (outSplitEl && outPanelEl) {
      let draggingRight = false;
      outSplitEl.addEventListener("mousedown", (e) => {
        if (e.target.closest("#outline-splitter-toggle-btn") || this.outlineCollapsed) return;
        e.preventDefault();
        draggingRight = true;
      });
      window.addEventListener("mousemove", (e) => {
        if (!draggingRight || this.outlineCollapsed) return;
        const newW = Math.max(240, Math.min(620, window.innerWidth - e.clientX - 14));
        this.outlineWidth = Math.round(newW);
        outPanelEl.style.width = `${this.outlineWidth}px`;
        localStorage.setItem("sqlu_outline_w", String(this.outlineWidth));
      });
      window.addEventListener("mouseup", () => {
        draggingRight = false;
      });
    }
  },

  toggleCollapse(e) {
    if (e) e.stopPropagation();
    this.collapsed = !this.collapsed;
    localStorage.setItem("sqlu_proj_sidebar_collapsed", this.collapsed ? "1" : "0");
    this.applySidebarCollapseState();
  },

  applySidebarCollapseState() {
    const panel = document.getElementById("project-sidebar-panel");
    const btn = document.getElementById("proj-splitter-toggle-btn");
    if (!panel || !btn) return;

    if (this.collapsed) {
      panel.style.display = "none";
      btn.innerHTML = "&gt;";
      btn.title = "Показать панель проектов";
    } else {
      panel.style.display = "flex";
      panel.style.width = `${this.width}px`;
      btn.innerHTML = "&lt;";
      btn.title = "Скрыть панель проектов влево";
    }
  },

  toggleOutlineCollapse(e) {
    if (e) e.stopPropagation();
    this.outlineCollapsed = !this.outlineCollapsed;
    localStorage.setItem("sqlu_outline_collapsed", this.outlineCollapsed ? "1" : "0");
    this.applyOutlineCollapseState();
  },

  applyOutlineCollapseState() {
    const panel = document.getElementById("outline-sidebar-panel");
    const btn = document.getElementById("outline-splitter-toggle-btn");
    if (!panel || !btn) return;

    if (this.outlineCollapsed) {
      panel.style.display = "none";
      btn.innerHTML = "&lt;";
      btn.title = "Развернуть панель содержания влево";
    } else {
      panel.style.display = "flex";
      panel.style.width = `${this.outlineWidth}px`;
      btn.innerHTML = "&gt;";
      btn.title = "Скрыть панель содержания вправо";
    }
  },

  toggleNotePopover(e) {
    if (e) e.stopPropagation();
    const pop = document.getElementById("top-note-popover");
    if (!pop) return;
    const dd = document.getElementById("top-project-dropdown");
    if (dd) dd.style.display = "none";

    const isOpening = pop.style.display !== "flex";
    pop.style.display = isOpening ? "flex" : "none";
    if (isOpening) {
      const ta = document.getElementById("top-note-textarea");
      const rawDesc = (App.state && App.state.active_project && App.state.active_project.description) || "";
      if (ta) {
        ta.value = rawDesc;
        setTimeout(() => ta.focus(), 15);
      }
    }
  },

  closeNotePopover() {
    const pop = document.getElementById("top-note-popover");
    if (pop) pop.style.display = "none";
  },

  toggleNoteExpanded(e) {
    this.toggleNotePopover(e);
  },

  _syncNoteUi(rawDesc) {
    const clean = String(rawDesc || "");
    const trimmed = clean.trim();
    const btn = document.getElementById("top-note-btn");
    if (btn) {
      btn.classList.toggle("has-note", Boolean(trimmed));
      btn.title = trimmed
        ? `📝 Заметка к проекту:\n${trimmed.slice(0, 220)}${trimmed.length > 220 ? "..." : ""}`
        : "📝 Добавить заметку к проекту (доступна на всех вкладках)";
    }
    const ta = document.getElementById("top-note-textarea");
    if (ta && document.activeElement !== ta) {
      ta.value = clean;
    }
  },

  onSearchInput(val) {
    this.searchFilter = String(val || "").trim().toLowerCase();
    const inp = document.getElementById("proj-search-inp");
    if (inp && inp.value !== val) inp.value = val;
    const clr = document.getElementById("proj-search-clear-btn");
    if (clr) clr.style.display = this.searchFilter ? "inline-flex" : "none";
    if (this.render) this.render();
  },

  onDescriptionInput(val) {
    if (!App.state || !App.state.active_project) return;
    App.state.active_project.description = val;
    this._syncNoteUi(val);
    this.scheduleUiStateSave();
  },

  markSavingIndicator(saving = false) {
    const badge = document.getElementById("top-autosave-badge");
    if (!badge) return;
    if (saving) {
      badge.innerText = "⏳ Сохранение...";
      badge.style.opacity = "1";
    } else {
      badge.innerText = "✓ Сохранено";
      badge.style.opacity = "0.82";
    }
  },

  collectCurrentUiState() {
    const activeTabBtn = document.querySelector(".tab-btn.active");
    const activeTab = activeTabBtn ? activeTabBtn.id.replace("tab-btn-", "") : "task";
    return {
      active_tab: activeTab,
      is_readonly: Boolean(window.EditorTab && EditorTab.isReadOnly),
      selected_node_id: App.selectedNodeId || null,
      layout_dir: App.layoutDir || "LR",
      layout_algo: (App.state && App.state.layout_algo) || "boxes",
      edge_style: (window.GraphCanvas && GraphCanvas.edgeStyle) || "orthogonal",
      manual_positions: (window.GraphTab && GraphTab.manualPositions) || {},
      collapsed_cards: (window.GraphTab && GraphTab.collapsedCards) || {},
      collapsed_clusters: (window.GraphTab && GraphTab.collapsedClusters) || {},
      focused_subgraph_node_id: (window.GraphTab && GraphTab.focusedSubgraphNodeId) || null,
      synth_reports: Array.isArray(App.synthReports) ? App.synthReports : [],
    };
  },

  scheduleUiStateSave(immediate = false) {
    if (this._restoringContext) return;
    clearTimeout(this._uiSyncTimer);
    this.markSavingIndicator(true);
    const delay = immediate ? 10 : 320;
    this._uiSyncTimer = setTimeout(async () => {
      const uiState = this.collectCurrentUiState();
      const desc = (App.state && App.state.active_project && App.state.active_project.description) || "";
      await App.apiPost("/api/project_sync_ui", {
        ui_state: uiState,
        detective_reports: App.detectiveReports || [],
        description: desc,
        _silent: true,
      });
      this.markSavingIndicator(false);
    }, delay);
  },

  applyLoadedProjectContext(state) {
    if (!state) return;
    this._restoringContext = true;
    try {
      App.state = state;
      if (Array.isArray(state.detective_reports)) {
        App.detectiveReports = state.detective_reports;
        App.updateReportsBadge();
      }

      const activeProj = state.active_project || {};
      const ui = activeProj.ui_state || {};

      if (Array.isArray(ui.synth_reports)) {
        App.synthReports = ui.synth_reports;
      } else {
        App.synthReports = [];
      }
      if (App.updateSynthReportsBadge) {
        App.updateSynthReportsBadge();
      }

      if (window.EditorTab) {
        if (EditorTab.switchProjectHistory) {
          EditorTab.switchProjectHistory(activeProj.rel_path || "__default__");
        }
        EditorTab.setCodeText(state.raw_script_text || "", false);
        EditorTab.setReadOnly(Boolean(ui.is_readonly));
      }

      if (window.GraphTab) {
        GraphTab.manualPositions = ui.manual_positions ? Object.assign({}, ui.manual_positions) : {};
        GraphTab.collapsedCards = ui.collapsed_cards ? Object.assign({}, ui.collapsed_cards) : {};
        GraphTab.collapsedClusters = ui.collapsed_clusters ? Object.assign({}, ui.collapsed_clusters) : {};
        GraphTab.focusedSubgraphNodeId = ui.focused_subgraph_node_id || null;
      }

      if (window.GraphCanvas && ui.edge_style) {
        GraphCanvas.edgeStyle = ui.edge_style;
      }
      if (window.GraphDetective) {
        GraphDetective.clear(true);
      }
      this.closeNotePopover();

      App.selectedNodeId = ui.selected_node_id || null;
      App.layoutDir = ui.layout_dir || state.layout_dir || "LR";
      App.updateDirButtonsUI();

      const wantTab = ui.active_tab || "task";
      const targetTab = (wantTab !== "task" && window.EditorTab && !EditorTab.isReadOnly) ? "task" : wantTab;
      document.querySelectorAll(".tab-btn").forEach((b) => b.classList.remove("active"));
      document.querySelectorAll(".tab-pane").forEach((p) => p.classList.remove("active"));
      const tBtn = document.getElementById(`tab-btn-${targetTab}`);
      const tPane = document.getElementById(`pane-${targetTab}`);
      if (tBtn) tBtn.classList.add("active");
      if (tPane) tPane.classList.add("active");

      App.renderAll();
    } finally {
      this._restoringContext = false;
    }
  },
};