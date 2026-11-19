// Файл: static/js/multicursor.js
// Выделенный модуль мультикурсора для SQL-редактора (колесо мыши, Alt+Клик, Ctrl+Alt+↑/↓,
// классический Ctrl+←/→ по словам, Alt+←/→ по колонкам VALUES и автозаполнение 1..N).

window.MultiCursor = {
  cursors: [],

  initEvents(ta) {
    if (!ta) return;

    let draggingWheel = false;
    let startLine = 0;
    let startCol = 0;

    const coordsToLineCol = (clientX, clientY) => {
      const rect = ta.getBoundingClientRect();
      const relY = clientY - rect.top + ta.scrollTop - 12;
      const relX = clientX - rect.left + ta.scrollLeft - 50;
      const lines = ta.value.split("\n");
      const lineIdx = Math.max(0, Math.min(lines.length - 1, Math.floor(relY / 20)));
      const colIdx = Math.max(0, Math.round(relX / 7.8));
      return { lineIdx, colIdx };
    };

    ta.addEventListener("mousedown", (e) => {
      if (e.button === 1) {
        e.preventDefault();
        draggingWheel = true;
        const pos = coordsToLineCol(e.clientX, e.clientY);
        startLine = pos.lineIdx;
        startCol = pos.colIdx;
        this.cursors = [{ line: startLine, col: startCol, anchorCol: startCol }];
        this.updateBadge();
        EditorTab.updateHighlight();
        ta.focus();
      } else if (e.button === 0 && !e.altKey) {
        this.clear();
        EditorTab.hideFloatingDeleteBtn();
      } else if (e.button === 0 && e.altKey) {
        e.preventDefault();
        const pos = coordsToLineCol(e.clientX, e.clientY);
        if (!this.cursors.some((c) => c.line === pos.lineIdx)) {
          this.cursors.push({ line: pos.lineIdx, col: pos.colIdx, anchorCol: pos.colIdx });
          this.cursors.sort((a, b) => a.line - b.line);
        }
        this.updateBadge();
        EditorTab.updateHighlight();
        ta.focus();
      }
    });

    window.addEventListener("mousemove", (e) => {
      if (!draggingWheel) return;
      const pos = coordsToLineCol(e.clientX, e.clientY);
      const minL = Math.min(startLine, pos.lineIdx);
      const maxL = Math.max(startLine, pos.lineIdx);
      const list = [];
      for (let l = minL; l <= maxL; l++) {
        list.push({ line: l, col: pos.colIdx, anchorCol: startCol });
      }
      this.cursors = list;
      this.updateBadge();
      EditorTab.updateHighlight();
    });

    window.addEventListener("mouseup", (e) => {
      if (e.button === 1 && draggingWheel) {
        draggingWheel = false;
        if (this.cursors.length <= 1) this.clear();
      }
    });

    ta.addEventListener("paste", (e) => {
      if (this.cursors.length > 1) {
        e.preventDefault();
        const clip = e.clipboardData ? e.clipboardData : window.clipboardData;
        const pasted = clip ? clip.getData("text") : "";
        this.applyTextEdit("insert", pasted.replace(/\r?\n/g, " "));
      }
    });
  },

  isActive() {
    return this.cursors.length > 1;
  },

  clear() {
    if (!this.cursors.length) return;
    this.cursors = [];
    this.updateBadge();
    EditorTab.updateHighlight();
  },

  updateBadge() {
    const b = document.getElementById("multicursor-badge");
    const seqBtn = document.getElementById("multicursor-seq-btn");
    const isMulti = this.cursors.length > 1;
    if (b) {
      b.style.display = isMulti ? "inline-flex" : "none";
      if (isMulti) b.innerText = `⚡ Мультикурсор: ${this.cursors.length} стр.`;
    }
    if (seqBtn) {
      seqBtn.style.display = isMulti ? "inline-block" : "none";
    }
  },

  addVerticalCursor(ta, dirKey) {
    const lines = ta.value.split("\n");
    if (this.cursors.length === 0) {
      const before = ta.value.slice(0, ta.selectionStart).split("\n");
      const curL = before.length - 1;
      const curC = before[before.length - 1].length;
      this.cursors = [{ line: curL, col: curC, anchorCol: curC }];
    }
    const ref = dirKey === "ArrowDown" ? this.cursors[this.cursors.length - 1] : this.cursors[0];
    const nextL = dirKey === "ArrowDown" ? ref.line + 1 : ref.line - 1;
    if (nextL >= 0 && nextL < lines.length && !this.cursors.some((c) => c.line === nextL)) {
      this.cursors.push({ line: nextL, col: ref.col, anchorCol: ref.col });
      this.cursors.sort((a, b) => a.line - b.line);
      this.updateBadge();
      EditorTab.updateHighlight();
    }
  },

  fillSequence() {
    if (this.cursors.length <= 1) return;
    const ta = document.getElementById("inp-batch-sql");
    const lines = ta.value.split("\n");

    this.cursors.forEach((c, idx) => {
      if (c.line < 0 || c.line >= lines.length) return;
      let ln = lines[c.line];
      const numStr = String(idx + 1);
      const c1 = Math.min(ln.length, Math.min(c.col, c.anchorCol));
      const c2 = Math.min(ln.length, Math.max(c.col, c.anchorCol));
      if (c1 !== c2) {
        lines[c.line] = ln.slice(0, c1) + numStr + ln.slice(c2);
        c.col = c1 + numStr.length;
      } else {
        if (ln.length < c.col) ln = ln.padEnd(c.col, " ");
        lines[c.line] = ln.slice(0, c.col) + numStr + ln.slice(c.col);
        c.col += numStr.length;
      }
      c.anchorCol = c.col;
    });

    EditorTab.setCodeText(lines.join("\n"), true);
    EditorTab.syncWithBackend(false);
    ta.focus();
  },

  _stepWordClassic(lineStr, col, dir) {
    const len = lineStr.length;
    let p = Math.max(0, Math.min(len, col));
    const isWordChar = (ch) => /[A-Za-zА-Яа-я0-9_]/.test(ch);

    if (dir < 0) {
      while (p > 0 && /\s/.test(lineStr[p - 1])) p--;
      if (p > 0 && isWordChar(lineStr[p - 1])) {
        while (p > 0 && isWordChar(lineStr[p - 1])) p--;
      } else {
        while (p > 0 && !isWordChar(lineStr[p - 1]) && !/\s/.test(lineStr[p - 1])) p--;
      }
    } else {
      while (p < len && /\s/.test(lineStr[p])) p++;
      if (p < len && isWordChar(lineStr[p])) {
        while (p < len && isWordChar(lineStr[p])) p++;
      } else {
        while (p < len && !isWordChar(lineStr[p]) && !/\s/.test(lineStr[p])) p++;
      }
    }
    return p;
  },

  _stepValueColumnOnLine(lineStr, col, dir) {
    const len = lineStr.length;
    let p = Math.max(0, Math.min(len, col));
    const isWordChar = (ch) => /[A-Za-zА-Яа-я0-9_.-]/.test(ch);

    const tokens = [];
    let i = 0;
    while (i < len) {
      if (lineStr[i] === "'") {
        let s = i;
        i++;
        while (i < len) {
          if (lineStr[i] === "'") {
            if (i + 1 < len && lineStr[i + 1] === "'") {
              i += 2;
              continue;
            }
            i++;
            break;
          }
          i++;
        }
        tokens.push({ start: s, end: i });
      } else if (isWordChar(lineStr[i])) {
        let s = i;
        while (i < len && isWordChar(lineStr[i])) i++;
        tokens.push({ start: s, end: i });
      } else {
        i++;
      }
    }

    if (dir > 0) {
      for (const t of tokens) {
        if (t.start > p) return t.start;
        if (p >= t.start && p <= t.end) {
          const nextT = tokens.find((x) => x.start > t.start);
          return nextT ? nextT.start : t.end;
        }
      }
      return len;
    } else {
      for (let k = tokens.length - 1; k >= 0; k--) {
        const t = tokens[k];
        if (p > t.end) return t.start;
        if (p > t.start && p <= t.end) return t.start;
      }
      return 0;
    }
  },

  moveCursors(key, ctrlKey, altKey, shiftKey) {
    const ta = document.getElementById("inp-batch-sql");
    const lines = ta.value.split("\n");

    if (key === "ArrowUp") {
      if (this.cursors[0].line > 0) {
        for (const c of this.cursors) {
          c.line -= 1;
          c.col = Math.min(c.col, (lines[c.line] ? lines[c.line] : "").length);
          if (!shiftKey) c.anchorCol = c.col;
        }
      }
      EditorTab.updateHighlight();
      return;
    }
    if (key === "ArrowDown") {
      if (this.cursors[this.cursors.length - 1].line < lines.length - 1) {
        for (const c of this.cursors) {
          c.line += 1;
          c.col = Math.min(c.col, (lines[c.line] ? lines[c.line] : "").length);
          if (!shiftKey) c.anchorCol = c.col;
        }
      }
      EditorTab.updateHighlight();
      return;
    }

    for (const c of this.cursors) {
      const ln = lines[c.line] ? lines[c.line] : "";
      let newCol = Math.min(c.col, ln.length);

      if (key === "ArrowLeft") {
        if (!shiftKey && c.anchorCol !== c.col && !ctrlKey && !altKey) {
          newCol = Math.min(c.col, c.anchorCol);
        } else if (altKey) {
          newCol = this._stepValueColumnOnLine(ln, newCol, -1);
        } else if (ctrlKey) {
          newCol = this._stepWordClassic(ln, newCol, -1);
        } else {
          newCol = Math.max(0, newCol - 1);
        }
      } else if (key === "ArrowRight") {
        if (!shiftKey && c.anchorCol !== c.col && !ctrlKey && !altKey) {
          newCol = Math.max(c.col, c.anchorCol);
        } else if (altKey) {
          newCol = this._stepValueColumnOnLine(ln, newCol, 1);
        } else if (ctrlKey) {
          newCol = this._stepWordClassic(ln, newCol, 1);
        } else {
          newCol = Math.min(ln.length, newCol + 1);
        }
      } else if (key === "Home") {
        const firstNonWs = ln.search(/\S/);
        const smartStart = firstNonWs === -1 ? 0 : firstNonWs;
        newCol = newCol === smartStart ? 0 : smartStart;
      } else if (key === "End") {
        newCol = ln.length;
      }

      c.col = newCol;
      if (!shiftKey) c.anchorCol = newCol;
    }
    EditorTab.updateHighlight();
  },

  applyTextEdit(actionType, textToInsert = "") {
    const ta = document.getElementById("inp-batch-sql");
    const lines = ta.value.split("\n");

    if (actionType === "enter") {
      let lineShift = 0;
      for (const c of this.cursors) {
        const realLine = c.line + lineShift;
        const ln = lines[realLine] ? lines[realLine] : "";
        const c1 = Math.min(ln.length, Math.min(c.col, c.anchorCol));
        const c2 = Math.min(ln.length, Math.max(c.col, c.anchorCol));
        const indentMatch = ln.match(/^(\s*)/);
        const indent = indentMatch ? indentMatch[1] : "";
        lines.splice(realLine, 1, ln.slice(0, c1), indent + ln.slice(c2));
        lineShift += 1;
        c.line = realLine + 1;
        c.col = indent.length;
        c.anchorCol = indent.length;
      }
      EditorTab.setCodeText(lines.join("\n"), true);
      EditorTab.scheduleBackendSync();
      return;
    }

    for (const c of this.cursors) {
      if (c.line < 0 || c.line >= lines.length) continue;
      let ln = lines[c.line];
      const c1 = Math.min(ln.length, Math.min(c.col, c.anchorCol));
      const c2 = Math.min(ln.length, Math.max(c.col, c.anchorCol));
      const hasSel = c1 !== c2;

      if (actionType === "insert") {
        if (hasSel) {
          lines[c.line] = ln.slice(0, c1) + textToInsert + ln.slice(c2);
          c.col = c1 + textToInsert.length;
        } else {
          if (ln.length < c.col) ln = ln.padEnd(c.col, " ");
          lines[c.line] = ln.slice(0, c.col) + textToInsert + ln.slice(c.col);
          c.col += textToInsert.length;
        }
        c.anchorCol = c.col;
      } else if (actionType === "backspace") {
        if (hasSel) {
          lines[c.line] = ln.slice(0, c1) + ln.slice(c2);
          c.col = c1;
        } else if (c1 > 0) {
          lines[c.line] = ln.slice(0, c1 - 1) + ln.slice(c1);
          c.col = c1 - 1;
        }
        c.anchorCol = c.col;
      } else if (actionType === "delete") {
        if (hasSel) {
          lines[c.line] = ln.slice(0, c1) + ln.slice(c2);
          c.col = c1;
        } else if (c1 < ln.length) {
          lines[c.line] = ln.slice(0, c1) + ln.slice(c1 + 1);
          c.col = c1;
        }
        c.anchorCol = c.col;
      }
    }

    EditorTab.setCodeText(lines.join("\n"), true);
    EditorTab.scheduleBackendSync();
  },

  renderBackdropHtml(rawText) {
    const lines = rawText.split("\n");
    const byLine = new Map(this.cursors.map((c) => [c.line, c]));
    return lines
      .map((ln, idx) => {
        const cur = byLine.get(idx);
        if (!cur) return EditorTab.colorizeSql(ln);
        const maxNeed = Math.max(cur.col, cur.anchorCol);
        const padded = ln.length < maxNeed ? ln.padEnd(maxNeed, " ") : ln;
        const c1 = Math.min(cur.col, cur.anchorCol);
        const c2 = Math.max(cur.col, cur.anchorCol);
        if (c1 === c2) {
          return `${EditorTab.colorizeSql(padded.slice(0, c1))}<span class="mc-caret"></span>${EditorTab.colorizeSql(padded.slice(c1))}`;
        }
        const caretAtStart = cur.col < cur.anchorCol;
        const selHtml = `<span class="mc-sel">${EditorTab.colorizeSql(padded.slice(c1, c2))}</span>`;
        return caretAtStart
          ? `${EditorTab.colorizeSql(padded.slice(0, c1))}<span class="mc-caret"></span>${selHtml}${EditorTab.colorizeSql(padded.slice(c2))}`
          : `${EditorTab.colorizeSql(padded.slice(0, c1))}${selHtml}<span class="mc-caret"></span>${EditorTab.colorizeSql(padded.slice(c2))}`;
      })
      .join("\n");
  },
};