// ============================================================================
// 4. DATA LOADERS & RENDERING
// ============================================================================

// --- 4.1 Base State & Config ---
function renderAppVersionBadge(verInfo) {
  if (!verInfo || typeof verInfo !== "object") return;
  const prevInfo = window._lastAppVersionInfo && typeof window._lastAppVersionInfo === "object"
    ? window._lastAppVersionInfo
    : null;
  let mergedInfo = verInfo;
  const hasExplicitBeta = Boolean(verInfo.effective_ui_version) || verInfo.is_beta_tester !== undefined;
  if (!hasExplicitBeta && prevInfo && prevInfo.effective_ui_version && String(prevInfo.version || "") === String(verInfo.version || "")) {
    mergedInfo = {
      ...verInfo,
      effective_ui_version: prevInfo.effective_ui_version,
      is_beta_tester: prevInfo.is_beta_tester,
      beta_build: prevInfo.beta_build,
      features: prevInfo.features,
    };
  }
  if (typeof window.setFeatureContext === "function" && (mergedInfo.features || mergedInfo.is_beta_tester !== undefined)) {
    window.setFeatureContext(mergedInfo);
  }
  const badge = document.getElementById("app-version-badge");
  if (!badge) return;
  const ver = String(mergedInfo.effective_ui_version || mergedInfo.version || "3.0.0");
  const sha = mergedInfo.git_sha ? ` · #${String(mergedInfo.git_sha).slice(0, 7)}` : "";
  badge.textContent = `Автономный клиент · v${ver}`;
  badge.title = `Версия v${ver}${sha}${mergedInfo.deployed_at ? " (" + mergedInfo.deployed_at + ")" : ""}`;
  window._lastAppVersionInfo = mergedInfo;
}

function formatVersionDateMsk(isoString) {
  const raw = String(isoString || "").trim();
  if (!raw) return "—";
  const legacy = raw.match(/^(\d{2})[,.](\d{2})[,.](\d{4})\s+(\d{2})[.:](\d{2})(?:[.:]\d{2})?(?:\s*МСК)?$/);
  if (legacy) {
    return `${legacy[1]}.${legacy[2]}.${legacy[3]} ${legacy[4]}:${legacy[5]} МСК`;
  }
  const parsed = new Date(raw);
  if (Number.isNaN(parsed.getTime())) return raw;
  const msk = new Date(parsed.getTime() + 3 * 3600 * 1000);
  const pad = (n) => String(n).padStart(2, "0");
  const dd = pad(msk.getUTCDate());
  const mm = pad(msk.getUTCMonth() + 1);
  const yyyy = msk.getUTCFullYear();
  const hh = pad(msk.getUTCHours());
  const mi = pad(msk.getUTCMinutes());
  return `${dd}.${mm}.${yyyy} ${hh}:${mi} МСК`;
}

function renderVersionChangelogModalHtml(info) {
  if (!info || typeof info !== "object") {
    return '<div style="font-size: 12px; color: var(--muted-foreground);">Нет данных о версии</div>';
  }
  const ver = escapeHtml(info.version || "3.0.0");
  const bump = escapeHtml(String(info.last_bump_type || "patch").toUpperCase());
  const _fmtMsk = (iso, preformatted) => {
    const _norm = (val) => {
      if (typeof formatVersionDateMsk === "function") return formatVersionDateMsk(val);
      const raw = String(val || "").trim();
      if (!raw) return "—";
      const legacy = raw.match(/^(\d{2})[,.](\d{2})[,.](\d{4})\s+(\d{2})[.:](\d{2})(?:[.:]\d{2})?(?:\s*МСК)?$/);
      if (legacy) return `${legacy[1]}.${legacy[2]}.${legacy[3]} ${legacy[4]}:${legacy[5]} МСК`;
      const d = new Date(raw);
      if (Number.isNaN(d.getTime())) return raw;
      const m = new Date(d.getTime() + 3 * 3600 * 1000);
      const p = (n) => String(n).padStart(2, "0");
      return `${p(m.getUTCDate())}.${p(m.getUTCMonth() + 1)}.${m.getUTCFullYear()} ${p(m.getUTCHours())}:${p(m.getUTCMinutes())} МСК`;
    };
    if (preformatted) {
      const norm = _norm(preformatted);
      if (norm && norm !== "—") return norm;
    }
    return _norm(iso);
  };
  const deployedMskFinal = escapeHtml(_fmtMsk(info.deployed_at, info.deployed_at_msk));
  const history = Array.isArray(info.history) ? info.history : [];
  const histHtml = history.length
    ? history.map(h => `
        <div class="version-history-item">
          <div class="version-history-top">
            <span class="version-history-ver">v${escapeHtml(h.version || "")}</span>
            <span class="version-bump-tag version-bump-${escapeHtml(String(h.type || "patch").toLowerCase())}">${escapeHtml(String(h.type || "patch").toUpperCase())}</span>
            <span class="version-history-meta">${escapeHtml(_fmtMsk(h.date, h.date_msk))}</span>
          </div>
          <div class="version-history-summary">${escapeHtml(h.summary || "")}</div>
        </div>
      `).join("")
    : '<div style="font-size: 11px; color: var(--muted-foreground);">История релизов пока пуста</div>';
  const truncNote = info.history_truncated
    ? '<div style="font-size: 11px; color: var(--muted-foreground); margin-top: 6px;">Показаны последние 4 обновления</div>'
    : "";
  return `
    <div class="version-current-box">
      <div><strong>Текущая версия:</strong> v${ver} <span class="version-bump-tag version-bump-${escapeHtml(String(info.last_bump_type || "patch").toLowerCase())}">${bump}</span></div>
      <div style="font-size: 11px; color: var(--muted-foreground); margin-top: 4px;">Обновлено: ${deployedMskFinal}</div>
      <div class="version-semver-hint">SemVer: <b>MAJOR</b> (крупные изменения) · <b>MINOR</b> (новые фичи/режимы) · <b>PATCH</b> (фиксы)</div>
    </div>
    <div class="version-history-title">История релизов</div>
    <div class="version-history-list">${histHtml}</div>${truncNote}
  `;
}

async function openVersionChangelogModal() {
  const modal = document.getElementById("version-changelog-modal");
  const body = document.getElementById("version-modal-body");
  if (!modal || !body) return;
  modal.style.display = "flex";
  if (window._lastAppVersionInfo) {
    body.innerHTML = renderVersionChangelogModalHtml(window._lastAppVersionInfo);
  }
  try {
    const res = await apiFetch("/version");
    if (res && res.success) {
      renderAppVersionBadge(res);
      body.innerHTML = renderVersionChangelogModalHtml(res);
    }
  } catch (e) {
    if (!window._lastAppVersionInfo) {
      body.innerHTML = `<div style="font-size: 12px; color: var(--danger);">Ошибка загрузки версии: ${escapeHtml(e.message || e)}</div>`;
    }
  }
}

document.getElementById("app-version-badge")?.addEventListener("click", openVersionChangelogModal);
document.getElementById("hud-tg-channel-link")?.addEventListener("click", (e) => {
  const tgWa = typeof window !== "undefined" && window.Telegram && window.Telegram.WebApp;
  if (tgWa && typeof tgWa.openTelegramLink === "function") {
    e.preventDefault();
    tgWa.openTelegramLink("https://t.me/obwak_channel");
  }
});
document.getElementById("btn-version-modal-close")?.addEventListener("click", () => {
  const modal = document.getElementById("version-changelog-modal");
  if (modal) modal.style.display = "none";
});
document.getElementById("version-changelog-modal")?.addEventListener("click", (e) => {
  if (e.target && e.target.id === "version-changelog-modal") {
    e.target.style.display = "none";
  }
});

function syncAllVisibleCounters(data) {
  if (!data || typeof data !== "object") return;
  const snap = data.snapshot;
  if (snap && typeof snap === "object") {
    if (snap.cigarettes !== undefined) setTextIfChanged(document.getElementById("cur-cigs"), formatNum(snap.cigarettes));
    if (snap.sugar !== undefined) setTextIfChanged(document.getElementById("cur-sugar"), formatNum(snap.sugar));
    if (snap.rubles !== undefined) setTextIfChanged(document.getElementById("cur-rubles"), formatNum(snap.rubles));
    if (snap.paper !== undefined) setTextIfChanged(document.getElementById("cur-paper"), formatNum(snap.paper));
    if (snap.soap !== undefined) {
      setTextIfChanged(document.getElementById("cur-soap"), formatNum(snap.soap));
      if (typeof updatePokerSoapButtonState === "function") updatePokerSoapButtonState(snap.soap);
    }
    if (snap.stew !== undefined) setTextIfChanged(document.getElementById("cur-stew"), formatNum(snap.stew));
    if (snap.energy !== undefined && snap.energy !== null && snap.maxEnergy !== undefined && Number(snap.maxEnergy) > 0) {
      const curE = Number(snap.energy);
      const maxE = Math.max(1, Number(snap.maxEnergy));
      if (Number.isFinite(curE) && curE >= 0) {
        setTextIfChanged(document.getElementById("stat-energy"), `${curE}/${maxE}`);
        setTextIfChanged(document.getElementById("prison-stat-energy"), `${curE}/${maxE}`);
        const pct = Math.min(100, Math.round((curE / maxE) * 100));
        setWidthIfChanged(document.getElementById("energy-progress-fill"), `${pct}%`);
        setWidthIfChanged(document.getElementById("prison-energy-progress-fill"), `${pct}%`);
      }
    }
  }
  if (data.game_resources) {
    if (typeof renderHomeGameResources === "function") renderHomeGameResources(data.game_resources);
    if (typeof renderRoutineGameBadges === "function") renderRoutineGameBadges(data.game_resources);
  }
}

function syncTermsModal(data) {
  if (typeof document === "undefined") return;
  const overlay = document.getElementById("terms-modal-overlay");
  if (!overlay) return;
  const required = Boolean(data && data.terms_required);
  if (required) {
    overlay.classList.add("is-open");
    overlay.setAttribute("aria-hidden", "false");
    document.body?.classList?.add("modal-open");
  } else {
    overlay.classList.remove("is-open");
    overlay.setAttribute("aria-hidden", "true");
    document.body?.classList?.remove("modal-open");
  }
}

let _lastThoughtsMeta = null;

function updateThoughtsPreviewAndCounter(rawVal) {
  const meta = _lastThoughtsMeta || {
    mode: "full",
    custom_text: "",
    signature: "",
    separator: " | ",
    full_phrase: "",
    max_total_len: 55,
    max_user_len: 55,
    effective_preview: "",
  };
  const maxUser = Math.max(0, Number(meta.max_user_len ?? 55));
  const maxTotal = Math.max(1, Number(meta.max_total_len ?? 55));
  const clean = String(rawVal || "").replace(/\s+/g, " ").trim().slice(0, maxUser).trimEnd();
  const rem = Math.max(0, maxUser - clean.length);

  const counterEl = document.getElementById("thoughts-char-counter");
  if (counterEl) {
    setTextIfChanged(counterEl, `Доступно символов: ${rem} / ${maxUser}`);
    counterEl.classList?.toggle("is-near-limit", rem > 0 && rem <= 5);
    counterEl.classList?.toggle("is-at-limit", rem === 0 && maxUser > 0);
  }

  const guardEnabled = meta.guard_enabled !== false;
  let preview = "";
  if (!guardEnabled) {
    preview = clean.slice(0, maxTotal);
  } else if (meta.mode === "admin") {
    preview = (clean || meta.effective_preview || "").slice(0, maxTotal);
  } else if (!clean) {
    preview = String(meta.full_phrase || meta.effective_preview || "").slice(0, maxTotal);
  } else {
    const sep = meta.separator !== undefined ? String(meta.separator) : " | ";
    const sig = String(meta.signature || "");
    preview = (sig ? `${clean}${sep}${sig}` : clean).slice(0, maxTotal);
  }

  const hintEl = document.querySelector("#thoughts-settings-card .thoughts-limit-hint");
  if (hintEl) {
    setTextIfChanged(
      hintEl,
      guardEnabled
        ? "Общий лимит игры - 55 символов (с учетом подписи бота)"
        : "Общий лимит игры - 55 символов"
    );
  }

  setTextIfChanged(document.getElementById("thoughts-live-preview"), preview || "-");
  setTextIfChanged(document.getElementById("thoughts-preview-len"), `${preview.length} / ${maxTotal}`);
}

