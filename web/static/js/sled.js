// ============================================================================
// SLED EVENT MODULE ("САНКИ") - Горка, дыхалка с живым таймером, толчок
// ============================================================================

let _sledLastState = null;
let _sledBreathTracker = {
  baseCurrent: null,
  max: 200,
  costPerRace: 10,
  intervalSec: 144,
  nextRegenAtMs: null,
  serverOffsetMs: 0,
  active: false,
};
let _sledRaceInFlight = false;

function _fmtMmSs(totalSec) {
  const sec = Math.max(0, Math.floor(Number(totalSec) || 0));
  const m = Math.floor(sec / 60);
  const s = sec % 60;
  return `${String(m).padStart(2, "0")}:${String(s).padStart(2, "0")}`;
}

function _updateSledBreathTimerTick() {
  const valEl = document.getElementById("sled-breath-value");
  const timerEl = document.getElementById("sled-breath-timer");
  const fillEl = document.getElementById("sled-breath-progress-fill");
  const raceBtn = document.getElementById("btn-sled-race");

  if (_sledBreathTracker.baseCurrent === null) return;

  const maxB = Math.max(1, Number(_sledBreathTracker.max) || 200);
  const cost = Math.max(1, Number(_sledBreathTracker.costPerRace) || 10);
  const intervalMs = Math.max(1000, (Number(_sledBreathTracker.intervalSec) || 144) * 1000);
  const nowServerMs = Date.now() + (_sledBreathTracker.serverOffsetMs || 0);

  let cur = Math.max(0, Number(_sledBreathTracker.baseCurrent) || 0);
  let remainSec = 0;

  if (cur < maxB && _sledBreathTracker.nextRegenAtMs) {
    if (nowServerMs >= _sledBreathTracker.nextRegenAtMs) {
      const gained = Math.floor((nowServerMs - _sledBreathTracker.nextRegenAtMs) / intervalMs) + 1;
      cur = Math.min(maxB, cur + gained);
      if (cur < maxB) {
        const nextMs = _sledBreathTracker.nextRegenAtMs + gained * intervalMs;
        remainSec = Math.max(1, Math.ceil((nextMs - nowServerMs) / 1000));
      }
    } else {
      remainSec = Math.max(1, Math.ceil((_sledBreathTracker.nextRegenAtMs - nowServerMs) / 1000));
    }
  }

  if (valEl) valEl.textContent = `${cur} / ${maxB}`;
  if (fillEl) {
    const pct = Math.max(0, Math.min(100, Math.round((cur / maxB) * 100)));
    fillEl.style.width = `${pct}%`;
  }
  if (timerEl) {
    if (!_sledBreathTracker.active) {
      timerEl.textContent = "Событие неактивно";
    } else if (cur >= maxB) {
      timerEl.textContent = "Полная";
    } else {
      timerEl.textContent = `(+1 через ${_fmtMmSs(remainSec)})`;
    }
  }
  if (raceBtn && !_sledRaceInFlight) {
    raceBtn.disabled = !_sledBreathTracker.active || cur < cost;
  }
}

function _renderSledPowerSelector(powerVal) {
  const norm = ["weak", "normal", "strong"].includes(String(powerVal)) ? String(powerVal) : "normal";
  document.querySelectorAll(".sled-power-btn").forEach((btn) => {
    const isSel = btn.getAttribute("data-power") === norm;
    btn.classList.toggle("is-active", isSel);
    btn.setAttribute("aria-pressed", isSel ? "true" : "false");
  });
}

function _renderSledLastRace(lastRace) {
  const box = document.getElementById("sled-last-race-box");
  if (!box) return;
  if (!lastRace || typeof lastRace !== "object") {
    box.style.display = "none";
    return;
  }
  const outcome = String(lastRace.outcome || "").toLowerCase();
  const isWin = Boolean(lastRace.won || outcome === "win");
  const titleMap = {
    win: "Победа в заезде",
    lose: "Поражение в заезде",
    crash: "Авария на трассе",
    destroy: "Сани сломаны",
  };
  const title = titleMap[outcome] || "Итог заезда";
  const parts = [];
  if (Number(lastRace.tokens_gained || 0) > 0) parts.push(`+${Number(lastRace.tokens_gained)} жетонов`);
  if (Number(lastRace.parts_gained || 0) > 0) parts.push(`+${Number(lastRace.parts_gained)} деталек`);
  if (Number(lastRace.xp_gained || 0) > 0) parts.push(`+${Number(lastRace.xp_gained)} опыта`);
  const rewardLine = parts.length ? parts.join(" | ") : "Без дополнительной награды";

  box.style.display = "";
  box.classList.toggle("is-win", isWin);
  box.classList.toggle("is-lose", !isWin);
  box.innerHTML = `<div class="sled-last-race-title">${escapeHtml(title)}</div><div class="sled-last-race-sub">${escapeHtml(rewardLine)}</div>`;
}

