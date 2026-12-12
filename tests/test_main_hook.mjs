import test from "node:test";
import assert from "node:assert/strict";
import fs from "node:fs";
import os from "node:os";
import path from "node:path";
import vm from "node:vm";
import { createRequire } from "node:module";
import { fileURLToPath } from "node:url";

const __filename = fileURLToPath(import.meta.url);
const __dirname = path.dirname(__filename);
const MAIN_HOOK_PATH = path.resolve(__dirname, "..", "runtime", "main_hook.js");
const IPC_CHANNEL = "agy-settings-ja:get-dict-sync";
const DICT_ENV_VAR = "ANTIGRAVITY_SETTINGS_JA_DICT";

function loadMainHookExports() {
  const require = createRequire(import.meta.url);
  const resolved = require.resolve(MAIN_HOOK_PATH);
  delete require.cache[resolved];

  const prevNoAutoInit = globalThis.__AGY_SETTINGS_JA_NO_AUTO_INIT__;
  const prevExports = globalThis.__AGY_SETTINGS_JA_TEST_EXPORTS__;
  globalThis.__AGY_SETTINGS_JA_NO_AUTO_INIT__ = true;
  globalThis.__AGY_SETTINGS_JA_TEST_EXPORTS__ = {};

  try {
    require(resolved);
    return globalThis.__AGY_SETTINGS_JA_TEST_EXPORTS__.mainHook;
  } finally {
    if (prevNoAutoInit === undefined) {
      delete globalThis.__AGY_SETTINGS_JA_NO_AUTO_INIT__;
    } else {
      globalThis.__AGY_SETTINGS_JA_NO_AUTO_INIT__ = prevNoAutoInit;
    }
    if (prevExports === undefined) {
      delete globalThis.__AGY_SETTINGS_JA_TEST_EXPORTS__;
    } else {
      globalThis.__AGY_SETTINGS_JA_TEST_EXPORTS__ = prevExports;
    }
  }
}

function createMockIpcMain() {
  const listeners = new Map();
  const removeCalls = [];

  return {
    listeners,
    removeCalls,
    removeAllListeners(channel) {
      removeCalls.push(channel);
      listeners.delete(channel);
    },
    on(channel, handler) {
      const existing = listeners.get(channel) ?? [];
      existing.push(handler);
      listeners.set(channel, existing);
    },
    emitSync(channel, event) {
      const handlers = listeners.get(channel) ?? [];
      for (const handler of handlers) {
        handler(event);
      }
      return event;
    },
  };
}

function makeSenderEvent({
  url = "https://127.0.0.1:54321/",
  frameUrl = undefined,
  type = "window",
  destroyed = false,
  subframe = false,
} = {}) {
  const mainFrame = { url: frameUrl ?? url };
  const senderFrame = subframe ? { url: frameUrl ?? url } : mainFrame;
  return {
    senderFrame,
    sender: {
      mainFrame,
      isDestroyed: () => destroyed,
      getType: () => type,
      getURL: () => url,
    },
  };
}

const {
  resolveCandidatePaths,
  loadDictionaryPayload,
  isAllowedSender,
  registerMainHook,
} = loadMainHookExports();

test("resolveCandidatePaths enforces priority order, trims env, excludes sentinel, and deduplicates", () => {
  const envPath = path.join("E:", "custom", "env-dict.json");
  const primaryPath = path.join("E:", "repo", "dict", "settings-ja.json");
  const resourcesDir = path.join("C:", "ProgramFiles", "antigravity", "resources");
  const expectedFallback = path.join(resourcesDir, "antigravity-settings-ja", "settings-ja.json");

  const ordered = resolveCandidatePaths({
    env: { [DICT_ENV_VAR]: `  ${envPath}  ` },
    primaryDictPath: primaryPath,
    resourcesPath: resourcesDir,
  });
  assert.deepEqual(ordered, [envPath, primaryPath, expectedFallback]);

  // Unreplaced placeholder sentinel and blank env must be excluded
  const withoutPrimary = resolveCandidatePaths({
    env: { [DICT_ENV_VAR]: "   " },
    primaryDictPath: "__" + "AGY_PRIMARY_DICT_PATH__",
    resourcesPath: resourcesDir,
  });
  assert.deepEqual(withoutPrimary, [expectedFallback]);

  // Duplicate paths (including slash differences) must be deduplicated keeping highest priority
  const fallbackWithPosixSlashes = expectedFallback.replace(/\\/g, "/");
  const deduped = resolveCandidatePaths({
    env: { [DICT_ENV_VAR]: primaryPath },
    primaryDictPath: fallbackWithPosixSlashes,
    resourcesPath: resourcesDir,
  });
  assert.deepEqual(deduped, [primaryPath, fallbackWithPosixSlashes]);

  const exactDup = resolveCandidatePaths({
    env: { [DICT_ENV_VAR]: expectedFallback },
    primaryDictPath: expectedFallback,
    resourcesPath: resourcesDir,
  });
  assert.deepEqual(exactDup, [expectedFallback]);
});