function syncThoughtsCard(thoughts) {
  if (!thoughts || typeof thoughts !== "object") return;
  _lastThoughtsMeta = thoughts;
  if (typeof document === "undefined") return;
  const inputEl = document.getElementById("thoughts-custom-input");
  if (!inputEl) return;
  const maxUser = Math.max(0, Number(thoughts.max_user_len ?? 55));
  inputEl.maxLength = maxUser;
  if (document.activeElement !== inputEl) {
    inputEl.value = String(thoughts.custom_text || "");
  }
  updateThoughtsPreviewAndCounter(inputEl.value);
}

function _syncHudStatusBadge(isPaused, isSleeping, isError) {
  const badge = document.getElementById("hud-status-badge");
  const drawerState = document.getElementById("drawer-scheduler-state");
  if (badge) {
    const beacon = badge.querySelector?.(".status-beacon");
    const label = badge.querySelector?.(".status-beacon-label");
    let stateClass = "is-active";
    let labelText = "Активен";
    if (isError) {
      stateClass = "is-error";
      labelText = "Техработы";
    } else if (isPaused) {
      stateClass = "is-paused";
      labelText = "Пауза";
    } else if (isSleeping) {
      stateClass = "is-sleeping";
      labelText = "Сон";
    }
    badge.classList?.toggle("paused", isPaused && !isError);
    badge.classList?.toggle("sleeping", isSleeping && !isPaused && !isError);
    badge.classList?.toggle("error", isError);
    if (beacon) {
      beacon.classList?.remove("is-active", "is-paused", "is-sleeping", "is-error");
      beacon.classList?.add(stateClass);
    }
    if (label) {
      setTextIfChanged(label, labelText);
    } else {
      setTextIfChanged(badge, labelText);
    }
  }
  if (drawerState) {
    setTextIfChanged(drawerState, isPaused ? "Планировщик: На паузе" : "Планировщик: Активен");
  }
}

function applyStateData(data) {
  if (!data || !data.success) return;
  liveSlices.data.state = data;
  if (typeof window.setFeatureContext === "function" && (data.features || data.is_beta_tester !== undefined)) {
    window.setFeatureContext(data);
  }
  syncTermsModal(data);
  if (data.thoughts) {
    syncThoughtsCard(data.thoughts);
  }
  if (data.app_version) {
    renderAppVersionBadge(data.app_version);
  }
  if (data.seasonal_events && typeof window.applySeasonalEventsVisibility === "function") {
    window.applySeasonalEventsVisibility(data.seasonal_events);
  }

  botConfig = data.config || {};
  updateConfigUI(botConfig);
  updateNightModeBanner(botConfig, data.scheduler || {});
  if (data.maintenance) {
    renderMaintenanceOverlay(data.maintenance);
  }
  if (data.subscription_gate && typeof renderSubscriptionPauseOverlay === "function") {
    renderSubscriptionPauseOverlay(data.subscription_gate);
  }
  if (data.katala_guard && data.katala_guard.rubles_guard_tripped) {
    renderKatalaFreeStatus({ success: true, guard_tripped: true, free_available: false });
  }
  if (data.parcels_progress && typeof renderParcelsProgress === "function") {
    renderParcelsProgress(data.parcels_progress);
  }
  if (data.resource_deltas && typeof renderResourceDeltas === "function") {
    renderResourceDeltas(data.resource_deltas, data.snapshot || null);
  }
  if (data.snapshot && data.snapshot.stew !== undefined) {
    setTextIfChanged(document.getElementById("cur-stew"), formatNum(data.snapshot.stew));
  }
  const dailyFdVal = Number(data.daily_friends_damage || 0);
  const dailyFdText = typeof formatNum === "function"
    ? formatNum(dailyFdVal)
    : String(dailyFdVal).replace(/\B(?=(\d{3})+(?!\d))/g, " ");
  setTextIfChanged(document.getElementById("home-daily-friends-damage"), dailyFdText);
  setTextIfChanged(document.getElementById("boss-daily-friends-damage"), dailyFdText);
  if (data.game_resources && typeof renderHomeGameResources === "function") {
    renderHomeGameResources(data.game_resources);
    if (typeof renderRoutineGameBadges === "function") {
      renderRoutineGameBadges(data.game_resources);
    }
  }
  if (data.domain_revisions && typeof handleDomainRevisionsSync === "function") {
    handleDomainRevisionsSync(data.domain_revisions);
  }

  const isPaused = Boolean(data.scheduler?.is_paused);
  const isSleeping = Boolean(data.scheduler?.night_mode_active);
  const isError = Boolean(data.maintenance?.is_maintenance);
  _syncHudStatusBadge(isPaused, isSleeping, isError);

  const notifRev = data && data.domain_revisions ? data.domain_revisions.notifications : undefined;
  updateNotificationCounts(data.counts || {}, { revision: notifRev });
  if (data.asset_version || data.frontend_hash) {
    checkUiAssetVersion(data.asset_version, data.frontend_hash);
  }
  syncAllVisibleCounters(data);
  if (typeof window !== "undefined" && typeof CustomEvent === "function") {
    try {
      window.dispatchEvent(new CustomEvent("obwak:state-updated", { detail: data }));
    } catch (_) {}
  }
}

const _UI_UPDATE_RELOAD_GUARD_KEY = "pb_ui_update_reloaded_build";
let _dismissedAssetVersion = null;
let _initialFrontendHash = (typeof window !== "undefined" && window.__INITIAL_FRONTEND_HASH__) || null;
let _dismissedFrontendHash = null;
let _initialEffectiveUiVersion = null;
let _dismissedEffectiveUiVersion = null;

function _readUiReloadGuard() {
  try {
    if (typeof window === "undefined" || !window.sessionStorage) return null;
    const raw = window.sessionStorage.getItem(_UI_UPDATE_RELOAD_GUARD_KEY);
    if (!raw) return null;
    const parsed = JSON.parse(raw);
    return parsed && typeof parsed === "object" ? parsed : null;
  } catch (_) {
    return null;
  }
}

function _writeUiReloadGuard(buildId) {
  try {
    if (typeof window === "undefined" || !window.sessionStorage) return;
    window.sessionStorage.setItem(
      _UI_UPDATE_RELOAD_GUARD_KEY,
      JSON.stringify({
        buildId: String(buildId || "").trim(),
        ts: Date.now(),
      })
    );
  } catch (_) {}
}

function _isUiReloadGuarded(buildId) {
  const guard = _readUiReloadGuard();
  if (!guard) return false;
  if (Date.now() - (Number(guard.ts) || 0) > 600000) return false;
  const b = String(buildId || "").trim();
  if (b && guard.buildId && guard.buildId === b) return true;
  return false;
}

function checkUiAssetVersion(serverAssetVersion, serverFrontendHash) {
  const srv = String(serverAssetVersion || "").trim();
  const srvHash = String(serverFrontendHash || "").trim();
  const banner = typeof document !== "undefined" ? document.getElementById("ui-update-banner") : null;
  if (!banner) return;

  if (srvHash) {
    if (!_initialFrontendHash) {
      _initialFrontendHash = srvHash;
    }
    if (srvHash === _initialFrontendHash || _dismissedFrontendHash === srvHash || _isUiReloadGuarded(srvHash)) {
      banner.style.display = "none";
      return;
    }
    banner.dataset.serverFrontendHash = srvHash;
    if (srv) banner.dataset.serverAssetVersion = srv;
    banner.style.display = "flex";
    return;
  }

  if (!srv || srv === ASSET_VERSION || _dismissedAssetVersion === srv || _isUiReloadGuarded(srv)) {
    banner.style.display = "none";
    return;
  }
  banner.dataset.serverAssetVersion = srv;
  banner.style.display = "flex";
}

let _hardReloadInProgress = false;

async function forceHardReloadApp(targetVersion) {
  if (_hardReloadInProgress) return;
  _hardReloadInProgress = true;

  const doc = typeof document !== "undefined" ? document : null;
  const btn = doc ? doc.getElementById("btn-ui-update-apply") : null;
  if (btn) {
    btn.disabled = true;
    btn.textContent = "Обновляем...";
  }

  const banner = doc ? doc.getElementById("ui-update-banner") : null;
  const targetBuildId = String(
    targetVersion ||
      (banner && (banner.dataset?.serverFrontendHash || banner.dataset?.serverAssetVersion)) ||
      _initialFrontendHash ||
      ""
  ).trim();
  _writeUiReloadGuard(targetBuildId);

  try {
    if (typeof window !== "undefined" && window.liveSyncClient && typeof window.liveSyncClient.stop === "function") {
      window.liveSyncClient.stop();
    } else if (typeof liveSyncClient !== "undefined" && typeof liveSyncClient.stop === "function") {
      liveSyncClient.stop();
    }
  } catch (_) {}

  const cleanupPromise = (async () => {
    try {
      if (typeof navigator !== "undefined" && "serviceWorker" in navigator && navigator.serviceWorker) {
        const reg = await navigator.serviceWorker.getRegistration().catch(() => null);
        if (reg) {
          await reg.update().catch(() => {});
          const swWaiting = reg.waiting;
          if (swWaiting) {
            await new Promise((resolve) => {
              let done = false;
              const finish = () => {
                if (!done) {
                  done = true;
                  resolve();
                }
              };
              try {
                navigator.serviceWorker.addEventListener("controllerchange", finish, { once: true });
                swWaiting.postMessage({ type: "SKIP_WAITING" });
              } catch (_) {
                finish();
              }
              setTimeout(finish, 250);
            });
          }
        }
      }
    } catch (_) {}

    try {
      const cacheApi = (typeof window !== "undefined" && window.caches) || (typeof caches !== "undefined" ? caches : null);
      if (cacheApi && typeof cacheApi.keys === "function") {
        const keys = await cacheApi.keys().catch(() => []);
        if (Array.isArray(keys) && keys.length > 0) {
          await Promise.all(
            keys
              .filter((k) => String(k).startsWith("prisonbot-assets-"))
              .map((k) => cacheApi.delete(k).catch(() => {}))
          );
        }
      }
    } catch (_) {}
  })();

  await Promise.race([
    cleanupPromise,
    new Promise((resolve) => setTimeout(resolve, 400)),
  ]);

  let targetHref = "";
  try {
    if (typeof window !== "undefined" && typeof window.getTelegramInitData === "function") {
      window.getTelegramInitData();
    }
    if (typeof window !== "undefined" && window.location && window.location.href) {
      const nextUrl = new URL(window.location.href);
      nextUrl.searchParams.set("_r", String(Date.now()));
      if (targetBuildId) {
        nextUrl.searchParams.set("_v", targetBuildId);
      }
      if (window.location.hash) {
        nextUrl.hash = window.location.hash;
      }
      targetHref = nextUrl.toString();
      if (typeof window.location.replace === "function") {
        window.location.replace(targetHref);
      } else {
        window.location.href = targetHref;
      }
    }
  } catch (_) {}

  setTimeout(() => {
    try {
      if (typeof window !== "undefined" && window.location) {
        if (targetHref) {
          window.location.href = targetHref;
        } else if (typeof window.location.reload === "function") {
          window.location.reload();
        }
      }
    } catch (_) {}
  }, 600);
}

async function applyUiUpdateNow() {
  return forceHardReloadApp();
}

if (typeof window !== "undefined") {
  window.forceHardReloadApp = forceHardReloadApp;
  window.applyUiUpdateNow = applyUiUpdateNow;
}
if (typeof document !== "undefined") {
  const _bindReloadBtnImmediate = () => {
    const btn = document.getElementById("btn-ui-update-apply");
    if (btn && !btn.dataset?.updBound) {
      if (!btn.dataset) btn.dataset = {};
      btn.dataset.updBound = "1";
      btn.addEventListener("click", applyUiUpdateNow);
    }
  };
  if (document.readyState === "loading") {
    document.addEventListener("DOMContentLoaded", _bindReloadBtnImmediate);
  } else {
    _bindReloadBtnImmediate();
  }
}

