// Файл: static/js/core/project_tree_ops.js
// Операции с деревом проектов, Drag & Drop, кнопка ⊟/⊞ «Свернуть/развернуть все» и рендер (ProjectSidebar):
// - Переключение, создание, ветвление, переименование, перемещение и удаление проектов.
// - Сворачивание/разворачивание отдельных узлов и всего дерева (toggleExpandAllNodes).
// - Отрисовка дерева проектов слева и выпадающего переключателя проектов в верхней шапке.

Object.assign(window.ProjectSidebar, {
  _collectParentPaths(nodes, out = []) {
    for (const n of nodes || []) {
      if (Array.isArray(n.children) && n.children.length > 0) {
        out.push(n.rel_path);
        this._collectParentPaths(n.children, out);
      }
    }
    return out;
  },

  toggleExpandAllNodes() {
    const tree = (App.state && App.state.projects_tree) || [];
    const parentPaths = this._collectParentPaths(tree);
    if (!parentPaths.length) return;

    const anyExpanded = parentPaths.some((p) => this.isNodeExpanded(p));
    const nextState = !anyExpanded;
    parentPaths.forEach((p) => {
      this.expandedPaths[p] = nextState;
    });
    this.render();
  },

  async switchProject(relPath) {
    if (!relPath) return;
    const activeRel = (App.state && App.state.active_project && App.state.active_project.rel_path) || "";
    if (relPath === activeRel) return;

    await App.apiPost("/api/project_sync_ui", {
      ui_state: this.collectCurrentUiState(),
      detective_reports: App.detectiveReports || [],
      description: (App.state && App.state.active_project && App.state.active_project.description) || "",
      _silent: true,
    });

    const res = await App.apiPost("/api/project_load", { rel_path: relPath });
    if (res.error) return App.showToast("⛔ " + res.error);

    const dd = document.getElementById("top-project-dropdown");
    if (dd) dd.style.display = "none";

    this.applyLoadedProjectContext(res);
    App.showToast(res.last_log || `📂 Открыт проект: ${relPath}`);
  },

  async createNewProject(parentRelPath = "", cloneCurrent = false) {
    const promptMsg = cloneCurrent
      ? "Имя нового вложенного проекта-ветки (с копией текущего SQL и данных):"
      : parentRelPath
      ? `Имя нового подпроекта внутри «${parentRelPath}»:`
      : "Имя нового проекта:";
    const defName = cloneCurrent ? "Гипотеза_1" : "Новый_проект";
    const name = prompt(promptMsg, defName);
    if (!name || !name.trim()) return;

    await App.apiPost("/api/project_sync_ui", {
      ui_state: this.collectCurrentUiState(),
      detective_reports: App.detectiveReports || [],
      _silent: true,
    });

    if (parentRelPath) {
      this.expandedPaths[parentRelPath] = true;
    }

    const res = await App.apiPost("/api/project_create", {
      name: name.trim(),
      parent_rel_path: parentRelPath,
      clone_current: cloneCurrent,
      initial_sql: "",
    });
    if (res.error) return App.showToast("⛔ " + res.error);

    const dd = document.getElementById("top-project-dropdown");
    if (dd) dd.style.display = "none";

    this.applyLoadedProjectContext(res);
    App.showToast(res.last_log || `✨ Создан проект «${name.trim()}»`);
  },

  async forkActiveProject() {
    const activeRel = (App.state && App.state.active_project && App.state.active_project.rel_path) || "";
    await this.createNewProject(activeRel, true);
  },

  startInlineRename(e, relPath) {
    if (e) e.stopPropagation();
    this.editingRelPath = relPath;
    this.render();
    setTimeout(() => {
      const inp = document.getElementById("proj-inline-rename-inp");
      if (inp) {
        inp.focus();
        inp.select();
      }
    }, 20);
  },

  async commitInlineRename(relPath, newName) {
    if (this.editingRelPath !== relPath) return;
    this.editingRelPath = null;
    const clean = String(newName || "").trim();
    if (!clean) {
      this.render();
      return;
    }
    const res = await App.apiPost("/api/project_rename", {
      rel_path: relPath,
      new_name: clean,
    });
    if (res.error) {
      App.showToast("⛔ " + res.error);
      this.render();
      return;
    }
    App.state = res;
    App.renderAll();
    App.showToast(res.last_log || "✏️ Проект переименован.");
  },

  openMoveModal(e, relPath) {
    if (e) e.stopPropagation();
    this.movingRelPath = relPath;
    const flat = (App.state && App.state.projects_flat) || [];
    const curParent = relPath.includes("/") ? relPath.split("/").slice(0, -1).join("/") : "";

    const validTargets = flat.filter(
      (p) => p.rel_path !== relPath && !p.rel_path.startsWith(relPath + "/")
    );

    const optionsHtml = [
      `<div class="proj-move-target-item ${curParent === "" ? "current-parent" : ""}"
            onclick="ProjectSidebar.confirmMoveProject('${App.esc(relPath)}', '')">
         <span>🏠 <b>В корень папки saved/ (верхний уровень)</b></span>
         ${curParent === "" ? '<span class="badge-pill">текущее место</span>' : ""}
       </div>`,
      ...validTargets.map((p) => {
        const indentPx = (p.depth || 0) * 16;
        const isCur = p.rel_path === curParent;
        return `
          <div class="proj-move-target-item ${isCur ? "current-parent" : ""}"
               style="padding-left:${12 + indentPx}px;"
               onclick="ProjectSidebar.confirmMoveProject('${App.esc(relPath)}', '${App.esc(p.rel_path)}')">
            <span>📁 <b>${App.esc(p.name)}</b> <span class="muted-note" style="font-size:11px;">(${App.esc(p.rel_path)})</span></span>
            ${isCur ? '<span class="badge-pill">текущий родитель</span>' : ""}
          </div>`;
      }),
    ].join("");

    const modal = document.getElementById("proj-move-modal-backdrop");
    if (!modal) return;
    modal.innerHTML = `
      <div class="modal-card" style="width:500px; max-width:94vw;">
        <div class="card-head-row" style="border-bottom:1px solid var(--border); padding-bottom:8px;">
          <strong>↪️ Перенести проект «${App.esc(relPath.split("/").pop())}»</strong>
          <button onclick="document.getElementById('proj-move-modal-backdrop').style.display='none'">✖</button>
        </div>
        <div class="muted-note">Выберите проект, внутрь которого нужно вложить «${App.esc(relPath)}», или перенесите его на верхний уровень:</div>
        <div class="proj-move-targets-list">${optionsHtml}</div>
        <div style="display:flex; justify-content:flex-end;">
          <button onclick="document.getElementById('proj-move-modal-backdrop').style.display='none'">Отмена</button>
        </div>
      </div>
    `;
    modal.style.display = "flex";
  },

  async confirmMoveProject(relPath, newParentRelPath) {
    const modal = document.getElementById("proj-move-modal-backdrop");
    if (modal) modal.style.display = "none";

    if (newParentRelPath) {
      this.expandedPaths[newParentRelPath] = true;
    }
    const res = await App.apiPost("/api/project_move", {
      rel_path: relPath,
      new_parent_rel_path: newParentRelPath,
    });
    if (res.error) return App.showToast("⛔ " + res.error);
    App.state = res;
    App.renderAll();
    App.showToast(res.last_log || "📦 Проект перенесён.");
  },

  async deleteProject(e, relPath, projName) {
    if (e) e.stopPropagation();
    if (!confirm(`Удалить проект «${projName}» (${relPath}) и все его вложенные подпроекты из папки saved/?`)) {
      return;
    }
    const res = await App.apiPost("/api/project_delete", { rel_path: relPath });
    if (res.error) return App.showToast("⛔ " + res.error);
    this.applyLoadedProjectContext(res);
    App.showToast(`🗑️ Проект «${projName}» удалён.`);
  },

  toggleNodeExpand(e, relPath) {
    if (e) e.stopPropagation();
    this.expandedPaths[relPath] = !this.isNodeExpanded(relPath);
    this.render();
  },

  isNodeExpanded(relPath) {
    if (this.searchFilter) return true;
    if (this.expandedPaths[relPath] !== undefined) return Boolean(this.expandedPaths[relPath]);
    return true;
  },

  onDragStartProject(e, relPath) {
    e.stopPropagation();
    if (e.dataTransfer) {
      e.dataTransfer.effectAllowed = "move";
      e.dataTransfer.setData("text/plain", relPath);
    }
    const dz = document.getElementById("proj-root-dropzone");
    if (dz) dz.style.display = "block";
  },

  onDragEndProject() {
    const dz = document.getElementById("proj-root-dropzone");
    if (dz) {
      dz.style.display = "none";
      dz.classList.remove("drag-over");
    }
    document.querySelectorAll(".proj-tree-row.drag-over").forEach((el) => el.classList.remove("drag-over"));
  },

  onDropOnProject(e, targetParentRel) {
    e.preventDefault();
    e.stopPropagation();
    const srcRel = e.dataTransfer ? e.dataTransfer.getData("text/plain") : "";
    document.querySelectorAll(".proj-tree-row.drag-over").forEach((el) => el.classList.remove("drag-over"));
    if (!srcRel || srcRel === targetParentRel) {
      setTimeout(() => this.onDragEndProject(), 0);
      return;
    }
    setTimeout(() => {
      this.onDragEndProject();
      this.confirmMoveProject(srcRel, targetParentRel);
    }, 0);
  },

  onDropToRoot(e) {
    e.preventDefault();
    e.stopPropagation();
    const srcRel = e.dataTransfer ? e.dataTransfer.getData("text/plain") : "";
    const dz = document.getElementById("proj-root-dropzone");
    if (dz) dz.classList.remove("drag-over");
    if (!srcRel) {
      setTimeout(() => this.onDragEndProject(), 0);
      return;
    }
    setTimeout(() => {
      this.onDragEndProject();
      this.confirmMoveProject(srcRel, "");
    }, 0);
  },

  toggleTopDropdown(e) {
    if (e) e.stopPropagation();
    const dd = document.getElementById("top-project-dropdown");
    if (!dd) return;
    const isOpening = dd.style.display === "none";
    if (isOpening) {
      this.renderTopDropdown(dd);
      dd.style.display = "flex";
    } else {
      dd.style.display = "none";
    }
  },

  renderTopDropdown(dd) {
    const flat = (App.state && App.state.projects_flat) || [];
    const activeRel = (App.state && App.state.active_project && App.state.active_project.rel_path) || "";

    const itemsHtml = flat
      .map((p) => {
        const isAct = p.rel_path === activeRel;
        const padLeft = 10 + (p.depth || 0) * 15;
        return `
          <div class="top-proj-dd-item ${isAct ? "active" : ""}"
               style="padding-left:${padLeft}px;"
               onclick="ProjectSidebar.switchProject('${App.esc(p.rel_path)}')">
            <span>${p.depth > 0 ? "↳ 📁" : "📁"} <b>${App.esc(p.name)}</b></span>
            <span class="badge-pill" style="font-size:10.5px;">${App.esc(p.dialect.toUpperCase())}</span>
          </div>`;
      })
      .join("");

    dd.innerHTML = `
      <div style="display:flex; justify-content:space-between; align-items:center; padding-bottom:6px; border-bottom:1px solid var(--border);">
        <strong style="font-size:12px;">📁 Быстрое переключение проекта</strong>
        <div style="display:flex; gap:4px;">
          <button class="btn-primary" style="padding:2px 8px; font-size:11px;"
                  onclick="ProjectSidebar.createNewProject('', false)">
            ➕ Новый проект
          </button>
          <button style="padding:2px 7px; font-size:11px;"
                  onclick="ProjectSidebar.forkActiveProject()"
                  title="Создать дочернюю ветку текущего проекта">
            🌿 Ветка
          </button>
        </div>
      </div>
      <div class="top-proj-dd-list">${itemsHtml || '<div class="muted-note">Нет проектов</div>'}</div>
    `;
  },

  _nodeMatchesFilter(node) {
    if (!this.searchFilter) return true;
    const hay = `${node.name} ${node.rel_path} ${node.description || ""} ${node.dialect || ""}`.toLowerCase();
    if (hay.includes(this.searchFilter)) return true;
    return (node.children || []).some((ch) => this._nodeMatchesFilter(ch));
  },

  _getTabMiniMeta(tabId) {
    const t = String(tabId || "task").toLowerCase();
    if (t === "graph") {
      return { icon: "🕸️", title: "Последняя вкладка: 2. Распутыватель (Граф)" };
    }
    if (t === "diff") {
      return { icon: "⚖️", title: "Последняя вкладка: 3. Diff и Финал" };
    }
    return { icon: "📄", title: "Последняя вкладка: 1. Скрипт и содержание" };
  },

  _renderTreeNodesHtml(nodes, depth = 0) {
    const activeRel = (App.state && App.state.active_project && App.state.active_project.rel_path) || "";
    const out = [];

    for (const n of nodes) {
      if (!this._nodeMatchesFilter(n)) continue;
      const hasChildren = Array.isArray(n.children) && n.children.length > 0;
      const isExp = this.isNodeExpanded(n.rel_path);
      const isAct = n.rel_path === activeRel;
      const isEditing = this.editingRelPath === n.rel_path;
      const activeDomTabBtn = isAct ? document.querySelector(".tab-btn.active") : null;
      const resolvedTab = isAct && activeDomTabBtn
        ? activeDomTabBtn.id.replace("tab-btn-", "")
        : (n.active_tab || (n.ui_state && n.ui_state.active_tab) || "task");
      const tabMeta = this._getTabMiniMeta(resolvedTab);
      const indentPx = depth * 14;

      const caretHtml = hasChildren
        ? `<span class="proj-tree-caret" onclick="ProjectSidebar.toggleNodeExpand(event, '${App.esc(n.rel_path)}')">${isExp ? "▾" : "▸"}</span>`
        : `<span class="proj-tree-caret-spacer">•</span>`;

      const titleHtml = isEditing
        ? `<input id="proj-inline-rename-inp"
                  class="proj-inline-rename-inp"
                  value="${App.esc(n.name)}"
                  onclick="event.stopPropagation()"
                  onkeydown="if(event.key==='Enter'){event.preventDefault();ProjectSidebar.commitInlineRename('${App.esc(n.rel_path)}', this.value);}else if(event.key==='Escape'){ProjectSidebar.editingRelPath=null;ProjectSidebar.render();}"
                  onblur="ProjectSidebar.commitInlineRename('${App.esc(n.rel_path)}', this.value)" />`
        : `<span class="proj-tree-name"
                 ondblclick="ProjectSidebar.startInlineRename(event, '${App.esc(n.rel_path)}')"
                 title="${App.esc(n.name)}${n.description ? "\n📝 " + App.esc(n.description) : ""}\nПуть: saved/${App.esc(n.rel_path)}">
             ${App.esc(n.name)}
           </span>`;

      const metaSub = [];
      if (n.queries_count > 0 || n.staging_count > 0) {
        metaSub.push(`${n.staging_count + n.queries_count} табл.`);
      }
      if (n.reports_count > 0) {
        metaSub.push(`🕵️ ${n.reports_count}`);
      }

      out.push(`
        <div class="proj-tree-row ${isAct ? "active" : ""}"
             style="padding-left:${6 + indentPx}px;"
             data-drop-hint="↳ Вложить внутрь"
             draggable="${!isEditing}"
             ondragstart="ProjectSidebar.onDragStartProject(event, '${App.esc(n.rel_path)}')"
             ondragend="ProjectSidebar.onDragEndProject()"
             ondragover="event.preventDefault(); this.classList.add('drag-over')"
             ondragleave="this.classList.remove('drag-over')"
             ondrop="ProjectSidebar.onDropOnProject(event, '${App.esc(n.rel_path)}')"
             onclick="ProjectSidebar.switchProject('${App.esc(n.rel_path)}')">
          <div class="proj-tree-main">
            ${caretHtml}
            <span class="proj-folder-icon">${hasChildren ? "📂" : "📁"}</span>
            ${titleHtml}
            <span class="proj-tab-icon" title="${App.esc(tabMeta.title)}">${tabMeta.icon}</span>
          </div>

          <div class="proj-tree-right">
            ${metaSub.length ? `<span class="proj-meta-tag">${App.esc(metaSub.join(" • "))}</span>` : ""}
            <span class="proj-row-actions" onclick="event.stopPropagation()">
              <button class="btn-icon" onclick="ProjectSidebar.createNewProject('${App.esc(n.rel_path)}', false)" title="Создать вложенный подпроект внутри «${App.esc(n.name)}»">➕</button>
              <button class="btn-icon" onclick="ProjectSidebar.openMoveModal(event, '${App.esc(n.rel_path)}')" title="Перенести проект в другой проект или в корень">↪️</button>
              <button class="btn-icon" onclick="ProjectSidebar.deleteProject(event, '${App.esc(n.rel_path)}', '${App.esc(n.name)}')" title="Удалить проект">🗑️</button>
            </span>
          </div>
        </div>
      `);

      if (hasChildren && isExp) {
        out.push(this._renderTreeNodesHtml(n.children, depth + 1));
      }
    }
    return out.join("");
  },

  render() {
    this.ensureDomStructure();
    if (!App.state) return;

    const activeProj = App.state.active_project || {};
    const tree = App.state.projects_tree || [];
    const flat = App.state.projects_flat || [];

    const topLbl = document.getElementById("top-project-name-lbl");
    if (topLbl) {
      topLbl.innerText = activeProj.rel_path
        ? activeProj.rel_path.split("/").join(" / ")
        : (activeProj.name || "Проект");
    }

    const cntBadge = document.getElementById("proj-total-count-badge");
    if (cntBadge) cntBadge.innerText = String(flat.length || 1);

    const parentPaths = this._collectParentPaths(tree);
    const expBtn = document.getElementById("proj-expand-all-btn");
    if (expBtn) {
      if (parentPaths.length > 0 && !this.searchFilter) {
        const anyExp = parentPaths.some((p) => this.isNodeExpanded(p));
        expBtn.style.display = "inline-flex";
        expBtn.innerText = anyExp ? "⊟" : "⊞";
        expBtn.title = anyExp
          ? "Свернуть все вложенные папки"
          : "Развернуть все вложенные папки";
      } else {
        expBtn.style.display = "none";
      }
    }

    const rawDesc = activeProj.description || "";
    if (this._syncNoteUi) {
      this._syncNoteUi(rawDesc);
    }

    const host = document.getElementById("project-tree-host");
    if (!host) return;
    const html = this._renderTreeNodesHtml(tree, 0);
    host.innerHTML =
      html ||
      `<div class="muted-note" style="padding:10px; text-align:center;">Проекты по фильтру не найдены.</div>`;
  },
});