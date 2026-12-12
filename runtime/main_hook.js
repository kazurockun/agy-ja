;(() => {
  "use strict";

  const PATCH_VERSION = "__AGY_PATCH_VERSION__";
  const PRIMARY_DICT_PATH = "__AGY_PRIMARY_DICT_PATH__";
  const IPC_CHANNEL = "agy-settings-ja:get-dict-sync";
  const DICT_ENV_VAR = "ANTIGRAVITY_SETTINGS_JA_DICT";
  const FALLBACK_DIR_NAME = "antigravity-settings-ja";
  const FALLBACK_FILE_NAME = "settings-ja.json";
  const UNREPLACED_PRIMARY_SENTINEL = "__" + "AGY_PRIMARY_DICT_PATH__";
  const LOCAL_ORIGIN_RE = /^https?:\/\/(127\.0\.0\.1|localhost)(:\d+)?(\/|$)/;

  /**
   * ランタイム環境に応じて CommonJS モジュールを安全に読み込む。
   * Electron 外（単体 Node.js 等）で `electron` が存在しない場合も例外を送出しない。
   */
  function tryRequire(name) {
    try {
      if (typeof require === "function") {
        return require(name);
      }
    } catch {
      return null;
    }
    return null;
  }

  function isPlainObject(value) {
    return value !== null && typeof value === "object" && !Array.isArray(value);
  }

  function makeFailurePayload(patchVersion, errorMessage) {
    return {
      ok: false,
      sourcePath: null,
      patchVersion: patchVersion ?? PATCH_VERSION,
      dictVersion: "",
      exact: {},
      patterns: [],
      error: errorMessage,
    };
  }

  /**
   * 同期 IPC リクエストの送信元がローカル Hub のメインフレームであるか検証する。
   */
  function isAllowedSender(event) {
    try {
      const sender = event?.sender;
      const frame = event?.senderFrame;
      if (!sender || sender.isDestroyed?.()) {
        return false;
      }
      if (sender.getType?.() === "webview") {
        return false;
      }
      if (frame && sender.mainFrame && frame !== sender.mainFrame) {
        return false;
      }
      const url = String(frame?.url || sender.getURL?.() || "");
      return url === "" || url === "about:blank" || LOCAL_ORIGIN_RE.test(url);
    } catch {
      return false;
    }
  }

  /**
   * 翻訳辞書の探索候補パスを優先順位付き（環境変数 > 一次パス > resources フォールバック）で解決し、重複を除去して返す。
   */
  function resolveCandidatePaths({
    env = typeof process !== "undefined" ? process.env : undefined,
    primaryDictPath = PRIMARY_DICT_PATH,
    resourcesPath = typeof process !== "undefined" ? process.resourcesPath : undefined,
    pathModule = null,
  } = {}) {
    const resolvedPath = pathModule || tryRequire("path");
    const candidates = [];
    const seen = new Set();

    const addCandidate = (raw) => {
      if (typeof raw !== "string") {
        return;
      }
      const trimmed = raw.trim();
      if (!trimmed) {
        return;
      }
      const normKey =
        resolvedPath && typeof resolvedPath.normalize === "function"
          ? resolvedPath.normalize(trimmed)
          : trimmed;
      if (seen.has(normKey)) {
        return;
      }
      seen.add(normKey);
      candidates.push(trimmed);
    };

    if (env && typeof env === "object") {
      addCandidate(env[DICT_ENV_VAR]);
    }

    if (
      typeof primaryDictPath === "string" &&
      primaryDictPath.trim() !== "" &&
      primaryDictPath.trim() !== UNREPLACED_PRIMARY_SENTINEL
    ) {
      addCandidate(primaryDictPath);
    }

    if (typeof resourcesPath === "string" && resourcesPath.trim() !== "") {
      const trimmedResources = resourcesPath.trim();
      const fallbackPath =
        resolvedPath && typeof resolvedPath.join === "function"
          ? resolvedPath.join(trimmedResources, FALLBACK_DIR_NAME, FALLBACK_FILE_NAME)
          : `${trimmedResources}/${FALLBACK_DIR_NAME}/${FALLBACK_FILE_NAME}`;
      addCandidate(fallbackPath);
    }

    return candidates;
  }

  /**
   * 候補パスを順に探索し、スキーマ検証を通過した最初の翻訳辞書ペイロードを返す。
   * 破損・検証失敗時は警告を出して次候補へフォールバックし、全滅時も例外を送出しない。
   */
  function loadDictionaryPayload(options = {}) {
    const opts = options && typeof options === "object" ? options : {};
    const patchVersion = opts.patchVersion ?? PATCH_VERSION;
    const fsModule = opts.fsModule || tryRequire("fs");
    const warn =
      typeof opts.logger?.warn === "function"
        ? opts.logger.warn.bind(opts.logger)
        : typeof console !== "undefined" && typeof console.warn === "function"
          ? console.warn.bind(console)
          : () => {};

    if (
      !fsModule ||
      typeof fsModule.existsSync !== "function" ||
      typeof fsModule.readFileSync !== "function"
    ) {
      return makeFailurePayload(patchVersion, "File system module is unavailable.");
    }

    let candidates;
    try {
      candidates = resolveCandidatePaths(opts);
    } catch (err) {
      const message = err instanceof Error ? err.message : String(err);
      return makeFailurePayload(patchVersion, message);
    }

    let lastError = "";
    for (const candidatePath of candidates) {
      try {
        if (!fsModule.existsSync(candidatePath)) {
          continue;
        }
        const raw = fsModule.readFileSync(candidatePath, "utf8");
        const parsed = JSON.parse(raw);
        if (!isPlainObject(parsed)) {
          throw new Error("Dictionary root must be a JSON object.");
        }
        if (!isPlainObject(parsed.exact)) {
          throw new Error("Dictionary 'exact' field must be a JSON object.");
        }
        if (parsed.patterns !== undefined && !Array.isArray(parsed.patterns)) {
          throw new Error("Dictionary 'patterns' field must be an array when present.");
        }
        const dictVersion = String(parsed.meta?.version || "");
        const patterns = parsed.patterns === undefined ? [] : parsed.patterns;
        return {
          ok: true,
          sourcePath: candidatePath,
          patchVersion,
          dictVersion,
          exact: parsed.exact,
          patterns,
        };
      } catch (err) {
        const message = err instanceof Error ? err.message : String(err);
        lastError = `${candidatePath}: ${message}`;
        warn(`[agy-settings-ja] Failed to load dictionary from ${candidatePath}: ${message}`);
      }
    }

    if (!lastError) {
      lastError =
        candidates.length === 0
          ? "No dictionary candidate paths resolved."
          : `Dictionary file not found in candidates: ${candidates.join(", ")}`;
    }
    return makeFailurePayload(patchVersion, lastError);
  }

  /**
   * Electron メインプロセスへ同期 IPC ハンドラを冪等登録する。
   */
  function registerMainHook(deps = {}) {
    try {
      const safeDeps = deps && typeof deps === "object" ? deps : {};
      const electronModule = safeDeps.ipcMain ? null : tryRequire("electron");
      const ipcMain = safeDeps.ipcMain || electronModule?.ipcMain;
      if (!ipcMain || typeof ipcMain.on !== "function") {
        return false;
      }

      if (typeof ipcMain.removeAllListeners === "function") {
        ipcMain.removeAllListeners(IPC_CHANNEL);
      }

      const patchVersion = safeDeps.patchVersion ?? PATCH_VERSION;

      ipcMain.on(IPC_CHANNEL, (event) => {
        try {
          if (!isAllowedSender(event)) {
            if (event && typeof event === "object") {
              event.returnValue = null;
            }
            return;
          }
          const payload = loadDictionaryPayload({
            env: safeDeps.env,
            primaryDictPath: safeDeps.primaryDictPath,
            resourcesPath: safeDeps.resourcesPath,
            fsModule: safeDeps.fsModule,
            pathModule: safeDeps.pathModule,
            patchVersion,
            logger: safeDeps.logger,
          });
          if (event && typeof event === "object") {
            event.returnValue = payload;
          }
        } catch (err) {
          const message = err instanceof Error ? err.message : String(err);
          if (event && typeof event === "object") {
            event.returnValue = makeFailurePayload(patchVersion, message);
          }
        }
      });

      return true;
    } catch {
      return false;
    }
  }

  if (globalThis.__AGY_SETTINGS_JA_TEST_EXPORTS__) {
    globalThis.__AGY_SETTINGS_JA_TEST_EXPORTS__.mainHook = {
      resolveCandidatePaths,
      loadDictionaryPayload,
      isAllowedSender,
      registerMainHook,
    };
  }

  if (!globalThis.__AGY_SETTINGS_JA_NO_AUTO_INIT__) {
    registerMainHook();
  }
})();