function renderSledState(data) {
  if (!data || typeof data !== "object") return;
  const src = data.state && typeof data.state === "object" ? data.state : data;
  _sledLastState = src;

  const active = Boolean(src.active);
  const badgeEl = document.getElementById("sled-status-badge");
  if (badgeEl) {
    badgeEl.textContent = active ? `День ${Number(src.day || 1)} - Активно` : "Событие завершено";
    badgeEl.classList.toggle("is-active", active);
  }

  // Защита дыхалки от сброса в 0 при частичном SSE-кадре
  const breath = src.breath && typeof src.breath === "object" ? src.breath : null;
  if (breath && breath.current !== undefined && breath.current !== null) {
    const serverNowSec = Number(src.server_now_ts || 0);
    const serverOffsetMs = serverNowSec > 0 ? serverNowSec * 1000 - Date.now() : 0;
    const nextRegenAtSec = breath.next_regen_at_ts ? Number(breath.next_regen_at_ts) : 0;
    const nextRegenInSec = Number(breath.next_regen_in_sec || 0);
    let nextRegenAtMs = null;
    if (nextRegenAtSec > 0) {
      nextRegenAtMs = nextRegenAtSec * 1000;
    } else if (nextRegenInSec > 0) {
      nextRegenAtMs = Date.now() + serverOffsetMs + nextRegenInSec * 1000;
    }
    _sledBreathTracker = {
      baseCurrent: Number(breath.current) || 0,
      max: Math.max(1, Number(breath.max) || 200),
      costPerRace: Math.max(1, Number(breath.cost_per_race) || 10),
      intervalSec: Math.max(1, Number(breath.regen_interval_sec) || 144),
      nextRegenAtMs,
      serverOffsetMs,
      active,
    };
    _updateSledBreathTimerTick();
  } else {
    _sledBreathTracker.active = active;
    _updateSledBreathTimerTick();
  }

  const tk = (src.tokens_by_kind && typeof src.tokens_by_kind === "object")
    ? src.tokens_by_kind
    : (src.sled_tokens_by_kind && typeof src.sled_tokens_by_kind === "object" ? src.sled_tokens_by_kind : null);
  if (tk) {
    const pEl = document.getElementById("sled-token-pacan");
    const bEl = document.getElementById("sled-token-blatnoy");
    const aEl = document.getElementById("sled-token-avtoritet");
    const poEl = document.getElementById("sled-token-ponty");
    if (pEl) pEl.textContent = String(Number(tk.pacan || 0));
    if (bEl) bEl.textContent = String(Number(tk.blatnoy || 0));
    if (aEl) aEl.textContent = String(Number(tk.avtoritet || 0));
    if (poEl) poEl.textContent = String(Number(tk.ponty || 0));
  }

  const partsEl = document.getElementById("sled-parts-val");
  if (partsEl && src.parts !== undefined) partsEl.textContent = String(Number(src.parts) || 0);

  const levelEl = document.getElementById("sled-level-val");
  if (levelEl && src.level !== undefined) levelEl.textContent = String(Number(src.level) || 0);

  const xpEl = document.getElementById("sled-xp-val");
  if (xpEl && src.xp !== undefined) {
    const xpCur = Number(src.xp) || 0;
    const xpNeed = Number(src.xp_need) || 0;
    xpEl.textContent = xpNeed > 0 ? `${xpCur} / ${xpNeed}` : String(xpCur);
  }

  const sled = src.sled && typeof src.sled === "object" ? src.sled : null;
  if (sled) {
    const spEl = document.getElementById("sled-stat-speed");
    const relEl = document.getElementById("sled-stat-reliability");
    const hanEl = document.getElementById("sled-stat-handling");
    const durEl = document.getElementById("sled-stat-durability");
    if (spEl) spEl.textContent = String(Number(sled.speed) || 0);
    if (relEl) relEl.textContent = String(Number(sled.reliability) || 0);
    if (hanEl) hanEl.textContent = String(Number(sled.handling) || 0);
    if (durEl) {
      durEl.textContent = sled.on_plank
        ? "Доски"
        : `${Number(sled.durability) || 0} / ${Number(sled.max_durability) || 0}`;
    }
  }

  const autoCb = document.getElementById("cfg-auto_sled_enabled");
  if (autoCb && data.auto_sled_enabled !== undefined) {
    autoCb.checked = Boolean(data.auto_sled_enabled);
  }
  const buyCb = document.getElementById("cfg-auto_sled_buy_sled");
  if (buyCb && data.auto_sled_buy_sled !== undefined) {
    buyCb.checked = Boolean(data.auto_sled_buy_sled);
  }
  if (data.sled_push_power !== undefined) {
    _renderSledPowerSelector(data.sled_push_power);
  }
  if (src.last_race !== undefined || data.race_result !== undefined) {
    _renderSledLastRace(data.race_result || src.last_race);
  }
}