function openSleepSettings() {
  if (typeof switchTab === "function") {
    switchTab("settings");
  }
  setTimeout(() => {
    const el = document.getElementById("settings-sleep-section");
    if (!el) return;
    el.scrollIntoView({ behavior: "smooth", block: "center" });
    el.classList.remove("highlight-focus-pulse");
    void el.offsetWidth;
    el.classList.add("highlight-focus-pulse");
    setTimeout(() => {
      el.classList.remove("highlight-focus-pulse");
    }, 2000);
  }, 60);
}

let _refreshStateInFlight = null;
let _lastFocusForceRefreshMs = 0;

async function refreshState(forceSync = false) {
  if (_refreshStateInFlight && !forceSync) {
    return _refreshStateInFlight;
  }
  const run = (async () => {
    try {
      const qs = forceSync ? "/state?force=1" : "/state";
      const data = await apiFetch(qs);
      applyStateData(data);
      if (!liveSlices.data.monthly) {
        loadMonthlyState();
      }
      return data;
    } catch (err) {
      console.warn("refreshState error:", err);
      return null;
    } finally {
      _refreshStateInFlight = null;
    }
  })();
  _refreshStateInFlight = run;
  return run;
}

if (typeof document !== "undefined" && typeof window !== "undefined") {
  const _onResumeSync = () => {
    if (document.hidden) return;
    const now = Date.now();
    if (now - _lastFocusForceRefreshMs < 10000) return;
    _lastFocusForceRefreshMs = now;
    refreshState(true);
  };
  document.addEventListener("visibilitychange", _onResumeSync);
  window.addEventListener("focus", _onResumeSync);

  const _thoughtsInput = document.getElementById("thoughts-custom-input");
  const _thoughtsSaveBtn = document.getElementById("btn-thoughts-save");
  const _thoughtsClearBtn = document.getElementById("btn-thoughts-clear");
  if (_thoughtsInput) {
    _thoughtsInput.addEventListener("input", () => {
      updateThoughtsPreviewAndCounter(_thoughtsInput.value);
    });
  }
  const _saveThoughtsValue = async (val) => {
    if (_thoughtsSaveBtn) _thoughtsSaveBtn.disabled = true;
    if (_thoughtsClearBtn) _thoughtsClearBtn.disabled = true;
    try {
      const res = await apiFetch("/thoughts", {
        method: "PATCH",
        body: JSON.stringify({ custom_text: val }),
      });
      if (res && res.thoughts) {
        if (_thoughtsInput) _thoughtsInput.value = String(res.thoughts.custom_text || "");
        syncThoughtsCard(res.thoughts);
      }
      if (typeof showToast === "function") {
        showToast(val ? "Мысли обновлены" : "Включен автоподбор фразы", "success");
      }
    } catch (err) {
      if (typeof showToast === "function") showToast(`Ошибка: ${err.message}`, "error");
    } finally {
      if (_thoughtsSaveBtn) _thoughtsSaveBtn.disabled = false;
      if (_thoughtsClearBtn) _thoughtsClearBtn.disabled = false;
    }
  };
  if (_thoughtsSaveBtn && _thoughtsInput) {
    _thoughtsSaveBtn.addEventListener("click", () => _saveThoughtsValue(_thoughtsInput.value));
  }
  if (_thoughtsClearBtn && _thoughtsInput) {
    _thoughtsClearBtn.addEventListener("click", () => {
      _thoughtsInput.value = "";
      updateThoughtsPreviewAndCounter("");
      _saveThoughtsValue("");
    });
  }

  const _termsChk = document.getElementById("terms-accept-checkbox");
  const _termsBtn = document.getElementById("btn-accept-terms");
  if (_termsChk && _termsBtn) {
    _termsChk.addEventListener("change", () => {
      _termsBtn.disabled = !_termsChk.checked;
    });
    _termsBtn.addEventListener("click", async () => {
      if (!_termsChk.checked || _termsBtn.disabled || _termsBtn.dataset.inFlight === "1") return;
      _termsBtn.dataset.inFlight = "1";
      _termsBtn.disabled = true;
      try {
        await apiFetch("/auth/accept-terms", {
          method: "POST",
          body: JSON.stringify({ version: "v1" }),
        });
        syncTermsModal({ terms_required: false });
        if (typeof showToast === "function") showToast("Соглашение принято", "success");
        await refreshState(true);
      } catch (err) {
        _termsBtn.disabled = false;
        _termsBtn.dataset.inFlight = "0";
        if (typeof showToast === "function") showToast(`Ошибка: ${err.message}`, "error");
      }
    });
  }
}

function updateNotificationCounts(counts, opts) {
  if (!counts || typeof counts !== "object") return;
  const o = opts || {};
  const syncState = (window._notifSyncState = window._notifSyncState || { revision: 0, lastReadAllAt: 0 });
  const rev = o.revision !== undefined && o.revision !== null ? Number(o.revision) : 0;
  if (!o.force && rev > 0 && syncState.revision > 0 && rev < syncState.revision) {
    return;
  }
  if (!o.force && !o.isNewNotif && syncState.lastReadAllAt > 0 && (Date.now() - syncState.lastReadAllAt) < 4000 && Number(counts.unread || 0) > 0 && rev <= syncState.revision) {
    return;
  }
  if (rev > syncState.revision) {
    syncState.revision = rev;
  }

  const unread = Number(counts.unread || 0);
  const bellBadge = document.getElementById("hud-bell-count");
  const drawerBadge = document.getElementById("drawer-unread-badge");

  if (bellBadge) {
    bellBadge.textContent = unread;
    bellBadge.style.display = unread > 0 ? "flex" : "none";
  }
  if (drawerBadge) {
    drawerBadge.textContent = unread;
    drawerBadge.style.display = unread > 0 ? "inline-block" : "none";
  }

  // Update pills badges
  ["all", "unread", "bosses", "prisons", "business", "other"].forEach(cat => {
    const el = document.getElementById(`cnt-${cat}`);
    if (el && counts[cat] !== undefined) el.textContent = counts[cat] || 0;
  });
}

function updateNightModeBanner(cfg, scheduler) {
  const banner = document.getElementById("boss-night-mode-banner");
  const textEl = document.getElementById("boss-night-mode-text");
  if (!banner || !textEl) return;
  const active = Boolean(scheduler && scheduler.night_mode_active);
  if (!active) {
    banner.style.display = "none";
    return;
  }
  const endHour = Number(cfg?.sleep_end_hour ?? 7) % 24;
  const endStr = String(endHour).padStart(2, "0") + ":00";
  setTextIfChanged(textEl, `Ночной режим до ${endStr} МСК (автобой боссов на паузе)`);
  banner.style.display = "block";
}

let _maintenancePollTimer = null;
let _maintenanceTickTimer = null;
let _maintenanceStartedAtMs = null;
let _maintenanceActive = false;

function formatMaintenanceDuration(seconds) {
  const sec = Math.max(0, Math.floor(Number(seconds) || 0));
  if (sec < 60) return "Длится меньше минуты";
  if (sec < 3600) {
    return `Длится ${Math.floor(sec / 60)} мин`;
  }
  const h = Math.floor(sec / 3600);
  const m = Math.floor((sec % 3600) / 60);
  return `Длится ${h} ч ${m} мин`;
}

function stopMaintenanceTimers() {
  if (_maintenancePollTimer) {
    clearInterval(_maintenancePollTimer);
    _maintenancePollTimer = null;
  }
  if (_maintenanceTickTimer) {
    clearInterval(_maintenanceTickTimer);
    _maintenanceTickTimer = null;
  }
}

function renderMaintenanceOverlay(maintenanceState) {
  const isActive = Boolean(maintenanceState && (maintenanceState.active || maintenanceState.is_maintenance));
  const wasActive = _maintenanceActive;
  _maintenanceActive = isActive;

  let durText = "";
  let metaText = "";
  if (isActive) {
    let durSec = Number(maintenanceState.duration_sec || 0);
    if (maintenanceState.started_at) {
      const parsedMs = Date.parse(maintenanceState.started_at);
      if (!Number.isNaN(parsedMs)) {
        _maintenanceStartedAtMs = parsedMs;
        durSec = Math.max(durSec, Math.floor((Date.now() - parsedMs) / 1000));
      }
    } else if (_maintenanceStartedAtMs == null) {
      _maintenanceStartedAtMs = Date.now() - durSec * 1000;
    }
    durText = formatMaintenanceDuration(durSec);
    const attempts = Number(maintenanceState.check_attempts || 0);
    metaText = `Проверок: ${attempts} · автопроверка каждые 10 сек`;
  } else {
    _maintenanceStartedAtMs = null;
  }

  if (typeof document !== "undefined") {
    const overlay = document.getElementById("maintenance-overlay");
    const durEl = document.getElementById("maintenance-duration");
    const metaEl = document.getElementById("maintenance-meta");
    if (overlay) {
      overlay.style.display = isActive ? "flex" : "none";
    }
    if (isActive) {
      if (durEl) durEl.textContent = durText;
      if (metaEl) {
        metaEl.textContent = metaText;
        metaEl.title = maintenanceState.reason ? String(maintenanceState.reason) : "";
      }
      if (!_maintenanceTickTimer && typeof setInterval === "function") {
        _maintenanceTickTimer = setInterval(() => {
          if (_maintenanceStartedAtMs != null && durEl) {
            const s = Math.max(0, Math.floor((Date.now() - _maintenanceStartedAtMs) / 1000));
            durEl.textContent = formatMaintenanceDuration(s);
          }
        }, 1000);
      }
      if (!_maintenancePollTimer && typeof setInterval === "function" && typeof apiFetch === "function") {
        _maintenancePollTimer = setInterval(async () => {
          try {
            const st = await apiFetch("/server-health");
            renderMaintenanceOverlay(st);
          } catch (e) { }
        }, 5000);
      }
    } else {
      stopMaintenanceTimers();
      if (wasActive && typeof refreshState === "function") {
        if (typeof showToast === "function") showToast("Игра ожила! Автоматика возобновлена", "success");
        refreshState();
        if (typeof loadProfile === "function") loadProfile();
        if (typeof switchSection === "function" && typeof activeSection !== "undefined") {
          switchSection(activeSection);
        }
      }
    }
  }

  return { active: isActive, durText, metaText, recovered: Boolean(wasActive && !isActive) };
}

document.getElementById("btn-maintenance-recheck")?.addEventListener("click", async () => {
  const btn = document.getElementById("btn-maintenance-recheck");
  if (!btn || btn.disabled) return;
  btn.disabled = true;
  const orig = btn.textContent;
  btn.textContent = "Проверяем...";
  try {
    const res = await apiFetch("/server-health/check", { method: "POST" });
    renderMaintenanceOverlay(res);
    if (res && res.active) {
      showToast("Игровой сервер пока не отвечает", "info");
    }
  } catch (e) {
    showToast("Ошибка проверки сервера", "error");
  } finally {
    btn.disabled = false;
    btn.textContent = orig;
  }
});

let _subPauseActive = false;
let _subPauseChannelUrl = "https://t.me/obwak_channel";
let _subPauseCheckInFlight = false;

function _formatSubDeleteRemaining(sec) {
  if (sec === null || sec === undefined) return "";
  const total = Math.max(0, Math.floor(Number(sec) || 0));
  const h = Math.floor(total / 3600);
  const m = Math.floor((total % 3600) / 60);
  return `До автоматического удаления аккаунта: ${h} ч ${m} мин`;
}

function renderSubscriptionPauseOverlay(gateState) {
  const isPaused = Boolean(gateState && gateState.paused);
  _subPauseActive = isPaused;
  const chUser = (gateState && gateState.channel_username) || "@obwak_channel";
  _subPauseChannelUrl = (gateState && gateState.channel_url) || "https://t.me/obwak_channel";

  if (typeof document === "undefined") return;
  const overlay = document.getElementById("subscription-pause-overlay");
  if (!overlay) return;
  overlay.style.display = isPaused ? "flex" : "none";
  if (isPaused) {
    const txtEl = document.getElementById("sub-pause-text");
    if (txtEl) {
      txtEl.textContent = `Для продолжения работы подпишитесь на канал ${chUser}. После подписки бот автоматически вернется в работу. При отсутствии подписки более 3 суток аккаунт будет удален.`;
    }
    const openBtn = document.getElementById("btn-sub-pause-open");
    if (openBtn) {
      openBtn.textContent = `Подписаться на ${chUser}`;
    }
    const metaEl = document.getElementById("sub-pause-meta");
    if (metaEl) {
      metaEl.textContent = _formatSubDeleteRemaining(gateState.delete_in_sec);
    }
  }
}
if (typeof window !== "undefined") {
  window.renderSubscriptionPauseOverlay = renderSubscriptionPauseOverlay;
}

