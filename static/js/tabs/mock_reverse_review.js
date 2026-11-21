// Файл: static/js/tabs/mock_reverse_review.js
// Модуль обратного синтеза данных для вычисляемых таблиц (CTAS), журнала отчётов синтеза и быстрого просмотра данных на Вкладке 1:
// - Живая активация кнопки #btn-reverse-synth (поддерживает как эксклюзивные, так и прямые источники)
// - Сохранение и отображение целевых строк, которые ввёл пользователь (requested_target_rows + target_columns)
// - Вкладка «📊 Предложенные таблицы» с предпросмотром целевого SQL-запроса
// - Вкладка «🧠 Раздумья синтезатора (по шагам)» в двухколоночном режиме: слева — ход мысли и INSERT, справа — SQL-код шага
// - Автосохранение и просмотр истории «🧠 Отчёты синтеза» с привязкой к проекту в папке saved/
// - Модальное окно быстрого просмотра данных и INSERT любой таблицы прямо из «Содержания» на Вкладке 1

Object.assign(window.MockGenModal, {
  reverseReviewTab: "proposals", // 'proposals' | 'reasoning'
  synthReportViewTab: "reasoning", // 'reasoning' | 'proposals'
  activeSynthReportId: null,
  outlinePreviewMode: "table",   // 'table' | 'insert'
  outlinePreviewTable: "",
  _lastOutlineInsertSql: "",

  _tr(text) {
    return window.I18n ? I18n.trText(String(text || "")) : String(text || "");
  },

  _getFilledNewRows(tbl) {
    if (!tbl || !tbl.is_computed) return [];
    const cols = tbl.columns || [];
    return (tbl.rows || []).filter((r) => {
      if (r._readonly) return false;
      return cols.some((c) => {
        const v = r[c.name];
        return v !== undefined && v !== null && String(v).trim() !== "";
      });
    });
  },

  _updateReverseButtonState() {
    const cur = this.workingTables[this.activeTableIdx];
    if (!cur || !cur.is_computed) return;
    const filledCnt = this._getFilledNewRows(cur).length;
    const hasSources =
      (cur.exclusive_sources || []).length > 0 || (cur.direct_sources || []).length > 0;
    const canRun = filledCnt > 0 && hasSources;

    const cntEl = document.getElementById("lbl-reverse-filled-cnt");
    if (cntEl) cntEl.innerText = String(filledCnt);

    const btn = document.getElementById("btn-reverse-synth");
    if (btn) {
      btn.disabled = !canRun;
      btn.style.opacity = canRun ? "1" : "0.45";
      btn.style.cursor = canRun ? "pointer" : "not-allowed";
    }
  },

  setReverseReviewTab(tabName) {
    this.reverseReviewTab = tabName === "reasoning" ? "reasoning" : "proposals";
    this._renderReverseReviewModalBody();
  },

  async openReversePreviewModal() {
    const cur = this.workingTables[this.activeTableIdx];
    if (!cur || !cur.is_computed) return;

    const filledRows = this._getFilledNewRows(cur);
    if (!filledRows.length) {
      return App.showToast("⚠️ Сначала добавьте и заполните хотя бы одну новую строку в этой таблице.");
    }

    const res = await App.apiPost("/api/mock_reverse_preview", {
      target_table: cur.table_name,
      target_rows: cur.rows,
      working_tables: this.workingTables,
    });
    if (res.error) return App.showToast("⛔ " + res.error);

    // Сохраняем колонки и целевые строки, которые запрашивал пользователь
    res.target_columns = (cur.columns || []).map((c) => ({
      name: c.name,
      type: c.type || "VARCHAR(100)",
    }));
    res.requested_target_rows = filledRows.map((r) => {
      const clean = {};
      (cur.columns || []).forEach((c) => {
        clean[c.name] = r[c.name] !== undefined && r[c.name] !== null ? r[c.name] : "";
      });
      return clean;
    });

    this.lastReversePreview = res;
    this.reverseReviewTab = "proposals";

    let modal = document.getElementById("mock-reverse-review-backdrop");
    if (!modal) {
      modal = document.createElement("div");
      modal.id = "mock-reverse-review-backdrop";
      modal.className = "modal-backdrop";
      modal.style.zIndex = "10050";
      document.body.appendChild(modal);
    }

    this._renderReverseReviewModalBody();
    modal.style.display = "flex";
  },

  _buildRequestedTargetRowsHtml(targetTable, targetCols, requestedRows, openByDefault = true, reportId = "") {
    const rows = Array.isArray(requestedRows) ? requestedRows : [];
    if (!rows.length) return "";

    let cols = Array.isArray(targetCols) && targetCols.length ? targetCols : [];
    if (!cols.length && rows[0]) {
      cols = Object.keys(rows[0])
        .filter((k) => !String(k).startsWith("_"))
        .map((k) => ({ name: k, type: "" }));
    }
    if (!cols.length) return "";

    const ths = cols
      .map((c) => {
        const tpSpan = c.type ? ` <span class="muted-note">(${App.esc(c.type)})</span>` : "";
        return `<th>${App.esc(c.name)}${tpSpan}</th>`;
      })
      .join("");

    const trs = rows
      .map((r, rIdx) => {
        const tds = cols
          .map((c) => {
            const v = r[c.name];
            const disp =
              v === null || v === undefined || String(v).trim() === ""
                ? `<i class="muted-note">NULL</i>`
                : App.esc(String(v));
            return `<td style="font-family:Consolas,monospace; font-size:12px; font-weight:700;">${disp}</td>`;
          })
          .join("");
        return `<tr style="background:var(--purple-bg);">
          <td style="width:32px; text-align:center; color:var(--text-muted);">${rIdx + 1}</td>
          ${tds}
        </tr>`;
      })
      .join("");

    const copyBtnHtml = reportId
      ? `<button type="button"
                 onclick="event.stopPropagation(); MockGenModal.copyRequestedTargetRows('${App.esc(reportId)}')"
                 style="padding:2px 8px; font-size:11px; margin-left:auto;">
           📋 ${App.esc(this._tr("Скопировать целевые строки"))}
         </button>`
      : "";

    return `
      <details ${openByDefault ? "open" : ""}
               style="flex-shrink:0; border:1.5px solid var(--purple); border-radius:7px; padding:6px 10px; background:var(--bg-subtle);">
        <summary style="cursor:pointer; font-size:12px; font-weight:800; color:var(--purple); user-select:none; display:flex; align-items:center; gap:8px;">
          <span>🎯 ${App.esc(this._tr(`Целевые строки пользователя для витрины «${targetTable}» (${rows.length} стр.)`))}</span>
          ${copyBtnHtml}
        </summary>
        <div style="margin-top:6px; max-height:150px; overflow:auto; border:1px solid var(--border); border-radius:6px; background:var(--bg-panel);">
          <table class="grid" style="margin:0; min-width:100%;">
            <thead><tr><th style="width:32px;">#</th>${ths}</tr></thead>
            <tbody>${trs}</tbody>
          </table>
        </div>
      </details>
    `;
  },

  async copyRequestedTargetRows(reportId) {
    const reports = (App && Array.isArray(App.synthReports)) ? App.synthReports : [];
    const rep =
      reportId === "__current__"
        ? this.lastReversePreview
        : reports.find((r) => r.id === reportId);
    if (!rep || !Array.isArray(rep.requested_target_rows) || !rep.requested_target_rows.length) {
      return;
    }

    const rows = rep.requested_target_rows;
    const cols =
      Array.isArray(rep.target_columns) && rep.target_columns.length
        ? rep.target_columns.map((c) => c.name)
        : Object.keys(rows[0]).filter((k) => !String(k).startsWith("_"));

    const headerLine = `| ${cols.join(" | ")} |`;
    const dividerLine = `| ${cols.map(() => "---").join(" | ")} |`;
    const bodyLines = rows.map(
      (r) => `| ${cols.map((c) => (r[c] === undefined || r[c] === null || r[c] === "" ? "NULL" : String(r[c]))).join(" | ")} |`
    );
    const mdTable = [headerLine, dividerLine, ...bodyLines].join("\n");

    try {
      await navigator.clipboard.writeText(mdTable);
    } catch (e) {
      const ta = document.createElement("textarea");
      ta.value = mdTable;
      document.body.appendChild(ta);
      ta.select();
      document.execCommand("copy");
      document.body.removeChild(ta);
    }
    App.showToast("📋 Целевые строки скопированы в буфер обмена (можно сразу вставить в конструктор)!");
  },

  _buildReasoningStepsHtml(steps) {
    if (!steps || !steps.length) {
      return `<div class="muted-note" style="padding:16px; text-align:center;">${App.esc(this._tr("Журнал шагов пуст."))}</div>`;
    }

    return steps
      .map((st) => {
        const kindBadge =
          st.node_kind === "cte"
            ? `<span class="badge-pill" style="color:var(--purple);border-color:var(--purple);">🟣 CTE</span>`
            : st.node_kind === "subquery"
            ? `<span class="badge-pill" style="color:var(--accent);border-color:var(--accent);">📦 Subquery</span>`
            : st.node_kind === "merge"
            ? `<span class="badge-pill" style="color:var(--green);border-color:var(--green);">🧬 Merge</span>`
            : st.node_kind === "detective"
            ? `<span class="badge-pill" style="color:var(--accent);border-color:var(--accent);background:var(--accent-soft);font-weight:800;">🕵️ Сыщик / Самопроверка</span>`
            : `<span class="badge-pill" style="color:var(--purple);border-color:var(--purple);background:var(--purple-bg);">🟪 CTAS</span>`;

        const eventsList = st.events || [];
        const hasWarn = eventsList.some((ev) => ev.type === "warn");
        const borderStyle = hasWarn
          ? "border:1.5px solid var(--yellow);"
          : st.node_kind === "detective"
          ? "border:1.5px solid var(--accent);"
          : "border:1.5px solid var(--border);";

        const eventsHtml = eventsList.length
          ? eventsList
              .map((ev) => {
                if (ev.type === "warn") {
                  return `<div style="padding:6px 10px; border-radius:6px; background:var(--yellow-bg); color:var(--yellow); border:1px solid var(--yellow); font-size:12px; font-weight:700; margin-top:4px;">
                    ${App.esc(this._tr(ev.text))}
                  </div>`;
                }
                const icon =
                  ev.type === "union"
                    ? "🔀"
                    : ev.type === "join"
                    ? "🔗"
                    : ev.type === "rule"
                    ? "📐"
                    : "ℹ️";
                return `<div style="font-size:12px; padding:3px 4px; display:flex; gap:6px; align-items:flex-start;">
                  <span>${icon}</span>
                  <span>${App.esc(this._tr(ev.text))}</span>
                </div>`;
              })
              .join("")
          : `<div class="muted-note" style="font-size:11.5px;">${App.esc(this._tr("Прямой проброс колонок без дополнительных ограничений."))}</div>`;

        const stepSql = (st.step_sql || "").trim();
        const coloredStepIns =
          stepSql && window.EditorTab && EditorTab.colorizeSql
            ? EditorTab.colorizeSql(stepSql)
            : App.esc(stepSql);

        const stepSqlDetailsHtml = stepSql
          ? `<details style="margin-top:8px; border-top:1px dashed var(--border); padding-top:6px;">
               <summary style="cursor:pointer; font-size:11.5px; font-weight:700; color:var(--accent); user-select:none;">
                 📝 ${App.esc(this._tr(`Показать сгенерированные данные этого шага (${st.output_summary})`))}
               </summary>
               <pre class="sql-box" style="margin-top:6px; max-height:170px; overflow:auto; font-size:11.5px;">${coloredStepIns}</pre>
             </details>`
          : "";

        const querySql = (st.query_sql || "").trim();
        const coloredQuerySql =
          querySql && window.EditorTab && EditorTab.colorizeSql
            ? EditorTab.colorizeSql(querySql)
            : App.esc(querySql);

        const bodyColumnsHtml = querySql
          ? `<div style="display:grid; grid-template-columns: 1.15fr 0.85fr; gap:12px; align-items:start;">
               <div style="display:flex; flex-direction:column; gap:2px; min-width:0;">
                 ${eventsHtml}
                 ${stepSqlDetailsHtml}
               </div>
               <div style="border-left:1px solid var(--border); padding-left:10px; min-width:0;">
                 <div class="muted-note" style="font-size:11px; font-weight:700; margin-bottom:4px;">
                   📄 ${App.esc(this._tr("SQL-код этого шага:"))}
                 </div>
                 <pre class="sql-box" style="margin:0; max-height:220px; overflow:auto; font-size:11.5px;">${coloredQuerySql}</pre>
               </div>
             </div>`
          : `<div style="display:flex; flex-direction:column; gap:2px;">
               ${eventsHtml}
               ${stepSqlDetailsHtml}
             </div>`;

        return `
          <div style="flex-shrink:0; ${borderStyle} border-radius:8px; background:var(--bg-panel); padding:10px 12px;">
            <div class="card-head-row" style="border-bottom:1px solid var(--border); padding-bottom:6px; margin-bottom:8px; flex-wrap:wrap; gap:8px;">
              <div style="display:flex; align-items:center; gap:8px;">
                <span class="badge-pill" style="font-weight:800;">${App.esc(this._tr(`Шаг #${st.step_num}`))}</span>
                ${kindBadge}
                <strong style="font-family:Consolas,monospace; font-size:13px;">${App.esc(this._tr(st.node_name))}</strong>
                ${hasWarn ? `<span class="badge-pill" style="color:var(--yellow); border-color:var(--yellow); background:var(--yellow-bg);">⚠️ ${App.esc(this._tr("Необратимая операция"))}</span>` : ""}
              </div>
              <span class="muted-note" style="font-size:11.5px;">
                ${App.esc(this._tr(`Входных целевых строк: ${st.input_rows_count} ➔ Передано вниз: ${st.output_summary}`))}
              </span>
            </div>
            ${bodyColumnsHtml}
          </div>
        `;
      })
      .join("");
  },

  _buildProposalsCardsHtml(proposals, withCheckboxes = true) {
    if (!proposals || !proposals.length) {
      return `<div class="muted-note" style="padding:16px; text-align:center;">${App.esc(this._tr("Нет таблиц-источников для заполнения."))}</div>`;
    }
    return proposals
      .map((p) => {
        const cols = p.columns || [];
        const allRows = p.proposed_rows || [];
        const isCompSrc = Boolean(p.is_computed);
        const tblBadge = isCompSrc
          ? `<span class="badge-pill" style="color:var(--purple);border-color:var(--purple);">🟪 ${App.esc(this._tr("Промежуточный CTAS"))}</span>`
          : `<span class="badge-pill" style="color:var(--green);border-color:var(--green);">🟩 ${App.esc(this._tr("Входная таблица (Staging)"))}</span>`;

        const hdrHtml =
          `<th style="width:32px;">#</th><th style="width:140px;">${App.esc(this._tr("Статус строки"))}</th>` +
          cols.map((c) => `<th>${App.esc(c.name)} <span class="muted-note">(${App.esc(c.type)})</span></th>`).join("");

        const bodyHtml = allRows
          .map((r, idx) => {
            const isNew = Boolean(r._is_new);
            const trStyle = isNew ? "background:var(--green-bg);" : "opacity:0.78;";
            const statusBadge = isNew
              ? `<span class="badge-pill" style="background:var(--green-bg); color:var(--green); border-color:var(--green); font-weight:800;">✨ ${App.esc(this._tr("Новая (синтез)"))}</span>`
              : `<span class="badge-pill">🔒 ${App.esc(this._tr("Было в таблице"))}</span>`;
            const tds = cols
              .map((c) => {
                const v = r[c.name];
                const disp =
                  v === null || v === undefined || String(v) === ""
                    ? `<i class="muted-note">NULL</i>`
                    : App.esc(String(v));
                return `<td style="font-family:Consolas,monospace; font-size:12px;">${disp}</td>`;
              })
              .join("");
            return `<tr style="${trStyle}">
              <td style="text-align:center; color:var(--text-muted);">${idx + 1}</td>
              <td>${statusBadge}</td>
              ${tds}
            </tr>`;
          })
          .join("");

        const chkHtml = withCheckboxes
          ? `<input type="checkbox" class="rev-prop-chk" data-tbl="${App.esc(p.table_name)}" checked style="cursor:pointer;" />`
          : "";

        return `
          <div style="flex-shrink:0; border:1.5px solid var(--border); border-radius:8px; background:var(--bg-panel); overflow:hidden;">
            <div class="card-head-row" style="padding:8px 12px; background:var(--bg-subtle); border-bottom:1px solid var(--border); flex-wrap:wrap; gap:8px;">
              <label style="display:inline-flex; align-items:center; gap:8px; font-weight:800; font-size:13px; ${withCheckboxes ? "cursor:pointer;" : ""}">
                ${chkHtml}
                <span>${App.esc(this._tr("Таблица"))} <code>${App.esc(p.table_name)}</code></span>
                ${tblBadge}
              </label>
              <span class="muted-note" style="font-size:12px;">
                ${App.esc(this._tr(`Было строк: ${p.existing_rows_count} • Будет добавлено: +${p.new_rows_count} (итого: ${allRows.length})`))}
              </span>
            </div>
            <div style="max-height:240px; overflow:auto;">
              <table class="grid" style="margin:0; min-width:100%;">
                <thead><tr>${hdrHtml}</tr></thead>
                <tbody>${bodyHtml}</tbody>
              </table>
            </div>
          </div>
        `;
      })
      .join("");
  },

  _renderReverseReviewModalBody() {
    const modal = document.getElementById("mock-reverse-review-backdrop");
    const res = this.lastReversePreview;
    if (!modal || !res) return;

    const proposals = res.proposals || [];
    const shared = res.skipped_shared_sources || [];
    const ver = res.verification || {};
    const warnings = res.warnings || [];
    const reasoningSteps = res.reasoning_steps || [];
    const warnStepsCnt = reasoningSteps.filter((s) => (s.events || []).some((e) => e.type === "warn")).length;

    const nonRevColsObj = ver.non_reversible_cols || {};
    const nonRevColNames = Object.keys(nonRevColsObj);
    const nonRevNote = nonRevColNames.length
      ? ` (поля с необратимыми функциями [${nonRevColNames.join(", ")}] вычислены автоматически песочницей DuckDB)`
      : "";

    const verBannerHtml =
      ver.total_new_rows > 0
        ? ver.ok
          ? `<div style="flex-shrink:0; padding:8px 12px; border-radius:6px; border:1.5px solid var(--green); background:var(--green-bg); color:var(--green); font-size:12.5px; font-weight:700;">
               ${App.esc(this._tr(`✅ 🦆 Самопроверка запроса в DuckDB: ${ver.matched_rows} из ${ver.total_new_rows} целевых строк в «${res.target_table}» формируются автоматически!${nonRevNote}`))}
             </div>`
          : `<div style="flex-shrink:0; padding:8px 12px; border-radius:6px; border:1.5px solid var(--yellow); background:var(--yellow-bg); color:var(--yellow); font-size:12px; font-weight:700;">
               ${App.esc(this._tr(`⚠️ 🦆 Самопроверка в DuckDB: автоматически совпало ${ver.matched_rows || 0} из ${ver.total_new_rows} строк.${nonRevNote}`))}${ver.error ? " (" + App.esc(ver.error) + ")" : ""}
             </div>`
        : "";

    const warningsHtml = warnings.length
      ? `<div style="flex-shrink:0; padding:8px 12px; border-radius:6px; border:1.5px solid var(--yellow); background:var(--yellow-bg); color:var(--yellow); font-size:12px;">
           ⚠️ <b>${App.esc(this._tr("Обнаружены необратимые операции в запросе:"))}</b> ${warnings.map((w) => `<code>${App.esc(this._tr(w))}</code>`).join(", ")}.
           <div style="margin-top:3px; font-weight:400;">
             ${App.esc(this._tr("Откройте вкладку «🧠 Раздумья синтезатора», чтобы увидеть, на каком именно шаге и в какой колонке встретилась эта операция."))}
           </div>
         </div>`
      : "";

    const sharedBannerHtml = shared.length
      ? `<div style="flex-shrink:0; padding:8px 10px; border-radius:6px; border:1px solid var(--yellow); background:var(--yellow-bg); color:var(--yellow); font-size:12px;">
           ℹ️ <b>${App.esc(this._tr(`Общие таблицы (${shared.map((s) => s.table_name).join(", ")}):`))}</b> ${App.esc(this._tr("используются также в других расчётах. Существующие ключи переиспользованы без дублирования."))}
         </div>`
      : "";

    const requestedTargetHtml = this._buildRequestedTargetRowsHtml(
      res.target_table,
      res.target_columns,
      res.requested_target_rows,
      false,
      "__current__"
    );

    const targetSqlRaw = (res.target_query_sql || "").trim();
    const coloredTargetSql =
      targetSqlRaw && window.EditorTab && EditorTab.colorizeSql
        ? EditorTab.colorizeSql(targetSqlRaw)
        : App.esc(targetSqlRaw);

    const targetSqlCollapsibleHtml =
      this.reverseReviewTab === "proposals" && targetSqlRaw
        ? `<details style="flex-shrink:0; border:1px solid var(--border); border-radius:7px; padding:6px 10px; background:var(--bg-subtle);">
             <summary style="cursor:pointer; font-size:12px; font-weight:700; color:var(--accent); user-select:none;">
               📄 ${App.esc(this._tr("Показать SQL-код целевого запроса"))} <code>${App.esc(res.target_table)}</code>
             </summary>
             <pre class="sql-box" style="margin-top:6px; max-height:160px; overflow:auto; font-size:11.5px;">${coloredTargetSql}</pre>
           </details>`
        : "";

    const cardsHtml = this._buildProposalsCardsHtml(proposals, true);

    const tabSwitchBarHtml = `
      <div class="card-head-row" style="flex-shrink:0; border-bottom:1px solid var(--border); padding-bottom:6px;">
        <div class="seg-group">
          <button type="button" class="seg-btn ${this.reverseReviewTab === "proposals" ? "active" : ""}"
                  onclick="MockGenModal.setReverseReviewTab('proposals')">
            📊 ${App.esc(this._tr(`Предложенные таблицы (${proposals.length})`))}
          </button>
          <button type="button" class="seg-btn ${this.reverseReviewTab === "reasoning" ? "active" : ""}"
                  onclick="MockGenModal.setReverseReviewTab('reasoning')">
            🧠 ${App.esc(this._tr(`Раздумья синтезатора (${reasoningSteps.length} шаг.)`))}${warnStepsCnt > 0 ? ` ⚠️` : ""}
          </button>
        </div>
        ${
          this.reverseReviewTab === "proposals"
            ? `<div style="display:flex; gap:8px;">
                 <button onclick="MockGenModal.toggleAllReverseProposals(true)" style="font-size:11.5px; padding:3px 9px;">☑️ ${App.esc(this._tr("Выбрать все"))}</button>
                 <button onclick="MockGenModal.toggleAllReverseProposals(false)" style="font-size:11.5px; padding:3px 9px;">⬜ ${App.esc(this._tr("Снять все"))}</button>
               </div>`
            : `<span class="muted-note" style="font-size:11.5px;">${App.esc(this._tr("Слева — логика синтеза и INSERT, справа — SQL-код шага"))}</span>`
        }
      </div>
    `;

    const activePaneHtml =
      this.reverseReviewTab === "reasoning"
        ? this._buildReasoningStepsHtml(reasoningSteps)
        : cardsHtml;

    modal.innerHTML = `
      <div class="modal-card" style="width:1160px; max-width:96vw; height:88vh; max-height:92vh; display:flex; flex-direction:column; padding:16px; gap:10px;">
        <div class="card-head-row" style="flex-shrink:0; border-bottom:1px solid var(--border); padding-bottom:8px;">
          <div>
            <strong style="font-size:15px;">${App.esc(this._tr("⏪ Ревью: подбор данных в таблицы-источники для"))} <code>${App.esc(res.target_table)}</code></strong>
            <div class="muted-note" style="margin-top:2px;">
              ${App.esc(this._tr(`Новых целевых строк: ${res.target_rows_count} • Отметьте галочками таблицы, в которые нужно добавить сгенерированные строки:`))}
            </div>
          </div>
          <div style="display:flex; align-items:center; gap:8px;">
            <button type="button"
                    onclick="MockGenModal.saveCurrentReversePreviewToReports(false)"
                    style="font-size:11.5px; padding:4px 10px; border-color:var(--accent); color:var(--accent); font-weight:700;"
                    title="Сохранить этот разбор в журнал «🧠 Отчёты синтеза» (даже без применения строк)">
              📌 ${App.esc(this._tr("Сохранить в отчёты"))}
            </button>
            <button class="btn-icon" onclick="MockGenModal.closeReverseReviewModal()">✖</button>
          </div>
        </div>

        ${verBannerHtml}
        ${warningsHtml}
        ${sharedBannerHtml}
        ${tabSwitchBarHtml}
        ${requestedTargetHtml}
        ${targetSqlCollapsibleHtml}

        <div style="flex:1; min-height:0; overflow-y:auto; display:flex; flex-direction:column; gap:12px; padding-right:6px;">
          ${activePaneHtml}
        </div>

        <div style="flex-shrink:0; display:flex; justify-content:flex-end; gap:8px; border-top:1px solid var(--border); padding-top:10px; flex-wrap:wrap;">
          <button onclick="MockGenModal.closeReverseReviewModal()">${App.esc(this._tr("Отмена"))}</button>
          <button class="btn-primary"
                  onclick="MockGenModal.applyReversePreview(false)"
                  ${proposals.length ? "" : "disabled"}>
            ${App.esc(this._tr("✅ Применить в выбранные таблицы (продолжить редактирование)"))}
          </button>
          <button class="btn-primary"
                  style="background:var(--green); border-color:var(--green); font-weight:800;"
                  onclick="MockGenModal.applyReversePreview(true)"
                  ${proposals.length ? "" : "disabled"}>
            ${App.esc(this._tr("💾 Применить и сразу сохранить ВСЁ в скрипт"))}
          </button>
        </div>
      </div>
    `;

    if (window.I18n) I18n.applyToPage();
  },

  toggleAllReverseProposals(checked) {
    document.querySelectorAll(".rev-prop-chk").forEach((chk) => {
      chk.checked = Boolean(checked);
    });
  },

  closeReverseReviewModal() {
    const modal = document.getElementById("mock-reverse-review-backdrop");
    if (modal) modal.style.display = "none";
  },

  saveCurrentReversePreviewToReports(autoSaved = false) {
    const res = this.lastReversePreview;
    if (!res) return null;

    if (!Array.isArray(App.synthReports)) {
      App.synthReports = [];
    }

    const now = new Date();
    const pad = (n) => String(n).padStart(2, "0");
    const tsLabel = `${pad(now.getDate())}.${pad(now.getMonth() + 1)} ${pad(now.getHours())}:${pad(now.getMinutes())}:${pad(now.getSeconds())}`;

    if (res._savedReportId) {
      const existing = App.synthReports.find((r) => r.id === res._savedReportId);
      if (existing) {
        if (!autoSaved) {
          App.showToast("📌 Этот отчёт синтеза уже сохранён в журнале!");
        }
        return existing.id;
      }
    }

    const reportId = "synth_" + Date.now() + "_" + Math.floor(Math.random() * 1000);
    res._savedReportId = reportId;

    const reportEntry = {
      id: reportId,
      created_at: tsLabel,
      target_table: res.target_table || "result_query",
      target_rows_count: res.target_rows_count || 0,
      target_columns: res.target_columns || [],
      requested_target_rows: res.requested_target_rows || [],
      target_query_sql: res.target_query_sql || "",
      verification: res.verification || {},
      warnings: res.warnings || [],
      skipped_shared_sources: res.skipped_shared_sources || [],
      reasoning_steps: res.reasoning_steps || [],
      proposals: res.proposals || [],
    };

    App.synthReports.unshift(reportEntry);
    if (App.synthReports.length > 15) {
      App.synthReports = App.synthReports.slice(0, 15);
    }

    this.activeSynthReportId = reportId;
    if (App.saveSynthReportsToStorage) {
      App.saveSynthReportsToStorage();
    }
    if (!autoSaved) {
      App.showToast(`📌 Отчёт синтеза для «${reportEntry.target_table}» сохранён в проект!`);
    }
    return reportId;
  },

  async applyReversePreview(andSaveToScript = false) {
    if (!this.lastReversePreview) return;
    if (this.reverseReviewTab !== "proposals") {
      this.reverseReviewTab = "proposals";
      this._renderReverseReviewModalBody();
    }

    const selectedTbls = new Set();
    document.querySelectorAll(".rev-prop-chk").forEach((chk) => {
      if (chk.checked) {
        selectedTbls.add((chk.getAttribute("data-tbl") || "").toLowerCase());
      }
    });

    if (!selectedTbls.size) {
      return App.showToast("⚠️ Отметьте галочкой хотя бы одну таблицу-источник.");
    }

    this.saveCurrentReversePreviewToReports(true);

    const proposals = this.lastReversePreview.proposals || [];
    let updatedCount = 0;

    for (const p of proposals) {
      const tLow = p.table_name.toLowerCase();
      if (!selectedTbls.has(tLow)) continue;
      const targetObj = this.workingTables.find((w) => w.table_name.toLowerCase() === tLow);
      if (targetObj) {
        targetObj.rows = (p.proposed_rows || []).map((r) => {
          const copy = { ...r };
          delete copy._is_new;
          if (targetObj.is_computed && copy._readonly === undefined) {
            copy._readonly = false;
          }
          return copy;
        });
        targetObj._is_dirty = true;
        updatedCount++;
      }
    }

    this.closeReverseReviewModal();
    this.render();

    if (andSaveToScript) {
      await this.saveAllTablesToScript();
    } else {
      App.showToast(`✅ Сгенерированные строки добавлены в таблицы-источники (${updatedCount} шт., отчёт сохранён)!`);
    }
  },

  openSynthReportsModal(reportId = null) {
    const reports = (App && Array.isArray(App.synthReports)) ? App.synthReports : [];
    if (reportId) {
      this.activeSynthReportId = reportId;
    } else if (!this.activeSynthReportId || !reports.some((r) => r.id === this.activeSynthReportId)) {
      this.activeSynthReportId = reports.length ? reports[0].id : null;
    }

    let modal = document.getElementById("synth-reports-modal-backdrop");
    if (!modal) {
      modal = document.createElement("div");
      modal.id = "synth-reports-modal-backdrop";
      modal.className = "modal-backdrop";
      modal.style.zIndex = "10060";
      modal.addEventListener("click", (e) => {
        if (e.target === modal) this.closeSynthReportsModal();
      });
      document.body.appendChild(modal);
    }

    this._renderSynthReportsModalBody();
    modal.style.display = "flex";
  },

  closeSynthReportsModal() {
    const modal = document.getElementById("synth-reports-modal-backdrop");
    if (modal) modal.style.display = "none";
  },

  selectSynthReport(reportId) {
    this.activeSynthReportId = reportId;
    this._renderSynthReportsModalBody();
  },

  setSynthReportViewTab(tabName) {
    this.synthReportViewTab = tabName === "proposals" ? "proposals" : "reasoning";
    this._renderSynthReportsModalBody();
  },

  deleteSynthReport(reportId, ev) {
    if (ev && ev.stopPropagation) ev.stopPropagation();
    if (!Array.isArray(App.synthReports)) return;
    App.synthReports = App.synthReports.filter((r) => r.id !== reportId);
    if (this.activeSynthReportId === reportId) {
      this.activeSynthReportId = App.synthReports.length ? App.synthReports[0].id : null;
    }
    if (App.saveSynthReportsToStorage) App.saveSynthReportsToStorage();
    this._renderSynthReportsModalBody();
  },

  clearAllSynthReports() {
    if (!Array.isArray(App.synthReports) || !App.synthReports.length) return;
    if (!confirm("Очистить все сохранённые отчёты синтеза данных в текущем проекте?")) return;
    App.synthReports = [];
    this.activeSynthReportId = null;
    if (App.saveSynthReportsToStorage) App.saveSynthReportsToStorage();
    this._renderSynthReportsModalBody();
  },

  async copySynthReportInserts(reportId) {
    const reports = (App && Array.isArray(App.synthReports)) ? App.synthReports : [];
    const rep = reports.find((r) => r.id === reportId);
    if (!rep || !rep.proposals) return;

    const chunks = [];
    for (const p of rep.proposals) {
      if (p.is_computed) continue;
      const cols = (p.columns || []).map((c) => c.name);
      const rows = p.proposed_rows || [];
      if (cols.length && rows.length && window.InspectorTab && InspectorTab._buildInsertSqlForNode) {
        const sql = InspectorTab._buildInsertSqlForNode(p.table_name, cols, rows);
        if (sql) chunks.push(sql);
      }
    }

    if (!chunks.length) {
      return App.showToast("⚠️ В этом отчёте нет сгенерированных INSERT для входных таблиц.");
    }
    const fullSql = chunks.join("\n\n");
    try {
      await navigator.clipboard.writeText(fullSql);
    } catch (e) {
      const ta = document.createElement("textarea");
      ta.value = fullSql;
      document.body.appendChild(ta);
      ta.select();
      document.execCommand("copy");
      document.body.removeChild(ta);
    }
    App.showToast("📋 Код INSERT всех таблиц отчёта скопирован в буфер обмена!");
  },

  _renderSynthReportsModalBody() {
    const modal = document.getElementById("synth-reports-modal-backdrop");
    if (!modal) return;

    const reports = (App && Array.isArray(App.synthReports)) ? App.synthReports : [];
    const activeRep = reports.find((r) => r.id === this.activeSynthReportId) || reports[0] || null;
    if (activeRep && this.activeSynthReportId !== activeRep.id) {
      this.activeSynthReportId = activeRep.id;
    }

    if (!reports.length) {
      modal.innerHTML = `
        <div class="modal-card" style="width:760px; max-width:94vw; padding:18px; display:flex; flex-direction:column; gap:12px;">
          <div class="card-head-row" style="border-bottom:1px solid var(--border); padding-bottom:8px;">
            <strong style="font-size:15px;">🧠 ${App.esc(this._tr("Отчёты обратного синтеза данных"))}</strong>
            <button class="btn-icon" onclick="MockGenModal.closeSynthReportsModal()">✖</button>
          </div>
          <div class="muted-note" style="padding:28px 16px; text-align:center; font-size:13px;">
            ${App.esc(this._tr("В этом проекте пока нет сохранённых отчётов синтеза данных."))}<br/>
            <span style="font-size:12px;">
              ${App.esc(this._tr("Откройте «🎲 Данные (CREATE / INSERT)», выберите вычисляемую таблицу (🟪 CTAS), задайте желаемые строки и нажмите «⏪ Подобрать данные в таблицы-источники» — каждый применённый разбор автоматически сохранится сюда и в папку saved/."))}
            </span>
          </div>
          <div style="display:flex; justify-content:flex-end;">
            <button onclick="MockGenModal.closeSynthReportsModal()">${App.esc(this._tr("Закрыть"))}</button>
          </div>
        </div>
      `;
      if (window.I18n) I18n.applyToPage();
      return;
    }

    const sidebarListHtml = reports
      .map((r, idx) => {
        const isAct = activeRep && r.id === activeRep.id;
        const ver = r.verification || {};
        const isOk = Boolean(ver.ok);
        const verPill = ver.total_new_rows
          ? `<span class="badge-pill" style="${
              isOk
                ? "color:var(--green);border-color:var(--green);background:var(--green-bg);"
                : "color:var(--yellow);border-color:var(--yellow);background:var(--yellow-bg);"
            } font-weight:800;">${isOk ? "✅" : "⚠️"} ${ver.matched_rows || 0}/${ver.total_new_rows}</span>`
          : "";

        return `
          <div class="outline-item ${isAct ? "active" : ""}"
               style="padding:8px 10px; border-left:3px solid ${isOk ? "var(--green)" : "var(--purple)"};"
               onclick="MockGenModal.selectSynthReport('${App.esc(r.id)}')">
            <div class="card-head-row" style="gap:4px;">
              <strong style="font-size:12.5px; overflow:hidden; text-overflow:ellipsis; white-space:nowrap;">
                #${reports.length - idx} • <code>${App.esc(r.target_table)}</code>
              </strong>
              <div style="display:flex; align-items:center; gap:4px;">
                ${verPill}
                <button class="btn-icon"
                        onclick="MockGenModal.deleteSynthReport('${App.esc(r.id)}', event)"
                        title="Удалить этот отчёт">🗑️</button>
              </div>
            </div>
            <div class="muted-note" style="font-size:11px; margin-top:3px;">
              🕒 ${App.esc(r.created_at || "")} • 🎯 ${(r.requested_target_rows || []).length || r.target_rows_count || 0} стр. • ${(r.reasoning_steps || []).length} шаг.
            </div>
          </div>
        `;
      })
      .join("");

    const ver = (activeRep && activeRep.verification) || {};
    const reasoningSteps = (activeRep && activeRep.reasoning_steps) || [];
    const proposals = (activeRep && activeRep.proposals) || [];
    const warnStepsCnt = reasoningSteps.filter((s) => (s.events || []).some((e) => e.type === "warn")).length;

    const verBannerHtml =
      ver.total_new_rows > 0
        ? ver.ok
          ? `<div style="flex-shrink:0; padding:7px 12px; border-radius:6px; border:1.5px solid var(--green); background:var(--green-bg); color:var(--green); font-size:12px; font-weight:700;">
               ${App.esc(this._tr(`✅ 🦆 Самопроверка запроса в DuckDB: ${ver.matched_rows} из ${ver.total_new_rows} целевых строк в «${activeRep.target_table}» формируются автоматически!`))}
             </div>`
          : `<div style="flex-shrink:0; padding:7px 12px; border-radius:6px; border:1.5px solid var(--yellow); background:var(--yellow-bg); color:var(--yellow); font-size:12px; font-weight:700;">
               ${App.esc(this._tr(`⚠️ 🦆 Самопроверка в DuckDB: автоматически совпало ${ver.matched_rows || 0} из ${ver.total_new_rows} строк.`))}${ver.error ? " (" + App.esc(ver.error) + ")" : ""}
             </div>`
        : "";

    const requestedTargetHtml = this._buildRequestedTargetRowsHtml(
      activeRep.target_table,
      activeRep.target_columns,
      activeRep.requested_target_rows,
      true,
      activeRep.id
    );

    const repTargetSql = (activeRep.target_query_sql || "").trim();
    const coloredRepTargetSql =
      repTargetSql && window.EditorTab && EditorTab.colorizeSql
        ? EditorTab.colorizeSql(repTargetSql)
        : App.esc(repTargetSql);

    const repTargetSqlHtml = repTargetSql
      ? `<details style="flex-shrink:0; border:1px solid var(--border); border-radius:7px; padding:6px 10px; background:var(--bg-subtle);">
           <summary style="cursor:pointer; font-size:12px; font-weight:700; color:var(--accent); user-select:none;">
             📄 ${App.esc(this._tr("Показать SQL-код целевого запроса"))} <code>${App.esc(activeRep.target_table)}</code>
           </summary>
           <pre class="sql-box" style="margin-top:6px; max-height:150px; overflow:auto; font-size:11.5px;">${coloredRepTargetSql}</pre>
         </details>`
      : "";

    const paneHtml =
      this.synthReportViewTab === "proposals"
        ? this._buildProposalsCardsHtml(proposals, false)
        : this._buildReasoningStepsHtml(reasoningSteps);

    modal.innerHTML = `
      <div class="modal-card" style="width:1220px; max-width:96vw; height:88vh; max-height:92vh; display:flex; flex-direction:column; padding:16px; gap:10px;">
        <div class="card-head-row" style="flex-shrink:0; border-bottom:1px solid var(--border); padding-bottom:8px;">
          <div style="display:flex; align-items:center; gap:10px; flex-wrap:wrap;">
            <strong style="font-size:15px;">🧠 ${App.esc(this._tr("Журнал отчётов обратного синтеза данных"))}</strong>
            <span class="badge-pill">${reports.length}</span>
            <span class="muted-note" style="font-size:11.5px;">
              ${App.esc(this._tr("(автоматически сохраняется в папку saved/ текущего проекта)"))}
            </span>
          </div>
          <div style="display:flex; align-items:center; gap:8px;">
            <button class="btn-danger" style="padding:3px 9px; font-size:11.5px;"
                    onclick="MockGenModal.clearAllSynthReports()">
              🗑️ ${App.esc(this._tr("Очистить список"))}
            </button>
            <button class="btn-icon" onclick="MockGenModal.closeSynthReportsModal()">✖</button>
          </div>
        </div>

        <div style="display:grid; grid-template-columns:265px 1fr; gap:14px; flex:1; min-height:0; overflow:hidden;">
          <div class="outline-list" style="border-right:1px solid var(--border); padding-right:10px;">
            ${sidebarListHtml}
          </div>

          <div style="display:flex; flex-direction:column; gap:8px; min-height:0; overflow:hidden;">
            ${verBannerHtml}
            ${requestedTargetHtml}
            ${repTargetSqlHtml}

            <div class="card-head-row" style="flex-shrink:0; border-bottom:1px solid var(--border); padding-bottom:6px; flex-wrap:wrap; gap:8px;">
              <div class="seg-group">
                <button type="button" class="seg-btn ${this.synthReportViewTab === "reasoning" ? "active" : ""}"
                        onclick="MockGenModal.setSynthReportViewTab('reasoning')">
                  🧠 ${App.esc(this._tr(`Раздумья синтезатора (${reasoningSteps.length} шаг.)`))}${warnStepsCnt > 0 ? " ⚠️" : ""}
                </button>
                <button type="button" class="seg-btn ${this.synthReportViewTab === "proposals" ? "active" : ""}"
                        onclick="MockGenModal.setSynthReportViewTab('proposals')">
                  📊 ${App.esc(this._tr(`Предложенные таблицы (${proposals.length})`))}
                </button>
              </div>

              <button class="btn-primary" style="padding:4px 10px; font-size:11.5px;"
                      onclick="MockGenModal.copySynthReportInserts('${App.esc(activeRep.id)}')">
                📋 ${App.esc(this._tr("Скопировать все INSERT отчёта"))}
              </button>
            </div>

            <div style="flex:1; min-height:0; overflow-y:auto; display:flex; flex-direction:column; gap:12px; padding-right:6px;">
              ${paneHtml}
            </div>
          </div>
        </div>
      </div>
    `;

    if (window.I18n) I18n.applyToPage();
  },

  openOutlineDataModal(tableName, ev) {
    if (ev && ev.stopPropagation) ev.stopPropagation();
    const tLow = String(tableName || "").trim().toLowerCase();
    if (!tLow) return;

    this.outlinePreviewTable = tLow;
    this.outlinePreviewMode = "table";

    let modal = document.getElementById("outline-data-preview-backdrop");
    if (!modal) {
      modal = document.createElement("div");
      modal.id = "outline-data-preview-backdrop";
      modal.className = "modal-backdrop";
      modal.style.zIndex = "10040";
      modal.addEventListener("click", (e) => {
        if (e.target === modal) this.closeOutlineDataModal();
      });
      document.body.appendChild(modal);
    }

    this._renderOutlineDataModalBody();
    modal.style.display = "flex";
  },

  setOutlinePreviewMode(mode) {
    this.outlinePreviewMode = mode === "insert" ? "insert" : "table";
    this._renderOutlineDataModalBody();
  },

  closeOutlineDataModal() {
    const modal = document.getElementById("outline-data-preview-backdrop");
    if (modal) modal.style.display = "none";
  },

  async copyOutlineInsertSql() {
    if (!this._lastOutlineInsertSql) return;
    try {
      await navigator.clipboard.writeText(this._lastOutlineInsertSql);
      App.showToast("📋 Код INSERT скопирован в буфер обмена!");
    } catch (e) {
      const ta = document.createElement("textarea");
      ta.value = this._lastOutlineInsertSql;
      document.body.appendChild(ta);
      ta.select();
      document.execCommand("copy");
      document.body.removeChild(ta);
      App.showToast("📋 Код INSERT скопирован в буфер обмена!");
    }
  },

  _renderOutlineDataModalBody() {
    const modal = document.getElementById("outline-data-preview-backdrop");
    if (!modal) return;

    const tLow = this.outlinePreviewTable;
    const execMap = (App.state && App.state.execution) || {};
    const ex = execMap[tLow] || {};
    const rows = ex.rows || [];
    const totalCnt = ex.count !== undefined ? ex.count : rows.length;
    const cols = rows.length > 0 ? Object.keys(rows[0]) : [];

    if (window.InspectorTab && InspectorTab._buildInsertSqlForNode) {
      this._lastOutlineInsertSql = InspectorTab._buildInsertSqlForNode(tLow, cols, rows);
    } else {
      this._lastOutlineInsertSql = "";
    }

    let contentHtml = "";
    if (ex.error) {
      contentHtml = `<div style="padding:12px; border-radius:6px; background:var(--red-bg); color:var(--red); font-size:12.5px;">${App.esc(ex.error)}</div>`;
    } else if (!rows.length) {
      contentHtml = `<div class="muted-note" style="padding:24px; text-align:center;">${App.esc(this._tr("0 строк в таблице."))}</div>`;
    } else if (this.outlinePreviewMode === "insert") {
      const coloredIns =
        window.EditorTab && EditorTab.colorizeSql
          ? EditorTab.colorizeSql(this._lastOutlineInsertSql)
          : App.esc(this._lastOutlineInsertSql);
      contentHtml = `<pre class="sql-box" style="margin:0; flex:1; overflow:auto; font-size:12px;">${coloredIns}</pre>`;
    } else {
      const colTypesMap = ex.column_types || {};
      const ths = cols
        .map((c) => {
          const rawT = colTypesMap[c] || (App.getColumnType ? App.getColumnType(tLow, c) : "");
          const shortT = App.formatShortType ? App.formatShortType(rawT) : rawT;
          const typePill = shortT
            ? ` <span class="col-type-badge" title="${App.esc(rawT)}">${App.esc(shortT)}</span>`
            : "";
          return `<th>${App.esc(c)}${typePill}</th>`;
        })
        .join("");
      const trs = rows
        .map((r, rIdx) => {
          const tds = cols
            .map((c) => {
              const cellHtml =
                window.InspectorTab && InspectorTab._formatCellDisplayValue
                  ? InspectorTab._formatCellDisplayValue(r[c])
                  : r[c] === null || r[c] === undefined
                  ? "<i>NULL</i>"
                  : App.esc(String(r[c]));
              return `<td style="font-family:Consolas,monospace; font-size:12px;">${cellHtml}</td>`;
            })
            .join("");
          return `<tr><td style="width:32px; text-align:center; color:var(--text-muted);">${rIdx + 1}</td>${tds}</tr>`;
        })
        .join("");

      contentHtml = `
        <div style="flex:1; min-height:0; overflow:auto; border:1px solid var(--border); border-radius:8px;">
          <table class="grid" style="margin:0; min-width:100%;">
            <thead><tr><th style="width:32px;">#</th>${ths}</tr></thead>
            <tbody>${trs}</tbody>
          </table>
        </div>
      `;
    }

    modal.innerHTML = `
      <div class="modal-card" style="width:920px; max-width:94vw; max-height:84vh; display:flex; flex-direction:column; padding:16px; gap:10px;">
        <div class="card-head-row" style="border-bottom:1px solid var(--border); padding-bottom:8px;">
          <div style="display:flex; align-items:center; gap:10px; flex-wrap:wrap;">
            <strong style="font-size:15px;">🦆 ${App.esc(this._tr("Просмотр данных таблицы:"))} <code>${App.esc(tLow)}</code></strong>
            <span class="badge-pill" style="color:var(--green); border-color:var(--green); font-weight:800;">
              ${App.esc(this._tr(`Строк: ${totalCnt}`))}
            </span>
          </div>
          <button class="btn-icon" onclick="MockGenModal.closeOutlineDataModal()">✖</button>
        </div>

        <div class="card-head-row" style="flex-shrink:0;">
          <div class="seg-group">
            <button type="button" class="seg-btn ${this.outlinePreviewMode === "table" ? "active" : ""}"
                    onclick="MockGenModal.setOutlinePreviewMode('table')">
              📊 ${App.esc(this._tr("Данные"))}
            </button>
            <button type="button" class="seg-btn ${this.outlinePreviewMode === "insert" ? "active" : ""}"
                    onclick="MockGenModal.setOutlinePreviewMode('insert')">
              📝 INSERT
            </button>
          </div>
          ${
            this.outlinePreviewMode === "insert" && rows.length > 0
              ? `<button class="btn-primary" onclick="MockGenModal.copyOutlineInsertSql()" style="padding:4px 10px; font-size:12px;">📋 ${App.esc(this._tr("Скопировать INSERT"))}</button>`
              : `<span class="muted-note" style="font-size:11.5px;">${App.esc(this._tr("Быстрый просмотр из Вкладки 1 без перехода на Граф"))}</span>`
          }
        </div>

        ${contentHtml}
      </div>
    `;

    if (window.I18n) I18n.applyToPage();
  },
});