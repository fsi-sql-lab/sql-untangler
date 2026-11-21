// Файл: static/js/tabs/diff_tab.js
// Вкладка 3 «Diff и Финал»:
// - Корректно распознаёт таблицы, вплетённые в секцию WITH (CTE), и сравнивает их данные с CTE-узлом
// - На вкладке «📄 Финальный скрипт» позволяет в 1 клик просмотреть и скопировать итоговый скрипт
//   в любом целевом диалекте СУБД (PostgreSQL, ClickHouse, Oracle, Snowflake, MS SQL, BigQuery, Spark, Trino, DuckDB)
// - Формирует идемпотентный DDL создания витрин под диалект (DROP + SELECT INTO для T-SQL,
//   DROP + CREATE TABLE AS для Postgres/Oracle, CREATE OR REPLACE TABLE AS для остальных)
// - 4 режима сравнения SQL и данных + 5-я вкладка «🕵️ Отчёты сыщика» с сортировкой по дате.

window.DiffTab = {
  mode: "sbs", // 'orig' | 'sbs' | 'data' | 'final' | 'reports'
  showUnchangedByTable: {},
  selectedKeyColsByTable: {},
  colsByTable: {},
  openKeyDropdownTable: null,
  pageByTable: {},
  pageSize: 25,
  dataSearchFilter: "",
  targetDialect: "", // '' означает «Как входной диалект»
  transpiledFinalSql: null,
  lastFinalRawText: "",
  reportsSortOrder: "newest",
  transpileWarnings: [],
  includeDropTable: localStorage.getItem("sqlu_diff_include_drop") !== "0",

  toggleReportsSortOrder() {
    this.reportsSortOrder = this.reportsSortOrder === "newest" ? "oldest" : "newest";
    this.render();
  },

  setMode(m) {
    this.mode = m;
    ["orig", "sbs", "data", "final", "reports"].forEach((k) => {
      const btn = document.getElementById(`diff-mode-${k}`);
      if (btn) btn.classList.toggle("active", k === m);
    });
    this.syncHideDdlCheckboxVisibility();
    this.render();
  },

  onIncludeDropChange(checked) {
    this.includeDropTable = Boolean(checked);
    localStorage.setItem("sqlu_diff_include_drop", this.includeDropTable ? "1" : "0");
    this.transpiledSig = null;
    this.render();
  },

  syncHideDdlCheckboxVisibility() {
    const hideControls = this.mode === "data" || this.mode === "reports";
    const chk = document.getElementById("chk-diff-hide-ddl");
    if (chk) {
      const lbl = chk.closest("label");
      if (lbl) lbl.style.display = hideControls ? "none" : "inline-flex";
    }
    const dropChk = document.getElementById("chk-diff-include-drop");
    if (dropChk) {
      dropChk.checked = this.includeDropTable;
      const dropLbl = dropChk.closest("label");
      if (dropLbl) dropLbl.style.display = hideControls ? "none" : "inline-flex";
    }
  },

  resetTargetDialect() {
    this.targetDialect = "";
    this.transpiledFinalSql = null;
    this.transpiledSig = null;
    this.transpileWarnings = [];
  },

  async onTargetDialectChange(newDialect) {
    this.targetDialect = newDialect !== undefined ? newDialect : (this.targetDialect || "");
    const srcDialect = (App.state && App.state.dialect) ? App.state.dialect : "postgres";
    const hideDdlChk = document.getElementById("chk-diff-hide-ddl");
    const hideDdl = hideDdlChk ? hideDdlChk.checked : false;
    const includeDrop = Boolean(this.includeDropTable);

    if (!this.targetDialect || this.targetDialect === srcDialect) {
      this.transpiledFinalSql = null;
      this.transpiledSig = null;
      this.transpileWarnings = [];
      this.render();
      return;
    }

    const res = await App.apiPost("/api/transpile_final", {
      target_dialect: this.targetDialect,
      hide_ddl: hideDdl,
      include_drop: includeDrop,
    });
    if (!res || res.error) {
      this.transpiledFinalSql = null;
      this.transpileWarnings = [];
      if (res && !res._network_error) {
        App.showToast(`⛔ Ошибка транспиляции: ${res.error}`);
      }
      return;
    }
    this.transpiledFinalSql = res.final_sql || "";
    this.transpileWarnings = Array.isArray(res.warnings) ? res.warnings : [];
    this.transpiledSig = `${srcDialect}|${this.targetDialect}|${hideDdl}|${includeDrop}|${JSON.stringify(App.state.queries || {})}`;
    this.render();
    if (this.transpileWarnings.length > 0) {
      App.showToast(`⚠️ Переведено ${srcDialect.toUpperCase()} ➔ ${this.targetDialect.toUpperCase()} с предупреждениями (${this.transpileWarnings.length})`);
    } else {
      App.showToast(`🔄 Финальный скрипт переведён: ${srcDialect.toUpperCase()} ➔ ${this.targetDialect.toUpperCase()}`);
    }
  },

  async copyFinalScriptToClipboard(which = "target") {
    const txt = (which === "source" ? this.lastSourceFinalRawText : this.lastFinalRawText) || "";
    if (!txt.trim()) return;
    try {
      await navigator.clipboard.writeText(txt);
      App.showToast("📋 SQL-скрипт скопирован в буфер обмена!");
    } catch (err) {
      const ta = document.createElement("textarea");
      ta.value = txt;
      document.body.appendChild(ta);
      ta.select();
      document.execCommand("copy");
      document.body.removeChild(ta);
      App.showToast("📋 SQL-скрипт скопирован в буфер обмена!");
    }
  },

  toggleUnchangedForTable(tableId) {
    this.showUnchangedByTable[tableId] = !this.showUnchangedByTable[tableId];
    this.pageByTable[tableId] = 1;
    this.refreshActiveView();
  },

  onDataSearchInput(val) {
    this.dataSearchFilter = (val ? val : "").trim().toLowerCase();
    Object.keys(this.pageByTable).forEach((k) => {
      this.pageByTable[k] = 1;
    });
    this.renderDataCardsOnly();
  },

  setTablePage(tableId, newPage) {
    this.pageByTable[tableId] = Math.max(1, newPage);
    this.refreshActiveView();
  },

  setPageSize(newSize) {
    const parsed = parseInt(newSize, 10);
    this.pageSize = isNaN(parsed) ? 25 : parsed;
    Object.keys(this.pageByTable).forEach((k) => {
      this.pageByTable[k] = 1;
    });
    this.refreshActiveView();
  },

  toggleKeyDropdown(e, tableId) {
    if (e) e.stopPropagation();
    this.openKeyDropdownTable = this.openKeyDropdownTable === tableId ? null : tableId;
    this.refreshActiveView();
  },

  toggleKeyColumn(e, tableId, colName) {
    if (e) e.stopPropagation();
    const allCols = this.colsByTable[tableId] ? this.colsByTable[tableId] : [colName];
    let current = this.selectedKeyColsByTable[tableId];
    if (!current || !current.length) {
      const defKey = this._getDefaultKeyCol(allCols);
      current = [defKey];
    } else {
      current = current.slice();
    }

    const idx = current.indexOf(colName);
    if (idx !== -1) {
      if (current.length <= 1) {
        App.showToast("⚠️ В ключе сверки должна оставаться хотя бы одна колонка!");
        return;
      }
      current.splice(idx, 1);
    } else {
      current.push(colName);
    }

    this.selectedKeyColsByTable[tableId] = current;
    this.pageByTable[tableId] = 1;
    this.refreshActiveView();
  },

  _getDefaultKeyCol(cols) {
    const found = cols.find((c) => (c.endsWith("_id") ? true : c === "id"));
    return found ? found : cols[0];
  },

  _formatCtasBlock(tbl, sql, dialect) {
    const d = (dialect || "postgres").toLowerCase();
    const cleanSql = (sql || "").trim().replace(/;+$/, "");
    const isUpper = Boolean(
      App.state && App.state.fmt_config && App.state.fmt_config.keyword_case === "upper"
    );
    const includeDrop = Boolean(this.includeDropTable);
    const dropKw = isUpper ? "DROP TABLE IF EXISTS" : "drop table if exists";
    const createKw = isUpper ? "CREATE TABLE" : "create table";
    const createOrReplaceKw = isUpper ? "CREATE OR REPLACE TABLE" : "create or replace table";
    const asKw = isUpper ? "AS" : "as";
    const intoKw = isUpper ? "INTO" : "into";

    if (d === "tsql") {
      const matches = [...cleanSql.matchAll(/^(\s*)(from\b)/gim)];
      let tsqlBody = cleanSql;
      if (matches.length > 0) {
        const lastMatch = matches[matches.length - 1];
        const idx = lastMatch.index;
        const indent = lastMatch[1] || "\n  ";
        tsqlBody =
          cleanSql.slice(0, idx) +
          `${indent}${intoKw} ${tbl}` +
          cleanSql.slice(idx);
      }
      return includeDrop ? `${dropKw} ${tbl};\n${tsqlBody};` : `${tsqlBody};`;
    }

    if (includeDrop) {
      return `${dropKw} ${tbl};\n${createKw} ${tbl} ${asKw}\n${cleanSql};`;
    }

    if (d === "postgres" || d === "oracle") {
      return `${createKw} ${tbl} ${asKw}\n${cleanSql};`;
    }

    return `${createOrReplaceKw} ${tbl} ${asKw}\n${cleanSql};`;
  },

  _findFoldedCteNodesForTable(tblName) {
    const nodes = (App.state && App.state.nodes) ? App.state.nodes : {};
    const tLow = tblName.toLowerCase();
    const matches = [];
    for (const [nid, ninfo] of Object.entries(nodes)) {
      if (ninfo.node_type === "cte" && ninfo.sub_cte && ninfo.sub_cte.toLowerCase() === tLow) {
        matches.push({ cteNodeId: nid, ownerTable: ninfo.owner_table, formattedSql: ninfo.formatted_sql });
      }
    }
    return matches;
  },

  refreshActiveView() {
    if (this.mode === "data") {
      this.renderDataCardsOnly();
    } else {
      this.render();
    }
    if (window.InspectorTab) InspectorTab.render();
  },

  deleteReport(reportId) {
    App.detectiveReports = (App.detectiveReports || []).filter((r) => r.id !== reportId);
    App.saveReportsToStorage();
    this.render();
  },

  clearAllReports() {
    if (!App.detectiveReports || !App.detectiveReports.length) return;
    if (!confirm("Очистить весь список сохранённых отчётов Сыщика?")) return;
    App.detectiveReports = [];
    App.saveReportsToStorage();
    this.render();
  },

  exportReportsToHtml(singleReportId = null) {
    const all = App.detectiveReports || [];
    const list = singleReportId ? all.filter((r) => r.id === singleReportId) : all;
    if (!list.length) return App.showToast("⚠️ Нет отчётов для экспорта.");

    const nowStr = new Date().toLocaleString("ru-RU");
    const cardsHtml = list
      .map((r) => {
        const rowsHtml = (r.node_badges || [])
          .map(
            (b) => `
            <tr>
              <td><b>${App.esc(b.node_title)}</b> <span style="color:#64748b;font-size:11px;">(${App.esc(b.node_type)})</span></td>
              <td>${b.total_rows !== null && b.total_rows !== undefined ? `${b.total_rows} стр.` : "—"}</td>
              <td><b>${App.esc(b.badge)}</b></td>
              <td>${App.esc(b.detail)}</td>
            </tr>`
          )
          .join("");

        return `
        <div class="rep-card">
          <div class="rep-hdr">
            <div>
              <span class="rep-seq">Отчёт #${r.seq}</span>
              <span class="pill">${App.esc(r.mode_title)}</span>
              <span class="pill">Таблица: <b>${App.esc(r.target_title)}</b></span>
              <span class="pill">Условие / ключ: <code>${App.esc(r.condition)}</code></span>
            </div>
            <div style="color:#64748b; font-size:12px;">
              🕒 ${App.esc(r.timestamp)} • Шаг графа #${r.graph_step_count} (строк в таблице: ${App.esc(String(r.target_rows_count))})
            </div>
          </div>
          <div class="rep-step-note">Состояние графа: <b>${App.esc(r.last_graph_action)}</b></div>
          <div class="rep-verdict">${App.esc(r.verdict)}</div>
          ${
            rowsHtml
              ? `<h4>Пошаговая трассировка по узлам графа:</h4>
                 <table>
                   <thead><tr><th>Узел графа</th><th>Всего строк в узле</th><th>Вердикт узла</th><th>Детали проверки</th></tr></thead>
                   <tbody>${rowsHtml}</tbody>
                 </table>`
              : ""
          }
          <h4>Финальный SQL-скрипт на момент проведения этой проверки:</h4>
          <pre>${App.esc(r.final_sql_snapshot || "-- нет SQL --")}</pre>
        </div>`;
      })
      .join("\n");

    const fullHtml = `<!DOCTYPE html>
<html lang="ru">
<head>
  <meta charset="UTF-8" />
  <title>Отчёты Сыщика SQLUntangler (${nowStr})</title>
  <style>
    body { font-family: -apple-system, BlinkMacSystemFont, "Segoe UI", Roboto, sans-serif; background: #f8fafc; color: #0f172a; margin: 24px; }
    h1 { font-size: 20px; margin-bottom: 6px; }
    .sub { color: #64748b; font-size: 13px; margin-bottom: 20px; }
    .rep-card { background: #ffffff; border: 1.5px solid #cbd5e1; border-radius: 10px; padding: 16px 20px; margin-bottom: 22px; box-shadow: 0 2px 6px rgba(0,0,0,0.04); }
    .rep-hdr { display: flex; justify-content: space-between; align-items: center; flex-wrap: wrap; gap: 8px; border-bottom: 1px solid #e2e8f0; padding-bottom: 10px; margin-bottom: 10px; }
    .rep-seq { font-weight: 800; font-size: 15px; color: #2563eb; margin-right: 8px; }
    .pill { display: inline-block; background: #f1f5f9; border: 1px solid #cbd5e1; border-radius: 999px; padding: 2px 10px; font-size: 12px; margin-right: 6px; }
    .rep-step-note { font-size: 12px; color: #475569; margin-bottom: 8px; }
    .rep-verdict { background: #fef9c3; border: 1px solid #facc15; border-radius: 8px; padding: 10px 14px; font-weight: 700; font-size: 13.5px; margin-bottom: 14px; }
    h4 { font-size: 13px; margin: 12px 0 6px 0; color: #334155; }
    table { width: 100%; border-collapse: collapse; font-size: 12.5px; margin-bottom: 12px; }
    th, td { border: 1px solid #cbd5e1; padding: 6px 10px; text-align: left; }
    th { background: #f1f5f9; font-weight: 700; }
    pre { background: #0f172a; color: #f8fafc; padding: 12px 14px; border-radius: 8px; font-family: Consolas, monospace; font-size: 12px; overflow-x: auto; white-space: pre-wrap; }
  </style>
</head>
<body>
  <h1>🕵️ Отчёты расследований Сыщика — SQLUntangler</h1>
  <div class="sub">Сформировано: ${App.esc(nowStr)} • Всего отчётов: ${list.length}</div>
  ${cardsHtml}
</body>
</html>`;

    const blob = new Blob([fullHtml], { type: "text/html;charset=utf-8" });
    const url = URL.createObjectURL(blob);
    const a = document.createElement("a");
    a.href = url;
    a.download = singleReportId ? `detective_report_${singleReportId}.html` : `sqluntangler_detective_reports.html`;
    document.body.appendChild(a);
    a.click();
    document.body.removeChild(a);
    URL.revokeObjectURL(url);
    App.showToast("📥 HTML-файл с отчётами Сыщика успешно сохранён!");
  },

  renderReportsView(host) {
    const reports = App.detectiveReports || [];
    if (!reports.length) {
      host.innerHTML = `
        <div class="sbs-card" style="padding:28px; text-align:center;">
          <div style="font-size:15px; font-weight:700; margin-bottom:6px;">🕵️ Пока нет сохранённых отчётов Сыщика</div>
          <div class="muted-note">
            Выполните любую проверку на вкладке <b>«2. Распутыватель (Граф)»</b> и нажмите кнопку <b>«💾 Сохранить отчёт»</b> справа в строке вердикта.<br/>
            Вы можете сохранять несколько отчётов для одного и того же условия на разных этапах перестройки графа — каждый отчёт сохранит свой слепок финального SQL и свой результат!
          </div>
        </div>`;
      return;
    }

    const sortedReports = reports.slice().sort((a, b) => {
      const ta = a.created_iso || a.id || "";
      const tb = b.created_iso || b.id || "";
      return this.reportsSortOrder === "newest" ? tb.localeCompare(ta) : ta.localeCompare(tb);
    });

    const cardsHtml = sortedReports
      .map((r) => {
        const badgeRowsHtml = (r.node_badges || [])
          .map(
            (b) => `
            <tr>
              <td><b>${App.esc(b.node_title)}</b> <span class="muted-note">(${App.esc(b.node_type)})</span></td>
              <td>${b.total_rows !== null && b.total_rows !== undefined ? `🦆 ${b.total_rows} стр.` : "—"}</td>
              <td><span class="badge-pill">${App.esc(b.badge)}</span></td>
              <td style="font-family:monospace; font-size:11.5px;">${App.esc(b.detail)}</td>
            </tr>`
          )
          .join("");

        return `
        <div class="sbs-card diff-table-card" style="margin-bottom:16px;">
          <div class="sbs-card-header diff-prominent-header" style="flex-wrap:wrap; gap:8px;">
            <div style="display:flex; align-items:center; gap:8px; flex-wrap:wrap;">
              <span class="badge-pill" style="background:var(--accent); color:#fff; font-weight:800;">Отчёт #${r.seq}</span>
              <span class="badge-pill">🕒 ${App.esc(r.timestamp)}</span>
              <span class="badge-pill"><b>${App.esc(r.mode_title)}</b></span>
              <span class="badge-pill">Таблица: <b>${App.esc(r.target_title)}</b></span>
              <span class="badge-pill">Условие: <code>${App.esc(r.condition)}</code></span>
              <span class="badge-pill" style="border-color:var(--purple); color:var(--purple);">
                Шаг графа #${r.graph_step_count} • Строк в таблице: ${App.esc(String(r.target_rows_count))}
              </span>
            </div>
            <div style="display:flex; gap:6px;">
              <button onclick="DiffTab.exportReportsToHtml('${App.esc(r.id)}')" title="Сохранить этот отчёт в отдельный HTML-файл">
                📥 Скачать HTML
              </button>
              <button class="btn-danger" onclick="DiffTab.deleteReport('${App.esc(r.id)}')" title="Удалить этот отчёт">
                🗑️
              </button>
            </div>
          </div>

          <div style="padding:14px; display:flex; flex-direction:column; gap:12px;">
            <div class="muted-note" style="font-size:12px;">
              📌 <b>Состояние графа на момент проверки:</b> ${App.esc(r.last_graph_action)}
            </div>

            <div class="detective-verdict-banner" style="display:block; margin:0;">
              ${App.esc(r.verdict)}
            </div>

            ${
              badgeRowsHtml
                ? `<div>
                     <div style="font-weight:700; font-size:12px; margin-bottom:6px;">Пошаговый результат по узлам графа:</div>
                     <table class="grid">
                       <thead>
                         <tr>
                           <th style="width:180px;">Узел графа</th>
                           <th style="width:110px;">Строк в DuckDB</th>
                           <th style="width:220px;">Статус Сыщика</th>
                           <th>Детали проверки</th>
                         </tr>
                       </thead>
                       <tbody>${badgeRowsHtml}</tbody>
                     </table>
                   </div>`
                : ""
            }

            <details style="border:1px solid var(--border); border-radius:8px; padding:8px 12px; background:var(--bg-subtle);">
              <summary style="cursor:pointer; font-weight:700; font-size:12.5px; color:var(--accent);">
                📄 Показать финальный SQL-скрипт, на котором выполнялась эта проверка (Шаг графа #${r.graph_step_count})
              </summary>
              <pre class="full-script-pre" style="margin-top:8px; max-height:280px; overflow:auto;">${EditorTab.colorizeSql(r.final_sql_snapshot || "")}</pre>
            </details>
          </div>
        </div>`;
      })
      .join("");

    host.innerHTML = `
      <div class="sql-toolbar" style="justify-content:space-between; flex-shrink:0; margin-bottom:10px;">
        <div>
          <strong>🕵️ Журнал сохранённых расследований Сыщика (${reports.length})</strong>
          <span class="muted-note" style="margin-left:8px;">Сравнивайте результаты одного и того же условия на разных версиях финального SQL</span>
        </div>
        <div style="display:flex; gap:8px;">
          <button onclick="DiffTab.toggleReportsSortOrder()" title="Переключить порядок сортировки отчётов по дате/времени">
            🕒 ${this.reportsSortOrder === "newest" ? "Сначала новые ▾" : "Сначала старые ▴"}
          </button>
          <button class="btn-primary" onclick="DiffTab.exportReportsToHtml()">
            📥 Сохранить все отчёты в HTML (${reports.length})
          </button>
          <button class="btn-danger" onclick="DiffTab.clearAllReports()">
            🗑️ Очистить список
          </button>
        </div>
      </div>
      <div>${cardsHtml}</div>
    `;
  },

  render() {
    this.syncHideDdlCheckboxVisibility();
    const host = document.getElementById("diff-view-host");
    if (!host) return;
    if (!App.state) return;

    if (this.mode === "reports") {
      this.renderReportsView(host);
      return;
    }

    const hideDdlChk = document.getElementById("chk-diff-hide-ddl");
    const hideDdl = hideDdlChk ? hideDdlChk.checked : false;
    const ddlBlocks = (!hideDdl && App.state.ddl_blocks) ? App.state.ddl_blocks : [];
    const baseQ = App.state.baseline_queries ? App.state.baseline_queries : {};
    const currQ = App.state.queries ? App.state.queries : {};
    const srcDialect = (App.state.dialect || "postgres").toLowerCase();

    if (this.mode === "orig") {
      const parts = [...ddlBlocks];
      for (const [t, sql] of Object.entries(baseQ)) {
        parts.push(`-- Таблица (Изначально [${srcDialect.toUpperCase()}]): ${t}\n${this._formatCtasBlock(t, sql, srcDialect)}`);
      }
      host.innerHTML = `<pre class="full-script-pre">${EditorTab.colorizeSql(parts.join("\n\n"))}</pre>`;
      return;
    }

    if (this.mode === "final") {
      const expectedSig = `${srcDialect}|${this.targetDialect}|${hideDdl}|${Boolean(this.includeDropTable)}|${JSON.stringify(currQ)}`;
      if (this.targetDialect && this.targetDialect !== srcDialect && this.transpiledSig !== expectedSig) {
        this.onTargetDialectChange(this.targetDialect);
        return;
      }

      const dialectOptions = [
        ["", `Как входной (${srcDialect.toUpperCase()})`],
        ["postgres", "🐘 PostgreSQL / Greenplum"],
        ["clickhouse", "⚡ ClickHouse"],
        ["oracle", "🔴 Oracle"],
        ["snowflake", "❄️ Snowflake"],
        ["tsql", "🟦 MS SQL (T-SQL)"],
        ["bigquery", "☁️ BigQuery"],
        ["spark", "🔥 Spark / Databricks"],
        ["trino", "⚡ Trino / Presto"],
        ["duckdb", "🦆 DuckDB"],
      ];
      const optsHtml = dialectOptions
        .map(
          ([val, label]) =>
            `<option value="${val}" ${this.targetDialect === val ? "selected" : ""}>${label}</option>`
        )
        .join("");

      const srcParts = [...ddlBlocks];
      for (const [t, sql] of Object.entries(currQ)) {
        srcParts.push(`-- Таблица (Финал [${srcDialect.toUpperCase()}]): ${t}\n${this._formatCtasBlock(t, sql, srcDialect)}`);
      }
      const sourceFinalSql = srcParts.join("\n\n");
      this.lastSourceFinalRawText = sourceFinalSql;

      const isDifferentDialect = Boolean(this.targetDialect && this.targetDialect !== srcDialect && this.transpiledFinalSql);
      const targetFinalSql = isDifferentDialect ? this.transpiledFinalSql : sourceFinalSql;
      this.lastFinalRawText = targetFinalSql;

      const transpileBadge = isDifferentDialect
        ? `<span class="badge-pill" style="background:var(--purple-bg); color:var(--purple); border-color:var(--purple); font-weight:800;">
             🔄 Сравнение диалектов: ${srcDialect.toUpperCase()} ➔ ${this.targetDialect.toUpperCase()}
           </span>`
        : "";

      const bodyHtml = isDifferentDialect
        ? this.buildDialectComparisonHtml(
            srcDialect.toUpperCase(),
            this.targetDialect.toUpperCase(),
            sourceFinalSql,
            targetFinalSql
          )
        : `<pre class="full-script-pre">${EditorTab.colorizeSql(sourceFinalSql)}</pre>`;

      const warningsBannerHtml =
       isDifferentDialect && Array.isArray(this.transpileWarnings) && this.transpileWarnings.length > 0
         ? `<div style="background:var(--yellow-bg); border:1.5px solid var(--yellow); color:var(--yellow); border-radius:8px; padding:10px 14px; margin-bottom:10px; font-size:12.5px;">
              <div style="font-weight:800; margin-bottom:4px;">
                ⚠️ Внимание: обнаружены непереводимые конструкции (${srcDialect.toUpperCase()} ➔ ${this.targetDialect.toUpperCase()})
              </div>
              ${this.transpileWarnings
                .map((w) => `<div style="margin-top:2px;">• ${App.esc(w.message || "")}</div>`)
                .join("")}
            </div>`
         : "";
      host.innerHTML = `
        <div class="sql-toolbar" style="justify-content:space-between; flex-shrink:0; margin-bottom:10px;">
          <div style="display:flex; gap:10px; align-items:center; flex-wrap:wrap;">
            <span>🔄 <b>Диалект финального скрипта:</b></span>
            <select onchange="DiffTab.onTargetDialectChange(this.value)"
                    style="padding:4px 10px; border-radius:6px; border:1.5px solid var(--accent); background:var(--bg-panel); color:var(--text-main); font-size:12.5px; font-weight:700; cursor:pointer;">
              ${optsHtml}
            </select>
            ${transpileBadge}
          </div>
          <div style="display:flex; gap:8px; align-items:center;">
            <button class="btn-primary" onclick="DiffTab.copyFinalScriptToClipboard('target')">
              📋 Скопировать финальный скрипт
            </button>
          </div>
        </div>
        ${warningsBannerHtml}
        ${bodyHtml}
      `;
      return;
    }

    if (this.mode === "data") {
      const pageOpts = [25, 50, 100]
        .map((sz) => `<option value="${sz}" ${this.pageSize === sz ? "selected" : ""}>${sz} строк</option>`)
        .join("");

      host.innerHTML = `
        <div class="sql-toolbar" style="justify-content:space-between; flex-shrink:0;">
          <div style="display:flex; gap:10px; align-items:center; flex-wrap:wrap;">
            <span>🔍 <b>Фильтр по значениям:</b></span>
            <input id="diff-data-search-inp"
                   value="${App.esc(this.dataSearchFilter)}"
                   oninput="DiffTab.onDataSearchInput(this.value)"
                   placeholder="Поиск по ID, клиенту, сумме..."
                   style="padding:5px 10px; border:1px solid var(--border); border-radius:6px; background:var(--bg-panel); color:var(--text-main); font-size:12.5px; min-width:240px;" />
            <button onclick="document.getElementById('diff-data-search-inp').value=''; DiffTab.onDataSearchInput('');" title="Очистить фильтр">✖</button>
          </div>
          <div style="display:flex; gap:10px; align-items:center;">
            <span class="muted-note">Показывать по:</span>
            <select onchange="DiffTab.setPageSize(this.value)"
                    style="padding:3px 7px; border-radius:5px; border:1px solid var(--border); background:var(--bg-panel); color:var(--text-main); font-size:12.5px;">
              ${pageOpts}
            </select>
            <span class="muted-note">💡 Ячейки: <b>Было ➔ Стало</b></span>
          </div>
        </div>
        <div id="diff-data-cards-host" style="display:flex; flex-direction:column; gap:18px;"></div>
      `;
      this.renderDataCardsOnly();
      return;
    }

    const cards = [];
    if (!hideDdl && ddlBlocks.length > 0) {
      const ddlText = ddlBlocks.join("\n\n");
      cards.push(this.buildSideBySideDiffHtml("DDL и входные данные (CREATE / INSERT)", ddlText, ddlText));
    }
    const allTables = Array.from(new Set([...Object.keys(baseQ), ...Object.keys(currQ)]));
    for (const tbl of allTables) {
      const foldedList = !(tbl in currQ) ? this._findFoldedCteNodesForTable(tbl) : [];
      const bSql = baseQ[tbl] ? this._formatCtasBlock(tbl, baseQ[tbl], srcDialect) : "";
      let cSql = "";
      let customTitle = `Таблица: ${tbl}`;
      if (tbl in currQ) {
        cSql = this._formatCtasBlock(tbl, currQ[tbl], srcDialect);
      } else if (foldedList.length > 0) {
        const owners = foldedList.map((f) => f.ownerTable).join(", ");
        customTitle = `Таблица: ${tbl} (🧶 Вплетена в WITH: ${owners})`;
        cSql = `-- Таблица '${tbl}' вплетена как CTE в WITH (${owners}):\n${foldedList[0].formattedSql.trim()}`;
      }
      cards.push(this.buildSideBySideDiffHtml(customTitle, bSql, cSql));
    }
    host.innerHTML = cards.join("");
  },

  renderDataCardsOnly() {
    const cardsHost = document.getElementById("diff-data-cards-host");
    if (!cardsHost || !App.state) return;

    const baseQ = App.state.baseline_queries ? App.state.baseline_queries : {};
    const currQ = App.state.queries ? App.state.queries : {};
    const baseEx = App.state.baseline_execution ? App.state.baseline_execution : {};
    const currEx = App.state.execution ? App.state.execution : {};
    const allTbls = Array.from(new Set([...Object.keys(baseQ), ...Object.keys(currQ)]));

    if (!allTbls.length) {
      cardsHost.innerHTML = `<div class="muted-note">Нет расчётных таблиц для сравнения.</div>`;
      return;
    }

    const cards = allTbls.map((t) => {
      const isPresentInCurr = t in currQ;
      const wasInBase = t in baseQ;
      const foldedList = !isPresentInCurr ? this._findFoldedCteNodesForTable(t) : [];

      const b = baseEx[t] ? baseEx[t] : { count: 0, rows: [] };
      let c = currEx[t];
      if (!isPresentInCurr && foldedList.length > 0) {
        c = currEx[foldedList[0].cteNodeId] || { count: 0, rows: [] };
      } else if (!c) {
        c = { count: 0, rows: [] };
      }

      const bCnt = b.count !== undefined ? b.count : 0;
      const cCnt = c.count !== undefined ? c.count : 0;
      const delta = cCnt - bCnt;
      const deltaStr = delta > 0 ? `+${delta}` : String(delta);

      let extraStatusPill = "";
      if (!isPresentInCurr && foldedList.length > 0) {
        const owners = foldedList.map((f) => f.ownerTable).join(", ");
        extraStatusPill = `<span class="badge-pill" style="background:var(--purple-bg); color:var(--purple); border:1.5px solid var(--purple); font-weight:800;">
          🧶 Вплетена в секцию WITH (${App.esc(owners)})
        </span>`;
      } else if (!isPresentInCurr && wasInBase) {
        extraStatusPill = `<span class="badge-pill badge-err">🗑️ Таблица удалена из скрипта</span>`;
      } else if (isPresentInCurr && !wasInBase) {
        extraStatusPill = `<span class="badge-pill" style="background:var(--green-bg); color:var(--green); border:1.5px solid var(--green); font-weight:800;">
          📤 Вынесена из CTE в отдельную таблицу
        </span>`;
      }

      const gridHtml =
        !isPresentInCurr && foldedList.length === 0
          ? `<div class="muted-note" style="padding:8px;">Самостоятельная таблица <b>${App.esc(t)}</b> больше не присутствует в финальном скрипте (было строк: ${bCnt}).</div>`
          : this.buildDataDiffGridHtml(b.rows ? b.rows : [], c.rows ? c.rows : [], t);

      return `
        <div class="sbs-card diff-table-card">
          <div class="sbs-card-header diff-prominent-header" style="flex-wrap:wrap; gap:8px;">
            <div class="diff-table-title-wrap" style="display:flex; align-items:center; gap:8px; flex-wrap:wrap;">
              <span class="diff-table-icon">🗂️</span>
              <span class="diff-table-name">${App.esc(t)}</span>
              ${extraStatusPill}
            </div>
            <span class="badge-pill" style="font-size:12.5px; font-weight:700;">
              🦆 Было: ${bCnt} стр. ⇄ Стало${!isPresentInCurr && foldedList.length > 0 ? " (внутри WITH)" : ""}: ${cCnt} стр. (${deltaStr})
            </span>
          </div>
          <div style="padding:12px; overflow-x:auto;">${gridHtml}</div>
        </div>`;
    });

    cardsHost.innerHTML = cards.join("");
  },

  buildDataDiffGridHtml(baseRows, currRows, tableId = "insp") {
    const bList = baseRows ? baseRows : [];
    const cList = currRows ? currRows : [];
    if (!bList.length && !cList.length) {
      return `<div class="muted-note">Обе выборки пусты (0 строк).</div>`;
    }

    const cols = Array.from(
      new Set([
        ...(bList[0] ? Object.keys(bList[0]) : []),
        ...(cList[0] ? Object.keys(cList[0]) : []),
      ])
    );
    if (!cols.length) return `<div class="muted-note">Нет колонок для сравнения.</div>`;

    this.colsByTable[tableId] = cols;

    const defaultKey = this._getDefaultKeyCol(cols);
    let keyCols = this.selectedKeyColsByTable[tableId];
    if (!keyCols || !keyCols.length) {
      keyCols = [defaultKey];
    } else {
      keyCols = keyCols.filter((k) => cols.includes(k));
      if (!keyCols.length) keyCols = [defaultKey];
    }
    const keyColSet = new Set(keyCols);

    const makeCompositeKey = (rowObj) =>
      keyCols.map((k) => String(rowObj[k] !== undefined && rowObj[k] !== null ? rowObj[k] : "NULL")).join("|#|");

    const bBuckets = new Map();
    bList.forEach((r) => {
      const k = makeCompositeKey(r);
      if (!bBuckets.has(k)) bBuckets.set(k, []);
      bBuckets.get(k).push(r);
    });

    const cBuckets = new Map();
    cList.forEach((r) => {
      const k = makeCompositeKey(r);
      if (!cBuckets.has(k)) cBuckets.set(k, []);
      cBuckets.get(k).push(r);
    });

    const showUnchanged = Boolean(this.showUnchangedByTable[tableId]);
    const allKeys = Array.from(new Set([...bBuckets.keys(), ...cBuckets.keys()]));
    let addedCnt = 0;
    let removedCnt = 0;
    let modifiedCnt = 0;
    let unchangedCnt = 0;
    const allDiffRowsHtml = [];

    const fmtVal = (v) => (v === null || v === undefined ? "<i>NULL</i>" : App.esc(String(v)));

    for (const k of allKeys) {
      const bArr = bBuckets.get(k) ? bBuckets.get(k).slice() : [];
      const cArr = cBuckets.get(k) ? cBuckets.get(k).slice() : [];

      for (let bi = bArr.length - 1; bi >= 0; bi--) {
        const bJson = JSON.stringify(bArr[bi]);
        const matchIdx = cArr.findIndex((cr) => JSON.stringify(cr) === bJson);
        if (matchIdx !== -1) {
          const sameRow = cArr[matchIdx];
          bArr.splice(bi, 1);
          cArr.splice(matchIdx, 1);
          unchangedCnt++;

          if (showUnchanged) {
            if (!this.dataSearchFilter || JSON.stringify(sameRow).toLowerCase().includes(this.dataSearchFilter)) {
              allDiffRowsHtml.push(`
                <tr class="row-unchanged">
                  <td><span class="badge-pill">= Без изм.</span></td>
                  ${cols.map((col) => `<td>${fmtVal(sameRow[col])}</td>`).join("")}
                </tr>`);
            }
          }
        }
      }

      const pairCount = Math.min(bArr.length, cArr.length);
      for (let i = 0; i < pairCount; i++) {
        const oldR = bArr[i];
        const newR = cArr[i];
        modifiedCnt++;

        if (this.dataSearchFilter) {
          const combStr = (JSON.stringify(oldR) + JSON.stringify(newR)).toLowerCase();
          if (!combStr.includes(this.dataSearchFilter)) continue;
        }

        const cellsHtml = cols
          .map((col) => {
            const vOld = oldR[col];
            const vNew = newR[col];
            if (String(vOld) === String(vNew)) {
              return `<td>${fmtVal(vNew)}</td>`;
            }
            return `<td class="cell-modified">
              <span class="cell-old-val">${fmtVal(vOld)}</span>
              <span style="margin:0 4px; font-weight:800;">➔</span>
              <span class="cell-new-val">${fmtVal(vNew)}</span>
            </td>`;
          })
          .join("");

        allDiffRowsHtml.push(`
          <tr class="row-modified">
            <td><span class="badge-pill" style="background:var(--yellow-bg);color:var(--yellow);border-color:var(--yellow);font-weight:800;">✏️ Изм.</span></td>
            ${cellsHtml}
          </tr>`);
      }

      for (let i = pairCount; i < cArr.length; i++) {
        const addedR = cArr[i];
        addedCnt++;
        if (this.dataSearchFilter && !JSON.stringify(addedR).toLowerCase().includes(this.dataSearchFilter)) continue;
        allDiffRowsHtml.push(`
          <tr class="row-added">
            <td><span class="badge-pill" style="background:var(--green-bg);color:var(--green);border-color:var(--green);font-weight:800;">➕ Добавлено</span></td>
            ${cols.map((col) => `<td>${fmtVal(addedR[col])}</td>`).join("")}
          </tr>`);
      }

      for (let i = pairCount; i < bArr.length; i++) {
        const remR = bArr[i];
        removedCnt++;
        if (this.dataSearchFilter && !JSON.stringify(remR).toLowerCase().includes(this.dataSearchFilter)) continue;
        allDiffRowsHtml.push(`
          <tr class="row-removed">
            <td><span class="badge-pill" style="background:var(--red-bg);color:var(--red);border-color:var(--red);font-weight:800;">➖ Удалено</span></td>
            ${cols.map((col) => `<td>${fmtVal(remR[col])}</td>`).join("")}
          </tr>`);
      }
    }

    const isDropdownOpen = this.openKeyDropdownTable === tableId;
    const checkItemsHtml = cols
      .map((c) => {
        const checked = keyColSet.has(c) ? "checked" : "";
        return `
          <label class="key-check-item" onclick="event.stopPropagation()">
            <input type="checkbox" ${checked}
                   onchange="DiffTab.toggleKeyColumn(event, '${App.esc(tableId)}', '${App.esc(c)}')" />
            <span>${App.esc(c)}</span>
          </label>`;
      })
      .join("");

    const totalVisible = allDiffRowsHtml.length;
    const totalPages = Math.max(1, Math.ceil(totalVisible / this.pageSize));
    const curPage = Math.min(totalPages, this.pageByTable[tableId] ? this.pageByTable[tableId] : 1);
    const startIdx = (curPage - 1) * this.pageSize;
    const pagedRowsHtml = allDiffRowsHtml.slice(startIdx, startIdx + this.pageSize);

    const paginationHtml =
      totalVisible > this.pageSize
        ? `<div class="diff-pagination-bar">
             <button ${curPage <= 1 ? "disabled" : ""} onclick="DiffTab.setTablePage('${App.esc(tableId)}', ${curPage - 1})">◀ Пред.</button>
             <span class="muted-note">Стр. <b>${curPage}</b> из <b>${totalPages}</b> (показаны ${startIdx + 1}–${Math.min(totalVisible, startIdx + this.pageSize)} из ${totalVisible})</span>
             <button ${curPage >= totalPages ? "disabled" : ""} onclick="DiffTab.setTablePage('${App.esc(tableId)}', ${curPage + 1})">След. ▶</button>
           </div>`
        : "";

    const summaryBar = `
      <div style="display:flex; justify-content:space-between; align-items:center; flex-wrap:wrap; gap:8px; margin-bottom:10px; font-size:12px;">
        <div style="display:flex; gap:6px; align-items:center; flex-wrap:wrap;">
          <span class="badge-pill" style="background:var(--yellow-bg);color:var(--yellow);border-color:var(--yellow);font-weight:700;">✏️ Изменились: ${modifiedCnt}</span>
          <span class="badge-pill" style="background:var(--green-bg);color:var(--green);border-color:var(--green);font-weight:700;">➕ Добавились: ${addedCnt}</span>
          <span class="badge-pill" style="background:var(--red-bg);color:var(--red);border-color:var(--red);font-weight:700;">➖ Пропали: ${removedCnt}</span>
          <label class="chk-pill" style="cursor:pointer; font-weight:600;">
            <input type="checkbox" ${showUnchanged ? "checked" : ""} onchange="DiffTab.toggleUnchangedForTable('${App.esc(tableId)}')" />
            👁️ Одинаковые (${unchangedCnt})
          </label>
        </div>

        <div style="position:relative;">
          <button onclick="DiffTab.toggleKeyDropdown(event, '${App.esc(tableId)}')"
                  style="border-color:var(--accent); color:var(--accent); font-weight:700;">
            🔑 Ключ PK (${keyCols.join(", ")}) ▾
          </button>
          <div class="key-check-dropdown" style="display:${isDropdownOpen ? "flex" : "none"};">
            <div style="font-size:11px; font-weight:800; color:var(--text-muted); margin-bottom:4px; border-bottom:1px solid var(--border); padding-bottom:3px;">
              Отметьте поля составного ключа:
            </div>
            ${checkItemsHtml}
          </div>
        </div>
      </div>
    `;

    if (pagedRowsHtml.length === 0) {
      const emptyMsg =
        modifiedCnt + addedCnt + removedCnt === 0
          ? `✅ Все строки в этой таблице (${unchangedCnt} шт.) на 100% совпадают! <button style="margin-left:8px; padding:2px 8px;" onclick="DiffTab.toggleUnchangedForTable('${App.esc(tableId)}')">👁️ Показать одинаковые строки (${unchangedCnt})</button>`
          : `По фильтру «${App.esc(this.dataSearchFilter)}» совпадений в этой таблице не найдено.`;
      return `${summaryBar}<div style="padding:12px; border:1px dashed var(--border); border-radius:6px; text-align:center;" class="muted-note">${emptyMsg}</div>`;
    }

    return `
      ${summaryBar}
      <table class="grid">
        <thead>
          <tr>
            <th style="width:105px;">Статус</th>
            ${cols.map((c) => `<th>${keyColSet.has(c) ? `🔑 ${App.esc(c)}` : App.esc(c)}</th>`).join("")}
          </tr>
        </thead>
        <tbody>${pagedRowsHtml.join("")}</tbody>
      </table>
      ${paginationHtml}`;
  },

  _highlightChangedTokensYellow(refLine, targetLine) {
    const tokRe = /([a-zA-Z0-9_."`\[\]]+|\s+|[^\s\w]+)/g;
    const refTokens = new Set(
      (refLine.match(/[a-zA-Z0-9_."`\[\]]+/g) || []).map((t) => t.toLowerCase())
    );
    const parts = targetLine.match(tokRe) || [targetLine];
    return parts
      .map((part) => {
        if (/^[a-zA-Z0-9_."`\[\]]+$/.test(part) && !refTokens.has(part.toLowerCase())) {
          return `<mark style="background:rgba(250, 204, 21, 0.55); color:inherit; padding:1px 4px; border-radius:4px; font-weight:800;">${App.esc(part)}</mark>`;
        }
        return EditorTab.colorizeSql(part);
      })
      .join("");
  },

  buildDialectComparisonHtml(srcDialectUpper, tgtDialectUpper, srcSql, tgtSql) {
    const normSrc = srcSql ? String(srcSql).replace(/\r\n/g, "\n").replace(/\r/g, "\n") : "";
    const normTgt = tgtSql ? String(tgtSql).replace(/\r\n/g, "\n").replace(/\r/g, "\n") : "";
    const a = normSrc ? normSrc.split("\n") : [];
    const b = normTgt ? normTgt.split("\n") : [];
    const dp = Array.from({ length: a.length + 1 }, () => Array(b.length + 1).fill(0));
    for (let i = a.length - 1; i >= 0; i--) {
      for (let j = b.length - 1; j >= 0; j--) {
        dp[i][j] = a[i] === b[j] ? 1 + dp[i + 1][j + 1] : Math.max(dp[i + 1][j], dp[i][j + 1]);
      }
    }

    const ops = [];
    let i = 0, j = 0;
    while (i < a.length || j < b.length) {
      if (i < a.length && j < b.length && a[i] === b[j]) {
        ops.push({ type: "same", left: a[i++], right: b[j++] });
      } else if (j < b.length && (i === a.length || dp[i][j + 1] >= dp[i + 1][j])) {
        ops.push({ type: "right", text: b[j++] });
      } else {
        ops.push({ type: "left", text: a[i++] });
      }
    }

    const leftRows = [];
    const rightRows = [];
    let lnL = 1, lnR = 1;
    let diffLinesCount = 0;
    const yellowRowStyle = "background:var(--yellow-bg); border-left:3px solid var(--yellow);";

    let k = 0;
    while (k < ops.length) {
      if (ops[k].type === "same") {
        const lineHtml = EditorTab.colorizeSql(ops[k].left);
        leftRows.push(`<div class="sbs-line"><span class="sbs-num">${lnL++}</span><span class="sbs-txt">${lineHtml}</span></div>`);
        rightRows.push(`<div class="sbs-line"><span class="sbs-num">${lnR++}</span><span class="sbs-txt">${lineHtml}</span></div>`);
        k++;
        continue;
      }

      const leftChunk = [];
      const rightChunk = [];
      while (k < ops.length && ops[k].type !== "same") {
        if (ops[k].type === "left") leftChunk.push(ops[k].text);
        else rightChunk.push(ops[k].text);
        k++;
      }

      const maxLen = Math.max(leftChunk.length, rightChunk.length);
      for (let m = 0; m < maxLen; m++) {
        const lTxt = m < leftChunk.length ? leftChunk[m] : null;
        const rTxt = m < rightChunk.length ? rightChunk[m] : null;
        diffLinesCount++;

        if (lTxt !== null && rTxt !== null) {
          leftRows.push(
            `<div class="sbs-line" style="${yellowRowStyle}"><span class="sbs-num">${lnL++}</span><span class="sbs-txt">${this._highlightChangedTokensYellow(rTxt, lTxt)}</span></div>`
          );
          rightRows.push(
            `<div class="sbs-line" style="${yellowRowStyle}"><span class="sbs-num">${lnR++}</span><span class="sbs-txt">${this._highlightChangedTokensYellow(lTxt, rTxt)}</span></div>`
          );
        } else if (lTxt !== null) {
          leftRows.push(
            `<div class="sbs-line" style="${yellowRowStyle}"><span class="sbs-num">${lnL++}</span><span class="sbs-txt">${this._highlightChangedTokensYellow("", lTxt)}</span></div>`
          );
          rightRows.push(`<div class="sbs-line sbs-empty"><span class="sbs-num"></span><span class="sbs-txt"></span></div>`);
        } else if (rTxt !== null) {
          leftRows.push(`<div class="sbs-line sbs-empty"><span class="sbs-num"></span><span class="sbs-txt"></span></div>`);
          rightRows.push(
            `<div class="sbs-line" style="${yellowRowStyle}"><span class="sbs-num">${lnR++}</span><span class="sbs-txt">${this._highlightChangedTokensYellow("", rTxt)}</span></div>`
          );
        }
      }
    }

    const diffBadge =
      diffLinesCount === 0
        ? `<span class="badge-pill">Синтаксис идентичен</span>`
        : `<span class="badge-pill" style="background:var(--yellow-bg); color:var(--yellow); border-color:var(--yellow); font-weight:800;">
             🟡 Отличий диалекта (строк): ${diffLinesCount}
           </span>`;

    return `
      <div class="sbs-card diff-table-card">
        <div class="sbs-card-header diff-prominent-header">
          <div class="diff-table-title-wrap">
            <span class="diff-table-icon">🔄</span>
            <span class="diff-table-name">Сравнение синтаксиса: ${App.esc(srcDialectUpper)} ➔ ${App.esc(tgtDialectUpper)}</span>
          </div>
          ${diffBadge}
        </div>
        <div class="sbs-grid">
          <div class="sbs-col">
            <div class="sbs-col-title" style="display:flex; justify-content:space-between; align-items:center;">
              <span>📥 ВХОДНОЙ ДИАЛЕКТ (${App.esc(srcDialectUpper)})</span>
              <button onclick="DiffTab.copyFinalScriptToClipboard('source')" style="padding:2px 8px; font-size:11px;">
                📋 Копировать ${App.esc(srcDialectUpper)}
              </button>
            </div>
            ${leftRows.join("")}
          </div>
          <div class="sbs-col">
            <div class="sbs-col-title" style="display:flex; justify-content:space-between; align-items:center;">
              <span>🚀 ЦЕЛЕВОЙ ДИАЛЕКТ (${App.esc(tgtDialectUpper)})</span>
              <button class="btn-primary" onclick="DiffTab.copyFinalScriptToClipboard('target')" style="padding:2px 8px; font-size:11px;">
                📋 Копировать ${App.esc(tgtDialectUpper)}
              </button>
            </div>
            ${rightRows.join("")}
          </div>
        </div>
      </div>`;
  },

  buildSideBySideDiffHtml(title, oldSql, newSql) {
    const normOld = oldSql ? String(oldSql).replace(/\r\n/g, "\n").replace(/\r/g, "\n") : "";
    const normNew = newSql ? String(newSql).replace(/\r\n/g, "\n").replace(/\r/g, "\n") : "";
    const a = normOld ? normOld.split("\n") : [];
    const b = normNew ? normNew.split("\n") : [];
    const dp = Array.from({ length: a.length + 1 }, () => Array(b.length + 1).fill(0));
    for (let i = a.length - 1; i >= 0; i--) {
      for (let j = b.length - 1; j >= 0; j--) {
        dp[i][j] = a[i] === b[j] ? 1 + dp[i + 1][j + 1] : Math.max(dp[i + 1][j], dp[i][j + 1]);
      }
    }

    let i = 0, j = 0, lnL = 1, lnR = 1;
    const leftRows = [], rightRows = [];
    let diffCount = 0;

    while (i < a.length || j < b.length) {
      if (i < a.length && j < b.length && a[i] === b[j]) {
        leftRows.push(`<div class="sbs-line"><span class="sbs-num">${lnL++}</span><span class="sbs-txt">${EditorTab.colorizeSql(a[i++])}</span></div>`);
        rightRows.push(`<div class="sbs-line"><span class="sbs-num">${lnR++}</span><span class="sbs-txt">${EditorTab.colorizeSql(b[j++])}</span></div>`);
      } else if (j < b.length && (i === a.length || dp[i][j + 1] >= dp[i + 1][j])) {
        diffCount++;
        leftRows.push(`<div class="sbs-line sbs-empty"><span class="sbs-num"></span><span class="sbs-txt"></span></div>`);
        rightRows.push(`<div class="sbs-line sbs-add"><span class="sbs-num">${lnR++}</span><span class="sbs-txt">+ ${App.esc(b[j++])}</span></div>`);
      } else {
        diffCount++;
        leftRows.push(`<div class="sbs-line sbs-del"><span class="sbs-num">${lnL++}</span><span class="sbs-txt">- ${App.esc(a[i++])}</span></div>`);
        rightRows.push(`<div class="sbs-line sbs-empty"><span class="sbs-num"></span><span class="sbs-txt"></span></div>`);
      }
    }

    const statusBadge =
      diffCount === 0
        ? `<span class="badge-pill">Без изменений</span>`
        : `<span class="badge-pill" style="color:var(--green); border-color:var(--green);">Изменений строк: ${diffCount}</span>`;

    return `
      <div class="sbs-card diff-table-card">
        <div class="sbs-card-header diff-prominent-header">
          <div class="diff-table-title-wrap">
            <span class="diff-table-icon">📄</span>
            <span class="diff-table-name">${App.esc(title)}</span>
          </div>
          ${statusBadge}
        </div>
        <div class="sbs-grid">
          <div class="sbs-col"><div class="sbs-col-title">БЫЛО (Исходный SQL)</div>${leftRows.join("")}</div>
          <div class="sbs-col"><div class="sbs-col-title">СТАЛО (После распутывания)</div>${rightRows.join("")}</div>
        </div>
      </div>`;
  },
};

document.addEventListener("click", () => {
  if (window.DiffTab && DiffTab.openKeyDropdownTable !== null) {
    DiffTab.openKeyDropdownTable = null;
    DiffTab.refreshActiveView();
  }
});