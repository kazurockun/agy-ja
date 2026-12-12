import test from "node:test";
import assert from "node:assert/strict";
import fs from "node:fs";
import path from "node:path";
import vm from "node:vm";
import { fileURLToPath } from "node:url";

const __filename = fileURLToPath(import.meta.url);
const __dirname = path.dirname(__filename);
const REPO_ROOT = path.resolve(__dirname, "..");
const PRELOAD_RUNTIME_PATH = path.join(REPO_ROOT, "runtime", "preload_runtime.js");

function loadPreloadRuntime({
  requireFn = null,
  autoInit = false,
  extraGlobals = {},
} = {}) {
  const code = fs.readFileSync(PRELOAD_RUNTIME_PATH, "utf8");
  const exportsContainer = {};
  const sandbox = {
    Map,
    Set,
    WeakMap,
    RegExp,
    Object,
    Array,
    String,
    Number,
    Boolean,
    Promise,
    Error,
    console,
    queueMicrotask,
    __AGY_SETTINGS_JA_TEST_EXPORTS__: exportsContainer,
    __AGY_SETTINGS_JA_NO_AUTO_INIT__: !autoInit,
    ...extraGlobals,
  };
  if (requireFn !== null) {
    sandbox.require = requireFn;
  }
  sandbox.globalThis = sandbox;
  const context = vm.createContext(sandbox);
  vm.runInContext(code, context, { filename: PRELOAD_RUNTIME_PATH });
  return {
    api: exportsContainer.preloadRuntime,
    sandbox,
  };
}

// --- 軽量 DOM / MutationObserver モック ---

