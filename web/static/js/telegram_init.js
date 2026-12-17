function getTelegramInitData() {
  try {
    const direct = window.Telegram && window.Telegram.WebApp && window.Telegram.WebApp.initData;
    if (typeof direct === "string" && direct.trim().length > 0) {
      return direct.trim();
    }
  } catch (_) {}

  try {
    const hash = String(window.location.hash || "").replace(/^#/, "");
    if (hash) {
      const params = new URLSearchParams(hash);
      const fromHash = params.get("tgWebAppData");
      if (fromHash && fromHash.trim().length > 0) {
        return fromHash.trim();
      }
    }
  } catch (_) {}

  try {
    const raw = window.sessionStorage && window.sessionStorage.getItem("__telegram__initParams");
    if (raw) {
      const parsed = JSON.parse(raw);
      if (parsed && typeof parsed.tgWebAppData === "string" && parsed.tgWebAppData.trim().length > 0) {
        return parsed.tgWebAppData.trim();
      }
    }
  } catch (_) {}

  return "";
}

window.getTelegramInitData = getTelegramInitData;