async function checkSubscriptionPauseNow(silent = false) {
  if (!_subPauseActive || _subPauseCheckInFlight) return;
  _subPauseCheckInFlight = true;
  const btn = document.getElementById("btn-sub-pause-check");
  if (btn && !silent) btn.disabled = true;
  try {
    const res = await apiFetch("/account/subscription/check", { method: "POST", body: JSON.stringify({}) });
    if (res && res.subscribed) {
      renderSubscriptionPauseOverlay({ paused: false });
      if (typeof showToast === "function") {
        showToast("Подписка подтверждена! Бот снова запущен.", "success");
      }
      if (typeof refreshState === "function") {
        refreshState(true);
      }
    } else if (!silent && typeof showToast === "function") {
      showToast("Подписка пока не найдена. Подпишитесь на канал и нажмите снова.", "warning");
    }
  } catch (e) {
    if (!silent && typeof showToast === "function") {
      showToast(e.message || "Ошибка проверки подписки", "error");
    }
  } finally {
    _subPauseCheckInFlight = false;
    if (btn) btn.disabled = false;
  }
}

if (typeof document !== "undefined") {
  document.getElementById("btn-sub-pause-open")?.addEventListener("click", () => {
    const tg = typeof window !== "undefined" && window.Telegram && window.Telegram.WebApp;
    if (tg && typeof tg.openTelegramLink === "function") {
      tg.openTelegramLink(_subPauseChannelUrl);
    } else if (typeof window !== "undefined") {
      window.open(_subPauseChannelUrl, "_blank", "noopener,noreferrer");
    }
  });
  document.getElementById("btn-sub-pause-check")?.addEventListener("click", () => {
    checkSubscriptionPauseNow(false);
  });
  document.addEventListener("visibilitychange", () => {
    if (document.visibilityState === "visible" && _subPauseActive) {
      checkSubscriptionPauseNow(true);
    }
  });
}

let _katalaStatusSeq = 0;

function formatKatalaWaitTime(secondsLeft) {
  const sec = Math.max(0, Math.floor(Number(secondsLeft) || 0));
  if (sec <= 0) return "";
  if (sec >= 3600) {
    const h = Math.floor(sec / 3600);
    const m = Math.floor((sec % 3600) / 60);
    return `${h}ч ${String(m).padStart(2, "0")}м`;
  }
  const m = Math.floor(sec / 60);
  const s = sec % 60;
  return `${m}м ${String(s).padStart(2, "0")}с`;
}

function renderKatalaFreeStatus(statusData) {
  let text = "";
  let color = "#9ca3af";
  let disabled = true;
  let title = "";

  if (!statusData || statusData.success === false) {
    text = "Статус Каталы не проверен (запуск заблокирован)";
    color = "#fbbf24";
    disabled = true;
    title = statusData && statusData.error ? String(statusData.error) : "";
  } else if (statusData.guard_tripped === true) {
    text = "Авто-Катала остановлена защитой рублей";
    color = "#f87171";
    disabled = true;
    title = (statusData.guard && statusData.guard.guard_reason) ? String(statusData.guard.guard_reason) : "";
  } else if (statusData.free_available === true) {
    text = "Бесплатная игра доступна (0 ₽)";
    color = "#34d399";
    disabled = false;
  } else {
    disabled = true;
    color = "#f59e0b";
    const waitStr = formatKatalaWaitTime(statusData.seconds_left);
    if (waitStr) {
      text = `Бесплатная игра использована · следующая через ${waitStr}`;
    } else {
      text = "Бесплатная игра сегодня уже использована";
    }
    title = [statusData.next_free_at_msk, statusData.reason].filter(Boolean).join(" · ");
  }

  if (typeof document !== "undefined") {
    const el = document.getElementById("katala-free-status-badge");
    if (el) {
      if (typeof setTextIfChanged === "function") setTextIfChanged(el, text);
      else el.textContent = text;
      el.style.color = color;
      el.title = title;
    }
    const btn = document.getElementById("btn-katala-play") || document.querySelector('button[data-target="katala"]');
    if (btn) {
      btn.disabled = disabled;
    }
  }

  return { text, color, disabled, title };
}

async function loadKatalaStatus() {
  const seq = ++_katalaStatusSeq;
  try {
    const data = await apiFetch("/daily/katala-status");
    if (seq !== _katalaStatusSeq) return null;
    renderKatalaFreeStatus(data);
    return data;
  } catch (e) {
    if (seq !== _katalaStatusSeq) return null;
    renderKatalaFreeStatus({ success: false, free_available: false, error: e.message });
    return null;
  }
}

function updateConfigUI(cfg) {
  // Sync HUD Master Switch
  const isPaused = Boolean(cfg.is_paused);
  const masterSwitch = document.getElementById("hud-master-switch");
  const masterText = document.getElementById("hud-master-text");
  if (masterSwitch) masterSwitch.checked = !isPaused;
  if (masterText) masterText.textContent = isPaused ? "БОТ: ВЫКЛ" : "БОТ: ВКЛ";
  const stSlice = typeof liveSlices !== "undefined" && liveSlices.data ? liveSlices.data.state : null;
  if (stSlice && stSlice.scheduler) {
    stSlice.scheduler.is_paused = isPaused;
    stSlice.scheduler.status = isPaused ? "paused" : "active";
  }
  _syncHudStatusBadge(
    isPaused,
    Boolean(stSlice?.scheduler?.night_mode_active),
    Boolean(stSlice?.maintenance?.is_maintenance)
  );

  // Sync checkboxes
  const checkboxKeys = [
    "is_paused", "sleep_mode_enabled", "auto_toilet_paper", "auto_business",
    "auto_beard", "auto_podogrev", "auto_podogrev_send", "auto_katala", "auto_monthly_tasks",
    "auto_poker_enabled", "auto_fartovy_enabled", "auto_zaruby_enabled",
    "auto_biceps", "auto_spit_balanda", "auto_throw_yeast",
    "auto_boss_enabled", "auto_boss_hits", "auto_boss_summon", "boss_auto_melee",
    "boss_allow_paid_weapons", "boss_auto_buy_keys", "auto_prison", "auto_masters", "auto_gifts",
    "auto_friends", "auto_events", "friend_accept_all", "friend_auto_decline_below",
    "auto_kolsik", "tg_notifications_enabled"
  ];
  checkboxKeys.forEach(k => {
    const el = document.getElementById(`cfg-${k}`);
    if (el && cfg[k] !== undefined) {
      el.checked = Boolean(cfg[k]);
    }
  });

  const tgEnabled = cfg.tg_notifications_enabled !== false;
  const tgModulesList = document.getElementById("tg-notify-modules-list");
  if (tgModulesList) {
    tgModulesList.classList.toggle("is-collapsed", !tgEnabled);
  }
  const tgMods = (cfg.tg_notify_modules && typeof cfg.tg_notify_modules === "object") ? cfg.tg_notify_modules : {};
  document.querySelectorAll(".tg-notify-module-cb").forEach((cb) => {
    const modKey = cb.getAttribute("data-module");
    if (!modKey) return;
    cb.checked = tgMods[modKey] !== false;
    cb.disabled = !tgEnabled || (modKey === "boss_auto_combo" && tgMods.bosses === false);
  });

  // Sync Boss Queue UI (skip if Boss Menu is actively being edited)
  if (!(typeof window.isBossMenuEditing === "function" && window.isBossMenuEditing())) {
    updateBossQueueUI(cfg.boss_targets || []);
  }

  // Sync Boss Auto-Buy Keys UI
  syncBossAutoBuyKeysUI(cfg);

  // Sync Kolsik Currency
  if (cfg.kolsik_currency) {
    const isRub = cfg.kolsik_currency === "rubles";
    const rubRadio = document.getElementById("kolsik-cur-rubles");
    const papRadio = document.getElementById("kolsik-cur-paper");
    if (rubRadio) rubRadio.checked = isRub;
    if (papRadio) papRadio.checked = !isRub;
  }

  const autoFriendsSec = document.getElementById("cfg-auto_friends_sec");
  if (autoFriendsSec && cfg.auto_friends !== undefined) {
    autoFriendsSec.checked = Boolean(cfg.auto_friends);
  }

  const zarubyTierEl = document.getElementById("cfg-auto_zaruby_tier");
  if (zarubyTierEl && cfg.auto_zaruby_tier) {
    zarubyTierEl.value = cfg.auto_zaruby_tier;
  }

  // Filter mode AND / OR
  const filterMode = cfg.friend_filter_mode || "and";
  document.getElementById("btn-filter-mode-and")?.classList.toggle("active", filterMode === "and");
  document.getElementById("btn-filter-mode-or")?.classList.toggle("active", filterMode === "or");

  // Obshak friend filter controls
  const reqObshakEl = document.getElementById("cfg-friend_require_obshak");
  if (reqObshakEl && cfg.friend_require_obshak !== undefined) {
    reqObshakEl.checked = Boolean(cfg.friend_require_obshak);
  }
  const minObshakEl = document.getElementById("cfg-friend_min_obshak_type");
  if (minObshakEl && cfg.friend_min_obshak_type) {
    minObshakEl.value = cfg.friend_min_obshak_type;
  }

  // Auto-parse news toggle
  const autoParseNewsEl = document.getElementById("cfg-auto_parse_news_raids");
  if (autoParseNewsEl && cfg.auto_parse_news_raids !== undefined) {
    autoParseNewsEl.checked = Boolean(cfg.auto_parse_news_raids);
  }

  // Auto-cleanup controls
  const autoCleanupEl = document.getElementById("cfg-auto_friend_cleanup");
  if (autoCleanupEl && cfg.auto_friend_cleanup !== undefined) {
    autoCleanupEl.checked = Boolean(cfg.auto_friend_cleanup);
  }
  const inactDaysEl = document.getElementById("cfg-friend_cleanup_inactive_days");
  if (inactDaysEl && cfg.friend_cleanup_inactive_days !== undefined) {
    inactDaysEl.value = cfg.friend_cleanup_inactive_days;
  }
  const dailyLimEl = document.getElementById("cfg-friend_cleanup_daily_limit");
  if (dailyLimEl && cfg.friend_cleanup_daily_limit !== undefined) {
    dailyLimEl.value = cfg.friend_cleanup_daily_limit;
  }

  // Sleep hours
  const startEl = document.getElementById("cfg-sleep_start_hour");
  const endEl = document.getElementById("cfg-sleep_end_hour");
  if (startEl && cfg.sleep_start_hour !== undefined) startEl.value = cfg.sleep_start_hour;
  if (endEl && cfg.sleep_end_hour !== undefined) endEl.value = cfg.sleep_end_hour;

  // Friend filter thresholds
  const friendInputs = [
    "friend_min_talents", "friend_min_poison_damage",
    "friend_min_level", "friend_min_authority", "friend_min_biceps"
  ];
  friendInputs.forEach(k => {
    const el = document.getElementById(`cfg-${k}`);
    if (el && cfg[k] !== undefined) {
      el.value = cfg[k];
    }
  });
}

