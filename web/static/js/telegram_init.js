(function (globalScope) {
  const OBWAK_TG_INIT_STORAGE_KEY = "__obwak_tg_init_data";

  function _readSessionStorage(key) {
    try {
      return globalScope.sessionStorage ? globalScope.sessionStorage.getItem(key) : "";
    } catch (_) {
      return "";
    }
  }

  function _writeSessionStorage(key, value) {
    try {
      if (globalScope.sessionStorage && value) {
        globalScope.sessionStorage.setItem(key, value);
      }
    } catch (_) {}
  }

  function _extractFromParamsString(raw) {
    try {
      const clean = String(raw || "").replace(/^[?#]/, "");
      if (!clean) return "";
      const params = new URLSearchParams(clean);
      const val = params.get("tgWebAppData");
      return typeof val === "string" && val.trim().length > 0 ? val.trim() : "";
    } catch (_) {
      return "";
    }
  }

  function _persistInitData(val) {
    if (typeof val === "string" && val.trim().length > 0) {
      _writeSessionStorage(OBWAK_TG_INIT_STORAGE_KEY, val.trim());
    }
  }

  function getTelegramInitData() {
    try {
      const direct = globalScope.Telegram && globalScope.Telegram.WebApp && globalScope.Telegram.WebApp.initData;
      if (typeof direct === "string" && direct.trim().length > 0) {
        const clean = direct.trim();
        _persistInitData(clean);
        return clean;
      }
    } catch (_) {}

    const fromHash = _extractFromParamsString(globalScope.location && globalScope.location.hash);
    if (fromHash) {
      _persistInitData(fromHash);
      return fromHash;
    }

    const fromSearch = _extractFromParamsString(globalScope.location && globalScope.location.search);
    if (fromSearch) {
      _persistInitData(fromSearch);
      return fromSearch;
    }

    try {
      const raw = _readSessionStorage("__telegram__initParams");
      if (raw) {
        const parsed = JSON.parse(raw);
        if (parsed && typeof parsed.tgWebAppData === "string" && parsed.tgWebAppData.trim().length > 0) {
          const clean = parsed.tgWebAppData.trim();
          _persistInitData(clean);
          return clean;
        }
      }
    } catch (_) {}

    const fromBackup = _readSessionStorage(OBWAK_TG_INIT_STORAGE_KEY);
    if (typeof fromBackup === "string" && fromBackup.trim().length > 0) {
      return fromBackup.trim();
    }

    return "";
  }

  function isTelegramMiniAppContext() {
    try {
      const webApp = globalScope.Telegram && globalScope.Telegram.WebApp;
      if (webApp) {
        const platform = String(webApp.platform || "").trim().toLowerCase();
        if (platform && platform !== "unknown") return true;
        if (typeof webApp.initData === "string" && webApp.initData.trim().length > 0) return true;
      }
    } catch (_) {}

    try {
      if (globalScope.TelegramWebviewProxy) return true;
      if (globalScope.external && typeof globalScope.external.notify === "function") return true;
    } catch (_) {}

    try {
      const hashStr = String((globalScope.location && globalScope.location.hash) || "");
      const searchStr = String((globalScope.location && globalScope.location.search) || "");
      if (/(?:^|[?&#])tgWebApp(?:Data|Platform|Version)=/i.test(hashStr) || /(?:^|[?&#])tgWebApp(?:Data|Platform|Version)=/i.test(searchStr)) {
        return true;
      }
    } catch (_) {}

    try {
      const rawParams = _readSessionStorage("__telegram__initParams");
      if (rawParams) {
        const parsed = JSON.parse(rawParams);
        if (parsed && (parsed.tgWebAppData || parsed.tgWebAppPlatform)) return true;
      }
    } catch (_) {}

    if (_readSessionStorage(OBWAK_TG_INIT_STORAGE_KEY)) return true;

    try {
      const ua = String((globalScope.navigator && globalScope.navigator.userAgent) || "");
      if (/Telegram/i.test(ua)) return true;
    } catch (_) {}

    return false;
  }

  function reloadMiniAppPreservingContext() {
    try {
      if (isTelegramMiniAppContext()) {
        try {
          globalScope.localStorage && globalScope.localStorage.removeItem("prison_admin_token");
          globalScope.localStorage && globalScope.localStorage.removeItem("admin_token");
        } catch (_) {}
      }
      const currentInit = getTelegramInitData();
      _persistInitData(currentInit);
      if (globalScope.location && globalScope.location.href) {
        const nextUrl = new URL(globalScope.location.href);
        nextUrl.searchParams.set("_r", String(Date.now()));
        globalScope.location.replace(nextUrl.toString());
        return;
      }
    } catch (_) {}
    try {
      globalScope.location && globalScope.location.reload();
    } catch (_) {}
  }

  function showAuthRecoveryModal(options) {
    const doc = globalScope.document;
    if (!doc) return;
    const modal = doc.getElementById("auth-modal");
    if (!modal) return;
    const opts = options || {};
    const inTg = typeof opts.inTelegram === "boolean" ? opts.inTelegram : isTelegramMiniAppContext();
    const titleEl = doc.getElementById("auth-modal-title-text");
    const descEl = doc.getElementById("auth-modal-desc");
    const tgActionsEl = doc.getElementById("auth-modal-tg-actions");
    const tokenBoxEl = doc.getElementById("auth-modal-token-box");
    const toggleTokenEl = doc.getElementById("btn-auth-modal-show-token");

    if (inTg) {
      if (titleEl) titleEl.textContent = opts.title || "Сессия Telegram устарела";
      if (descEl) {
        descEl.textContent =
          opts.message ||
          "Сессия Telegram устарела или не удалось получить данные входа. Нажмите «Обновить приложение» либо закройте и заново откройте мини-приложение через кнопку бота.";
      }
      if (tgActionsEl) tgActionsEl.style.display = "flex";
      if (tokenBoxEl) tokenBoxEl.style.display = "none";
      if (toggleTokenEl) toggleTokenEl.style.display = "inline-block";
    } else {
      if (titleEl) titleEl.textContent = opts.title || "Требуется авторизация";
      if (descEl) {
        descEl.textContent =
          opts.message || "Для входа откройте приложение внутри Telegram или введите код доступа.";
      }
      if (tgActionsEl) tgActionsEl.style.display = "none";
      if (tokenBoxEl) tokenBoxEl.style.display = "block";
      if (toggleTokenEl) toggleTokenEl.style.display = "none";
    }
    modal.style.display = "flex";
  }

  globalScope.getTelegramInitData = getTelegramInitData;
  globalScope.isTelegramMiniAppContext = isTelegramMiniAppContext;
  globalScope.reloadMiniAppPreservingContext = reloadMiniAppPreservingContext;
  globalScope.showAuthRecoveryModal = showAuthRecoveryModal;
  if (typeof window !== "undefined") {
    window.getTelegramInitData = getTelegramInitData;
    window.isTelegramMiniAppContext = isTelegramMiniAppContext;
    window.reloadMiniAppPreservingContext = reloadMiniAppPreservingContext;
    window.showAuthRecoveryModal = showAuthRecoveryModal;
  }

  // Захватываем и сохраняем initData сразу при первом исполнении скрипта
  getTelegramInitData();
})(typeof window !== "undefined" ? window : globalThis);