function parseSimpleParts(selector) {
  let rest = selector.trim();
  const checks = [];

  const notMatch = /:not\(([^()]+)\)/.exec(rest);
  if (notMatch) {
    const inner = notMatch[1];
    rest = rest.replace(notMatch[0], "");
    checks.push((el) => !matchesCompoundSelector(el, inner));
  }

  const attrRegex = /\[([a-zA-Z0-9_-]+)(?:=(?:"([^"]*)"|'([^']*)'))?\]/g;
  let attrMatch;
  while ((attrMatch = attrRegex.exec(rest)) !== null) {
    const attrName = attrMatch[1];
    const attrVal = attrMatch[2] ?? attrMatch[3];
    if (attrVal === undefined) {
      checks.push((el) => el.hasAttribute(attrName));
    } else {
      checks.push((el) => el.getAttribute(attrName) === attrVal);
    }
  }
  rest = rest.replace(attrRegex, "");

  const classRegex = /\.([a-zA-Z0-9_-]+)/g;
  let classMatch;
  while ((classMatch = classRegex.exec(rest)) !== null) {
    const cls = classMatch[1];
    checks.push((el) => el.classList.contains(cls));
  }
  rest = rest.replace(classRegex, "");

  if (rest.trim() !== "") {
    const tag = rest.trim().toUpperCase();
    checks.push((el) => el.tagName === tag);
  }

  return checks;
}

function matchesCompoundSelector(el, selector) {
  if (!el || el.nodeType !== 1) {
    return false;
  }
  const checks = parseSimpleParts(selector);
  return checks.every((fn) => fn(el));
}

function matchesSelector(el, selector) {
  return selector
    .split(",")
    .map((s) => s.trim())
    .filter(Boolean)
    .some((part) => matchesCompoundSelector(el, part));
}

class MockTextNode {
  constructor(text, ownerDocument = null) {
    this.nodeType = 3;
    this._value = String(text);
    this.parentNode = null;
    this._ownerDocument = ownerDocument;
    this.nodeValueSetCount = 0;
  }

  get parentElement() {
    return this.parentNode && this.parentNode.nodeType === 1 ? this.parentNode : null;
  }

  get nodeValue() {
    return this._value;
  }

  set nodeValue(next) {
    this.nodeValueSetCount += 1;
    this._value = String(next);
    if (this._ownerDocument) {
      this._ownerDocument._recordMutation({
        type: "characterData",
        target: this,
      });
    }
  }
}

class MockElement {
  constructor(tagName, attrs = {}, ownerDocument = null) {
    this.nodeType = 1;
    this.tagName = String(tagName).toUpperCase();
    this.attributes = new Map();
    this.setAttributeCounts = new Map();
    this.childNodes = [];
    this.parentNode = null;
    this._ownerDocument = ownerDocument;

    for (const [k, v] of Object.entries(attrs)) {
      if (v !== undefined && v !== null) {
        this.attributes.set(k, String(v));
      }
    }

    this.classList = {
      contains: (cls) => {
        const raw = this.attributes.get("class") || "";
        return raw.split(/\s+/).filter(Boolean).includes(cls);
      },
      add: (cls) => {
        const cur = (this.attributes.get("class") || "").split(/\s+/).filter(Boolean);
        if (!cur.includes(cls)) {
          cur.push(cls);
          this.setAttribute("class", cur.join(" "));
        }
      },
      remove: (cls) => {
        const cur = (this.attributes.get("class") || "")
          .split(/\s+/)
          .filter((item) => item && item !== cls);
        this.setAttribute("class", cur.join(" "));
      },
    };
  }

  get parentElement() {
    return this.parentNode && this.parentNode.nodeType === 1 ? this.parentNode : null;
  }

  get isContentEditable() {
    const ce = this.getAttribute("contenteditable");
    return ce === "" || ce === "true" || ce === "plaintext-only";
  }

  getAttribute(name) {
    return this.attributes.has(name) ? this.attributes.get(name) : null;
  }

  setAttribute(name, value) {
    const strVal = String(value);
    this.attributes.set(name, strVal);
    this.setAttributeCounts.set(name, (this.setAttributeCounts.get(name) || 0) + 1);
    if (this._ownerDocument) {
      this._ownerDocument._recordMutation({
        type: "attributes",
        attributeName: name,
        target: this,
      });
    }
  }

  removeAttribute(name) {
    this.attributes.delete(name);
    if (this._ownerDocument) {
      this._ownerDocument._recordMutation({
        type: "attributes",
        attributeName: name,
        target: this,
      });
    }
  }

  hasAttribute(name) {
    return this.attributes.has(name);
  }

  appendChild(child) {
    child.parentNode = this;
    propagateOwnerDocument(child, this._ownerDocument);
    this.childNodes.push(child);
    if (this._ownerDocument) {
      this._ownerDocument._recordMutation({
        type: "childList",
        target: this,
      });
    }
    return child;
  }

  contains(other) {
    let cur = other;
    while (cur) {
      if (cur === this) {
        return true;
      }
      cur = cur.parentNode;
    }
    return false;
  }

  closest(selector) {
    let cur = this;
    while (cur && cur.nodeType === 1) {
      if (matchesSelector(cur, selector)) {
        return cur;
      }
      cur = cur.parentNode;
    }
    return null;
  }

  querySelectorAll(selector) {
    const results = [];
    const walk = (node) => {
      for (const child of node.childNodes) {
        if (child.nodeType === 1) {
          if (matchesSelector(child, selector)) {
            results.push(child);
          }
          walk(child);
        }
      }
    };
    walk(this);
    return results;
  }

  querySelector(selector) {
    return this.querySelectorAll(selector)[0] || null;
  }
}

function propagateOwnerDocument(node, doc) {
  node._ownerDocument = doc;
  if (node.childNodes) {
    for (const child of node.childNodes) {
      propagateOwnerDocument(child, doc);
    }
  }
}

class MockDocument {
  constructor({ createHtmlRoot = true } = {}) {
    this.nodeType = 9;
    this.readyState = "loading";
    this._listeners = new Map();
    this._observers = [];
    this.documentElement = null;
    this.body = null;

    if (createHtmlRoot) {
      this.initDocumentElement();
    }
  }

  initDocumentElement() {
    const html = new MockElement("html", {}, this);
    const body = new MockElement("body", {}, this);
    html.parentNode = this;
    html.appendChild(body);
    this.documentElement = html;
    this.body = body;
  }

  createElement(tagName, attrs = {}) {
    return new MockElement(tagName, attrs, this);
  }

  createTextNode(text) {
    return new MockTextNode(text, this);
  }

  addEventListener(type, fn) {
    if (!this._listeners.has(type)) {
      this._listeners.set(type, new Set());
    }
    this._listeners.get(type).add(fn);
  }

  removeEventListener(type, fn) {
    this._listeners.get(type)?.delete(fn);
  }

  dispatchEvent(type) {
    for (const fn of this._listeners.get(type) || []) {
      fn({ type, target: this });
    }
  }

  querySelectorAll(selector) {
    if (!this.documentElement) {
      return [];
    }
    const results = [];
    if (matchesSelector(this.documentElement, selector)) {
      results.push(this.documentElement);
    }
    results.push(...this.documentElement.querySelectorAll(selector));
    return results;
  }

  querySelector(selector) {
    return this.querySelectorAll(selector)[0] || null;
  }

  _recordMutation(record) {
    for (const obs of this._observers) {
      obs._enqueueIfObserved(record);
    }
  }
}

function createMockMutationObserverClass(doc) {
  const createdObservers = [];

  class MockMutationObserver {
    constructor(callback) {
      this.callback = callback;
      this.observed = [];
      this.disconnected = false;
      this.records = [];
      this.takeRecordsCallCount = 0;
      this.callbackCallCount = 0;
      createdObservers.push(this);
      doc._observers.push(this);
    }

    observe(target, options) {
      this.disconnected = false;
      this.observed.push({ target, options });
    }

    disconnect() {
      this.disconnected = true;
    }

    takeRecords() {
      this.takeRecordsCallCount += 1;
      const out = this.records.slice();
      this.records.length = 0;
      return out;
    }

    _enqueueIfObserved(record) {
      if (this.disconnected || this.observed.length === 0) {
        return;
      }
      const matchesTarget = this.observed.some(({ target, options }) => {
        if (!target || !target.contains(record.target)) {
          return false;
        }
        if (record.type === "attributes" && options.attributeFilter) {
          return options.attributeFilter.includes(record.attributeName);
        }
        return true;
      });
      if (matchesTarget) {
        this.records.push(record);
      }
    }

    flushToCallback() {
      if (this.disconnected || this.records.length === 0) {
        return;
      }
      const batch = this.records.slice();
      this.records.length = 0;
      this.callbackCallCount += 1;
      this.callback(batch, this);
    }
  }

  MockMutationObserver.createdObservers = createdObservers;
  return MockMutationObserver;
}

const SAMPLE_DICT = {
  ok: true,
  exact: {
    Settings: "設定",
    General: "一般",
    Close: "閉じる",
    "Your Plan:": "現在のプラン:",
    "Terminal Command Auto Execution": "ターミナルコマンドの自動実行",
    "Search shortcuts...": "ショートカットを検索...",
    "Filter resources...": "リソースを絞り込む...",
    "Enter target...": "対象を入力...",
    "Sign Out": "サインアウト",
    "Signing Out...": "サインアウト中...",
    Project: "プロジェクト",
    Workspace: "ワークスペース",
    "Always Proceed": "常に続行",
    "Request Review": "確認を要求",
    "Reset to default": "デフォルトに戻す",
    "Open Settings": "設定を開く",
    "e.g., https://example.com": "例: https://example.com",
  },
  patterns: [
    {
      id: "invalid-regex",
      regex: "[unclosed(",
      replace: "壊れたパターン",
    },
    {
      id: "manage-app-settings",
      regex: "^Manage (.+) app settings\\.$",
      replace: "$1 のアプリ設定を管理します。",
    },
    {
      id: "your-plan-value",
      regex: "^Your Plan:\\s*(.+)$",
      replace: "現在のプラン: $1",
    },
    {
      id: "delete-entity",
      regex: "^Delete (Project|Workspace)$",
      replace: "$1を削除",
      translateGroups: [1],
    },
  ],
};

// --- テストケース ---

test("static sandbox and safe DOM constraints check on preload_runtime.js", () => {
  const source = fs.readFileSync(PRELOAD_RUNTIME_PATH, "utf8");

  const forbiddenSnippets = [
    'require("fs")',
    "require('fs')",
    'require("path")',
    "require('path')",
    "require('./",
    'require("./',
    "require('../",
    'require("../',
    "innerHTML",
    "replaceChild",
    "removeChild",
    "insertBefore",
  ];

  for (const snippet of forbiddenSnippets) {
    assert.equal(
      source.includes(snippet),
      false,
      `Forbidden snippet found in preload_runtime.js: ${snippet}`,
    );
  }

  // Sandbox runtime test: reject any require except "electron"
  const requiredModules = [];
  const { api } = loadPreloadRuntime({
    autoInit: true,
    requireFn: (name) => {
      requiredModules.push(name);
      if (name !== "electron") {
        throw new Error(`Sandbox blocked require(${name})`);
      }
      return {
        ipcRenderer: {
          sendSync: () => ({ ok: false }),
        },
      };
    },
    extraGlobals: {
      document: new MockDocument(),
    },
  });

  assert.equal(typeof api.installSettingsTranslator, "function");
  assert.deepEqual(requiredModules, ["electron"]);

  // Bare Node context without auto-init flag and without DOM/Electron must not throw and must not touch module.exports
  const bareCode = fs.readFileSync(PRELOAD_RUNTIME_PATH, "utf8");
  const moduleObj = { exports: { sentinel: 123 } };
  const bareContext = vm.createContext({
    Map,
    Set,
    WeakMap,
    RegExp,
    Object,
    Array,
    String,
    Number,
    Boolean,
    Promise,
    Error,
    console,
    queueMicrotask,
    module: moduleObj,
    exports: moduleObj.exports,
  });
  bareContext.globalThis = bareContext;
  assert.doesNotThrow(() => {
    vm.runInContext(bareCode, bareContext, { filename: PRELOAD_RUNTIME_PATH });
  });
  assert.deepEqual(moduleObj.exports, { sentinel: 123 });
});

test("normalizeKey and createTranslator handle exact match, whitespace preservation, patterns, translateGroups, and safety skips", () => {
  const { api } = loadPreloadRuntime();
  const { normalizeKey, createTranslator } = api;

  assert.equal(normalizeKey("  Terminal   Command\n\t Auto  Execution  "), "Terminal Command Auto Execution");

  const translator = createTranslator({
    exact: {
      ...SAMPLE_DICT.exact,
      // Strict trim match must take precedence over normalized collision regardless of order
      "Foo Bar": "正規化優先",
      "Foo  Bar": "厳密一致優先",
      "A  B": "空白2個厳密",
      "A B": "空白1個正規化",
      "   ": "無効キー",
      EmptyVal: "",
      WhitespaceVal: "   ",
      NonStringVal: 42,
    },
    patterns: SAMPLE_DICT.patterns,
  });

  // Exact match + leading/trailing whitespace preservation
  assert.equal(translator.translateText("Your Plan: "), "現在のプラン: ");
  assert.equal(translator.translateText("  General\n"), "  一般\n");

  // Multi-whitespace normalization
  assert.equal(
    translator.translateText("  Terminal   Command\n  Auto Execution "),
    "  ターミナルコマンドの自動実行 ",
  );

  // Strict trim priority over normalized key
  assert.equal(translator.translateText("Foo  Bar"), "厳密一致優先");
  assert.equal(translator.translateText("Foo Bar"), "正規化優先");
  assert.equal(translator.translateText("Foo   Bar"), "正規化優先");
  assert.equal(translator.translateText("A  B"), "空白2個厳密");
  assert.equal(translator.translateText("A B"), "空白1個正規化");
  assert.equal(translator.translateText("A   B"), "空白1個正規化");

  // Invalid / empty entries skipped
  assert.equal(translator.translateText("EmptyVal"), null);
  assert.equal(translator.translateText("WhitespaceVal"), null);
  assert.equal(translator.translateText("NonStringVal"), null);
  assert.equal(translator.translateText(null), null);
  assert.equal(translator.translateText(123), null);
  assert.equal(translator.translateText("   \n\t "), null);

  // Dynamic patterns (and invalid regex skipped without crashing)
  assert.equal(
    translator.translateText("Manage Antigravity app settings."),
    "Antigravity のアプリ設定を管理します。",
  );
  assert.equal(translator.translateText("  Your Plan: Pro  "), "  現在のプラン: Pro  ");

  // Recursive translateGroups translation + fallback when group missing from exact
  assert.equal(translator.translateText("Delete Project"), "プロジェクトを削除");
  assert.equal(translator.translateText("Delete Workspace"), "ワークスペースを削除");

  // 600-char limit check
  const translator600 = createTranslator({
    exact: {
      ["x".repeat(600)]: "ちょうど600文字",
      ["y".repeat(601)]: "601文字超え",
    },
  });
  assert.equal(translator600.translateText(`  ${"x".repeat(600)}  `), "  ちょうど600文字  ");
  assert.equal(translator600.translateText("y".repeat(601)), null);

  // Japanese text and URL/file path skip
  const patternCatchAllTranslator = createTranslator({
    exact: SAMPLE_DICT.exact,
    patterns: [
      ...SAMPLE_DICT.patterns,
      { id: "catch-all-test", regex: "^(.+) items$", replace: "$1 件" },
    ],
  });
  assert.equal(patternCatchAllTranslator.translateText("設定項目 items"), null);
  assert.equal(patternCatchAllTranslator.translateText("https://example.com/foo items"), null);
  assert.equal(patternCatchAllTranslator.translateText("http://127.0.0.1:8080 items"), null);
  assert.equal(patternCatchAllTranslator.translateText("/usr/local/bin items"), null);
  assert.equal(patternCatchAllTranslator.translateText("C:\\Users\\demo\\file items"), null);
  // Exact entry that happens to mention URL after prefix still translates
  assert.equal(
    patternCatchAllTranslator.translateText("e.g., https://example.com"),
    "例: https://example.com",
  );
});

test("Settings closed state protects chat content and global portals; open state scopes roots without duplicate traversal", () => {
  const { api } = loadPreloadRuntime();
  const { isSettingsOpen, collectTranslationRoots, createTranslator, createDomApplier } = api;

  const doc = new MockDocument();
  const translator = createTranslator(SAMPLE_DICT);
  const applier = createDomApplier(translator);

  // Chat area & unrelated portal outside settings
  const chatPanel = doc.createElement("div", { class: "chat-panel" });
  const chatText = doc.createTextNode("General");
  const chatPlan = doc.createTextNode("Your Plan: Pro");
  chatPanel.appendChild(chatText);
  chatPanel.appendChild(chatPlan);
  doc.body.appendChild(chatPanel);

  const chatMenu = doc.createElement("div", { role: "menu" });
  const chatMenuText = doc.createTextNode("Close");
  chatMenu.appendChild(chatMenuText);
  doc.body.appendChild(chatMenu);

  // Case 1: Settings absent
  assert.equal(isSettingsOpen(doc), false);
  assert.deepEqual(Array.from(collectTranslationRoots(doc)), []);

  // Case 2: Settings backdrop exists with aria-hidden="true"
  const backdrop = doc.createElement("div", {
    class: "settings-modal-backdrop",
    "aria-hidden": "true",
  });
  const modal = doc.createElement("div", {
    class: "settings-modal-container",
    "aria-label": "Settings",
    title: "Open Settings",
  });
  const sidebar = doc.createElement("aside", { "data-testid": "settings-sidebar" });
  const sidebarItem = doc.createElement("span");
  const sidebarText = doc.createTextNode("General");
  sidebarItem.appendChild(sidebarText);
  sidebar.appendChild(sidebarItem);
  modal.appendChild(sidebar);
  backdrop.appendChild(modal);
  doc.body.appendChild(backdrop);

  assert.equal(isSettingsOpen(doc), false);
  assert.deepEqual(Array.from(collectTranslationRoots(doc)), []);
  for (const root of collectTranslationRoots(doc)) {
    applier.applyToSubtree(root);
  }
  assert.equal(chatText.nodeValue, "General");
  assert.equal(chatPlan.nodeValue, "Your Plan: Pro");
  assert.equal(chatMenuText.nodeValue, "Close");
  assert.equal(sidebarText.nodeValue, "General");

  // Case 3: Settings opened (aria-hidden removed) + portal opened
  backdrop.removeAttribute("aria-hidden");
  const baseUiPortal = doc.createElement("div", { "data-base-ui-portal": "" });
  const listbox = doc.createElement("div", { role: "listbox" });
  const option1 = doc.createElement("div");
  const option1Text = doc.createTextNode("Always Proceed");
  option1.appendChild(option1Text);
  listbox.appendChild(option1);
  baseUiPortal.appendChild(listbox);
  doc.body.appendChild(baseUiPortal);

  const portalDialog = doc.createElement("div", { role: "dialog" });
  const dialogTitle = doc.createElement("h2");
  const dialogText = doc.createTextNode("Delete Project");
  dialogTitle.appendChild(dialogText);
  portalDialog.appendChild(dialogTitle);
  doc.body.appendChild(portalDialog);

  assert.equal(isSettingsOpen(doc), true);
  const roots = collectTranslationRoots(doc);
  // Deduplication: modal & sidebar inside backdrop, listbox inside baseUiPortal must not appear as separate roots
  assert.equal(roots.includes(backdrop), true);
  assert.equal(roots.includes(modal), false);
  assert.equal(roots.includes(sidebar), false);
  assert.equal(roots.includes(baseUiPortal), true);
  assert.equal(roots.includes(listbox), false);
  assert.equal(roots.includes(portalDialog), true);

  for (const root of roots) {
    applier.applyToSubtree(root);
  }

  assert.equal(sidebarText.nodeValue, "一般");
  assert.equal(option1Text.nodeValue, "常に続行");
  assert.equal(dialogText.nodeValue, "プロジェクトを削除");
  // .settings-modal-container preserves its own aria-label="Settings", while other attrs (title) translate
  assert.equal(modal.getAttribute("aria-label"), "Settings");
  assert.equal(modal.getAttribute("title"), "設定を開く");
  // Chat area remains untouched
  assert.equal(chatText.nodeValue, "General");
  assert.equal(chatPlan.nodeValue, "Your Plan: Pro");

  // Case 4: Narrow layout where [data-testid="settings-sidebar"] is inside [role="dialog"] without backdrop
  const narrowDoc = new MockDocument();
  const narrowDialog = narrowDoc.createElement("div", { role: "dialog" });
  const narrowSidebar = narrowDoc.createElement("div", { "data-testid": "settings-sidebar" });
  const narrowLabel = narrowDoc.createTextNode("General");
  narrowSidebar.appendChild(narrowLabel);
  narrowDialog.appendChild(narrowSidebar);
  narrowDoc.body.appendChild(narrowDialog);

  assert.equal(isSettingsOpen(narrowDoc), true);
  const narrowRoots = collectTranslationRoots(narrowDoc);
  assert.equal(narrowRoots.length, 1);
  assert.equal(narrowRoots[0], narrowDialog);
});

test("isExcludedElement and createDomApplier protect code, editors, input.value, textarea children, no-translate, and URLs", () => {
  const { api } = loadPreloadRuntime();
  const { isExcludedElement, createTranslator, createDomApplier } = api;

  const doc = new MockDocument();
  const modal = doc.createElement("div", {
    class: "settings-modal-container",
    "aria-label": "Settings",
  });
  doc.body.appendChild(modal);

  // 1. <code> and <pre>
  const codeEl = doc.createElement("code");
  const codeText = doc.createTextNode("General");
  codeEl.appendChild(codeText);
  modal.appendChild(codeEl);

  const preEl = doc.createElement("pre");
  const preText = doc.createTextNode("Close");
  preEl.appendChild(preText);
  modal.appendChild(preEl);

  // 2. <textarea>: attribute translates, child text untouched
  const textareaEl = doc.createElement("textarea", {
    placeholder: "Search shortcuts...",
    title: "Open Settings",
  });
  const textareaText = doc.createTextNode("General");
  textareaEl.appendChild(textareaText);
  modal.appendChild(textareaEl);

  // 3. <input>: placeholder translates, value property is NEVER read or written
  const inputEl = doc.createElement("input", {
    placeholder: "Filter resources...",
    "aria-label": "Enter target...",
  });
  let inputValueGetCount = 0;
  let inputValueSetCount = 0;
  let inputValueBacking = "General";
  Object.defineProperty(inputEl, "value", {
    get() {
      inputValueGetCount += 1;
      return inputValueBacking;
    },
    set(v) {
      inputValueSetCount += 1;
      inputValueBacking = v;
    },
  });
  modal.appendChild(inputEl);

  // 4. contenteditable="true" and contenteditable=""
  const ceTrueEl = doc.createElement("div", { contenteditable: "true" });
  const ceTrueText = doc.createTextNode("General");
  ceTrueEl.appendChild(ceTrueText);
  modal.appendChild(ceTrueEl);

  const ceEmptyEl = doc.createElement("div", { contenteditable: "" });
  const ceEmptyText = doc.createTextNode("Close");
  ceEmptyEl.appendChild(ceEmptyText);
  modal.appendChild(ceEmptyEl);

  // 5. .prism-code, .monaco-editor, [data-code-preview], [data-agy-no-translate="true"]
  const prismEl = doc.createElement("div", { class: "prism-code language-js" });
  const prismText = doc.createTextNode("Settings");
  prismEl.appendChild(prismText);
  modal.appendChild(prismEl);

  const monacoEl = doc.createElement("div", { class: "monaco-editor" });
  const monacoText = doc.createTextNode("Settings");
  monacoEl.appendChild(monacoText);
  modal.appendChild(monacoEl);

  const codePreviewEl = doc.createElement("div", { "data-code-preview": "" });
  const codePreviewText = doc.createTextNode("General");
  codePreviewEl.appendChild(codePreviewText);
  modal.appendChild(codePreviewEl);

  const noTranslateEl = doc.createElement("div", {
    "data-agy-no-translate": "true",
    title: "Open Settings",
  });
  const noTranslateText = doc.createTextNode("General");
  noTranslateEl.appendChild(noTranslateText);
  modal.appendChild(noTranslateEl);

  // 6. URL / file path text node
  const urlNode = doc.createTextNode("https://example.com");
  const pathNode = doc.createTextNode("C:\\Users\\alice\\project");
  const posixPathNode = doc.createTextNode("/etc/hosts");
  modal.appendChild(urlNode);
  modal.appendChild(pathNode);
  modal.appendChild(posixPathNode);

  // Normal translatable child button
  const closeBtn = doc.createElement("button", { "aria-label": "Close" });
  const closeBtnText = doc.createTextNode("Close");
  closeBtn.appendChild(closeBtnText);
  modal.appendChild(closeBtn);

  assert.equal(isExcludedElement(codeEl), true);
  assert.equal(isExcludedElement(preEl), true);
  assert.equal(isExcludedElement(textareaEl), true);
  assert.equal(isExcludedElement(ceTrueEl), true);
  assert.equal(isExcludedElement(ceEmptyEl), true);
  assert.equal(isExcludedElement(prismEl), true);
  assert.equal(isExcludedElement(monacoEl), true);
  assert.equal(isExcludedElement(codePreviewEl), true);
  assert.equal(isExcludedElement(noTranslateEl), true);
  assert.equal(isExcludedElement(inputEl), false);
  assert.equal(isExcludedElement(closeBtn), false);

  const translator = createTranslator({
    ...SAMPLE_DICT,
    patterns: [
      ...SAMPLE_DICT.patterns,
      { id: "any-test", regex: "^(https?://.+|C:\\\\.+|/.+)$", replace: "誤変換:$1" },
    ],
  });
  const applier = createDomApplier(translator);
  applier.applyToSubtree(modal);

  // Excluded elements untouched
  assert.equal(codeText.nodeValue, "General");
  assert.equal(preText.nodeValue, "Close");
  assert.equal(textareaText.nodeValue, "General");
  assert.equal(ceTrueText.nodeValue, "General");
  assert.equal(ceEmptyText.nodeValue, "Close");
  assert.equal(prismText.nodeValue, "Settings");
  assert.equal(monacoText.nodeValue, "Settings");
  assert.equal(codePreviewText.nodeValue, "General");
  assert.equal(noTranslateText.nodeValue, "General");
  assert.equal(noTranslateEl.getAttribute("title"), "Open Settings");
  assert.equal(urlNode.nodeValue, "https://example.com");
  assert.equal(pathNode.nodeValue, "C:\\Users\\alice\\project");
  assert.equal(posixPathNode.nodeValue, "/etc/hosts");

  // <textarea> & <input> attributes translated, input.value never touched or read
  assert.equal(textareaEl.getAttribute("placeholder"), "ショートカットを検索...");
  assert.equal(textareaEl.getAttribute("title"), "設定を開く");
  assert.equal(inputEl.getAttribute("placeholder"), "リソースを絞り込む...");
  assert.equal(inputEl.getAttribute("aria-label"), "対象を入力...");
  assert.equal(inputValueGetCount, 0);
  assert.equal(inputValueSetCount, 0);
  assert.equal(inputValueBacking, "General");

  // Normal child translated, modal container aria-label preserved
  assert.equal(modal.getAttribute("aria-label"), "Settings");
  assert.equal(closeBtn.getAttribute("aria-label"), "閉じる");
  assert.equal(closeBtnText.nodeValue, "閉じる");
});

test("createDomApplier prevents infinite loops on repeated scans and follows React re-renders", () => {
  const { api } = loadPreloadRuntime();
  const { createTranslator, createDomApplier } = api;

  const doc = new MockDocument();
  const modal = doc.createElement("div", { class: "settings-modal-container" });
  const btn = doc.createElement("button", { title: "Open Settings" });
  const textNode = doc.createTextNode("Sign Out");
  btn.appendChild(textNode);
  modal.appendChild(btn);
  doc.body.appendChild(modal);

  const translator = createTranslator(SAMPLE_DICT);
  const applier = createDomApplier(translator);

  // First scan translates textNode and attribute once
  applier.applyToSubtree(modal);
  assert.equal(textNode.nodeValue, "サインアウト");
  assert.equal(textNode.nodeValueSetCount, 1);
  assert.equal(btn.getAttribute("title"), "設定を開く");
  assert.equal(btn.setAttributeCounts.get("title"), 1);

  // Subsequent scans must NOT re-assign nodeValue or re-call setAttribute
  applier.applyToSubtree(modal);
  applier.applyToSubtree(modal);
  assert.equal(textNode.nodeValue, "サインアウト");
  assert.equal(textNode.nodeValueSetCount, 1);
  assert.equal(btn.setAttributeCounts.get("title"), 1);

  // Simulate React updating the same TextNode from translated text to new English text
  textNode.nodeValue = "Signing Out...";
  assert.equal(textNode.nodeValueSetCount, 2);

  applier.applyToSubtree(modal);
  assert.equal(textNode.nodeValue, "サインアウト中...");
  assert.equal(textNode.nodeValueSetCount, 3);

  // Repeated scan after re-render stays at 3
  applier.applyToSubtree(modal);
  assert.equal(textNode.nodeValueSetCount, 3);

  // Simulate React updating to an untranslatable email string
  textNode.nodeValue = "alice@example.com";
  applier.applyToSubtree(modal);
  assert.equal(textNode.nodeValue, "alice@example.com");
  assert.equal(textNode.nodeValueSetCount, 4);

  // Simulate React updating attribute back to English
  btn.setAttribute("title", "Close");
  applier.applyToSubtree(modal);
  assert.equal(btn.getAttribute("title"), "閉じる");
  assert.equal(btn.setAttributeCounts.get("title"), 3); // initial(1) + React(2) + translate(3)
  applier.applyToSubtree(modal);
  assert.equal(btn.setAttributeCounts.get("title"), 3);
});

test("installSettingsTranslator enforces top-frame, origin, IPC payload checks, deferred DOMContentLoaded, rAF batching, and takeRecords", async () => {
  const { api } = loadPreloadRuntime();
  const { installSettingsTranslator } = api;

  // 1. Non-top frame rejected before IPC
  let ipcCallCount = 0;
  const rejectedFrameResult = installSettingsTranslator({
    window: { top: { id: "top" }, self: { id: "iframe" }, location: { protocol: "https:", hostname: "127.0.0.1" } },
    document: new MockDocument(),
    ipcRenderer: {
      sendSync: () => {
        ipcCallCount += 1;
        return SAMPLE_DICT;
      },
    },
  });
  assert.equal(rejectedFrameResult, false);
  assert.equal(ipcCallCount, 0);

  // 2. External origin rejected before IPC
  const rejectedOriginResult = installSettingsTranslator({
    window: { top: undefined, self: undefined, location: { protocol: "https:", hostname: "example.com", href: "https://example.com/" } },
    document: new MockDocument(),
    ipcRenderer: {
      sendSync: () => {
        ipcCallCount += 1;
        return SAMPLE_DICT;
      },
    },
  });
  assert.equal(rejectedOriginResult, false);
  assert.equal(ipcCallCount, 0);

  // 3. Failed IPC payload (ok: false) disables translator cleanly
  const docFailed = new MockDocument();
  const MockMOFailed = createMockMutationObserverClass(docFailed);
  const failedIpcResult = installSettingsTranslator({
    window: { top: null, self: null, location: { protocol: "https:", hostname: "127.0.0.1", href: "https://127.0.0.1:54321/" } },
    document: docFailed,
    MutationObserver: MockMOFailed,
    ipcRenderer: {
      sendSync: (channel) => {
        assert.equal(channel, "agy-settings-ja:get-dict-sync");
        return { ok: false, exact: {}, patterns: [] };
      },
    },
  });
  assert.equal(failedIpcResult, false);
  assert.equal(MockMOFailed.createdObservers.length, 0);

  // 4. Deferred documentElement (DOMContentLoaded + load) + rAF batching + takeRecords
  const docDeferred = new MockDocument({ createHtmlRoot: false });
  const MockMODeferred = createMockMutationObserverClass(docDeferred);
  const rafQueue = [];
  const topWin = {};
  topWin.top = topWin;
  topWin.self = topWin;
  topWin.location = { protocol: "http:", hostname: "localhost", href: "http://localhost:3000/" };
  const winListeners = new Map();
  topWin.addEventListener = (type, fn) => {
    if (!winListeners.has(type)) winListeners.set(type, new Set());
    winListeners.get(type).add(fn);
  };
  topWin.removeEventListener = (type, fn) => {
    winListeners.get(type)?.delete(fn);
  };

  const handle = installSettingsTranslator({
    window: topWin,
    document: docDeferred,
    MutationObserver: MockMODeferred,
    requestAnimationFrame: (cb) => {
      rafQueue.push(cb);
      return rafQueue.length;
    },
    ipcRenderer: {
      sendSync: () => SAMPLE_DICT,
    },
  });

  assert.ok(handle);
  assert.equal(MockMODeferred.createdObservers.length, 0);

  // Create documentElement and fire DOMContentLoaded
  docDeferred.initDocumentElement();
  const modal = docDeferred.createElement("div", { class: "settings-modal-container" });
  const label = docDeferred.createTextNode("General");
  modal.appendChild(label);
  docDeferred.body.appendChild(modal);

  docDeferred.dispatchEvent("DOMContentLoaded");
  assert.equal(MockMODeferred.createdObservers.length, 1);
  const observer = MockMODeferred.createdObservers[0];
  assert.equal(observer.observed[0].target, docDeferred.documentElement);
  assert.deepEqual(JSON.parse(JSON.stringify(observer.observed[0].options)), {
    childList: true,
    subtree: true,
    characterData: true,
    attributes: true,
    attributeFilter: ["placeholder", "aria-label", "title", "aria-hidden", "class"],
  });

  // Batching: flush queued rAF -> translates and clears self-mutation records via takeRecords()
  assert.equal(rafQueue.length, 1);
  rafQueue.shift()();
  assert.equal(label.nodeValue, "一般");
  assert.equal(observer.takeRecordsCallCount, 1);
  assert.equal(observer.records.length, 0);

  // Multiple mutations in one tick trigger only 1 scheduled rAF
  const itemA = docDeferred.createTextNode("Close");
  const itemB = docDeferred.createTextNode("Sign Out");
  modal.appendChild(itemA);
  modal.appendChild(itemB);
  observer.flushToCallback();
  observer.flushToCallback();
  assert.equal(rafQueue.length, 1);

  rafQueue.shift()();
  assert.equal(itemA.nodeValue, "閉じる");
  assert.equal(itemB.nodeValue, "サインアウト");
  assert.equal(observer.takeRecordsCallCount, 2);
  assert.equal(observer.records.length, 0);

  // Window load event schedules scan cleanly
  for (const fn of winListeners.get("load") || []) {
    fn({ type: "load" });
  }
  assert.equal(rafQueue.length, 1);
  rafQueue.shift()();

  handle.disconnect();
  assert.equal(observer.disconnected, true);

  // 5. queueMicrotask fallback when requestAnimationFrame is unavailable, plus about:blank location
  const docMicro = new MockDocument();
  const MockMOMicro = createMockMutationObserverClass(docMicro);
  const microModal = docMicro.createElement("div", { class: "settings-modal-container" });
  const microLabel = docMicro.createTextNode("Settings");
  microModal.appendChild(microLabel);
  docMicro.body.appendChild(microModal);

  const microHandle = installSettingsTranslator({
    window: { location: { protocol: "about:", href: "about:blank" } },
    document: docMicro,
    MutationObserver: MockMOMicro,
    requestAnimationFrame: null,
    ipcRenderer: {
      sendSync: () => SAMPLE_DICT,
    },
  });
  assert.ok(microHandle);
  await new Promise((resolve) => queueMicrotask(resolve));
  assert.equal(microLabel.nodeValue, "設定");
  microHandle.disconnect();

  // 6. Empty href location permitted, file:// protocol rejected, and isApplying blocks synchronous re-entry
  const rejectedFileOrigin = installSettingsTranslator({
    window: { location: { protocol: "file:", href: "file:///C:/index.html" } },
    document: new MockDocument(),
    ipcRenderer: {
      sendSync: () => {
        ipcCallCount += 1;
        return SAMPLE_DICT;
      },
    },
  });
  assert.equal(rejectedFileOrigin, false);
  assert.equal(ipcCallCount, 0);

  const docSyncGuard = new MockDocument();
  const syncModal = docSyncGuard.createElement("div", { class: "settings-modal-container" });
  const syncLabel = docSyncGuard.createTextNode("General");
  syncModal.appendChild(syncLabel);
  docSyncGuard.body.appendChild(syncModal);

  const syncRafQueue = [];
  class SyncNotifyingObserver {
    constructor(cb) {
      this.cb = cb;
      this.records = [];
      docSyncGuard._observers.push(this);
    }
    observe() {}
    disconnect() {}
    takeRecords() {
      this.records.length = 0;
      return [];
    }
    _enqueueIfObserved(record) {
      this.records.push(record);
      // Simulate synchronous observer callback firing during applyToSubtree
      this.cb([record], this);
    }
  }

  const syncGuardHandle = installSettingsTranslator({
    window: { location: { href: "" } },
    document: docSyncGuard,
    MutationObserver: SyncNotifyingObserver,
    requestAnimationFrame: (cb) => {
      syncRafQueue.push(cb);
      return syncRafQueue.length;
    },
    ipcRenderer: {
      sendSync: () => SAMPLE_DICT,
    },
  });
  assert.ok(syncGuardHandle);
  assert.equal(syncRafQueue.length, 1);
  syncRafQueue.shift()();
  assert.equal(syncLabel.nodeValue, "一般");
  // Synchronous callback during applyToSubtree was blocked by isApplying guard -> no new rAF queued!
  assert.equal(syncRafQueue.length, 0);
  syncGuardHandle.disconnect();
});