test("loadDictionaryPayload falls back on corrupted JSON/schema and returns safe error when all fail", () => {
  const tmpDir = fs.mkdtempSync(path.join(os.tmpdir(), "agy-main-hook-fallback-"));
  try {
    const primaryPath = path.join(tmpDir, "primary.json");
    const resourcesDir = path.join(tmpDir, "resources");
    const fallbackPath = path.join(resourcesDir, "antigravity-settings-ja", "settings-ja.json");
    fs.mkdirSync(path.dirname(fallbackPath), { recursive: true });

    // Corrupted JSON at primary -> must warn and fall back to resources dict
    fs.writeFileSync(primaryPath, "{ invalid json !!!", "utf8");
    fs.writeFileSync(
      fallbackPath,
      JSON.stringify({
        meta: { version: "1.2.3" },
        exact: { Settings: "設定" },
        patterns: [{ id: "p1", regex: "^General$", replace: "一般" }],
      }),
      "utf8",
    );

    const warnings = [];
    const logger = { warn: (msg) => warnings.push(msg) };

    const fallbackPayload = loadDictionaryPayload({
      env: {},
      primaryDictPath: primaryPath,
      resourcesPath: resourcesDir,
      patchVersion: "1.0.0",
      logger,
    });

    assert.equal(fallbackPayload.ok, true);
    assert.equal(fallbackPayload.sourcePath, fallbackPath);
    assert.equal(fallbackPayload.patchVersion, "1.0.0");
    assert.equal(fallbackPayload.dictVersion, "1.2.3");
    assert.deepEqual(fallbackPayload.exact, { Settings: "設定" });
    assert.equal(fallbackPayload.patterns.length, 1);
    assert.equal(warnings.length, 1);

    // Invalid schema (exact is an array, patterns missing on fallback)
    fs.writeFileSync(primaryPath, JSON.stringify({ exact: ["bad"] }), "utf8");
    fs.writeFileSync(fallbackPath, JSON.stringify({ exact: { General: "一般" } }), "utf8");

    const schemaFallbackPayload = loadDictionaryPayload({
      env: {},
      primaryDictPath: primaryPath,
      resourcesPath: resourcesDir,
      patchVersion: "1.0.0",
      logger,
    });
    assert.equal(schemaFallbackPayload.ok, true);
    assert.equal(schemaFallbackPayload.sourcePath, fallbackPath);
    assert.equal(schemaFallbackPayload.dictVersion, "");
    assert.deepEqual(schemaFallbackPayload.exact, { General: "一般" });
    assert.deepEqual(schemaFallbackPayload.patterns, []);

    // All candidates missing -> safe failure payload without throwing
    const missingPayload = loadDictionaryPayload({
      env: {},
      primaryDictPath: path.join(tmpDir, "missing1.json"),
      resourcesPath: path.join(tmpDir, "missing-resources"),
      patchVersion: "1.0.0",
      logger,
    });
    assert.equal(missingPayload.ok, false);
    assert.equal(missingPayload.sourcePath, null);
    assert.equal(missingPayload.patchVersion, "1.0.0");
    assert.equal(missingPayload.dictVersion, "");
    assert.deepEqual(missingPayload.exact, {});
    assert.deepEqual(missingPayload.patterns, []);
    assert.equal(typeof missingPayload.error, "string");
    assert.ok(missingPayload.error.length > 0);
  } finally {
    fs.rmSync(tmpDir, { recursive: true, force: true });
  }
});