// --- 4.2 Live Profile (Главная) ---
function renderProfileData(data) {
  if (!data || !data.success) return;
  const incomingTs = Number(data.server_now_ts || 0);
  if (incomingTs > 0 && window._lastProfileFreshTs && incomingTs < window._lastProfileFreshTs - 0.5) {
    return;
  }
  if (incomingTs > 0) {
    window._lastProfileFreshTs = incomingTs;
  }
  liveSlices.data.profile = data;
  playerProfile = data;
  if (data.characterLayers) {
    window.characterLayers = data.characterLayers;
  }
  const prof = data.profile || {};
  const cur = data.currencies || {};
  const wep = data.weapons || {};

  setTextIfChanged(document.getElementById("player-nickname"), prof.nickname || "Арестант");
  setTextIfChanged(document.getElementById("player-level-badge"), `Ур. ${prof.level || 1}`);
  setTextIfChanged(document.getElementById("player-avatar-badge"), (prof.nickname || "П")[0].toUpperCase());

  setTextIfChanged(document.getElementById("stat-authority"), formatNum(prof.authority));
  setTextIfChanged(document.getElementById("stat-biceps"), formatNum(prof.biceps));
  const totalTalents = window.totalTalentsCached || prof.talentPointsTotal || prof.talents || 0;
  setTextIfChanged(document.getElementById("stat-talents"), formatNum(totalTalents));

  if (prof.energy !== undefined && prof.energy !== null && Number(prof.maxEnergy) > 0) {
    const curEnergy = Number(prof.energy);
    const maxEnergy = Number(prof.maxEnergy);
    if (Number.isFinite(curEnergy) && curEnergy >= 0) {
      setTextIfChanged(document.getElementById("stat-energy"), `${curEnergy}/${maxEnergy}`);
      setTextIfChanged(document.getElementById("prison-stat-energy"), `${curEnergy}/${maxEnergy}`);
      const energyPct = Math.min(100, Math.round((curEnergy / maxEnergy) * 100));
      setWidthIfChanged(document.getElementById("energy-progress-fill"), `${energyPct}%`);
      setWidthIfChanged(document.getElementById("prison-energy-progress-fill"), `${energyPct}%`);
    }
  }
  updateEnergyTimer();

  setTextIfChanged(document.getElementById("cur-cigs"), formatNum(cur.cigarettes));
  setTextIfChanged(document.getElementById("cur-sugar"), formatNum(cur.sugar));
  setTextIfChanged(document.getElementById("cur-rubles"), formatNum(cur.rubles));
  setTextIfChanged(document.getElementById("cur-paper"), formatNum(cur.paper));
  setTextIfChanged(document.getElementById("cur-soap"), formatNum(cur.soap));
  if (typeof updatePokerSoapButtonState === "function") updatePokerSoapButtonState(cur.soap);
  if (cur.stew !== undefined) {
    setTextIfChanged(document.getElementById("cur-stew"), formatNum(cur.stew));
  }
  if (data.parcels_progress && typeof renderParcelsProgress === "function") {
    renderParcelsProgress(data.parcels_progress);
  }
  renderResourceDeltas(data.resource_deltas, cur);

  setTextIfChanged(document.getElementById("inv-poison-count"), `${wep.poisonCount || 0} шт.`);
  setTextIfChanged(document.getElementById("inv-gunshot-count"), `${wep.gunshotCount || 0} шт.`);
  setTextIfChanged(document.getElementById("inv-knife-count"), `${wep.knifeCount || 0} шт.`);

  setTextIfChanged(document.getElementById("boss-poison-count"), `${wep.poisonCount || 0} шт.`);
  setTextIfChanged(document.getElementById("boss-gunshot-count"), `${wep.gunshotCount || 0} шт.`);
  setTextIfChanged(document.getElementById("boss-knife-count"), `${wep.knifeCount || 0} шт.`);

  renderBusinesses();

  if (data.toiletPaper || prof.toiletPaper) {
    updateToiletPaperState(data.toiletPaper || prof.toiletPaper);
  } else {
    updateToiletPaperState({ canClaim: Boolean(prof.canClaimToiletPaper), resetMode: "midnight_msk" });
  }
}

function formatResourceDelta(value) {
  if (value === null || value === undefined || value === "" || Number.isNaN(Number(value))) {
    return { text: "", cls: "is-empty" };
  }
  const n = Math.trunc(Number(value));
  if (n > 0) return { text: `+${formatNum(n)}`, cls: "is-positive" };
  if (n < 0) return { text: `-${formatNum(Math.abs(n))}`, cls: "is-negative" };
  return { text: "0", cls: "is-zero" };
}

function renderParcelsProgress(parcels) {
  if (!parcels || typeof parcels !== "object") return;
  if (parcels.stew_count !== undefined && parcels.stew_count !== null) {
    setTextIfChanged(document.getElementById("cur-stew"), formatNum(parcels.stew_count));
  }
  const aCur = Math.max(0, Number(parcels.achievements_current || 0));
  const aTgt = Math.max(1, Number(parcels.achievements_target || 50));
  const aPct = Math.min(100, Math.round((aCur / aTgt) * 100));
  setTextIfChanged(document.getElementById("home-achiev-progress-text"), `${aCur} / ${aTgt}`);
  setWidthIfChanged(document.getElementById("home-achiev-progress-fill"), `${aPct}%`);

  const pCur = Math.max(0, Number(parcels.guaranteed_item_current || 0));
  const pTgt = Math.max(1, Number(parcels.guaranteed_item_target || 20));
  const pPct = Math.min(100, Math.round((pCur / pTgt) * 100));
  setTextIfChanged(document.getElementById("home-parcel-pity-text"), `${pCur} / ${pTgt}`);
  setWidthIfChanged(document.getElementById("home-parcel-pity-fill"), `${pPct}%`);
}

function renderResourceDeltas(resourceDeltas, currentCurrencies = null) {
  const keys = [
    ["cigarettes", "cigarettes"],
    ["sugar", "sugar"],
    ["rubles", "rubles"],
    ["paper", "paper"],
    ["soap", "soap"],
    ["stew", "stew"],
    ["poker_chips", "pokerChips"],
    ["match_red", "redMatches"],
    ["match_blue", "blueMatches"],
    ["wheel_tickets", "wheelTickets"],
    ["weapon_poison", "weapon_poison"],
    ["weapon_gunshot", "weapon_gunshot"],
    ["weapon_knife", "weapon_knife"],
  ];
  const deltas = (resourceDeltas && resourceDeltas.deltas) || {};
  const baseline = (resourceDeltas && resourceDeltas.baseline) || {};
  const capturedAt = resourceDeltas && resourceDeltas.captured_at ? formatMoscowTime(resourceDeltas.captured_at) : "";
  const timePrefix = capturedAt ? `с ${capturedAt}` : "за сутки";

  for (const [key, aliasKey] of keys) {
    const el = document.getElementById(`res-${key}-delta`);
    if (!el) continue;
    const rawVal = Object.prototype.hasOwnProperty.call(deltas, key)
      ? deltas[key]
      : (Object.prototype.hasOwnProperty.call(deltas, aliasKey) ? deltas[aliasKey] : null);
    const formatted = formatResourceDelta(rawVal);
    el.className = `resource-delta ${formatted.cls}`;
    setTextIfChanged(el, formatted.text);
    if (formatted.cls !== "is-empty" && Object.prototype.hasOwnProperty.call(baseline, key)) {
      const baseVal = Number(baseline[key] || 0);
      const curVal = currentCurrencies && currentCurrencies[key] !== undefined
        ? Number(currentCurrencies[key])
        : baseVal + Number(rawVal || 0);
      el.title = `Суточная дельта (МСК, ${timePrefix}): было ${formatNum(baseVal)} -> стало ${formatNum(curVal)} (${formatted.text})`;
    } else {
      el.title = "";
    }
  }
}

async function loadProfile() {
  try {
    const data = await apiFetch("/live/profile");
    renderProfileData(data);
  } catch (err) {
    console.warn("loadProfile error:", err);
  }
}

let toiletPaperResetState = null;
let _tpRefreshTriggered = false;

function updateToiletPaperState(tpObj) {
  if (!tpObj) return;
  const targetMs = tpObj.nextResetAt
    ? Date.parse(tpObj.nextResetAt)
    : (tpObj.secondsUntilReset ? getSyncedNowMs() + Number(tpObj.secondsUntilReset) * 1000 : null);
  toiletPaperResetState = {
    canClaim: Boolean(tpObj.canClaim),
    resetMode: tpObj.resetMode || "midnight_msk",
    nextResetMs: Number.isFinite(targetMs) ? targetMs : null,
  };
  _tpRefreshTriggered = false;
  updateToiletPaperTimer();
}

function updateToiletPaperTimer() {
  const badge = document.getElementById("toilet-paper-timer-badge");
  const btn = document.querySelector('.btn-routine-action[data-target="toilet_paper"]');
  if (!badge) return;

  if (!toiletPaperResetState) {
    badge.className = "tp-timer-badge";
    badge.textContent = "Загрузка статуса...";
    return;
  }

  if (toiletPaperResetState.canClaim) {
    badge.className = "tp-timer-badge tp-timer-ready";
    badge.textContent = "Доступно сейчас";
    if (btn) btn.disabled = false;
    return;
  }

  const nowMs = getSyncedNowMs();
  let remSec = 0;
  if (toiletPaperResetState.nextResetMs) {
    remSec = Math.max(0, Math.floor((toiletPaperResetState.nextResetMs - nowMs) / 1000));
  } else {
    // Fallback compute next 00:00 MSK (UTC+3)
    const mskOffsetMs = 3 * 3600 * 1000;
    const nowMsk = new Date(nowMs + mskOffsetMs);
    const nextMidnightMsk = Date.UTC(nowMsk.getUTCFullYear(), nowMsk.getUTCMonth(), nowMsk.getUTCDate() + 1, 0, 0, 0) - mskOffsetMs;
    remSec = Math.max(0, Math.floor((nextMidnightMsk - nowMs) / 1000));
  }

  if (remSec <= 0) {
    badge.className = "tp-timer-badge tp-timer-ready";
    badge.textContent = "Сброс наступил — обновление...";
    if (!_tpRefreshTriggered) {
      _tpRefreshTriggered = true;
      loadProfile();
    }
    return;
  }

  badge.className = "tp-timer-badge tp-timer-wait";
  badge.textContent = `Сброс через ${formatCountdown(remSec)}`;
}

function updateEnergyTimer() {
  const timerEls = [
    document.getElementById("energy-restore-timer"),
    document.getElementById("prison-energy-restore-timer"),
  ].filter(Boolean);
  if (!playerProfile || !playerProfile.profile) return;
  const prof = playerProfile.profile;
  const rawEnergy = Number(prof.energy);
  const maxEnergy = Number(prof.maxEnergy);
  if (!Number.isFinite(rawEnergy) || !Number.isFinite(maxEnergy) || maxEnergy <= 0) return;

  const lastTimeStr = prof.lastEnergyRestoreTime;
  const interval = Math.max(1, Number(prof.energyRestoreIntervalSeconds || 300));
  const nowSec = (typeof getSyncedNowMs === "function" ? getSyncedNowMs() : Date.now()) / 1000;

  let effectiveEnergy = rawEnergy;
  let remaining = interval;
  const absNextTs = Number(prof.next_energy_at_ts || 0);
  if (rawEnergy < maxEnergy && absNextTs > 0) {
    if (nowSec >= absNextTs) {
      const extraTicks = 1 + Math.floor((nowSec - absNextTs) / interval);
      effectiveEnergy = Math.min(maxEnergy, rawEnergy + extraTicks);
      remaining = Math.max(0, Math.floor(interval - ((nowSec - absNextTs) % interval)));
    } else {
      remaining = Math.max(0, Math.floor(absNextTs - nowSec));
    }
  } else if (lastTimeStr && rawEnergy < maxEnergy) {
    const lastSec = new Date(lastTimeStr).getTime() / 1000;
    if (!isNaN(lastSec) && lastSec > 0 && nowSec >= lastSec) {
      const diff = nowSec - lastSec;
      const regenTicks = Math.floor(diff / interval);
      if (regenTicks > 0) {
        effectiveEnergy = Math.min(maxEnergy, rawEnergy + regenTicks);
      }
      const elapsed = diff % interval;
      remaining = Math.max(0, Math.floor(interval - elapsed));
    }
  }

  // Плавная локальная интерполяция энергии на Главной и в Ходках синхронно
  for (const statEl of [document.getElementById("stat-energy"), document.getElementById("prison-stat-energy")]) {
    if (statEl) {
      setTextIfChanged(statEl, `${effectiveEnergy}/${maxEnergy}`);
    }
  }
  const pct = maxEnergy > 0 ? Math.min(100, Math.round((effectiveEnergy / maxEnergy) * 100)) : 0;
  for (const fillEl of [document.getElementById("energy-progress-fill"), document.getElementById("prison-energy-progress-fill")]) {
    if (fillEl && maxEnergy > 0) {
      setWidthIfChanged(fillEl, `${pct}%`);
    }
  }

  if (timerEls.length === 0) return;
  let timerText = "восстановление: --:--";
  if (effectiveEnergy >= maxEnergy) {
    timerText = "восстановление: Максимум";
  } else if (lastTimeStr && !isNaN(new Date(lastTimeStr).getTime())) {
    const m = Math.floor(remaining / 60);
    const s = Math.floor(remaining % 60);
    timerText = `восстановление: ${String(m).padStart(2, "0")}:${String(s).padStart(2, "0")}`;
  }
  for (const tEl of timerEls) {
    setTextIfChanged(tEl, timerText);
  }
}


