// Файл: static/js/tabs/mock_gen_modal.js
// Конструктор входных таблиц и тестовых данных (CREATE TABLE + INSERT):
// - Управление окном конструктора, структурой колонок и таблицей строк.
// - Отслеживание флага _is_dirty (нетронутые таблицы не перезаписываются в скрипте и сохраняют ::json и комментарии).
// - Парсер вставки из буфера (SQL INSERT / VALUES / CSV / TSV / Markdown) вынесен в static/js/tabs/mock_paste_parser.js.

window.MockGenModal = {
  schemaData: null,
  activeTableIdx: 0,
  activeSubTab: "data",
  workingTables: [],
  lastReversePreview: null,

  defaultTypes: [
    "INTEGER",
    "BIGINT",
    "DECIMAL(12, 2)",
    "VARCHAR(50)",
    "VARCHAR(100)",
    "VARCHAR(1000)",
    "TEXT",
    "DATE",
    "TIMESTAMP",
    "BOOLEAN",
    "JSON",
    "INTEGER[]",
    "VARCHAR[]",
  ],

  _normalizeCellValueFromBackend(val) {
    if (val === null || val === undefined) return "";
    if (Array.isArray(val) || (typeof val === "object" && val !== null)) {
      try {
        return JSON.stringify(val);
      } catch (e) {
        return String(val);
      }
    }
    return val;
  },

  async open() {
    const res = await App.apiPost("/api/mock_schema", {});
    if (res.error) return App.showToast("⛔ " + res.error);

    this.schemaData = res;
    this.activeSubTab = "data";
    this.lastReversePreview = null;

    this.workingTables = (res.tables || []).map((t) => {
      const isComp = Boolean(t.is_computed);
      const initialRows = (t.existing_rows || []).map((r) => {
        const cleanRow = { _readonly: isComp };
        Object.keys(r).forEach((k) => {
          cleanRow[k] = this._normalizeCellValueFromBackend(r[k]);
        });
        return cleanRow;
      });

      return {
        table_name: t.table_name,
        is_computed: isComp,
        has_create_in_script: t.has_create_in_script,
        include_create: !isComp,
        _is_dirty: !isComp && !t.has_create_in_script,
        used_columns: t.used_columns || [],
        direct_sources: t.direct_sources || [],
        exclusive_sources: t.exclusive_sources || [],
        columns: t.columns.map((c) => ({
          name: c.name,
          type: c.type ? c.type.toUpperCase() : "VARCHAR(100)",
        })),
        rows: initialRows,
      };
    });
    this.activeTableIdx = 0;

    const backdrop = document.getElementById("mock-gen-backdrop");
    if (backdrop) {
      const card = backdrop.querySelector(".modal-card");
      if (card) {
        card.style.width = "1180px";
        card.style.maxWidth = "96vw";
      }
      backdrop.style.display = "flex";
    }
    this.render();
  },

  close() {
    document.getElementById("mock-gen-backdrop").style.display = "none";
    if (this.closeReverseReviewModal) this.closeReverseReviewModal();
  },

  selectTable(idx) {
    this.activeTableIdx = idx;
    this.render();
  },

  setSubTab(tabName) {
    this.activeSubTab = tabName === "schema" ? "schema" : "data";
    this.render();
  },

  pruneUnusedColumns() {
    const cur = this.workingTables[this.activeTableIdx];
    if (!cur) return;
    const usedSet = new Set((cur.used_columns || []).map((c) => c.toLowerCase()));
    if (!usedSet.size) {
      return App.showToast("ℹ️ Для этой таблицы в запросах нет явных обращений к колонкам.");
    }
    const beforeCnt = cur.columns.length;
    const keptCols = cur.columns.filter((c) => usedSet.has(c.name.toLowerCase()));
    if (!keptCols.length) {
      return App.showToast("⚠️ Ни одна из текущих колонок таблицы не совпала с используемыми в запросе.");
    }
    if (keptCols.length === beforeCnt) {
      return App.showToast("✅ Все колонки этой таблицы уже используются в запросе!");
    }
    cur.columns = keptCols;
    cur._is_dirty = true;
    const keptNames = new Set(keptCols.map((c) => c.name));
    cur.rows.forEach((r) => {
      Object.keys(r).forEach((k) => {
        if (!k.startsWith("_") && !keptNames.has(k)) delete r[k];
      });
    });
    this.render();
    App.showToast(`✂️ Оставлено используемых колонок: ${keptCols.length} из ${beforeCnt}!`);
  },

  render() {
    const listEl = document.getElementById("mock-tables-list");
    const mainEl = document.getElementById("mock-table-editor");
    if (!listEl || !mainEl) return;

    const prevScrollWrap = document.getElementById("mock-grid-scroll-wrap");
    const savedScrollLeft = prevScrollWrap ? prevScrollWrap.scrollLeft : 0;
    const savedScrollTop = prevScrollWrap ? prevScrollWrap.scrollTop : 0;

    if (!this.workingTables.length) {
      listEl.innerHTML = `<div class="muted-note">Нет таблиц.</div>`;
      mainEl.innerHTML = `<div class="muted-note">Сначала вставьте хотя бы один SELECT или CREATE TABLE в скрипт на Вкладке 1.</div>`;
      return;
    }

    const fillEmptyHeaderBtn = `
      <div style="margin-bottom:8px; padding-bottom:8px; border-bottom:1px solid var(--border);">
        <button onclick="MockGenModal.fillAllEmptyTablesRandom(5)"
                style="width:100%; justify-content:center; font-weight:700; padding:6px 8px;"
                title="Автоматически сгенерировать по 5 строк во все пустые входные таблицы (Staging)">
          ⚡ Заполнить пустые таблицы (+5 стр.)
        </button>
      </div>
    `;

    listEl.innerHTML =
      fillEmptyHeaderBtn +
      this.workingTables
        .map((t, i) => {
          const isAct = i === this.activeTableIdx;
          const isComp = Boolean(t.is_computed);
          const iconSquare = isComp ? "🟪" : "🟩";
          const newAddedCnt = isComp ? (t.rows || []).filter((r) => !r._readonly).length : 0;
          const badgeText =
            isComp && newAddedCnt > 0
              ? `🦆 ${t.rows.length} стр. (+${newAddedCnt} нов.)`
              : `🦆 ${t.rows.length} стр.`;
          const badge =
            t.rows.length > 0
              ? `<span class="badge-pill" style="${
                  isComp
                    ? "color:var(--purple);border-color:var(--purple);background:var(--purple-bg);"
                    : "color:var(--green);border-color:var(--green);"
                }">${badgeText}</span>`
              : `<span class="badge-pill">0 стр.</span>`;
          const subNote = isComp
            ? `Колонок: ${t.columns.length} • Вычисляемая (CTAS, не идёт в INSERT)`
            : `Колонок: ${t.columns.length} • ${t.has_create_in_script ? "CREATE уже в скрипте" : "Создаст CREATE"}`;
          return `
          <div class="outline-item ${isAct ? "active" : ""}"
               style="${isComp ? "border-left:3px solid var(--purple);" : ""}"
               onclick="MockGenModal.selectTable(${i})">
            <div class="card-head-row">
              <strong>${iconSquare} ${App.esc(t.table_name)}</strong>
              ${badge}
            </div>
            <div class="muted-note" style="margin-top:3px;">
              ${subNote}
            </div>
          </div>`;
        })
        .join("");

    const cur = this.workingTables[this.activeTableIdx];
    const isComp = Boolean(cur.is_computed);
    const baseTypes = (this.schemaData && this.schemaData.supported_types) ? this.schemaData.supported_types : this.defaultTypes;
    const allTypesSet = new Set([...baseTypes, ...this.defaultTypes]);
    cur.columns.forEach((c) => {
      if (c.type) allTypesSet.add(c.type.toUpperCase());
    });
    const datalistOptions = Array.from(allTypesSet)
      .map((tp) => `<option value="${App.esc(tp)}"></option>`)
      .join("");

    const usedSet = new Set((cur.used_columns || []).map((u) => u.toLowerCase()));
    const usedCnt = cur.columns.filter((c) => usedSet.has(c.name.toLowerCase())).length;
    const canPrune = usedSet.size > 0 && usedCnt > 0 && usedCnt < cur.columns.length;

    const lockedCnt = isComp ? cur.rows.filter((r) => r._readonly).length : 0;
    const addedCnt = isComp ? cur.rows.filter((r) => !r._readonly).length : cur.rows.length;
    const filledNewCnt = isComp && this._getFilledNewRows ? this._getFilledNewRows(cur).length : 0;
    const hasSources =
      (cur.exclusive_sources || []).length > 0 || (cur.direct_sources || []).length > 0;
    const canRunReverse = Boolean(isComp && filledNewCnt > 0 && hasSources);

    const computedNoticeHtml = isComp
      ? `<div style="padding:6px 10px; border-radius:7px; border:1.5px solid var(--purple); background:var(--purple-bg); color:var(--purple); font-size:12px; font-weight:700; display:flex; justify-content:space-between; align-items:center; gap:8px; flex-wrap:wrap; flex-shrink:0;">
           <span>🟪 Вычисляемая таблица (CTAS): строки <b>🔒 Вычислено (${lockedCnt})</b> получены по текущим INSERT и не редактируются, а добавленные строки <b>➕ Новая (${addedCnt})</b> используются для подбора данных в источники.</span>
         </div>`
      : "";

    const subTabsNavHtml = `
      <div class="card-head-row" style="border-bottom:1px solid var(--border); padding-bottom:6px; flex-shrink:0;">
        <div class="seg-group">
          <button type="button" class="seg-btn ${this.activeSubTab === "schema" ? "active" : ""}"
                  onclick="MockGenModal.setSubTab('schema')">
            🧱 1. Структура и типы колонок (${cur.columns.length})
          </button>
          <button type="button" class="seg-btn ${this.activeSubTab === "data" ? "active" : ""}"
                  onclick="MockGenModal.setSubTab('data')">
            📊 2. Данные (${cur.rows.length} стр.)
          </button>
        </div>
        <span class="muted-note" style="font-size:11.5px;">
          Таблица: <b>${App.esc(cur.table_name)}</b>
        </span>
      </div>
    `;

    if (this.activeSubTab === "schema") {
      const colsHtml = cur.columns
        .map((c, cIdx) => {
          const isUsed = !usedSet.size || usedSet.has(c.name.toLowerCase());
          const borderStyle = isUsed ? "border:1px solid var(--border);" : "border:1px dashed var(--text-muted); opacity:0.75;";
          return `
          <div style="display:inline-flex; align-items:center; gap:6px; background:var(--bg-subtle); ${borderStyle} padding:6px 9px; border-radius:6px;"
               title="${isUsed ? "Используется в SQL-запросе" : "Колонка НЕ используется в запросах скрипта"}">
            <span class="muted-note" style="font-size:11px;">#${cIdx + 1}</span>
            <input value="${App.esc(c.name)}" onchange="MockGenModal.renameCol(${cIdx}, this.value)"
                   style="width:140px; padding:3px 6px; font-family:monospace; font-size:12.5px; border:1px solid var(--border); border-radius:4px; background:var(--bg-panel); color:var(--text-main);" />
            <input list="mock-col-types-datalist"
                   value="${App.esc(c.type)}"
                   onchange="MockGenModal.changeColType(${cIdx}, this.value)"
                   placeholder="VARCHAR(1000)..."
                   style="width:145px; padding:3px 6px; font-family:monospace; font-size:12px; font-weight:700; border:1px solid var(--border); border-radius:4px; background:var(--bg-panel); color:var(--accent);" />
            <button class="btn-icon" onclick="MockGenModal.deleteCol(${cIdx})" title="Удалить колонку">✖</button>
          </div>`;
        })
        .join("");

      mainEl.innerHTML = `
        <datalist id="mock-col-types-datalist">${datalistOptions}</datalist>
        ${computedNoticeHtml}
        ${subTabsNavHtml}
        <div style="flex:1; overflow-y:auto; border:1px solid var(--border); border-radius:8px; padding:12px; background:var(--bg-code); display:flex; flex-direction:column; gap:12px;">
          <div class="card-head-row" style="flex-wrap:wrap; gap:8px;">
            <span class="sec-title">Настройка колонок таблицы <code>${App.esc(cur.table_name)}</code></span>
            <div style="display:flex; gap:8px; flex-wrap:wrap;">
              <button onclick="MockGenModal.pruneUnusedColumns()"
                      style="${canPrune ? "border-color:var(--accent); color:var(--accent); font-weight:700;" : ""}"
                      title="Удалить лишние колонки, которые не упоминаются в SELECT / JOIN / WHERE">
                ✂️ Оставить только используемые в запросах колонки (${usedCnt}/${cur.columns.length})
              </button>
              <button class="btn-primary" onclick="MockGenModal.addCol()">➕ Добавить колонку</button>
            </div>
          </div>
          <div style="display:flex; flex-wrap:wrap; gap:8px;">${colsHtml}</div>
        </div>
      `;
      return;
    }

    const stickyThStyle =
      "width:36px; position:sticky; right:0; z-index:3; background:var(--bg-subtle); border-left:1px solid var(--border); text-align:center;";
    const stickyTdBaseStyle =
      "width:36px; position:sticky; right:0; z-index:2; background:var(--bg-panel); border-left:1px solid var(--border); box-shadow:-2px 0 4px rgba(0,0,0,0.06); text-align:center;";

    const statusColHeader = isComp ? `<th style="width:110px;">Статус</th>` : "";
    const gridHeader =
      statusColHeader +
      cur.columns
        .map((c) => `<th>${App.esc(c.name)} <span class="muted-note">(${App.esc(c.type)})</span></th>`)
        .join("");

    const gridRows = cur.rows
      .map((r, rIdx) => {
        const isLocked = Boolean(isComp && r._readonly);
        const rowStyle = isLocked
          ? "background:var(--bg-subtle); opacity:0.82;"
          : isComp
          ? "background:var(--green-bg);"
          : "";

        const statusCell = isComp
          ? `<td>
               ${
                 isLocked
                   ? `<span class="badge-pill" title="Строка вычислена по текущим данным скрипта и не редактируется">🔒 Вычислено</span>`
                   : `<span class="badge-pill" style="background:var(--green-bg); color:var(--green); border-color:var(--green); font-weight:800;">➕ Новая</span>`
               }
             </td>`
          : "";

        const cells = cur.columns
          .map((c) => {
            const rawVal = r[c.name];
            const val = rawVal !== undefined && rawVal !== null ? String(this._normalizeCellValueFromBackend(rawVal)) : "";
            if (isLocked) {
              return `<td>
                <input value="${App.esc(val)}"
                       readonly disabled
                       title="Вычисленная строка (только для чтения)"
                       style="width:100%; min-width:90px; border:none; background:transparent; color:var(--text-muted); font-family:Consolas,monospace; font-size:12px; padding:2px 4px; cursor:not-allowed;" />
              </td>`;
            }
            return `<td>
              <input value="${App.esc(val)}"
                     oninput="MockGenModal.updateCell(${rIdx}, '${App.esc(c.name)}', this.value)"
                     placeholder="NULL"
                     style="width:100%; min-width:90px; border:none; background:transparent; color:var(--text-main); font-family:Consolas,monospace; font-size:12px; padding:2px 4px; outline:none;" />
            </td>`;
          })
          .join("");

        const actionCell = isLocked
          ? `<td style="${stickyTdBaseStyle}" title="Вычисленную строку нельзя удалить">🔒</td>`
          : `<td style="${stickyTdBaseStyle}">
               <button class="btn-icon" onclick="MockGenModal.deleteRow(${rIdx})" title="Удалить строку">🗑️</button>
             </td>`;

        return `<tr style="${rowStyle}">
          <td style="width:28px; text-align:center; color:var(--text-muted);">${rIdx + 1}</td>
          ${statusCell}
          ${cells}
          ${actionCell}
        </tr>`;
      })
      .join("");

    const exclListStr = (cur.exclusive_sources || []).join(", ") || "нет эксклюзивных источников";
    const bottomReverseBarHtml = isComp
      ? `<div style="display:flex; justify-content:space-between; align-items:center; gap:10px; padding:8px 12px; border:1.5px solid var(--purple); border-radius:8px; background:var(--bg-subtle); flex-shrink:0; flex-wrap:wrap;">
           <span class="muted-note" style="font-size:12px;">
             Заполненных новых строк: <b id="lbl-reverse-filled-cnt">${filledNewCnt}</b> • Таблицы-источники только этого CTAS: <b>${App.esc(exclListStr)}</b>
           </span>
           <button id="btn-reverse-synth"
                   class="btn-primary"
                   ${canRunReverse ? "" : "disabled"}
                   onclick="MockGenModal.openReversePreviewModal()"
                   style="margin-left:auto; background:var(--purple); border-color:var(--purple); font-weight:800; opacity:${canRunReverse ? "1" : "0.45"}; cursor:${canRunReverse ? "pointer" : "not-allowed"};">
             ⏪ Подобрать данные в таблицы-источники
           </button>
         </div>`
      : "";

    const totalColSpan = cur.columns.length + (isComp ? 3 : 2);
    const colNamesHint = cur.columns.map((c) => c.name).join(", ");

    mainEl.innerHTML = `
      <datalist id="mock-col-types-datalist">${datalistOptions}</datalist>
      ${computedNoticeHtml}
      ${subTabsNavHtml}

      <div class="sql-toolbar" style="justify-content:space-between; flex-shrink:0;">
        <div style="display:flex; gap:6px; align-items:center; flex-wrap:nowrap;">
          <button class="btn-primary" onclick="MockGenModal.addRandomRows(5)">🎲 +5 случайных строк</button>
          <button onclick="MockGenModal.addEmptyRow()">➕ Пустая строка</button>
          <button onclick="MockGenModal.togglePasteBox()">📋 Вставить из буфера/CSV</button>
          <button class="btn-danger" onclick="MockGenModal.clearRows()">
            ${isComp ? "🗑️ Очистить новые строки" : "🗑️ Очистить строки"}
          </button>
        </div>
      </div>

      <div id="mock-paste-box" style="display:none; border:1px dashed var(--accent); border-radius:8px; padding:8px; background:var(--bg-subtle); flex-shrink:0;">
        <div class="muted-note" style="margin-bottom:4px;">
          Поддерживается: <b>1)</b> <code>INSERT INTO ${App.esc(cur.table_name)} [(колонки)] VALUES (...)</code>, <b>2)</b> просто <code>VALUES (...), (...)</code> или кортежи <code>(...)</code>, <b>3)</b> таблица из DBeaver / Excel / CSV / Markdown (с шапкой или без):
        </div>
        <textarea id="mock-paste-ta" rows="4" style="width:100%; font-family:monospace; font-size:12px; padding:6px;" placeholder="INSERT INTO ${App.esc(cur.table_name)} (${App.esc(colNamesHint)}) VALUES (1, ...);\n-- ИЛИ просто VALUES (1, ...), (2, ...)\n-- ИЛИ строки из DBeaver / Excel / CSV / Markdown (наличие шапки распознаётся автоматически)"></textarea>
        <div style="display:flex; justify-content:space-between; align-items:center; gap:8px; margin-top:4px; flex-wrap:wrap;">
          <span class="muted-note" style="font-size:11px;">💡 Формат (SQL <code>INSERT / VALUES</code>, <code>CSV / TSV / Markdown</code> и наличие первой строки-шапки) определяется автоматически</span>
          <div style="display:flex; gap:8px; align-items:center; flex-wrap:wrap;">
            <button class="btn-primary" onclick="MockGenModal.applyPastedCsv()">✅ Распознать в таблицу</button>
          </div>
        </div>
      </div>

      <div id="mock-grid-scroll-wrap" style="flex:1; overflow:auto; border:1px solid var(--border); border-radius:8px; position:relative;">
        <table class="grid">
          <thead>
            <tr><th style="width:28px;">#</th>${gridHeader}<th style="${stickyThStyle}">🗑️</th></tr>
          </thead>
          <tbody>
            ${gridRows || `<tr><td colspan="${totalColSpan}" class="muted-note" style="text-align:center; padding:18px;">Нет строк. Нажмите «🎲 +5 случайных строк», «➕ Пустая строка» или вставьте данные из буфера.</td></tr>`}
          </tbody>
        </table>
      </div>

      ${bottomReverseBarHtml}
    `;

    const newScrollWrap = document.getElementById("mock-grid-scroll-wrap");
    if (newScrollWrap) {
      newScrollWrap.scrollLeft = savedScrollLeft;
      newScrollWrap.scrollTop = savedScrollTop;
    }
  },

  renameCol(colIdx, newName) {
    const clean = newName.trim().toLowerCase();
    if (!clean) return;
    const cur = this.workingTables[this.activeTableIdx];
    const oldName = cur.columns[colIdx].name;
    cur.columns[colIdx].name = clean;
    cur._is_dirty = true;
    cur.rows.forEach((r) => {
      if (oldName !== clean && r[oldName] !== undefined) {
        r[clean] = r[oldName];
        delete r[oldName];
      }
    });
    this.render();
  },

  changeColType(colIdx, newType) {
    const cleanType = (newType || "").trim().toUpperCase() || "VARCHAR(100)";
    const cur = this.workingTables[this.activeTableIdx];
    cur.columns[colIdx].type = cleanType;
    cur._is_dirty = true;
    this.render();
  },

  addCol() {
    const cur = this.workingTables[this.activeTableIdx];
    const name = prompt("Имя новой колонки:", `col_${cur.columns.length + 1}`);
    if (!name || !name.trim()) return;
    cur.columns.push({ name: name.trim().toLowerCase(), type: "VARCHAR(100)" });
    cur._is_dirty = true;
    this.render();
  },

  deleteCol(colIdx) {
    const cur = this.workingTables[this.activeTableIdx];
    if (cur.columns.length <= 1) return App.showToast("⚠️ Должна остаться хотя бы одна колонка!");
    cur.columns.splice(colIdx, 1);
    cur._is_dirty = true;
    this.render();
  },

  updateCell(rowIdx, colName, val) {
    const cur = this.workingTables[this.activeTableIdx];
    if (cur.rows[rowIdx] && !cur.rows[rowIdx]._readonly) {
      cur.rows[rowIdx][colName] = val;
      cur._is_dirty = true;
      if (this._updateReverseButtonState) this._updateReverseButtonState();
    }
  },

  addEmptyRow() {
    const cur = this.workingTables[this.activeTableIdx];
    const empty = { _readonly: false };
    cur.columns.forEach((c) => {
      empty[c.name] = "";
    });
    cur.rows.push(empty);
    cur._is_dirty = true;
    this.render();
  },

  deleteRow(rowIdx) {
    const cur = this.workingTables[this.activeTableIdx];
    if (cur.rows[rowIdx] && cur.rows[rowIdx]._readonly) {
      return App.showToast("🔒 Вычисленную строку нельзя удалить.");
    }
    cur.rows.splice(rowIdx, 1);
    cur._is_dirty = true;
    this.render();
  },

  clearRows() {
    const cur = this.workingTables[this.activeTableIdx];
    cur._is_dirty = true;
    if (cur.is_computed) {
      cur.rows = cur.rows.filter((r) => r._readonly);
      this.render();
      App.showToast("🗑️ Удалены добавленные строки (вычисленные строки сохранены).");
      return;
    }
    cur.rows = [];
    this.render();
  },

  async addRandomRows(cnt = 5) {
    const cur = this.workingTables[this.activeTableIdx];
    const res = await App.apiPost("/api/mock_generate_rows", {
      columns: cur.columns,
      count: cnt,
      start_offset: cur.rows.length,
      filter_hints: (this.schemaData && this.schemaData.filter_hints) || {},
    });
    if (res.rows) {
      const tagged = res.rows.map((r) => ({ ...r, _readonly: false }));
      cur.rows.push(...tagged);
      cur._is_dirty = true;
      this.render();
    }
  },

  async fillAllEmptyTablesRandom(cnt = 5) {
    for (const tbl of this.workingTables) {
      if (!tbl.is_computed && tbl.rows.length === 0) {
        const res = await App.apiPost("/api/mock_generate_rows", {
          columns: tbl.columns,
          count: cnt,
          start_offset: 0,
          filter_hints: (this.schemaData && this.schemaData.filter_hints) || {},
        });
        if (res.rows) {
          tbl.rows.push(...res.rows);
          tbl._is_dirty = true;
        }
      }
    }
    this.render();
    App.showToast("⚡ Все пустые входные таблицы заполнены тестовыми строками с учётом фильтров!");
  },

  togglePasteBox() {
    const b = document.getElementById("mock-paste-box");
    if (b) b.style.display = b.style.display === "none" ? "block" : "none";
  },

  async saveAllTablesToScript() {
    const res = await App.apiPost("/api/mock_apply_all", {
      tables: this.workingTables,
    });
    if (res.error) return App.showToast("⛔ " + res.error);

    App.state = res;
    EditorTab.setCodeText(res.raw_script_text || "", true, "🎲 Сохранение таблиц и INSERT");
    this.close();
    App.showToast("💾 Входные таблицы и INSERT успешно сохранены в скрипт!");
    App.renderAll();
  },
};