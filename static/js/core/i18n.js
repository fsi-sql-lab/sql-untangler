// Файл: static/js/core/i18n.js
// Модульный движок интернационализации (RU ⇄ EN ⇄ ZH):
// - Собирает тематические файлы словарей из window.I18nRegistry, где каждая запись хранит
//   все языки рядом в одном кортеже: [RU, EN, ZH] (для фраз) и [RegExp_RU, EN, ZH] (для шаблонов).
// - Проверяет кириллические границы слов, перехватывает prompt/confirm/alert и обновляет DOM на лету.

window.I18nRegistry = window.I18nRegistry || {
  patterns: [],
  phrases: [],
  registerPatterns(list) {
    if (Array.isArray(list)) {
      this.patterns.push(...list);
      if (window.I18n && window.I18n._initialized) {
        window.I18n._compileCatalog();
      }
    }
  },
  registerPhrases(list) {
    if (Array.isArray(list)) {
      this.phrases.push(...list);
      if (window.I18n && window.I18n._initialized) {
        window.I18n._compileCatalog();
      }
    }
  },
};

window.I18n = {
  lang: ["ru", "en", "zh"].includes(localStorage.getItem("sqlu_lang"))
    ? localStorage.getItem("sqlu_lang")
    : "ru",
  _isApplying: false,
  _observer: null,
  _initialized: false,
  _compiledPatterns: [],
  _compiledRules: [],

  svgFlags: {
    ru: `<svg width="18" height="13" viewBox="0 0 18 13" style="border-radius:2px; box-shadow:0 0 1px rgba(0,0,0,0.4); flex-shrink:0;"><rect width="18" height="4.33" y="0" fill="#ffffff"/><rect width="18" height="4.33" y="4.33" fill="#0039a6"/><rect width="18" height="4.34" y="8.66" fill="#d52b1e"/></svg>`,
    en: `<svg width="18" height="13" viewBox="0 0 60 40" style="border-radius:2px; box-shadow:0 0 1px rgba(0,0,0,0.4); flex-shrink:0;"><rect width="60" height="40" fill="#012169"/><path d="M0,0 L60,40 M60,0 L0,40" stroke="#ffffff" stroke-width="7"/><path d="M0,0 L60,40 M60,0 L0,40" stroke="#c8102e" stroke-width="4"/><path d="M30,0 V40 M0,20 H60" stroke="#ffffff" stroke-width="11"/><path d="M30,0 V40 M0,20 H60" stroke="#c8102e" stroke-width="6"/></svg>`,
    zh: `<svg width="18" height="13" viewBox="0 0 30 20" style="border-radius:2px; box-shadow:0 0 1px rgba(0,0,0,0.4); flex-shrink:0;"><rect width="30" height="20" fill="#de2910"/><polygon fill="#ffde00" points="5,2 6,5 9,5 6.5,7 7.5,10 5,8 2.5,10 3.5,7 1,5 4,5"/><circle fill="#ffde00" cx="10.5" cy="2.2" r="0.9"/><circle fill="#ffde00" cx="12.2" cy="4.2" r="0.9"/><circle fill="#ffde00" cx="12.2" cy="6.8" r="0.9"/><circle fill="#ffde00" cx="10.5" cy="8.8" r="0.9"/></svg>`,
  },

  ruFixes: [
    ["Заменить все", "Заменить всё"],
  ],

  _compileCatalog() {
    const reg = window.I18nRegistry || { patterns: [], phrases: [] };

    this._compiledPatterns = (reg.patterns || []).map((tuple) => ({
      rx: tuple[0],
      en: tuple[1],
      zh: tuple[2] || tuple[1],
    }));

    const sortedPhrases = (reg.phrases || [])
      .map((tuple) => ({
        ru: tuple[0],
        en: tuple[1],
        zh: tuple[2] || tuple[1],
      }))
      .sort((a, b) => b.ru.length - a.ru.length);

    this._compiledRules = sortedPhrases.map((item) => {
      const escaped = item.ru.replace(/[.*+?^${}()|[\]\\]/g, "\\$&");
      const startsCyr = /^[А-Яа-яЁё]/.test(item.ru);
      const endsCyr = /[А-Яа-яЁё]$/.test(item.ru);
      const prefix = startsCyr ? "(?<![А-Яа-яЁё])" : "";
      const suffix = endsCyr ? "(?![А-Яа-яЁё])" : "";
      return {
        rx: new RegExp(`${prefix}${escaped}${suffix}`, "gi"),
        en: item.en,
        zh: item.zh,
      };
    });
  },

  init() {
    if (this._initialized) return;
    this._initialized = true;

    this._compileCatalog();

    const origPrompt = window.prompt.bind(window);
    window.prompt = (msg, defVal) => origPrompt(this.trText(String(msg || "")), defVal);

    const origConfirm = window.confirm.bind(window);
    window.confirm = (msg) => origConfirm(this.trText(String(msg || "")));

    const origAlert = window.alert.bind(window);
    window.alert = (msg) => origAlert(this.trText(String(msg || "")));

    this.updateToggleButton();
    this.applyToPage();

    this._observer = new MutationObserver(() => {
      if (this._isApplying) return;
      this.applyToPage();
    });
    this._observer.observe(document.body, {
      childList: true,
      characterData: true,
      subtree: true,
    });
  },

  toggleLang() {
    const order = ["ru", "en", "zh"];
    const nextIdx = (order.indexOf(this.lang) + 1) % order.length;
    this.setLang(order[nextIdx]);
    App.renderAll();
    if (window.MockGenModal) {
      const mockBackdrop = document.getElementById("mock-gen-backdrop");
      if (mockBackdrop && mockBackdrop.style.display !== "none") {
        MockGenModal.render();
      }
      const revBackdrop = document.getElementById("mock-reverse-review-backdrop");
      if (revBackdrop && revBackdrop.style.display !== "none" && MockGenModal._renderReverseReviewModalBody) {
        MockGenModal._renderReverseReviewModalBody();
      }
    }
  },

  setLang(newLang) {
    this.lang = ["ru", "en", "zh"].includes(newLang) ? newLang : "ru";
    localStorage.setItem("sqlu_lang", this.lang);
    this.updateToggleButton();
    this.applyToPage();
  },

  updateToggleButton() {
    const btn = document.getElementById("btn-lang-toggle");
    if (!btn) return;
    btn.style.display = "inline-flex";
    btn.style.alignItems = "center";
    btn.style.gap = "6px";
    const flagSvg = this.svgFlags[this.lang] || this.svgFlags.ru;
    const codeMap = { ru: "RU", en: "EN", zh: "中文" };
    const titleMap = {
      ru: "Переключить на английский (Switch to English)",
      en: "Switch to Chinese (切换到中文)",
      zh: "切换到俄语 (Переключить на русский)",
    };
    btn.innerHTML = `${flagSvg}<span>${codeMap[this.lang] || "RU"}</span>`;
    btn.title = titleMap[this.lang] || "";
  },

  trText(raw) {
    if (!raw) return raw;

    if (this.lang === "ru") {
      let ruOut = raw;
      for (const [badRu, goodRu] of this.ruFixes) {
        if (ruOut.includes(badRu)) {
          ruOut = ruOut.split(badRu).join(goodRu);
        }
      }
      return ruOut;
    }

    if (!/[А-Яа-яЁё]/.test(raw)) return raw;

    if (
      window.I18nRegistry &&
      (this._compiledRules.length !== window.I18nRegistry.phrases.length ||
        this._compiledPatterns.length !== window.I18nRegistry.patterns.length)
    ) {
      this._compileCatalog();
    }

    const targetKey = this.lang === "zh" ? "zh" : "en";
    let out = raw;

    for (const pat of this._compiledPatterns) {
      out = out.replace(pat.rx, pat[targetKey]);
      if (!/[А-Яа-яЁё]/.test(out)) return out;
    }

    for (const rule of this._compiledRules) {
      out = out.replace(rule.rx, rule[targetKey]);
      if (!/[А-Яа-яЁё]/.test(out)) break;
    }
    return out;
  },

  _shouldSkipElement(el) {
    if (!el || !el.tagName) return true;
    const tag = el.tagName.toUpperCase();
    if (["SCRIPT", "STYLE", "TEXTAREA"].includes(tag)) return true;

    if (
      el.closest &&
      el.closest(
        "#btn-lang-toggle, #sql-highlight-backdrop, #insp-sql-backdrop, .sbs-txt, .pred-sql-text, .node-title-name, .diff-table-name, .with-cte-chip, .alias-badge"
      )
    ) {
      return true;
    }
    if (tag === "CODE" || tag === "PRE") {
      if (el.classList && el.classList.contains("hl-com")) return false;
      return true;
    }
    return false;
  },

  applyToPage(root = document.body) {
    if (!root || this._isApplying) return;
    this._isApplying = true;
    try {
      const walker = document.createTreeWalker(root, NodeFilter.SHOW_TEXT, null);
      let textNode;
      while ((textNode = walker.nextNode())) {
        const parent = textNode.parentElement;
        if (this._shouldSkipElement(parent)) continue;

        const currentVal = textNode.nodeValue;
        if (!currentVal || !currentVal.trim()) continue;

        if (!textNode._origRu && /[А-Яа-яЁё]/.test(currentVal)) {
          textNode._origRu = currentVal;
        }

        if (textNode._origRu) {
          const targetVal = this.trText(textNode._origRu);
          if (textNode.nodeValue !== targetVal) {
            textNode.nodeValue = targetVal;
          }
        }
      }

      const allEls = root.querySelectorAll ? root.querySelectorAll("[placeholder], [title]") : [];
      allEls.forEach((el) => {
        if (el.id === "btn-lang-toggle") return;
        ["placeholder", "title"].forEach((attr) => {
          const val = el.getAttribute(attr);
          if (!val) return;
          const origKey = `_origRu_${attr}`;
          if (!el[origKey] && /[А-Яа-яЁё]/.test(val)) {
            el[origKey] = val;
          }
          if (el[origKey]) {
            const tr = this.trText(el[origKey]);
            if (val !== tr) el.setAttribute(attr, tr);
          }
        });
      });
    } finally {
      this._isApplying = false;
    }
  },
};

if (document.readyState === "loading") {
  document.addEventListener("DOMContentLoaded", () => I18n.init());
} else {
  I18n.init();
}