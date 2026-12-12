;(() => {
  "use strict";

  const IPC_CHANNEL = "agy-settings-ja:get-dict-sync";
  const MAX_TEXT_LENGTH = 600;
  const LEADING_TRAILING_RE = /^(\s*)([\s\S]*?)(\s*)$/;
  const JAPANESE_CHAR_RE = /[\u3040-\u309F\u30A0-\u30FF\u4E00-\u9FFF]/;
  const URL_OR_PATH_RE = /^(https?:\/\/|\/|[A-Za-z]:\\)/;
  const LOCAL_ORIGIN_RE = /^https?:\/\/(127\.0\.0\.1|localhost)(:\d+)?(\/|$)/;

  const SETTINGS_OPEN_SELECTORS = [
    '.settings-modal-backdrop:not([aria-hidden="true"])',
    ".settings-modal-container",
    '[data-testid="settings-sidebar"]',
  ];

  const PORTAL_ROOT_SELECTORS = [
    "[data-base-ui-portal]",
    "[data-radix-popper-content-wrapper]",
    '[role="dialog"]',
    '[role="alertdialog"]',
    '[role="listbox"]',
    '[role="menu"]',
    '[role="tooltip"]',
    ".agy-dialog",
  ];

  const EXCLUDED_TAGS = new Set([
    "SCRIPT",
    "STYLE",
    "NOSCRIPT",
    "CODE",
    "PRE",
    "KBD",
    "SAMP",
    "TEXTAREA",
    "SVG",
    "MATH",
    "CANVAS",
  ]);

  const TRANSLATABLE_ATTRS = ["placeholder", "aria-label", "title"];

  const OBSERVER_OPTIONS = {
    childList: true,
    subtree: true,
    characterData: true,
    attributes: true,
    attributeFilter: ["placeholder", "aria-label", "title", "aria-hidden", "class"],
  };

  const installedDocs = typeof WeakMap === "function" ? new WeakMap() : null;

  /**
   * サンドボックス済み preload 環境のため electron モジュールのみを安全に読み込む。
   */
  function tryRequireElectron() {
    try {
      if (typeof require === "function") {
        return require("electron");
      }
    } catch {
      return null;
    }
    return null;
  }

  /**
   * 連続空白を単一スペースへ正規化し、前後空白を除去した辞書キーを生成する。
   */
  function normalizeKey(str) {
    return String(str).trim().replace(/\s+/g, " ");
  }

  /**
   * 辞書オブジェクト（exact / patterns）から高速・安全な翻訳器を構築する。
   */
  function createTranslator(dict) {
    const exactMap = new Map();
    const rawExact =
      dict &&
      typeof dict === "object" &&
      dict.exact &&
      typeof dict.exact === "object" &&
      !Array.isArray(dict.exact)
        ? dict.exact
        : {};

    const trimmedEntries = [];
    for (const [rawKey, rawVal] of Object.entries(rawExact)) {
      if (typeof rawKey !== "string" || typeof rawVal !== "string") {
        continue;
      }
      const trimmedKey = rawKey.trim();
      if (!trimmedKey || rawVal.trim() === "") {
        continue;
      }
      trimmedEntries.push([trimmedKey, rawVal]);
      exactMap.set(trimmedKey, rawVal);
    }

    // 厳密 trim 一致を優先した上で、未登録の正規化キーのみを補完登録する。
    for (const [trimmedKey, rawVal] of trimmedEntries) {
      const normKey = normalizeKey(trimmedKey);
      if (normKey && !exactMap.has(normKey)) {
        exactMap.set(normKey, rawVal);
      }
    }

    const compiledPatterns = [];
    const rawPatterns =
      dict && typeof dict === "object" && Array.isArray(dict.patterns) ? dict.patterns : [];

    for (const entry of rawPatterns) {
      if (!entry || typeof entry !== "object") {
        continue;
      }
      if (
        typeof entry.regex !== "string" ||
        entry.regex === "" ||
        typeof entry.replace !== "string"
      ) {
        continue;
      }
      let re;
      try {
        re = new RegExp(entry.regex);
      } catch {
        continue;
      }
      const translateGroups = new Set();
      if (Array.isArray(entry.translateGroups)) {
        for (const groupIndex of entry.translateGroups) {
          if (Number.isInteger(groupIndex) && groupIndex >= 1 && groupIndex <= 9) {
            translateGroups.add(groupIndex);
          }
        }
      }
      compiledPatterns.push({
        re,
        replace: entry.replace,
        translateGroups,
      });
    }

    function lookupExact(text) {
      if (typeof text !== "string") {
        return undefined;
      }
      const trimmed = text.trim();
      if (!trimmed) {
        return undefined;
      }
      return exactMap.get(trimmed) ?? exactMap.get(normalizeKey(trimmed));
    }

    function translateGroupCapture(captured) {
      if (typeof captured !== "string") {
        return "";
      }
      const parts = LEADING_TRAILING_RE.exec(captured);
      if (!parts) {
        return captured;
      }
      const grpLeading = parts[1];
      const grpCore = parts[2];
      const grpTrailing = parts[3];
      if (!grpCore) {
        return captured;
      }
      const hit = lookupExact(grpCore);
      return hit !== undefined ? grpLeading + hit + grpTrailing : captured;
    }

    function translateText(raw) {
      if (typeof raw !== "string") {
        return null;
      }
      const parts = LEADING_TRAILING_RE.exec(raw);
      if (!parts) {
        return null;
      }
      const leading = parts[1];
      const core = parts[2];
      const trailing = parts[3];

      if (core === "" || core.length > MAX_TEXT_LENGTH) {
        return null;
      }

      const exactHit = lookupExact(core);
      if (exactHit !== undefined) {
        return leading + exactHit + trailing;
      }

      if (JAPANESE_CHAR_RE.test(core) || URL_OR_PATH_RE.test(core)) {
        return null;
      }

      for (const pattern of compiledPatterns) {
        pattern.re.lastIndex = 0;
        const match = pattern.re.exec(core);
        if (!match) {
          continue;
        }
        const replaced = pattern.replace.replace(/\$([1-9$])/g, (_full, token) => {
          if (token === "$") {
            return "$";
          }
          const idx = Number(token);
          const captured = match[idx];
          if (captured === undefined) {
            return "";
          }
          if (pattern.translateGroups.has(idx)) {
            return translateGroupCapture(captured);
          }
          return captured;
        });
        return leading + replaced + trailing;
      }

      return null;
    }

    return {
      translateText,
    };
  }

  /**
   * 要素自身または祖先に aria-hidden="true" が設定されていないか判定する。
   */
  function isVisibleNode(el) {
    if (!el) {
      return false;
    }
    let cur = el;
    while (cur && cur.nodeType !== 9) {
      if (typeof cur.getAttribute === "function" && cur.getAttribute("aria-hidden") === "true") {
        return false;
      }
      cur = cur.parentElement || cur.parentNode || null;
    }
    return true;
  }

  function querySelectorAllSafe(root, selector) {
    if (!root) {
      return [];
    }
    try {
      if (typeof root.querySelectorAll === "function") {
        return Array.from(root.querySelectorAll(selector));
      }
      if (typeof root.querySelector === "function") {
        const single = root.querySelector(selector);
        return single ? [single] : [];
      }
    } catch {
      return [];
    }
    return [];
  }

  function containsNode(parent, child) {
    if (!parent || !child || parent === child) {
      return false;
    }
    if (typeof parent.contains === "function") {
      return parent.contains(child);
    }
    let cur = child.parentElement || child.parentNode || null;
    while (cur && cur.nodeType !== 9) {
      if (cur === parent) {
        return true;
      }
      cur = cur.parentElement || cur.parentNode || null;
    }
    return false;
  }

  /**
   * Settings モーダルが現在表示中であるかを判定する。
   */
  function isSettingsOpen(doc) {
    if (!doc) {
      return false;
    }
    for (const selector of SETTINGS_OPEN_SELECTORS) {
      const matches = querySelectorAllSafe(doc, selector);
      for (const el of matches) {
        if (isVisibleNode(el)) {
          return true;
        }
      }
    }
    return false;
  }

  /**
   * Settings 開放中のみ、重複しない最小ルート要素群（Settings 本体およびポータル）を収集する。
   */
  function collectTranslationRoots(doc) {
    if (!isSettingsOpen(doc)) {
      return [];
    }

    const candidates = new Set();

    for (const selector of SETTINGS_OPEN_SELECTORS) {
      for (const el of querySelectorAllSafe(doc, selector)) {
        if (!isVisibleNode(el)) {
          continue;
        }
        candidates.add(el);
        if (selector === '[data-testid="settings-sidebar"]' && typeof el.closest === "function") {
          const dialog = el.closest('[role="dialog"]');
          if (dialog && isVisibleNode(dialog)) {
            candidates.add(dialog);
          }
        }
      }
    }

    for (const selector of PORTAL_ROOT_SELECTORS) {
      for (const el of querySelectorAllSafe(doc, selector)) {
        if (isVisibleNode(el)) {
          candidates.add(el);
        }
      }
    }

    const list = Array.from(candidates);
    return list.filter((child) => {
      for (const parent of list) {
        if (parent !== child && containsNode(parent, child)) {
          return false;
        }
      }
      return true;
    });
  }

  function hasClass(el, className) {
    if (!el) {
      return false;
    }
    if (el.classList && typeof el.classList.contains === "function") {
      return el.classList.contains(className);
    }
    if (typeof el.className === "string" && el.className !== "") {
      return el.className.split(/\s+/).includes(className);
    }
    return false;
  }

  /**
   * 子孫テキストノードを翻訳してはならない除外要素かを判定する。
   */
  function isExcludedElement(el) {
    if (!el || (el.nodeType !== undefined && el.nodeType !== 1)) {
      return false;
    }
    const tagName = typeof el.tagName === "string" ? el.tagName.toUpperCase() : "";
    if (EXCLUDED_TAGS.has(tagName)) {
      return true;
    }
    if (el.isContentEditable === true) {
      return true;
    }
    if (typeof el.getAttribute === "function") {
      const ce = el.getAttribute("contenteditable");
      if (typeof ce === "string") {
        const ceLower = ce.toLowerCase();
        if (ceLower === "" || ceLower === "true" || ceLower === "plaintext-only") {
          return true;
        }
      }
      if (el.getAttribute("data-agy-no-translate") === "true") {
        return true;
      }
      const codePreview = el.getAttribute("data-code-preview");
      if (codePreview !== null && codePreview !== undefined) {
        return true;
      }
    }
    if (typeof el.hasAttribute === "function" && el.hasAttribute("data-code-preview")) {
      return true;
    }
    if (hasClass(el, "monaco-editor") || hasClass(el, "prism-code")) {
      return true;
    }
    return false;
  }

  /**
   * React 仮想 DOM と競合しない TextNode.nodeValue および限定属性のみの in-place 適用器を構築する。
   */
  function createDomApplier(translator) {
    const textStateMap = new WeakMap();
    const attrStateMap = new WeakMap();

    function translateTextNode(node) {
      if (!node || typeof node.nodeValue !== "string") {
        return false;
      }
      const curValue = node.nodeValue;
      const prev = textStateMap.get(node);
      if (prev && curValue === prev.translated) {
        return false;
      }

      const nextValue = translator.translateText(curValue);
      if (nextValue !== null && nextValue !== curValue) {
        node.nodeValue = nextValue;
        textStateMap.set(node, { original: curValue, translated: nextValue });
        return true;
      }

      textStateMap.delete(node);
      return false;
    }

    function translateElementAttributes(el) {
      if (!el || typeof el.getAttribute !== "function" || typeof el.setAttribute !== "function") {
        return false;
      }
      if (el.getAttribute("data-agy-no-translate") === "true") {
        return false;
      }

      let stateByAttr = attrStateMap.get(el);
      let changed = false;

      for (const attr of TRANSLATABLE_ATTRS) {
        if (attr === "aria-label" && hasClass(el, "settings-modal-container")) {
          continue;
        }
        const curVal = el.getAttribute(attr);
        if (typeof curVal !== "string" || curVal === "") {
          if (stateByAttr && attr in stateByAttr) {
            delete stateByAttr[attr];
          }
          continue;
        }

        const prev = stateByAttr ? stateByAttr[attr] : undefined;
        if (prev && curVal === prev.translated) {
          continue;
        }

        const nextVal = translator.translateText(curVal);
        if (nextVal !== null && nextVal !== curVal) {
          el.setAttribute(attr, nextVal);
          if (!stateByAttr) {
            stateByAttr = Object.create(null);
            attrStateMap.set(el, stateByAttr);
          }
          stateByAttr[attr] = { original: curVal, translated: nextVal };
          changed = true;
        } else if (stateByAttr && attr in stateByAttr) {
          delete stateByAttr[attr];
        }
      }

      return changed;
    }

    function applyToSubtree(root) {
      if (!root) {
        return 0;
      }
      let changeCount = 0;
      const stack = [root];

      while (stack.length > 0) {
        const node = stack.pop();
        if (!node) {
          continue;
        }
        if (node.nodeType === 3) {
          if (translateTextNode(node)) {
            changeCount += 1;
          }
          continue;
        }
        if (node.nodeType === 1 || node.nodeType === 11) {
          if (node.nodeType === 1) {
            if (translateElementAttributes(node)) {
              changeCount += 1;
            }
            if (isExcludedElement(node)) {
              continue;
            }
          }
          const children = node.childNodes;
          if (children && typeof children.length === "number") {
            for (let i = children.length - 1; i >= 0; i -= 1) {
              stack.push(children[i]);
            }
          }
        }
      }

      return changeCount;
    }

    return {
      translateTextNode,
      translateElementAttributes,
      applyToSubtree,
    };
  }

  function isAllowedLocation(loc) {
    if (!loc || typeof loc !== "object") {
      return true;
    }
    const href = typeof loc.href === "string" ? loc.href : "";
    const protocol = typeof loc.protocol === "string" ? loc.protocol : "";
    const hostname = typeof loc.hostname === "string" ? loc.hostname : "";

    if (protocol === "about:" || /^about:/i.test(href)) {
      return true;
    }
    if (protocol === "" && href === "") {
      return true;
    }
    if (protocol === "http:" || protocol === "https:") {
      if (hostname !== "") {
        return hostname === "127.0.0.1" || hostname === "localhost";
      }
      return href !== "" && LOCAL_ORIGIN_RE.test(href);
    }
    if (protocol === "" && href !== "") {
      return LOCAL_ORIGIN_RE.test(href);
    }
    return false;
  }

  /**
   * サンドボックス済み preload のトップフレームへ MutationObserver ベースの Settings 翻訳を導入する。
   */
  function installSettingsTranslator(env = {}) {
    try {
      const safeEnv = env && typeof env === "object" ? env : {};
      const fallbackGlobal = typeof globalThis !== "undefined" ? globalThis : {};
      const win = safeEnv.window || safeEnv.globalObj || safeEnv.global || safeEnv;

      const topRef = win.top !== undefined ? win.top : fallbackGlobal.top;
      const selfRef = win.self !== undefined ? win.self : fallbackGlobal.self;
      if (topRef && selfRef && topRef !== selfRef) {
        return false;
      }

      const loc =
        safeEnv.location !== undefined
          ? safeEnv.location
          : win.location !== undefined
            ? win.location
            : fallbackGlobal.location;
      if (!isAllowedLocation(loc)) {
        return false;
      }

      const electronModule = safeEnv.ipcRenderer ? null : tryRequireElectron();
      const ipcRenderer = safeEnv.ipcRenderer || electronModule?.ipcRenderer;
      if (!ipcRenderer || typeof ipcRenderer.sendSync !== "function") {
        return false;
      }

      const doc = safeEnv.document || win.document || fallbackGlobal.document;
      if (!doc) {
        return false;
      }

      let payload;
      try {
        payload = ipcRenderer.sendSync(IPC_CHANNEL);
      } catch {
        return false;
      }
      if (!payload || typeof payload !== "object" || payload.ok !== true) {
        return false;
      }

      const translator = createTranslator(payload);
      const applier = createDomApplier(translator);

      const MutationObserverCtor =
        safeEnv.MutationObserver || win.MutationObserver || fallbackGlobal.MutationObserver;

      const raf =
        "requestAnimationFrame" in safeEnv
          ? typeof safeEnv.requestAnimationFrame === "function"
            ? safeEnv.requestAnimationFrame
            : null
          : typeof win.requestAnimationFrame === "function"
            ? win.requestAnimationFrame.bind(win)
            : typeof fallbackGlobal.requestAnimationFrame === "function"
              ? fallbackGlobal.requestAnimationFrame.bind(fallbackGlobal)
              : null;

      const microtask =
        typeof safeEnv.queueMicrotask === "function"
          ? safeEnv.queueMicrotask
          : typeof win.queueMicrotask === "function"
            ? win.queueMicrotask.bind(win)
            : typeof fallbackGlobal.queueMicrotask === "function"
              ? fallbackGlobal.queueMicrotask.bind(fallbackGlobal)
              : (cb) => Promise.resolve().then(cb);

      const schedule = raf || microtask;

      if (installedDocs) {
        const existing = installedDocs.get(doc);
        if (existing && typeof existing.disconnect === "function") {
          existing.disconnect();
        }
      }

      let observer = null;
      let observedTarget = null;
      let scheduled = false;
      let isApplying = false;
      let disposed = false;

      function runScan() {
        scheduled = false;
        if (disposed || isApplying) {
          return;
        }
        isApplying = true;
        try {
          const roots = collectTranslationRoots(doc);
          for (const root of roots) {
            applier.applyToSubtree(root);
          }
        } finally {
          if (observer && typeof observer.takeRecords === "function") {
            observer.takeRecords();
          }
          isApplying = false;
        }
      }

      function scheduleScan() {
        if (disposed || scheduled || isApplying) {
          return;
        }
        scheduled = true;
        schedule(runScan);
      }

      function ensureObserverAttached() {
        if (disposed) {
          return false;
        }
        const target = doc.documentElement;
        if (!target) {
          return false;
        }
        if (observer && observedTarget === target) {
          return true;
        }
        if (observer && typeof observer.disconnect === "function") {
          observer.disconnect();
        }
        if (typeof MutationObserverCtor === "function") {
          observer = new MutationObserverCtor(() => {
            if (!isApplying && !disposed) {
              scheduleScan();
            }
          });
          observer.observe(target, OBSERVER_OPTIONS);
          observedTarget = target;
        }
        return true;
      }

      const onDomContentLoaded = () => {
        ensureObserverAttached();
        scheduleScan();
      };
      const onLoad = () => {
        ensureObserverAttached();
        scheduleScan();
      };

      const loadTarget = typeof win.addEventListener === "function" ? win : doc;
      if (typeof doc.addEventListener === "function") {
        doc.addEventListener("DOMContentLoaded", onDomContentLoaded);
      }
      if (loadTarget && typeof loadTarget.addEventListener === "function") {
        loadTarget.addEventListener("load", onLoad);
      }

      if (ensureObserverAttached()) {
        scheduleScan();
      }

      const handle = {
        disconnect() {
          disposed = true;
          if (observer && typeof observer.disconnect === "function") {
            observer.disconnect();
          }
          observer = null;
          observedTarget = null;
          if (typeof doc.removeEventListener === "function") {
            doc.removeEventListener("DOMContentLoaded", onDomContentLoaded);
          }
          if (loadTarget && typeof loadTarget.removeEventListener === "function") {
            loadTarget.removeEventListener("load", onLoad);
          }
        },
        runScan,
        scheduleScan,
      };

      if (installedDocs) {
        installedDocs.set(doc, handle);
      }
      return handle;
    } catch {
      return false;
    }
  }

  if (globalThis.__AGY_SETTINGS_JA_TEST_EXPORTS__) {
    globalThis.__AGY_SETTINGS_JA_TEST_EXPORTS__.preloadRuntime = {
      normalizeKey,
      createTranslator,
      isSettingsOpen,
      collectTranslationRoots,
      isExcludedElement,
      createDomApplier,
      installSettingsTranslator,
    };
  }

  if (!globalThis.__AGY_SETTINGS_JA_NO_AUTO_INIT__) {
    installSettingsTranslator();
  }
})();