// --- 4.5 Live Catalogs ---
async function loadCatalogs() {
  try {
    const data = await apiFetch("/catalogs");
    if (!data.success) return;
    catalogsData = data;

    // Populate Daily Boss Queue Checklist
    renderBossQueueChecklist(data.bosses || []);
  } catch (err) {
    console.warn("loadCatalogs error:", err);
  }
}

function renderBossQueueChecklist(bosses) {
  const container = document.getElementById("boss-queue-checklist");
  if (!container) return;

  const normalizeTarget = item => {
    if (typeof item === "object" && item !== null) {
      return {
        bossId: Number(item.bossId ?? item.boss_id ?? item.id),
        name: item.name || item.bossName,
        mode: item.mode || "pacansky",
        limit: Number(item.limit || 7),
        enabled: item.enabled !== false,
      };
    }
    return { bossId: Number(item), mode: "pacansky", limit: 7, enabled: true };
  };

  const currentTargets = (Array.isArray(botConfig.boss_targets) ? botConfig.boss_targets : []).map(normalizeTarget);
  const patchRow = (row, b) => {
    const isChecked = currentTargets.some(t => t.bossId === Number(b.id) && t.enabled !== false);
    const chk = row.querySelector("input");
    const lbl = row.querySelector(".boss-q-label");
    setTextIfChanged(lbl, `${b.name} (${formatNum(b.hp)} HP)`);
    if (chk && chk.checked !== isChecked) chk.checked = isChecked;
  };

  reconcileKeyedList(
    container,
    bosses || [],
    b => b.id,
    b => `${b.id}|${b.name}|${b.hp}|${currentTargets.some(t => t.bossId === Number(b.id) && t.enabled !== false)}`,
    b => {
      const isChecked = currentTargets.some(t => t.bossId === Number(b.id) && t.enabled !== false);
      const row = document.createElement("label");
      row.setAttribute("data-boss-id", String(b.id));
      row.style.cssText = "display: flex; align-items: center; justify-content: space-between; background: var(--secondary); padding: 6px 10px; border-radius: 6px; cursor: pointer;";
      row.innerHTML = `
        <span class="boss-q-label" style="font-size: 12px; font-weight: 600;">${b.name} (${formatNum(b.hp)} HP)</span>
        <input type="checkbox" value="${b.id}" ${isChecked ? 'checked' : ''} style="width: 16px; height: 16px;">
      `;
      const chk = row.querySelector("input");
      chk.addEventListener("change", async () => {
        let targets = (Array.isArray(botConfig.boss_targets) ? botConfig.boss_targets : []).map(normalizeTarget);
        if (chk.checked) {
          const idx = targets.findIndex(t => t.bossId === Number(b.id));
          if (idx >= 0) {
            targets[idx].enabled = true;
          } else {
            targets.push({ bossId: Number(b.id), name: b.name, mode: "pacansky", limit: 7, enabled: true });
          }
        } else {
          targets = targets.filter(t => t.bossId !== Number(b.id));
        }
        botConfig.boss_targets = targets;
        updateBossQueueUI(targets);
        await apiFetch("/config", {
          method: "PATCH",
          body: JSON.stringify({ boss_targets: targets }),
        });
        showToast("Очередь боссов обновлена", "info");
      });
      return row;
    },
    (row, b) => patchRow(row, b),
    '<div style="color: var(--muted-foreground); font-size: 11px;">Каталог боссов пуст</div>'
  );
}

// --- 4.6 Routine & Businesses ---
let isBusinessesExpanded = false;

function renderBusinesses() {
  const container = document.getElementById("businesses-list");
  const pillsContainer = document.getElementById("biz-pending-pills");
  const bizList = playerProfile.businesses || [];

  // 1. Pending rewards pills in accordion header
  if (pillsContainer) {
    const pending = playerProfile.pendingResources || {};
    const orderedKeys = ["cigarettes", "rubles", "authority", "respect", "rating", "sugar"];
    const pills = [];
    for (const key of orderedKeys) {
      if (pending[key]) {
        pills.push(`<span class="biz-pending-pill">${renderResourceBadge({ currency: key, amount: pending[key] })}</span>`);
      }
    }
    for (const [key, val] of Object.entries(pending)) {
      if (val && !orderedKeys.includes(key)) {
        pills.push(`<span class="biz-pending-pill">${renderResourceBadge({ currency: key, amount: val })}</span>`);
      }
    }
    if (pills.length === 0) {
      pills.push('<span class="biz-pending-pill">0 ресурсов</span>');
    }
    pillsContainer.innerHTML = pills.join("");
  }

  const btnToggleText = document.getElementById("btn-toggle-biz-text");
  const btnToggleIcon = document.getElementById("btn-toggle-biz-icon");
  setTextIfChanged(btnToggleText, `(${bizList.length})`);
  setTextIfChanged(btnToggleIcon, isBusinessesExpanded ? "▴" : "▾");

  if (!container) return;
  const patchBiz = (item, b) => {
    const rewardAmount = b.rewardPerLevel ? b.rewardPerLevel * (b.level || 1) : (b.currentReward || 0);
    const rewardInfo = rewardAmount ? `+${formatNum(rewardAmount)} / 8ч` : "";
    const titleEl = item.querySelector(".biz-title");
    if (titleEl) {
      const zoneBadge = b.prisonName ? ` <span style="font-weight: 500; font-size: 10px; color: var(--muted-foreground);">· ${b.prisonName}</span>` : "";
      const titleHtml = `${b.title || b.name || `Бизнес #${b.businessId || ''}`}${zoneBadge}`;
      if (titleEl.innerHTML !== titleHtml) titleEl.innerHTML = titleHtml;
    }
    const subEl = item.querySelector(".biz-sub");
    if (subEl) {
      const html = `${renderResourceIcon(b.rewardType || 'cigarettes', 'res-icon')} <span>${rewardInfo || 'Доход'}</span>`;
      if (subEl.innerHTML !== html) subEl.innerHTML = html;
    }
    setTextIfChanged(item.querySelector(".biz-lvl"), `Ур. ${b.level || 0}/${b.maxLevel || 8}`);
  };

  reconcileKeyedList(
    container,
    bizList,
    b => `${b.businessId}-${b.prisonId || 1}`,
    b => `${b.businessId}|${b.prisonId}|${b.prisonName || ''}|${b.title}|${b.level}|${b.rewardPerLevel}`,
    b => {
      const item = document.createElement("div");
      item.setAttribute("data-biz-id", String(b.businessId));
      item.style.cssText = "display: flex; justify-content: space-between; align-items: center; background: var(--secondary); padding: 8px 10px; border-radius: 6px;";
      item.innerHTML = `
        <div>
          <div class="biz-title" style="font-weight: 700; color: #fff;"></div>
          <div class="biz-sub" style="font-size: 10px; color: var(--muted-foreground);"></div>
        </div>
        <div style="display: flex; align-items: center; gap: 8px;">
          <span class="biz-lvl" style="color: #34d399; font-weight: 700; font-size: 12px;"></span>
          <button class="btn btn-secondary btn-sm btn-upgrade-biz" data-biz-id="${b.businessId}" data-prison-id="${b.prisonId}" style="padding: 3px 8px; font-size: 11px;">
            Улучшить
          </button>
        </div>
      `;
      const upgBtn = item.querySelector(".btn-upgrade-biz");
      upgBtn.addEventListener("click", async () => {
        if (upgBtn.disabled) return;
        upgBtn.disabled = true;
        try {
          const res = await apiFetch("/actions/business/upgrade", {
            method: "POST",
            body: JSON.stringify({ businessId: b.businessId, prisonId: b.prisonId }),
          });
          if (res.success) {
            showToast(`Бизнес ${b.title || ''} успешно улучшен!`, "success");
            loadProfile();
          }
        } catch (e) {
          showToast(`Ошибка улучшения: ${e.message}`, "error");
          if (String(e.message || "").toLowerCase().includes("максимальный уровень")) {
            upgBtn.textContent = "Макс.";
            return;
          }
        }
        upgBtn.disabled = false;
      });
      patchBiz(item, b);
      return item;
    },
    (item, b) => patchBiz(item, b),
    '<div style="color: var(--muted-foreground); font-size: 11px; padding: 6px;">Нет приобретенных бизнесов</div>'
  );
}

let monthlyScheduleExpanded = false;
let _monthlyScrolledOnce = false;

function toggleMonthlyScheduleAccordion(forceState = null) {
  monthlyScheduleExpanded = forceState !== null ? Boolean(forceState) : !monthlyScheduleExpanded;
  const acc = document.getElementById("monthly-schedule-accordion");
  const body = document.getElementById("monthly-schedule-body");
  if (acc) acc.setAttribute("data-expanded", monthlyScheduleExpanded ? "true" : "false");
  if (body) body.style.display = monthlyScheduleExpanded ? "block" : "none";
  if (monthlyScheduleExpanded && !_monthlyScrolledOnce && body) {
    _monthlyScrolledOnce = true;
    const todayRow = body.querySelector(".monthly-schedule-row.is-today");
    todayRow?.scrollIntoView?.({ block: "center", behavior: "smooth" });
  }
}

document.getElementById("btn-toggle-monthly-schedule")?.addEventListener("click", () => {
  toggleMonthlyScheduleAccordion();
});