test("isAllowedSender permits local hub main frames and blocks webviews, subframes, external URLs, and destroyed senders", () => {
  assert.equal(isAllowedSender(makeSenderEvent({ url: "https://127.0.0.1:54321/" })), true);
  assert.equal(isAllowedSender(makeSenderEvent({ url: "http://localhost:3000/" })), true);
  assert.equal(isAllowedSender(makeSenderEvent({ url: "http://localhost" })), true);
  assert.equal(isAllowedSender(makeSenderEvent({ url: "about:blank" })), true);
  assert.equal(isAllowedSender(makeSenderEvent({ url: "" })), true);

  assert.equal(
    isAllowedSender(makeSenderEvent({ url: "https://127.0.0.1:54321/", type: "webview" })),
    false,
  );
  assert.equal(
    isAllowedSender(makeSenderEvent({ url: "https://127.0.0.1:54321/", subframe: true })),
    false,
  );
  assert.equal(isAllowedSender(makeSenderEvent({ url: "https://example.com/" })), false);
  assert.equal(
    isAllowedSender(
      makeSenderEvent({
        url: "https://127.0.0.1:54321/",
        frameUrl: "https://example.com/embed",
      }),
    ),
    false,
  );
  assert.equal(
    isAllowedSender(makeSenderEvent({ url: "https://127.0.0.1.evil.com/" })),
    false,
  );
  assert.equal(
    isAllowedSender(makeSenderEvent({ url: "https://127.0.0.1:54321/", destroyed: true })),
    false,
  );
  assert.equal(isAllowedSender(null), false);
  assert.equal(isAllowedSender({}), false);
});

test("registerMainHook deduplicates listener registration, enforces sender check, and serves live dictionary updates", () => {
  const tmpDir = fs.mkdtempSync(path.join(os.tmpdir(), "agy-main-hook-ipc-"));
  try {
    const dictPath = path.join(tmpDir, "settings-ja.json");
    fs.writeFileSync(
      dictPath,
      JSON.stringify({
        meta: { version: "1.0.0" },
        exact: { General: "一般" },
        patterns: [],
      }),
      "utf8",
    );

    const mockIpc = createMockIpcMain();
    registerMainHook({
      ipcMain: mockIpc,
      env: {},
      primaryDictPath: dictPath,
      resourcesPath: null,
      patchVersion: "1.0.0",
    });
    // Registering a second time must removeAllListeners first and keep exactly 1 listener
    registerMainHook({
      ipcMain: mockIpc,
      env: {},
      primaryDictPath: dictPath,
      resourcesPath: null,
      patchVersion: "1.0.0",
    });

    assert.deepEqual(mockIpc.removeCalls, [IPC_CHANNEL, IPC_CHANNEL]);
    assert.equal((mockIpc.listeners.get(IPC_CHANNEL) ?? []).length, 1);

    // Rejected sender gets null
    const deniedEvent = makeSenderEvent({ url: "https://example.com/" });
    mockIpc.emitSync(IPC_CHANNEL, deniedEvent);
    assert.equal(deniedEvent.returnValue, null);

    // Allowed sender gets v1 dictionary
    const allowedEvent1 = makeSenderEvent({ url: "https://127.0.0.1:54321/" });
    mockIpc.emitSync(IPC_CHANNEL, allowedEvent1);
    assert.equal(allowedEvent1.returnValue.ok, true);
    assert.equal(allowedEvent1.returnValue.dictVersion, "1.0.0");
    assert.equal(allowedEvent1.returnValue.exact.General, "一般");

    // Update dictionary on disk without repacking or re-registering hook
    fs.writeFileSync(
      dictPath,
      JSON.stringify({
        meta: { version: "1.0.1" },
        exact: { General: "全般", Appearance: "外観" },
        patterns: [],
      }),
      "utf8",
    );

    const allowedEvent2 = makeSenderEvent({ url: "http://localhost:3000/" });
    mockIpc.emitSync(IPC_CHANNEL, allowedEvent2);
    assert.equal(allowedEvent2.returnValue.ok, true);
    assert.equal(allowedEvent2.returnValue.dictVersion, "1.0.1");
    assert.equal(allowedEvent2.returnValue.exact.General, "全般");
    assert.equal(allowedEvent2.returnValue.exact.Appearance, "外観");

    // Unexpected error inside handler returns safe failure payload rather than crashing main process
    const throwingIpc = createMockIpcMain();
    registerMainHook({
      ipcMain: throwingIpc,
      env: {
        get [DICT_ENV_VAR]() {
          throw new Error("boom-env");
        },
      },
      primaryDictPath: dictPath,
      resourcesPath: null,
      patchVersion: "1.0.0",
    });
    const boomEvent = makeSenderEvent({ url: "https://127.0.0.1:54321/" });
    throwingIpc.emitSync(IPC_CHANNEL, boomEvent);
    assert.equal(boomEvent.returnValue.ok, false);
    assert.match(boomEvent.returnValue.error, /boom-env/);
  } finally {
    fs.rmSync(tmpDir, { recursive: true, force: true });
  }
});

