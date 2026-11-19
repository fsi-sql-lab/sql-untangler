// Файл: static/js/tabs/mock_paste_parser.js
// Умный парсер вставки данных из буфера обмена для конструктора таблиц (MockGenModal):
// - Разбор SQL-конструкций INSERT INTO tbl (cols) VALUES (...), VALUES (...) и кортежей (...).
// - Автоматическое распознавание CSV / TSV / Markdown-таблиц и определение первой строки-шапки без чекбокса.
// - Бережное сопоставление колонок шапки со схемой таблицы без затирания существующих имён колонок.

Object.assign(window.MockGenModal, {
  _inferColTypeFromValues(colName, valuesList) {
    const cleanVals = valuesList.filter((v) => v !== "" && v !== null && v !== undefined);
    const cLow = colName.toLowerCase();
    if (!cleanVals.length) {
      if (cLow === "id" || cLow.endsWith("_id")) return "INTEGER";
      if (cLow.endsWith("_at") || cLow.endsWith("_ts")) return "TIMESTAMP";
      if (cLow.endsWith("_dt") || cLow.endsWith("_date")) return "DATE";
      return "VARCHAR(100)";
    }
    if (cleanVals.every((v) => /^(true|false)$/i.test(v))) return "BOOLEAN";
    if (cleanVals.every((v) => /^\d{4}-\d{2}-\d{2}\s+\d{2}:\d{2}/.test(v))) return "TIMESTAMP";
    if (cleanVals.every((v) => /^\d{4}-\d{2}-\d{2}$/.test(v))) return "DATE";
    if (cleanVals.every((v) => /^-?\d+$/.test(v))) return "INTEGER";
    if (cleanVals.every((v) => /^-?\d+([.,]\d+)?$/.test(v))) return "DECIMAL(12, 2)";
    const maxLen = Math.max(...cleanVals.map((v) => String(v).length), 10);
    return maxLen > 100 ? "VARCHAR(1000)" : "VARCHAR(100)";
  },

  _parseSqlValueToken(rawTok) {
    let s = (rawTok || "").trim();
    if (!s) return "";

    const prefMatch = s.match(/^(?:DATE|TIMESTAMP|TIMESTAMPTZ|TIME)\s+('.*')$/is);
    if (prefMatch) {
      s = prefMatch[1];
    }

    const castMatch = s.match(/^(.*)::[a-zA-Z0-9_[\]()]+$/s);
    if (castMatch && castMatch[1].trim().length > 0) {
      s = castMatch[1].trim();
    }

    if (/^(null|\[null\]|<null>|\(null\)|\\n)$/i.test(s)) {
      return "";
    }

    if (s.length >= 2 && s.startsWith("'") && s.endsWith("'")) {
      return s.slice(1, -1).replace(/''/g, "'");
    }

    return s;
  },

  _extractSqlTuplesFromValuesBody(valuesBody) {
    const tuples = [];
    let idx = 0;
    const len = valuesBody.length;

    while (idx < len) {
      while (idx < len && valuesBody[idx] !== "(") {
        if (valuesBody[idx] === "-" && valuesBody[idx + 1] === "-") {
          while (idx < len && valuesBody[idx] !== "\n") idx++;
        } else {
          idx++;
        }
      }
      if (idx >= len) break;

      idx++;
      const fields = [];
      let cur = "";
      let depth = 0;
      let inQuote = false;

      while (idx < len) {
        const ch = valuesBody[idx];
        if (inQuote) {
          cur += ch;
          if (ch === "'") {
            if (idx + 1 < len && valuesBody[idx + 1] === "'") {
              cur += "'";
              idx += 2;
              continue;
            }
            inQuote = false;
          }
          idx++;
          continue;
        }

        if (ch === "'") {
          inQuote = true;
          cur += ch;
          idx++;
          continue;
        }
        if (ch === "(" || ch === "[") {
          depth++;
          cur += ch;
          idx++;
          continue;
        }
        if (ch === "]") {
          depth = Math.max(0, depth - 1);
          cur += ch;
          idx++;
          continue;
        }
        if (ch === ")") {
          if (depth > 0) {
            depth--;
            cur += ch;
            idx++;
            continue;
          }
          fields.push(this._parseSqlValueToken(cur));
          idx++;
          break;
        }
        if (ch === "," && depth === 0) {
          fields.push(this._parseSqlValueToken(cur));
          cur = "";
          idx++;
          continue;
        }
        cur += ch;
        idx++;
      }

      if (fields.length > 0) {
        tuples.push(fields);
      }
    }
    return tuples;
  },

  _tryParseSqlInsertOrValues(rawText, curTable) {
    const cleaned = rawText
      .replace(/\/\*[\s\S]*?\*\//g, " ")
      .replace(/^\s*--.*$/gm, "")
      .trim();

    if (!/^(insert\s+into\b|values\b|\()/i.test(cleaned)) {
      return null;
    }

    const curTblLow = (curTable.table_name || "").trim().toLowerCase();
    const curTblShort = curTblLow.includes(".") ? curTblLow.split(".").pop() : curTblLow;
    const existingColNames = curTable.columns.map((c) => c.name.toLowerCase());

    const statements = [];
    const insertRegex = /insert\s+into\s+([^\s(;]+)\s*(?:\(([^)]+)\))?\s*values\s*([\s\S]*?)(?=;\s*insert\s+into\b|$)/gi;
    let match;
    let matchedAnyInsert = false;

    while ((match = insertRegex.exec(cleaned)) !== null) {
      matchedAnyInsert = true;
      const rawTargetTbl = (match[1] || "").replace(/["`[\]]/g, "").trim().toLowerCase();
      const rawTargetShort = rawTargetTbl.includes(".") ? rawTargetTbl.split(".").pop() : rawTargetTbl;

      if (rawTargetTbl !== curTblLow && rawTargetShort !== curTblShort) {
        return {
          error: `⛔ Ошибка вставки: в буфере указана таблица «${rawTargetTbl}», а сейчас открыта «${curTable.table_name}»!`,
        };
      }

      let colList = null;
      if (match[2] && match[2].trim()) {
        colList = match[2]
          .split(",")
          .map((c) => c.replace(/["`[\]]/g, "").trim().toLowerCase())
          .filter(Boolean);
        const unknownCols = colList.filter((c) => !existingColNames.includes(c));
        if (unknownCols.length > 0) {
          return {
            error: `⛔ В INSERT указаны неизвестные колонки (${unknownCols.join(", ")}), которых нет в таблице «${curTable.table_name}» (${existingColNames.join(", ")})!`,
          };
        }
      }

      const tuples = this._extractSqlTuplesFromValuesBody(match[3] || "");
      statements.push({ colList, tuples });
    }

    if (!matchedAnyInsert) {
      const bodyAfterValues = cleaned.replace(/^values\s*/i, "");
      const tuples = this._extractSqlTuplesFromValuesBody(bodyAfterValues);
      if (!tuples.length) {
        return { error: "⚠️ Не удалось распознать кортежи значений в конструкции VALUES (...)." };
      }
      statements.push({ colList: null, tuples });
    }

    const rowObjects = [];
    for (const st of statements) {
      for (const tup of st.tuples) {
        const rowObj = { _readonly: false };
        curTable.columns.forEach((c) => {
          rowObj[c.name] = "";
        });

        if (st.colList && st.colList.length > 0) {
          st.colList.forEach((colLow, colPos) => {
            const colDef = curTable.columns.find((c) => c.name.toLowerCase() === colLow);
            if (colDef && tup[colPos] !== undefined) {
              rowObj[colDef.name] = tup[colPos];
            }
          });
        } else {
          curTable.columns.forEach((c, colPos) => {
            rowObj[c.name] = tup[colPos] !== undefined ? tup[colPos] : "";
          });
        }
        rowObjects.push(rowObj);
      }
    }

    return { rows: rowObjects };
  },

  _normIdent(s) {
    return String(s || "")
      .toLowerCase()
      .replace(/[^a-zа-яё0-9]/gi, "");
  },

  _isDataLiteralCell(val) {
    const s = String(val ?? "").trim();
    if (!s) return false;
    if (/^-?\d+([.,]\d+)?$/.test(s)) return true;
    if (/^\d{4}-\d{2}-\d{2}/.test(s) || /^\d{2}[./-]\d{2}[./-]\d{4}/.test(s)) return true;
    if (/^(true|false|null|\[null\]|<null>|\(null\)|\\n|none)$/i.test(s)) return true;
    if ((s.startsWith("{") && s.endsWith("}")) || (s.startsWith("[") && s.endsWith("]"))) return true;
    return false;
  },

  _isValidHeaderToken(val) {
    const s = String(val ?? "").trim();
    if (!s || s.length > 64) return false;
    if (this._isDataLiteralCell(s)) return false;
    return /^[a-zA-Zа-яА-ЯёЁ_#][a-zA-Zа-яА-ЯёЁ0-9_\s.-]*$/.test(s);
  },

  _isLikelyCsvHeaderRow(firstRow, secondRow, curTable, hasMarkdownDivider) {
    if (!firstRow || !firstRow.length) return false;
    const nonEmptyFirst = firstRow.filter((c) => String(c ?? "").trim() !== "");
    if (!nonEmptyFirst.length) return false;

    if (nonEmptyFirst.some((c) => !this._isValidHeaderToken(c))) {
      return false;
    }

    if (hasMarkdownDivider) {
      return true;
    }

    const cols = (curTable && curTable.columns) || [];
    const existingNorms = new Set(cols.map((c) => this._normIdent(c.name)).filter(Boolean));

    let matchedColNames = 0;
    for (const cell of nonEmptyFirst) {
      const nCell = this._normIdent(cell);
      if (nCell && existingNorms.has(nCell)) {
        matchedColNames++;
      }
    }
    if (
      matchedColNames > 0 &&
      (matchedColNames >= Math.min(2, nonEmptyFirst.length) || matchedColNames === cols.length)
    ) {
      return true;
    }

    let strictTypeConflict = 0;
    for (let i = 0; i < Math.min(firstRow.length, cols.length); i++) {
      const cell = String(firstRow[i] ?? "").trim();
      if (!cell) continue;
      const tp = String(cols[i].type || "").toUpperCase();
      const isStrictNonTextCol =
        tp.includes("INT") ||
        tp.includes("DEC") ||
        tp.includes("NUM") ||
        tp.includes("FLOAT") ||
        tp.includes("DOUBLE") ||
        tp.includes("REAL") ||
        tp.includes("DATE") ||
        tp.includes("TIME") ||
        tp.includes("BOOL");
      if (isStrictNonTextCol && !this._isDataLiteralCell(cell)) {
        strictTypeConflict++;
      }
    }
    if (strictTypeConflict > 0) {
      return true;
    }

    if (secondRow && secondRow.length > 0) {
      const hasDataLiteralsInSecond = secondRow.some((c) => this._isDataLiteralCell(c));
      if (hasDataLiteralsInSecond) {
        return true;
      }
    }

    return false;
  },

  _mapHeaderToColumns(hdrCells, curTable, dataRowsCells) {
    const cols = curTable.columns || [];
    const isDefaultPlaceholderSchema =
      !curTable.is_computed &&
      !curTable.has_create_in_script &&
      (!curTable.used_columns || curTable.used_columns.length === 0) &&
      cols.length === 2 &&
      cols[0].name === "id" &&
      cols[1].name === "name";

    if (isDefaultPlaceholderSchema) {
      const newCols = hdrCells.map((h, colPos) => {
        const cleanName =
          String(h || "")
            .trim()
            .toLowerCase()
            .replace(/[^a-zа-яё0-9_]/gi, "_")
            .replace(/^_+|_+$/g, "") || `col_${colPos + 1}`;
        const colValues = dataRowsCells.map((r) => r[colPos] || "");
        const guessedType = this._inferColTypeFromValues(cleanName, colValues);
        return { name: cleanName, type: guessedType };
      });
      if (newCols.length > 0) {
        curTable.columns = newCols;
      }
      return curTable.columns.map((c, idx) => ({ colPos: idx, targetColName: c.name }));
    }

    const usedTargetCols = new Set();
    const mapping = [];

    hdrCells.forEach((h, colPos) => {
      const hLow = String(h || "").trim().toLowerCase();
      const hNorm = this._normIdent(hLow);
      let matched = cols.find(
        (c) => !usedTargetCols.has(c.name) && c.name.toLowerCase() === hLow
      );
      if (!matched && hNorm) {
        matched = cols.find(
          (c) => !usedTargetCols.has(c.name) && this._normIdent(c.name) === hNorm
        );
      }
      if (matched) {
        usedTargetCols.add(matched.name);
        mapping.push({ colPos, targetColName: matched.name });
      } else {
        mapping.push({ colPos, targetColName: null });
      }
    });

    mapping.forEach((m) => {
      if (!m.targetColName && m.colPos < cols.length) {
        const positionalCol = cols[m.colPos];
        if (positionalCol && !usedTargetCols.has(positionalCol.name)) {
          usedTargetCols.add(positionalCol.name);
          m.targetColName = positionalCol.name;
        }
      }
    });

    return mapping.filter((m) => Boolean(m.targetColName));
  },

  applyPastedCsv() {
    const raw = (document.getElementById("mock-paste-ta")?.value || "").trim();
    if (!raw) return;
    const cur = this.workingTables[this.activeTableIdx];

    const sqlParsed = this._tryParseSqlInsertOrValues(raw, cur);
    if (sqlParsed) {
      if (sqlParsed.error) {
        return App.showToast(sqlParsed.error);
      }
      if (sqlParsed.rows && sqlParsed.rows.length > 0) {
        cur.rows.push(...sqlParsed.rows);
        cur._is_dirty = true;
        this.render();
        return App.showToast(`📋 Из SQL-конструкции добавлено строк: ${sqlParsed.rows.length}!`);
      }
    }

    const rawNonEmptyLines = raw
      .split(/\r?\n/)
      .map((l) => l.trim())
      .filter((l) => l.length > 0);
    if (!rawNonEmptyLines.length) return;

    const isDividerLine = (ln) => /^[-+|:=\s]+$/.test(ln) && /[-=]/.test(ln);
    const hasMarkdownDividerAfterFirst =
      rawNonEmptyLines.length >= 2 && isDividerLine(rawNonEmptyLines[1]);

    const lines = rawNonEmptyLines.filter((l) => !isDividerLine(l));
    if (!lines.length) return;

    const sep = lines[0].includes("\t")
      ? "\t"
      : lines[0].includes(";")
      ? ";"
      : lines[0].includes("|")
      ? "|"
      : ",";

    const parseLine = (ln) => {
      let parts = ln.split(sep).map((s) => s.trim().replace(/^['"]|['"]$/g, ""));
      if (sep === "|" && parts.length > 2 && parts[0] === "" && parts[parts.length - 1] === "") {
        parts = parts.slice(1, -1);
      }
      return parts.map((cell) => {
        if (/^(null|\[null\]|<null>|\(null\)|\\n|none)$/i.test(cell)) return "";
        return cell;
      });
    };

    const allParsedRows = lines.map(parseLine);
    const firstRow = allParsedRows[0];
    const secondRow = allParsedRows.length > 1 ? allParsedRows[1] : null;

    const hasHdr = this._isLikelyCsvHeaderRow(
      firstRow,
      secondRow,
      cur,
      hasMarkdownDividerAfterFirst
    );

    const dataRowsCells = hasHdr ? allParsedRows.slice(1) : allParsedRows;
    if (!dataRowsCells.length) {
      return App.showToast("⚠️ В буфере обмена найдена только строка заголовков без строк данных.");
    }

    if (hasHdr) {
      const colMapping = this._mapHeaderToColumns(firstRow, cur, dataRowsCells);
      for (const cells of dataRowsCells) {
        const rowObj = { _readonly: false };
        cur.columns.forEach((c) => {
          rowObj[c.name] = "";
        });
        colMapping.forEach(({ colPos, targetColName }) => {
          if (cells[colPos] !== undefined) {
            rowObj[targetColName] = cells[colPos];
          }
        });
        cur.rows.push(rowObj);
      }
    } else {
      for (const cells of dataRowsCells) {
        const rowObj = { _readonly: false };
        cur.columns.forEach((c, cIdx) => {
          rowObj[c.name] = cells[cIdx] !== undefined ? cells[cIdx] : "";
        });
        cur.rows.push(rowObj);
      }
    }

    cur._is_dirty = true;
    this.render();
    const hdrNote = hasHdr ? " (шапка распознана автоматически)" : "";
    App.showToast(`📋 Добавлено новых строк из буфера: ${dataRowsCells.length}${hdrNote}!`);
  },
});