function renderMonthlyStateData(data) {
  const el = document.getElementById("monthly-progress-text");
  if (!el) return;
  if (data) liveSlices.data.monthly = data;
  if (data && data.success && (data.state || Array.isArray(data.schedule))) {
    const st = data.state || {};
    const completedCnt = Number(data.completed_count ?? st.summary?.completedCount ?? st.user?.completedCount ?? 0);
    const totalDays = Number(data.total_days ?? st.summary?.totalDays ?? 30);
    const completedDisp = st.summary?.completedDisplay || `${completedCnt}/${totalDays}`;
    const rewardsList = Array.isArray(data.rewards) ? data.rewards : [];
    const claimableCnt = rewardsList.length
      ? rewardsList.filter(r => r.claimable).length
      : (Array.isArray(st.user?.claimableTiers) ? st.user.claimableTiers.length : 0);

    let text = `Выполнено: <b>${escapeHtml(completedDisp)}</b> • Готово к сбору наград: <b>${claimableCnt}</b>`;
    const todayTask = data.today_task || st.today;
    if (todayTask && todayTask.title) {
      const cur = Number(todayTask.current ?? todayTask.progress ?? 0);
      const tgt = Number(todayTask.target ?? 0);
      const progSuffix = tgt > 0 ? ` (${cur}/${tgt})` : "";
      text += ` • Сегодня: <i>${escapeHtml(todayTask.title)}</i>${progSuffix}`;
    }
    if (el.innerHTML !== text) el.innerHTML = text;

    // 1. Рендер ленты этапных наград месяца
    const rewardsEl = document.getElementById("monthly-rewards-ribbon");
    if (rewardsEl) {
      if (rewardsList.length) {
        rewardsEl.innerHTML = rewardsList.map(rw => {
          const items = Array.isArray(rw.items) && rw.items.length
            ? rw.items
            : [{ title: rw.title, amount: rw.amount, icon: rw.icon }];
          const itemsHtml = items.map(it => {
            const iconRel = String(it.icon || "assets/icons/stash.webp").replace(/^\/+/, "");
            const iconSrc = typeof resolveAppAssetUrl === "function" ? resolveAppAssetUrl(`/static/${iconRel}`) : iconRel;
            return `<span style="display:inline-flex;align-items:center;gap:3px;font-weight:700;color:#fff;" title="${escapeHtml(it.title || "")}"><img src="${escapeHtml(iconSrc)}" class="game-icon-xs" alt="">x${formatNum(it.amount)}</span>`;
          }).join(" ");
          const reqCnt = Number(rw.required_count || rw.tier || 0);
          const curCnt = Number(rw.current_count ?? completedCnt);
          let statusHtml = `<span style="color:var(--muted-foreground);">Осталось ${Math.max(0, reqCnt - curCnt)}</span>`;
          let cls = "";
          if (rw.status === "claimed") {
            cls = "is-claimed";
            statusHtml = `<span style="color:#4ade80;font-weight:700;">${typeof renderUiIcon === 'function' ? renderUiIcon('check', 14) : ''} Получено</span>`;
          } else if (rw.claimable || rw.status === "claimable") {
            cls = "is-claimable";
            statusHtml = `<button type="button" class="btn btn-primary btn-sm btn-monthly-claim-tier" data-tier="${escapeHtml(String(rw.tier ?? rw.reward_id))}" style="padding:2px 8px;font-size:10px;">Забрать</button>`;
          }
          return `
            <div class="monthly-reward-card ${cls}">
              <div style="color:var(--muted-foreground);font-size:10px;">Выполни <b>${reqCnt}</b> делюг</div>
              <div class="monthly-reward-items">${itemsHtml}</div>
              <div>${statusHtml}</div>
            </div>
          `;
        }).join("");

        rewardsEl.querySelectorAll(".btn-monthly-claim-tier").forEach(btn => {
          btn.addEventListener("click", async () => {
            const tier = btn.getAttribute("data-tier");
            btn.disabled = true;
            try {
              const res = await apiFetch("/monthly/claim", {
                method: "POST",
                body: JSON.stringify({ tier: Number(tier) }),
              });
              showToast(`Награда за ${tier} делюг получена!`, "success");
              if (res) renderMonthlyStateData(res);
              refreshState();
            } catch (err) {
              showToast(`Ошибка сбора награды: ${err.message}`, "error");
              btn.disabled = false;
            }
          });
        });
      } else {
        rewardsEl.innerHTML = "";
      }
    }

    // 2. Рендер аккордеона календаря делюг
    const titleEl = document.getElementById("monthly-schedule-title");
    const badgeEl = document.getElementById("monthly-schedule-badge");
    const tbodyEl = document.getElementById("monthly-schedule-tbody");
    const accEl = document.getElementById("monthly-schedule-accordion");
    const bodyEl = document.getElementById("monthly-schedule-body");
    if (accEl) accEl.setAttribute("data-expanded", monthlyScheduleExpanded ? "true" : "false");
    if (bodyEl) bodyEl.style.display = monthlyScheduleExpanded ? "block" : "none";

    if (titleEl) {
      const mLabel = data.month_label || "Месяц";
      setTextIfChanged(titleEl, `Расписание на месяц (${mLabel})`);
    }
    if (badgeEl) {
      setTextIfChanged(badgeEl, completedDisp);
    }

    const sched = Array.isArray(data.schedule) ? data.schedule : [];
    if (tbodyEl) {
      tbodyEl.innerHTML = sched.length
        ? sched.map(row => {
          const stCode = row.status || "upcoming";
          const rowCls = `monthly-schedule-row is-${stCode}${row.is_today ? " is-today" : ""}`;
          const dateCell = `
            <div style="white-space:nowrap;font-weight:${row.is_today ? "700" : "600"};color:${row.is_today ? "#fde68a" : "#fff"};">
              ${escapeHtml(row.date_label || String(row.day_num))} <span style="font-size:10px;color:var(--muted-foreground);">${escapeHtml(row.weekday || "")}</span>
            </div>
            ${row.is_today ? `<span class="badge" style="background:rgba(251,191,36,0.22);color:#fbbf24;font-size:9px;padding:1px 5px;margin-top:2px;display:inline-block;">Сегодня</span>` : ""}
          `;
          const hasTitle = Boolean(row.title && String(row.title).trim());
          const tgt = Number(row.target || 0);
          const cur = Number(row.progress || 0);
          const progStr = hasTitle && tgt > 0 ? ` <span style="color:var(--muted-foreground);">(${formatNum(cur)}/${formatNum(tgt)})</span>` : "";
          const taskCell = hasTitle
            ? `<span style="color:#e5e7eb;">${escapeHtml(row.title)}</span>${progStr}`
            : `<span style="color:var(--muted-foreground);font-style:italic;">Откроется ${escapeHtml(row.date_label || "")}</span>`;

          let statusBadge = `<span style="color:var(--muted-foreground);">Ожидается</span>`;
          if (stCode === "completed") statusBadge = `<span style="color:#4ade80;font-weight:700;">${typeof renderUiIcon === 'function' ? renderUiIcon('check', 14) : ''} Выполнено</span>`;
          else if (stCode === "missed") statusBadge = `<span style="color:#f87171;">Пропущено</span>`;
          else if (stCode === "today") statusBadge = `<span style="color:#fbbf24;font-weight:700;">Активно</span>`;

          return `<tr class="${rowCls}"><td>${dateCell}</td><td>${taskCell}</td><td style="white-space:nowrap;">${statusBadge}</td></tr>`;
        }).join("")
        : `<tr><td colspan="3" style="color:var(--muted-foreground);text-align:center;">Нет данных календаря</td></tr>`;
    }
  } else {
    setTextIfChanged(el, "Ежемесячные задания и награды активны");
  }
}

async function loadMonthlyState() {
  const el = document.getElementById("monthly-progress-text");
  if (!el) return;
  try {
    const data = await apiFetch("/monthly/state");
    renderMonthlyStateData(data);
  } catch (e) {
    setTextIfChanged(el, "Месячные делюги активны");
  }
}

async function loadRoutine() {
  renderBusinesses();
  loadMonthlyState();
}

function updateBusinessCountdown() {
  const el = document.getElementById("biz-countdown");
  const card = document.getElementById("biz-collect-card");
  const collectBtn = document.getElementById("btn-collect-business");
  if (!el) return;

  let diff = 0;
  const nextAtStr = playerProfile.nextBusinessCollectAt;
  const lastCollectStr = playerProfile.lastBusinessCollectTime || playerProfile.lastCollectTime;

  if (nextAtStr && !isNaN(Date.parse(nextAtStr))) {
    diff = (Date.parse(nextAtStr) - getSyncedNowMs()) / 1000;
  } else if (lastCollectStr && !isNaN(Date.parse(lastCollectStr))) {
    const lastSec = Date.parse(lastCollectStr) / 1000;
    const nowSec = getSyncedNowMs() / 1000;
    const cdSec = Number(playerProfile.businessCooldownTotalSec || 8 * 3600);
    diff = (lastSec + cdSec) - nowSec;
  }

  if (!diff || diff <= 0) {
    el.textContent = "Готово!";
    el.style.color = "#34d399";
    if (card) card.classList.remove("business-cooldown-locked");
    if (collectBtn) {
      collectBtn.disabled = false;
      const collectHtml = `${gameIcon("rubles", "Рубли", "game-icon-sm")} Собрать прибыль сейчас`;
      if (collectBtn.innerHTML !== collectHtml) {
        collectBtn.innerHTML = collectHtml;
      }
    }
  } else {
    const cdStr = formatCountdown(diff);
    el.textContent = cdStr;
    el.style.color = "#fbbf24";
    if (card) card.classList.add("business-cooldown-locked");
    if (collectBtn) {
      collectBtn.disabled = true;
      setTextIfChanged(collectBtn, `Доступно через ${cdStr}`);
    }
  }
}


// --- 4.10 Talents ---
function isValidTalentsState(s) {
  if (!s || typeof s !== "object") return false;
  const req = Number(s.requiredDamage || s.next_point_damage || 0);
  const cur = Number(s.currentDamage || s.damage || 0);
  const spent = Number(s.spentPoints || 0);
  const unspent = Number(s.unspentPoints !== undefined ? s.unspentPoints : (s.free_points || 0));
  const total = Number(s.totalPoints !== undefined ? s.totalPoints : (s.points !== undefined ? s.points : (spent + unspent)));
  return req > 0 || total > 0 || unspent > 0 || cur > 0;
}

function mergeTalentsState(incoming, allowDamageZero = false) {
  const prev = isValidTalentsState(window._lastTalentsState) ? window._lastTalentsState : null;
  if (allowDamageZero && prev) {
    window._lastTalentsState = { ...prev, currentDamage: 0 };
    return window._lastTalentsState;
  }
  if (!isValidTalentsState(incoming)) {
    return prev || incoming || {};
  }
  const s = { ...incoming };
  if (prev) {
    if (Number(s.requiredDamage || 0) <= 0 && Number(prev.requiredDamage || 0) > 0) {
      s.requiredDamage = prev.requiredDamage;
    }
    const incTotal = s.totalPoints !== undefined ? Number(s.totalPoints) : (Number(s.spentPoints || 0) + Number(s.unspentPoints || 0));
    const prevTotal = prev.totalPoints !== undefined ? Number(prev.totalPoints) : (Number(prev.spentPoints || 0) + Number(prev.unspentPoints || 0));
    if (incTotal <= 0 && prevTotal > 0) {
      s.totalPoints = prev.totalPoints;
      s.spentPoints = prev.spentPoints;
      s.unspentPoints = prev.unspentPoints;
    }
  }
  window._lastTalentsState = s;
  return s;
}

function renderBossTalentsWidget(state) {
  const s = mergeTalentsState(state);
  const totalPts = s.totalPoints !== undefined ? Number(s.totalPoints) : (Number(s.spentPoints || 0) + Number(s.unspentPoints || 0));
  const unspentPts = Number(s.unspentPoints || 0);
  const curDmg = Number(s.currentDamage || 0);
  const reqDmg = Math.max(1, Number(s.requiredDamage || 1));
  const dmgPct = Math.min(100, Math.round((curDmg / reqDmg) * 100));

  const dmgFill = document.getElementById("boss-talents-dmg-fill");
  const dmgNum = document.getElementById("boss-talents-dmg-numbers");
  const totalEl = document.getElementById("boss-talents-total");
  const newEl = document.getElementById("boss-talents-new");
  const newBadge = document.getElementById("boss-talents-new-badge");

  if (dmgFill) setWidthIfChanged(dmgFill, `${dmgPct}%`);
  if (dmgNum) setTextIfChanged(dmgNum, `${formatNum(curDmg)} / ${formatNum(reqDmg)}`);
  if (totalEl) setTextIfChanged(totalEl, formatNum(totalPts));
  if (newEl) setTextIfChanged(newEl, formatNum(unspentPts));
  if (newBadge) {
    newBadge.classList.toggle("has-new", unspentPts > 0);
  }

  // Idle card: keep actual progress without jumping to 0 on tab switch
  const idleDmgFill = document.getElementById("boss-talents-idle-dmg-fill");
  const idleDmgNum = document.getElementById("boss-talents-idle-dmg-numbers");
  const idleTotal = document.getElementById("boss-talents-idle-total");
  const idleNew = document.getElementById("boss-talents-idle-new");
  const idleNewBadge = document.getElementById("boss-talents-idle-new-badge");

  if (idleDmgFill) setWidthIfChanged(idleDmgFill, `${dmgPct}%`);
  if (idleDmgNum) setTextIfChanged(idleDmgNum, `${formatNum(curDmg)} / ${formatNum(reqDmg)}`);
  if (idleTotal) setTextIfChanged(idleTotal, formatNum(totalPts));
  if (idleNew) setTextIfChanged(idleNew, formatNum(unspentPts));
  if (idleNewBadge) {
    idleNewBadge.classList.toggle("has-new", unspentPts > 0);
  }
}