test("main_hook.js executes safely without electron, preserves module.exports, and survives placeholder replacement", () => {
  const source = fs.readFileSync(MAIN_HOOK_PATH, "utf8");
  assert.ok(source.includes('"__AGY_PATCH_VERSION__"'));
  assert.ok(source.includes('"__AGY_PRIMARY_DICT_PATH__"'));

  // 1. Evaluate with auto-init enabled in a context where require("electron") throws (like bare Node)
  const moduleStub = { exports: { originalMainExport: true } };
  const bareSandbox = {
    module: moduleStub,
    exports: moduleStub.exports,
    require(name) {
      if (name === "electron") {
        throw new Error("Cannot find module 'electron'");
      }
      if (name === "fs") return fs;
      if (name === "path") return path;
      throw new Error(`Unexpected require: ${name}`);
    },
    process,
    console,
    globalThis: undefined,
  };
  bareSandbox.globalThis = bareSandbox;

  assert.doesNotThrow(() => {
    vm.runInNewContext(source, bareSandbox);
  });
  assert.deepEqual(moduleStub.exports, { originalMainExport: true });

  // 2. Simulate patcher.py placeholder replacement (replaceAll with JSON.stringify)
  const tmpDir = fs.mkdtempSync(path.join(os.tmpdir(), "agy-main-hook-patched-"));
  try {
    const primaryDictPath = path.join(tmpDir, "dict", "settings-ja.json");
    fs.mkdirSync(path.dirname(primaryDictPath), { recursive: true });
    fs.writeFileSync(
      primaryDictPath,
      JSON.stringify({
        meta: { version: "2.0.0" },
        exact: { Browser: "ブラウザ" },
      }),
      "utf8",
    );

    const patchedSource = source
      .replaceAll('"__AGY_PATCH_VERSION__"', JSON.stringify("1.0.0"))
      .replaceAll('"__AGY_PRIMARY_DICT_PATH__"', JSON.stringify(primaryDictPath));

    const mockIpc = createMockIpcMain();
    const patchedSandbox = {
      module: { exports: {} },
      exports: {},
      require(name) {
        if (name === "electron") return { ipcMain: mockIpc };
        if (name === "fs") return fs;
        if (name === "path") return path;
        throw new Error(`Unexpected require: ${name}`);
      },
      process: { env: {}, resourcesPath: undefined },
      console,
      globalThis: undefined,
    };
    patchedSandbox.globalThis = patchedSandbox;

    vm.runInNewContext(patchedSource, patchedSandbox);
    assert.equal((mockIpc.listeners.get(IPC_CHANNEL) ?? []).length, 1);

    const evt = makeSenderEvent({ url: "https://127.0.0.1:12345/" });
    mockIpc.emitSync(IPC_CHANNEL, evt);
    assert.equal(evt.returnValue.ok, true);
    assert.equal(evt.returnValue.patchVersion, "1.0.0");
    assert.equal(evt.returnValue.dictVersion, "2.0.0");
    assert.equal(evt.returnValue.sourcePath, primaryDictPath);
    assert.equal(evt.returnValue.exact.Browser, "ブラウザ");
  } finally {
    fs.rmSync(tmpDir, { recursive: true, force: true });
  }
});