let _sledLoadInFlight = false;
let _sledLastLoadMs = 0;
const SLED_REFRESH_COOLDOWN_MS = 15000;

async function loadSledState(force = false) {
  if (typeof document !== "undefined" && document.hidden) return;
  if (_sledLoadInFlight) return;
  const nowMs = Date.now();
  if (force && _sledLastLoadMs > 0 && (nowMs - _sledLastLoadMs) < SLED_REFRESH_COOLDOWN_MS) {
    return;
  }
  if (!force && _sledLastState && _sledLastLoadMs > 0 && (nowMs - _sledLastLoadMs) < 5000) {
    return;
  }
  _sledLoadInFlight = true;
  try {
    const url = force ? "/sled/state?force=true" : "/sled/state";
    const data = await apiFetch(url);
    if (data && data.success) {
      _sledLastLoadMs = Date.now();
      renderSledState(data);
    }
  } catch (err) {
    console.warn("loadSledState error:", err);
  } finally {
    _sledLoadInFlight = false;
  }
}

async function updateSledConfig(patch) {
  try {
    const res = await apiFetch("/sled/config", {
      method: "PATCH",
      body: JSON.stringify(patch),
    });
    if (res && res.success) {
      if (res.auto_sled_enabled !== undefined) {
        const autoCb = document.getElementById("cfg-auto_sled_enabled");
        if (autoCb) autoCb.checked = Boolean(res.auto_sled_enabled);
      }
      if (res.auto_sled_buy_sled !== undefined) {
        const buyCb = document.getElementById("cfg-auto_sled_buy_sled");
        if (buyCb) buyCb.checked = Boolean(res.auto_sled_buy_sled);
      }
      if (res.sled_push_power !== undefined) {
        _renderSledPowerSelector(res.sled_push_power);
      }
      showToast("Настройки события «Санки» сохранены", "success");
    } else if (res && res.detail) {
      showToast(String(res.detail), "error");
      await loadSledState(false);
    }
  } catch (err) {
    showToast(err.message || "Ошибка сохранения настроек", "error");
    await loadSledState(false);
  }
}

async function triggerManualSledRace() {
  if (_sledRaceInFlight) return;
  const raceBtn = document.getElementById("btn-sled-race");
  _sledRaceInFlight = true;
  if (raceBtn) {
    raceBtn.disabled = true;
    raceBtn.textContent = "Заезд идет...";
  }
  try {
    const activeBtn = document.querySelector(".sled-power-btn.is-active");
    const pushPower = activeBtn ? activeBtn.getAttribute("data-power") : "normal";
    const res = await apiFetch("/sled/race", {
      method: "POST",
      body: JSON.stringify({ push_power: pushPower }),
    });
    if (res && res.success) {
      renderSledState(res);
      const r = res.race_result || {};
      const msg = r.won ? "Победа в заезде!" : "Заезд завершен";
      showToast(msg, r.won ? "success" : "info");
    } else if (res && res.detail) {
      showToast(String(res.detail), "error");
    }
  } catch (err) {
    showToast(err.message || "Не удалось запустить заезд", "error");
  } finally {
    _sledRaceInFlight = false;
    if (raceBtn) raceBtn.textContent = "Поехали (10 дыхалки)";
    _updateSledBreathTimerTick();
  }
}

function initSledModule() {
  document.getElementById("btn-refresh-sled")?.addEventListener("click", () => loadSledState(true));
  document.getElementById("btn-sled-race")?.addEventListener("click", () => triggerManualSledRace());

  const autoCb = document.getElementById("cfg-auto_sled_enabled");
  autoCb?.addEventListener("change", () => {
    updateSledConfig({ auto_sled_enabled: Boolean(autoCb.checked) });
  });

  const buyCb = document.getElementById("cfg-auto_sled_buy_sled");
  buyCb?.addEventListener("change", () => {
    updateSledConfig({ auto_sled_buy_sled: Boolean(buyCb.checked) });
  });

  document.querySelectorAll(".sled-power-btn").forEach((btn) => {
    btn.addEventListener("click", () => {
      const power = btn.getAttribute("data-power") || "normal";
      _renderSledPowerSelector(power);
      updateSledConfig({ sled_push_power: power });
    });
  });

  document.addEventListener("visibilitychange", () => {
    if (document.visibilityState === "visible") _updateSledBreathTimerTick();
  });
  window.addEventListener("focus", () => _updateSledBreathTimerTick());
}

if (document.readyState === "loading") {
  document.addEventListener("DOMContentLoaded", initSledModule);
} else {
  initSledModule();
}