let _talentsReqSeq = 0;
async function loadTalents() {
  const container = document.getElementById("talents-list");
  const reqSeq = ++_talentsReqSeq;
  const reqAcc = (typeof currentAccountId !== "undefined") ? Number(currentAccountId) : 1;
  try {
    window._lastTalentsFetchTs = Date.now();
    const data = await apiFetch("/talents");
    if (reqSeq !== _talentsReqSeq) return;
    if (typeof currentAccountId !== "undefined" && Number(currentAccountId) !== reqAcc) return;
    const state = data.state || {};
    renderBossTalentsWidget(state);
    if (!container) return;
    const talentsList = data.talents || [];

    const totalPts = state.totalPoints !== undefined ? state.totalPoints : ((state.spentPoints || 0) + (state.unspentPoints || 0));
    const unspentPts = state.unspentPoints || 0;
    const curDmg = state.currentDamage || 0;
    const reqDmg = state.requiredDamage || 1;
    const dmgPct = Math.min(100, Math.round((curDmg / reqDmg) * 100));

    const totalEl = document.getElementById("talents-total-points");
    const availEl = document.getElementById("talents-available-points");
    const dmgNumEl = document.getElementById("talents-dmg-numbers");
    const dmgPctEl = document.getElementById("talents-dmg-percent");
    const dmgFillEl = document.getElementById("talents-dmg-fill");
    const chip = document.getElementById("talents-summary-chip");

    if (totalEl) totalEl.textContent = totalPts;
    if (availEl) availEl.textContent = unspentPts;
    if (dmgNumEl) dmgNumEl.textContent = `${formatNum(curDmg)} / ${formatNum(reqDmg)}`;
    if (dmgPctEl) dmgPctEl.textContent = `${dmgPct}%`;
    if (dmgFillEl) dmgFillEl.style.width = `${dmgPct}%`;
    if (chip) {
      chip.textContent = `Очков: ${totalPts} (свободно: ${unspentPts}) | До следующего: ${dmgPct}%`;
    }

    window.totalTalentsCached = totalPts;
    const statTalentsEl = document.getElementById("stat-talents");
    if (statTalentsEl) statTalentsEl.textContent = formatNum(totalPts);

    if (talentsList.length === 0) {
      container.innerHTML = '<div style="color: var(--muted-foreground); font-size: 11px;">Нет данных о талантах</div>';
      return;
    }

    container.innerHTML = "";
    talentsList.forEach(t => {
      const item = document.createElement("div");
      item.className = "hook-item";
      const isMax = t.currentLevel >= t.maxLevel;
      const canUpgrade = unspentPts >= (t.cost || 1) && !isMax;

      item.innerHTML = `
        <div>
          <div class="hook-item-title">${t.name || 'Талант #' + t.id}</div>
          <div class="hook-item-desc">${t.description || ''}</div>
          <div style="font-size: 11px; font-weight: 700; color: #60a5fa; margin-top: 4px;">
            Ур. ${t.currentLevel}/${t.maxLevel}
          </div>
        </div>
        <button class="btn btn-sm ${canUpgrade ? 'btn-primary' : 'btn-secondary'} btn-upgrade-talent" data-talent-id="${t.id}" ${!canUpgrade ? 'disabled' : ''} style="width: 100%; margin-top: 4px;">
          ${isMax ? 'Максимум' : `Прокачать (${t.cost || 1} очк.)`}
        </button>
      `;
      if (canUpgrade) {
        item.querySelector(".btn-upgrade-talent").addEventListener("click", async () => {
          try {
            const res = await apiFetch("/actions/talents/upgrade", {
              method: "POST",
              body: JSON.stringify({ talentId: t.id }),
            });
            if (res.success) {
              showToast(`Талант «${t.name}» прокачан!`, "success");
              loadTalents();
              loadProfile();
            }
          } catch (e) {
            showToast(`Ошибка: ${e.message}`, "error");
          }
        });
      }
      container.appendChild(item);
    });
  } catch (e) {
    console.warn("loadTalents error:", e);
  }
}

// --- 4.11 Collections (Нычки) ---
function renderCollectionsData(data) {
  const container = document.getElementById("collections-list");
  if (!container || !data) return;
  liveSlices.data.collections = data;

  const list = Array.isArray(data.collections) ? [...data.collections] : [];
  const stashes = Array.isArray(data.stashes) ? data.stashes : [];
  const totalOwnedItems = list.reduce(
    (acc, c) => acc + (c.items || []).reduce((s, it) => s + Number(it.count || 0), 0),
    0
  );
  const stashesCount = stashes.length > 0 ? stashes.length : totalOwnedItems;

  const stashesCountEl = document.getElementById("collections-stashes-count");
  if (stashesCountEl) stashesCountEl.textContent = formatNum(stashesCount);

  const readyToExchange = list.filter(c => c.canExchange).length;
  const chip = document.getElementById("collections-summary-chip");
  if (chip) {
    chip.textContent = `Нычек: ${stashesCount} | Готово к обмену: ${readyToExchange}`;
  }

  const stashesPillsEl = document.getElementById("collections-stashes-pills");
  if (stashesPillsEl) {
    if (stashes.length > 0) {
      stashesPillsEl.innerHTML = stashes.map(s => `
        <span class="reward-pill" style="background: rgba(251, 191, 36, 0.1); border-color: rgba(251, 191, 36, 0.25); color: #fbbf24;">
          ${gameIcon('stash', '', 'game-icon-sm')} ${s.name || 'Нычка #' + (s.id || '')}
        </span>
      `).join("");
    } else if (totalOwnedItems > 0) {
      stashesPillsEl.innerHTML = `<span style="font-size: 11px; color: var(--muted-foreground);">Всего предметов в коллекциях: <b style="color:#fbbf24;">${formatNum(totalOwnedItems)}</b></span>`;
    } else {
      stashesPillsEl.innerHTML = '<span style="font-size: 11px; color: var(--muted-foreground);">Нычек в инвентаре нет</span>';
    }
  }

  if (list.length === 0) {
    container.innerHTML = '<div style="color: var(--muted-foreground); font-size: 11px;">Нет данных о коллекциях</div>';
    return;
  }

  list.sort((a, b) => (b.canExchange ? 1 : 0) - (a.canExchange ? 1 : 0));

  container.innerHTML = "";
  list.forEach(c => {
    const isComplete = Boolean(c.canExchange);
    const card = document.createElement("div");
    card.className = `collection-card ${isComplete ? 'ready' : ''}`;

    const itemsHtml = (c.items || []).map((itm, idx) => {
      const owned = (itm.count || 0) > 0;
      const itmNum = itm.itemNumber || (idx + 1);
      const displayName = itm.name || `Предмет #${itmNum}`;
      const iconUrl = resolveAppAssetUrl(itm.icon || itm.imageUrl || itm.image || "");
      if (!iconUrl) {
        console.warn("Collection item missing icon:", c.collectionId, itm.id, itm);
      }
      return `
        <div class="col-item-thumb ${!owned ? 'unowned' : ''}" title="${displayName} (x${itm.count || 0})">
          ${iconUrl ? `<img src="${iconUrl}" alt="${displayName}" loading="lazy" decoding="async" referrerpolicy="no-referrer" onerror="console.warn('Collection icon load failed:', this.src)">` : `<span style="font-size:10px; font-weight:700;">#${itmNum}</span>`}
          <span class="col-item-count">x${itm.count || 0}</span>
        </div>
      `;
    }).join("");

    const prisonLabel = c.prisonName ? `<span class="badge" style="background: rgba(255,255,255,0.08); font-size: 10px; margin-right: 6px;">${c.prisonName}</span>` : "";
    const readyBadge = isComplete ? `<span class="badge-can-exchange">${typeof renderUiIcon === 'function' ? renderUiIcon('zap', 14) : ''} Готово к обмену</span>` : "";

    card.innerHTML = `
      <div style="display: flex; justify-content: space-between; align-items: center; margin-bottom: 4px;">
        <div>
          <div style="font-size: 12px; font-weight: 700; color: #fff; display: flex; align-items: center; flex-wrap: wrap; gap: 4px;">
            ${prisonLabel}
            <span>${c.name}</span>
            ${readyBadge}
          </div>
          <div style="font-size: 10px; color: var(--muted-foreground); margin-top: 2px;">Собрано предметов: <b style="color: ${isComplete ? '#34d399' : '#fff'};">${c.collected || 0}/${c.total || 7}</b></div>
        </div>
        <button class="btn btn-sm ${isComplete ? 'btn-primary' : 'btn-secondary'} btn-exchange-coll" ${!isComplete ? 'disabled' : ''}>
          ${isComplete ? 'Обменять (впарить)' : 'Не собрана'}
        </button>
      </div>
      <div class="collection-items-row">
        ${itemsHtml}
      </div>
    `;

    if (isComplete) {
      card.querySelector(".btn-exchange-coll").addEventListener("click", async () => {
        try {
          const res = await apiFetch("/actions/collections/exchange", {
            method: "POST",
            body: JSON.stringify({ collectionId: c.collectionId, prisonId: c.prisonId }),
          });
          if (res.success) {
            showToast(`Коллекция «${c.name}» успешно обменена!`, "success");
            loadCollections();
            loadProfile();
          }
        } catch (e) {
          showToast(`Ошибка сдачи коллекции: ${e.message}`, "error");
        }
      });
    }
    container.appendChild(card);
  });
}

async function loadCollections() {
  const container = document.getElementById("collections-list");
  if (!container) return;
  try {
    const data = await apiFetch("/collections");
    renderCollectionsData(data);
  } catch (e) {
    console.warn("loadCollections error:", e);
  }
}

// --- 4.12 Bauls ---
function renderBaulsData(data) {
  const card = document.getElementById("bauls-card");
  if (!card || !data) return;
  liveSlices.data.bauls = data;
  const stats = data.stats || {};

  const lvl = stats.level || 0;
  const maxLvl = stats.maxLevel || 30;
  const curExp = stats.currentExp || 0;
  const nextExp = stats.expToNext || 1;
  const pct = Math.min(100, Math.round((curExp / nextExp) * 100));

  setTextIfChanged(document.getElementById("baul-level-text"), `Ур. ${lvl}/${maxLvl}`);
  setTextIfChanged(document.getElementById("baul-exp-text"), `${formatNum(curExp)} / ${formatNum(nextExp)}`);
  setTextIfChanged(document.getElementById("baul-exp-percent"), `${pct}%`);
  setWidthIfChanged(document.getElementById("baul-exp-fill"), `${pct}%`);

  const pendingRewardsEl = document.getElementById("baul-pending-rewards");
  if (pendingRewardsEl) {
    const rewards = stats.pendingRewards || [];
    if (rewards.length === 0) {
      if (pendingRewardsEl.dataset.emptySig !== "empty") {
        pendingRewardsEl.innerHTML = '<span style="font-size: 11px; color: var(--muted-foreground);">Нет накопленных наград</span>';
        pendingRewardsEl.dataset.emptySig = "empty";
      }
    } else {
      const nextSig = JSON.stringify(rewards.map(r => [r.type, r.id, r.amount || r.count]));
      if (pendingRewardsEl.dataset.sig !== nextSig) {
        pendingRewardsEl.dataset.emptySig = "";
        pendingRewardsEl.dataset.sig = nextSig;
        pendingRewardsEl.innerHTML = rewards.map(r => {
          const iconSrc = resolveAppAssetUrl(r.imageUrl || (r.iconKey ? `/static/assets/icons/${r.iconKey}.webp` : "/static/assets/icons/rubles.webp"));
          const lbl = r.label || r.title || r.type || 'Награда';
          const amt = r.amount !== undefined ? r.amount : (r.count || 0);
          return `
            <span class="baul-reward-pill" title="${lbl}: +${formatNum(amt)}">
              <img src="${iconSrc}" class="game-icon-sm" alt="${lbl}" onerror="this.src='/static/assets/icons/rubles.webp'">
              <span class="baul-reward-amount">+${formatNum(amt)}</span>
              <span class="baul-reward-label">${lbl}</span>
            </span>
          `;
        }).join("");
      }
    }
  }
}

async function loadBauls() {
  const card = document.getElementById("bauls-card");
  if (!card) return;
  try {
    const data = await apiFetch("/bauls");
    renderBaulsData(data);
  } catch (e) {
    console.warn("loadBauls error:", e);
  }
}

