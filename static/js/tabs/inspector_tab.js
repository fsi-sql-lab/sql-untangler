// Файл: static/js/tabs/inspector_tab.js
window.InspectorTab = {
  mode: "sql",        // 'sql' | 'cols' | 'diff'
  dataView: "table",  // 'table' | 'insert'
  _lastInsertSql: "",

  setMode(m) {
    this.mode = m;
    ["sql", "cols", "diff"].forEach((k) => {
      const btn = document.getElementById(`insp-mode-${k}`);
      if (btn) btn.classList.toggle("active", k === m);
    });
    this.render();
  },

  setDataView(v) {
    this.dataView = v === "insert" ? "insert" : "table";
    this.render();
  },

  _clearStaleDetectiveHighlight() {
    if (!window.GraphDetective || !GraphDetective.detectiveResult) return;
    GraphDetective.detectiveResult = null;
    const banner = document.getElementById("graph-det-verdict-banner");
    const clearBtn = document.getElementById("graph-det-clear-btn");
    if (banner) {
      banner.style.display = "none";
      banner.innerHTML = "";
    }
    if (clearBtn) clearBtn.style.display = "none";
  },

  focusSelectedNodeOnGraph() {
    const nid = App.selectedNodeId;
    if (!nid || !App.state || !App.state.nodes || !App.state.nodes[nid]) return;

    const node = App.state.nodes[nid];
    // Если это CTE внутри свёрнутого WITH-блока, автоматически разворачиваем кластер, чтобы карточка была видна
    if (node.node_type === "cte" && window.GraphTab && GraphTab.collapsedClusters && GraphTab.collapsedClusters[node.owner_table]) {
      delete GraphTab.collapsedClusters[node.owner_table];
      GraphTab.render();
    }

    if (window.GraphCanvas && GraphCanvas.panToNode) {
      GraphCanvas.panToNode(nid);
    }

    const cardEl = document.querySelector(`.node-card[data-node-id="${nid}"]`);
    if (cardEl) {
      cardEl.classList.remove("node-Locate-pulse");
      void cardEl.offsetWidth;
      cardEl.classList.add("node-Locate-pulse");
      setTimeout(() => cardEl.classList.remove("node-Locate-pulse"), 1100);
    }
  },

  _formatSqlLiteralValue(v) {
    if (v === null || v === undefined) return "null";
    if (typeof v === "boolean") return v ? "true" : "false";
    if (typeof v === "number") return String(v);
    if (Array.isArray(v)) {
      if (v.length === 0) return "'{}'";
      return `ARRAY[${v.map((item) => this._formatSqlLiteralValue(item)).join(", ")}]`;
    }
    if (typeof v === "object") {
      try {
        return `'${JSON.stringify(v).replace(/'/g, "''")}'`;
      } catch (e) {
        return "null";
      }
    }
    const s = String(v);
    if (/^-?\d+(\.\d+)?$/.test(s)) return s;
    return `'${s.replace(/'/g, "''")}'`;
  },

  _formatCellDisplayValue(v) {
    if (v === null || v === undefined) return "<i>NULL</i>";
    if (Array.isArray(v) || typeof v === "object") {
      try {
        return App.esc(JSON.stringify(v));
      } catch (e) {
        return App.esc(String(v));
      }
    }
    return App.esc(String(v));
  },

  _buildInsertSqlForNode(tableName, cols, rows) {
    if (!rows || !rows.length || !cols || !cols.length) return "";
    const tClean = String(tableName || "table_name").trim().toLowerCase();
    // Если все имена колонок — валидные идентификаторы, выводим (col1, col2);
    // если в SELECT есть выражение без алиаса вроде cast(list_value(...) as text[]), опускаем список колонок
    const allValidIdents = cols.every((c) => /^[a-zA-Z_][a-zA-Z0-9_]*$/.test(c));
    const colClause = allValidIdents ? ` (${cols.map((c) => c.toLowerCase()).join(", ")})` : "";

    const tuples = rows.map((r) => {
      const vals = cols.map((c) => this._formatSqlLiteralValue(r[c]));
      return `(${vals.join(", ")})`;
    });
    if (tuples.length === 1) {
      return `insert into ${tClean}${colClause}\nvalues ${tuples[0]};`;
    }
    return `insert into ${tClean}${colClause}\nvalues\n    ${tuples.join(",\n    ")};`;
  },

  async copyNodeInsertSql() {
    if (!this._lastInsertSql) return;
    try {
      await navigator.clipboard.writeText(this._lastInsertSql);
      App.showToast("📋 Код INSERT скопирован в буфер обмена!");
    } catch (e) {
      const ta = document.createElement("textarea");
      ta.value = this._lastInsertSql;
      document.body.appendChild(ta);
      ta.select();
      document.execCommand("copy");
      document.body.removeChild(ta);
      App.showToast("📋 Код INSERT скопирован в буфер обмена!");
    }
  },

  render() {
    const nodes = (App.state && App.state.nodes) || {};
    const node = nodes[App.selectedNodeId];
    const codeHost = document.getElementById("insp-code-host");
    const grid = document.getElementById("insp-data-grid");
    const focusBtn = document.getElementById("insp-focus-node-btn");
    if (!node) {
      if (focusBtn) focusBtn.style.display = "none";
      if (codeHost) codeHost.innerHTML = `<pre class="sql-box">Выберите узел на графе.</pre>`;
      if (grid) grid.innerHTML = "";
      return;
    }
    if (focusBtn) focusBtn.style.display = "inline-flex";

    const owner = node.owner_table;
    const isCte = node.node_type === "cte";
    const hasCtes = isCte || (node.cte_names && node.cte_names.length > 0);
    document.getElementById("insp-title").innerText = isCte
      ? `📄 CTE: ${node.title} (в запросе ${owner})`
      : `📄 Узел: ${node.title}`;

    const fullOwnerSql = (App.state.queries || {})[owner] || node.full_owner_sql || node.formatted_sql || "";
    const baseSql = (App.state.baseline_queries || {})[owner] || fullOwnerSql;

    if (this.mode === "cols" && node.node_type !== "staging") {
      codeHost.innerHTML = this.buildColumnsManagerHtml(node);
      this.attachAutocompleteHandlers(node.node_id);
    } else if (this.mode === "diff" && node.node_type !== "staging") {
      codeHost.innerHTML = DiffTab.buildSideBySideDiffHtml(owner, baseSql, fullOwnerSql);
    } else if (node.node_type !== "staging") {
      const focusLabel = hasCtes
        ? isCte
          ? `🟣 Выделен CTE «${node.title}» внутри общего запроса «${owner}»`
          : `🟦 Выделен основной SELECT таблицы «${owner}»`
        : `🟦 Запрос таблицы «${owner}»`;

      codeHost.innerHTML = `
        <div style="display:flex; flex-direction:column; gap:6px; flex:1; min-height:0;">
          <div class="card-head-row" style="font-size:11.5px; color:var(--purple); font-weight:700;">
            <span>${App.esc(focusLabel)}</span>
          </div>
          <div class="code-editor-container" style="flex:1; min-height:130px;">
            <pre id="insp-sql-backdrop" class="sql-backdrop" aria-hidden="true"></pre>
            <textarea id="insp-direct-sql-editor" class="sql-textarea-overlay" spellcheck="false" wrap="off"
                      oninput="InspectorTab.syncInspectorHighlight()"
                      onscroll="InspectorTab.syncInspectorScroll()"
                      onkeydown="if((event.ctrlKey||event.metaKey)&&event.key==='Enter'){event.preventDefault();InspectorTab.applyDirectNodeSql('${owner}');}">${App.esc(fullOwnerSql)}</textarea>
          </div>
          <div style="display:flex; justify-content:space-between; align-items:center;">
            <span class="muted-note">Единый запрос блока (правьте и жмите Ctrl+Enter)</span>
            <button class="btn-primary" onclick="InspectorTab.applyDirectNodeSql('${owner}')">
              ✅ Проверить и применить SQL
            </button>
          </div>
          <div id="insp-sql-validation-err" style="display:none; padding:6px 8px; border-radius:6px; background:var(--red-bg); color:var(--red); font-size:11.5px; white-space:pre-wrap;"></div>
        </div>
      `;
      this._currentFocusNode = hasCtes ? node : null;
      this.syncInspectorHighlight(true);
    } else {
      codeHost.innerHTML = `<pre class="sql-box">${EditorTab.colorizeSql(node.formatted_sql || "")}</pre>`;
    }

    const currEx = (App.state.execution || {})[App.selectedNodeId] || {};
    const baseEx = (App.state.baseline_execution || {})[App.selectedNodeId] || {};
    const modePill = document.getElementById("insp-data-mode-pill");

    if (this.mode === "diff" && node.node_type !== "staging") {
      modePill.innerText = `Было (${baseEx.count || 0}) ⇄ Стало (${currEx.count || 0})`;
      document.getElementById("insp-data-title").innerText = `🦆 Разница данных: ${node.title}`;
      grid.innerHTML = DiffTab.buildDataDiffGridHtml(baseEx.rows || [], currEx.rows || []);
      return;
    }

    const totalCnt = currEx.count !== undefined ? currEx.count : 0;
    modePill.innerText = currEx.truncated ? `Показаны 100 из ${totalCnt} стр.` : `${totalCnt} строк`;
    document.getElementById("insp-data-title").innerText = `🦆 Данные узла: ${node.title}`;
    if (currEx.error) {
      grid.innerHTML = `<div class="muted-note">Ошибка: ${App.esc(currEx.error)}</div>`;
      return;
    }
    const rows = currEx.rows || [];
    if (!rows.length) {
      grid.innerHTML = `<div class="muted-note">0 строк.</div>`;
      return;
    }
    const cols = Object.keys(rows[0]);
    const activeTraceCol = (window.GraphDetective && GraphDetective.detectiveResult && GraphDetective.detectiveResult.mode === "column_lineage" && GraphDetective.detectiveResult.target_node === node.node_id)
      ? GraphDetective.detectiveResult.target_column
      : "";

    this._lastInsertSql = this._buildInsertSqlForNode(node.title, cols, rows);

    const dataSwitcherHtml = `
      <div class="card-head-row" style="padding:4px 6px; border-bottom:1px solid var(--border); background:var(--bg-subtle); position:sticky; top:0; z-index:4;">
        <div class="seg-group">
          <button type="button" class="seg-btn ${this.dataView === "table" ? "active" : ""}"
                  style="padding:2px 9px; font-size:11.5px;"
                  onclick="InspectorTab.setDataView('table')">
            📊 Данные
          </button>
          <button type="button" class="seg-btn ${this.dataView === "insert" ? "active" : ""}"
                  style="padding:2px 9px; font-size:11.5px;"
                  onclick="InspectorTab.setDataView('insert')">
            📝 INSERT
          </button>
        </div>
        ${
          this.dataView === "insert"
            ? `<button onclick="InspectorTab.copyNodeInsertSql()" style="padding:2px 8px; font-size:11px;">📋 Скопировать INSERT</button>`
            : `<span class="muted-note" style="font-size:11px;">Клик по колонке — трасса поля</span>`
        }
      </div>
    `;

    if (this.dataView === "insert") {
      grid.innerHTML = `
        ${dataSwitcherHtml}
        <pre class="sql-box" style="margin:0; border:none; border-radius:0;">${EditorTab.colorizeSql(this._lastInsertSql)}</pre>
      `;
      return;
    }

    const colTypesMap = currEx.column_types || {};
    grid.innerHTML = `
      ${dataSwitcherHtml}
      <table class="grid"><thead><tr>${cols
        .map((c) => {
          const isTraced = c.toLowerCase() === activeTraceCol;
          const thStyle = isTraced
            ? "cursor:pointer; background:var(--accent-soft); color:var(--accent); border-bottom:2px solid var(--accent);"
            : "cursor:pointer;";
          const rawT = colTypesMap[c] || App.getColumnType(node.node_id, c, node.owner_table);
          const shortT = App.formatShortType(rawT);
          const typePill = shortT ? ` <span class="col-type-badge">${App.esc(shortT)}</span>` : "";
          const tipType = rawT ? ` [${rawT}]` : "";
          return `<th style="${thStyle}" onclick="GraphDetective.traceColumn('${node.node_id}', '${App.esc(c)}')" title="Кликните, чтобы подсветить на графе, откуда рождается и куда течёт колонка '${App.esc(c)}'${App.esc(tipType)}">${App.esc(c)}${typePill}</th>`;
        })
        .join("")}</tr></thead><tbody>${rows
        .map((r) => `<tr>${cols.map((c) => `<td>${this._formatCellDisplayValue(r[c])}</td>`).join("")}</tr>`)
        .join("")}</tbody></table>
    `;
  },

  // Ищет закрывающую скобку ')', парную для openParenIdx, игнорируя скобки в строках и комментариях
  _findMatchingCloseParen(sql, openParenIdx) {
    let depth = 0;
    let inSingle = false;
    let inDouble = false;
    let inLineComment = false;
    let inBlockComment = false;

    for (let i = openParenIdx; i < sql.length; i++) {
      const ch = sql[i];
      const nxt = sql[i + 1] || "";

      if (inLineComment) {
        if (ch === "\n") inLineComment = false;
        continue;
      }
      if (inBlockComment) {
        if (ch === "*" && nxt === "/") {
          inBlockComment = false;
          i++;
        }
        continue;
      }
      if (inSingle) {
        if (ch === "'" && nxt === "'") {
          i++;
          continue;
        }
        if (ch === "'") inSingle = false;
        continue;
      }
      if (inDouble) {
        if (ch === '"') inDouble = false;
        continue;
      }

      if (ch === "-" && nxt === "-") {
        inLineComment = true;
        i++;
        continue;
      }
      if (ch === "/" && nxt === "*") {
        inBlockComment = true;
        i++;
        continue;
      }
      if (ch === "'") {
        inSingle = true;
        continue;
      }
      if (ch === '"') {
        inDouble = true;
        continue;
      }

      if (ch === "(") {
        depth++;
      } else if (ch === ")") {
        depth--;
        if (depth === 0) return i;
      }
    }
    return -1;
  },

  // Вычисляет точный диапазон символов [matchStart, matchEnd] для выбранного CTE или главного SELECT
  _findAstBlockSpan(fullText, node) {
    if (!node || !fullText) return null;

    if (node.node_type === "cte" && node.sub_cte) {
      const escapedCte = node.sub_cte.replace(/[.*+?^${}()|[\]\\]/g, "\\$&");
      const cteHeaderRx = new RegExp(
        `(?:^|[\\s,])${escapedCte}\\s*(?:\\([^)]*\\))?\\s+as\\s*(?:(?:materialized|not\\s+materialized)\\s*)?\\(`,
        "ig"
      );
      const m = cteHeaderRx.exec(fullText);
      if (!m) return null;
      const openParenIdx = m.index + m[0].length - 1;
      const closeParenIdx = this._findMatchingCloseParen(fullText, openParenIdx);
      if (closeParenIdx === -1) return null;

      let nameStart = m.index;
      while (nameStart < openParenIdx && /[\s,]/.test(fullText[nameStart])) {
        nameStart++;
      }
      const lineStart = fullText.lastIndexOf("\n", nameStart) + 1;
      return { start: lineStart, end: closeParenIdx + 1 };
    }

    // Если выбран главный узел таблицы, у которой есть секция WITH — пропускаем все CTE до основного SELECT
    if (node.node_type === "table" && node.cte_names && node.cte_names.length > 0) {
      const cteHeaderRx = /(?:^|[\s,])[a-zA-Z0-9_."]+\s*(?:\([^)]*\))?\s+as\s*(?:(?:materialized|not\s+materialized)\s*)?\(/ig;
      let lastCteEnd = -1;
      let m;
      while ((m = cteHeaderRx.exec(fullText)) !== null) {
        const openIdx = m.index + m[0].length - 1;
        const closeIdx = this._findMatchingCloseParen(fullText, openIdx);
        if (closeIdx !== -1) {
          lastCteEnd = closeIdx + 1;
          cteHeaderRx.lastIndex = closeIdx + 1;
        }
      }
      if (lastCteEnd !== -1 && lastCteEnd < fullText.length) {
        let mainStart = lastCteEnd;
        while (mainStart < fullText.length && /[\s,]/.test(fullText[mainStart])) {
          mainStart++;
        }
        const lineStart = fullText.lastIndexOf("\n", mainStart) + 1;
        return { start: lineStart, end: fullText.length };
      }
    }

    return null;
  },

  syncInspectorHighlight(autoScroll = false) {
    const ta = document.getElementById("insp-direct-sql-editor");
    const bd = document.getElementById("insp-sql-backdrop");
    if (!ta || !bd) return;

    const fullText = ta.value;
    const span = this._findAstBlockSpan(fullText, this._currentFocusNode);

    if (span && span.end > span.start) {
      const before = EditorTab.colorizeSql(fullText.slice(0, span.start));
      const middle = EditorTab.colorizeSql(fullText.slice(span.start, span.end));
      const after = EditorTab.colorizeSql(fullText.slice(span.end));

      const beforeHtml = before ? `<span class="dimmed-ast-block">${before}</span>` : "";
      const afterHtml = after ? `<span class="dimmed-ast-block">${after}</span>` : "";
      bd.innerHTML = `${beforeHtml}<mark class="active-ast-block">${middle}</mark>${afterHtml}\n`;

      if (autoScroll) {
        const lineNum = fullText.slice(0, span.start).split("\n").length;
        ta.scrollTop = Math.max(0, (lineNum - 3) * 20);
      }
    } else {
      bd.innerHTML = EditorTab.colorizeSql(fullText) + "\n";
    }
    this.syncInspectorScroll();
  },

  syncInspectorScroll() {
    const ta = document.getElementById("insp-direct-sql-editor");
    const bd = document.getElementById("insp-sql-backdrop");
    if (ta && bd) {
      bd.scrollTop = ta.scrollTop;
      bd.scrollLeft = ta.scrollLeft;
    }
  },

  async applyDirectNodeSql(ownerTableId) {
    const ta = document.getElementById("insp-direct-sql-editor");
    const errBox = document.getElementById("insp-sql-validation-err");
    if (!ta) return;

    const res = await App.apiPost("/api/update_node_sql", { node_id: ownerTableId, new_sql: ta.value });
    if (res.error) {
      if (errBox) {
        errBox.style.display = "block";
        errBox.innerText = "⛔ " + res.error;
      } else {
        alert(res.error);
      }
      return;
    }

    this._clearStaleDetectiveHighlight();
    GraphTab.manualPositions = {};
    App.state = res;
    App.showToast(res.last_log);
    App.renderAll();
  },

  buildColumnsManagerHtml(node) {
    const projs = node.projections || [];
    const avail = node.available_columns || [];

    const rowsHtml = projs
      .map((p) => {
        const usedBy = p.used_by || [];
        let statusCls = "";
        let badgeHtml = "";
        if (p.usage_status === "used") {
          statusCls = "col-used";
          badgeHtml = `<span class="badge-pill" style="color:var(--green); border-color:var(--green);">🎯 Исп. в: ${App.esc(usedBy.join(", "))}</span>`;
        } else if (p.usage_status === "unused") {
          statusCls = "col-unused";
          badgeHtml = `<span class="badge-pill" style="color:var(--yellow); border-color:var(--yellow);">💤 Не исп.</span>`;
        } else {
          badgeHtml = `<span class="badge-pill">🏁 Витрина</span>`;
        }

        const usedListStr = App.esc(usedBy.join(", ")).replace(/'/g, "\\'");
        const pFullT = App.getColumnType(node.node_id, p.alias, node.owner_table);
        const pShortT = App.formatShortType(pFullT);
        const pTypeBadge = pShortT
          ? `<span class="col-type-badge" title="Тип в DuckDB: ${App.esc(pFullT)}">${App.esc(pShortT)}</span>`
          : "";

        return `
        <div class="proj-row ${statusCls}">
          <input class="proj-input" id="proj-inp-${p.proj_idx}" value="${App.esc(p.sql)}" />
          ${pTypeBadge}
          ${badgeHtml}
          <button onclick="GraphDetective.traceColumn('${node.node_id}', '${App.esc(p.alias)}')" title="Показать трассировку поля '${App.esc(p.alias)}' на графе (Column Lineage)">🧬</button>
          <button onclick="InspectorTab.saveProjection('${node.node_id}', ${p.proj_idx})" title="Проверить и сохранить">💾</button>
          <button class="btn-danger" onclick="InspectorTab.deleteProjection('${node.node_id}', ${p.proj_idx}, '${App.esc(p.alias)}', '${usedListStr}')" title="Удалить поле">🗑️</button>
        </div>`;
      })
      .join("");

    const chipsHtml = avail.length
      ? `<div style="margin-top:8px;">
           <div class="muted-note" style="margin-bottom:4px;">💡 Доступные поля источников (кликните для вставки):</div>
           <div style="display:flex; flex-wrap:wrap; gap:4px;">
             ${avail
               .map((c) => {
                 const fullT = App.getColumnType(c.source_table, c.column, node.owner_table);
                 const shortT = App.formatShortType(fullT);
                 const tTag = shortT ? ` <span class="col-type-badge">${App.esc(shortT)}</span>` : "";
                 const tip = fullT ? `Тип в DuckDB: ${fullT} (источник: ${c.source_table})` : `Источник: ${c.source_table}`;
                 return `<button style="font-size:11px; padding:2px 7px;" title="${App.esc(tip)}" onclick="InspectorTab.insertAvailableCol('${App.esc(c.expr)}')">
                   <b>${App.esc(c.alias)}</b>.${App.esc(c.column)}${tTag}
                 </button>`;
               })
               .join("")}
           </div>
         </div>`
      : "";

    return `
      <div style="padding:4px 2px;">
        <div id="proj-validation-err" style="display:none; margin-bottom:8px; padding:6px 8px; border-radius:6px; background:var(--red-bg); color:var(--red); font-size:11.5px; white-space:pre-wrap;"></div>
        <div class="muted-note" style="margin-bottom:6px;">
          🎯 Зелёным отмечены используемые поля; 💤 жёлтым — неиспользуемые («мёртвый груз»):
        </div>
        ${rowsHtml}
        <div class="proj-row" style="margin-top:10px; padding-top:8px; border-top:1px dashed var(--border);">
          <input class="proj-input" id="proj-new-inp" placeholder="Поле или формула (проверяется в DuckDB перед добавлением)..." />
          <button class="btn-primary" onclick="InspectorTab.addProjection('${node.node_id}')">➕ Добавить</button>
        </div>
        ${chipsHtml}
      </div>`;
  },

  showProjError(msg) {
    const box = document.getElementById("proj-validation-err");
    if (box) {
      box.style.display = "block";
      box.innerText = "⛔ " + msg;
    } else {
      alert(msg);
    }
  },

  attachAutocompleteHandlers(nodeId) {
    const newInp = document.getElementById("proj-new-inp");
    if (newInp) App.bindColumnAutocomplete(newInp, nodeId);
    document.querySelectorAll(".proj-input").forEach((inp) => {
      if (inp.id !== "proj-new-inp") App.bindColumnAutocomplete(inp, nodeId);
    });
  },

  insertAvailableCol(expr) {
    const inp = document.getElementById("proj-new-inp");
    if (!inp) return;
    inp.value = inp.value ? `${inp.value} ${expr}` : expr;
    inp.focus();
  },

  async saveProjection(nodeId, projIdx) {
    const inp = document.getElementById(`proj-inp-${projIdx}`);
    const res = await App.apiPost("/api/update_projection", { node_id: nodeId, proj_idx: projIdx, expr_sql: inp.value });
    if (res.error) return this.showProjError(res.error);

    this._clearStaleDetectiveHighlight();
    GraphTab.manualPositions = {};
    App.state = res;
    App.showToast(res.last_log);
    App.renderAll();
  },

  async deleteProjection(nodeId, projIdx, colAlias, usedByStr) {
    if (usedByStr) {
      const ok = confirm(
        `⚠️ ВНИМАНИЕ: Поле "${colAlias}" используется дальше по графу в узлах: [${usedByStr}]!\n\n` +
        `Удаление этого поля сломает расчёт родительских таблиц. Удалить всё равно?`
      );
      if (!ok) return;
    }
    const res = await App.apiPost("/api/delete_projection", { node_id: nodeId, proj_idx: projIdx });
    if (res.error) return this.showProjError(res.error);

    this._clearStaleDetectiveHighlight();
    GraphTab.manualPositions = {};
    App.state = res;
    App.showToast(res.last_log);
    App.renderAll();
  },

  async addProjection(nodeId) {
    const inp = document.getElementById("proj-new-inp");
    if (!inp || !inp.value.trim()) return this.showProjError("Введите имя поля или формулу!");
    const res = await App.apiPost("/api/add_projection", { node_id: nodeId, expr_sql: inp.value });
    if (res.error) return this.showProjError(res.error);

    this._clearStaleDetectiveHighlight();
    GraphTab.manualPositions = {};
    App.state = res;
    App.showToast(res.last_log);
    App.renderAll();
  },
};