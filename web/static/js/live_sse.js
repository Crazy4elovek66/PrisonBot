// ============================================================================
// 6. LIVESTATEHUB SSE CLIENT & LOCAL TIMERS
// ============================================================================

const liveSyncClient = (() => {
  let evtSource = null;
  let deltaTimer = null;
  let reconnectTimer = null;
  let retryDelayMs = 2000;
  let started = false;
  let currentHubEpoch = null;
  const pendingUpdates = new Map();

  function syncHubEpoch(epoch) {
    if (!epoch) return;
    const nextEpoch = String(epoch);
    if (currentHubEpoch !== null && currentHubEpoch !== nextEpoch) {
      liveSlices.versions = {};
      pendingUpdates.clear();
    }
    currentHubEpoch = nextEpoch;
  }

  function applyLiveSlice(slice, data, version) {
    if (!slice || data === undefined) return;
    if (version && Number(liveSlices.versions[slice] || 0) >= Number(version)) {
      return;
    }
    if (version) {
      liveSlices.versions[slice] = Number(version);
    }
    liveSlices.data[slice] = data;

    if (slice === "profile") renderProfileData(data);
    else if (slice === "state") applyStateData(data);
    else if (slice === "config" && data) {
      const editingBoss = typeof window.isBossMenuEditing === "function" && window.isBossMenuEditing();
      const prevTargets = editingBoss && botConfig ? botConfig.boss_targets : undefined;
      botConfig = data;
      if (editingBoss && prevTargets !== undefined) {
        botConfig.boss_targets = prevTargets;
      }
      updateConfigUI(botConfig);
    } else if (slice === "boss") renderBossData(data);
    else if (slice === "talents" && data) {
      const st = data.state || data;
      if (isValidTalentsState(st)) renderBossTalentsWidget(st);
    }
    else if (slice === "presets" && data && Array.isArray(data.presets)) {
      bossPresets = data.presets;
      renderBossPresets();
    } else if (slice === "prisons") renderPrisonsData(data);
    else if (slice === "friends") renderFriendsSummaryData(data);
    else if (slice === "friend_requests") renderFriendRequestsData(data);
    else if (slice === "friends_stats") renderFriendsAuditData(data);
    else if (slice === "monthly") renderMonthlyStateData(data);
    else if (slice === "outreach" && typeof applyOutreachStatusData === "function") {
      applyOutreachStatusData(data);
      const secRaids = document.getElementById("sec-raids");
      if (secRaids && secRaids.classList.contains("active") && typeof loadUnifiedRaidsPlayers === "function" && document.getElementById("unified-raids-players-list")) {
        loadUnifiedRaidsPlayers();
      }
    } else if (slice === "active_players") {
      if (data && data.obshak_coverage && typeof updateObshakCoverageUI === "function") {
        updateObshakCoverageUI(data.obshak_coverage);
      }
      const secRaids = document.getElementById("sec-raids");
      if (secRaids && secRaids.classList.contains("active") && typeof loadUnifiedRaidsPlayers === "function" && document.getElementById("unified-raids-players-list")) {
        loadUnifiedRaidsPlayers();
      }
    }
    else if (slice === "collections") renderCollectionsData(data);
    else if (slice === "bauls") renderBaulsData(data);
    else if (slice === "radar" && typeof renderActivePlayersRadarFromData === "function") {
      renderActivePlayersRadarFromData(data);
    } else if (slice === "zaruby" && typeof renderZarubyState === "function") {
      renderZarubyState({ success: true, state: data });
    } else if (slice === "sled" && typeof renderSledState === "function") {
      renderSledState({ success: true, state: data });
    } else if (slice === "menyala" && typeof renderMenyalaState === "function") {
      renderMenyalaState(data);
    } else if (slice === "game_resources" && typeof renderHomeGameResources === "function") {
      renderHomeGameResources(data);
    } else if (slice === "routine" && data) {
      if (data.monthly) renderMonthlyStateData(data.monthly);
      if (data.bauls) renderBaulsData(data.bauls);
    }
  }

  const domainRevisions = {};
  let domainRefetchTimers = {};
  let lastHiddenAt = 0;

  function scheduleDomainRefetch(domain, fn) {
    if (domainRefetchTimers[domain]) clearTimeout(domainRefetchTimers[domain]);
    domainRefetchTimers[domain] = setTimeout(() => {
      delete domainRefetchTimers[domain];
      try { fn(); } catch (e) { console.debug("domain refetch error:", e); }
    }, 300);
  }

  function applySocialUpdatedEvent(payload) {
    if (!payload || typeof payload !== "object") return;
    if (payload.revision !== undefined) {
      const prev = domainRevisions.social || 0;
      if (Number(payload.revision) < prev) return;
      domainRevisions.social = Number(payload.revision);
    }
    const existing = liveSlices.data.friend_requests || { success: true, requests: [], total: 0 };
    let nextReqs = Array.isArray(payload.incoming_requests) ? payload.incoming_requests : (existing.requests || []);
    const processed = new Set([
      ...(Array.isArray(payload.accepted_ids) ? payload.accepted_ids : []),
      ...(Array.isArray(payload.rejected_ids) ? payload.rejected_ids : []),
    ].map(x => String(x)));
    if (!Array.isArray(payload.incoming_requests) && processed.size > 0) {
      nextReqs = nextReqs.filter(r => !processed.has(getFriendRequestKey(r)));
    }
    const updatedPayload = { ...existing, requests: nextReqs, total: nextReqs.length };
    renderFriendRequestsData(updatedPayload);
    if ((payload.accepted_ids || []).length > 0 && typeof loadFriendsSummary === "function") {
      scheduleDomainRefetch("friends_summary", () => loadFriendsSummary(true));
    }
  }

  function applyDomainSyncEvent(payload) {
    if (!payload || typeof payload !== "object") return;
    const revs = payload.revisions || {};
    const domains = Array.isArray(payload.domains) ? payload.domains : Object.keys(revs);
    const activeDomains = [];
    for (const d of domains) {
      const r = Number(revs[d] || 0);
      if (r > 0 && r <= (domainRevisions[d] || 0)) continue;
      if (r > 0) domainRevisions[d] = r;
      activeDomains.push(d);
    }
    if (activeDomains.length === 0) return;

    const patch = payload.patch || {};
    if (patch.maintenance) {
      renderMaintenanceOverlay(patch.maintenance);
    }
    if (patch.talents && isValidTalentsState(patch.talents)) {
      renderBossTalentsWidget(patch.talents);
    }
    if (patch.config && typeof patch.config === "object") {
      const editingBoss = typeof window.isBossMenuEditing === "function" && window.isBossMenuEditing();
      const prevTargets = editingBoss && botConfig ? botConfig.boss_targets : undefined;
      botConfig = { ...(botConfig || {}), ...patch.config };
      if (editingBoss && prevTargets !== undefined) {
        botConfig.boss_targets = prevTargets;
      }
      updateConfigUI(botConfig);
    }
    if (patch.scheduler && typeof patch.scheduler === "object") {
      const stSlice = liveSlices.data.state || {};
      stSlice.scheduler = { ...(stSlice.scheduler || {}), ...patch.scheduler };
      liveSlices.data.state = stSlice;
      if (typeof _syncHudStatusBadge === "function") {
        _syncHudStatusBadge(
          Boolean(stSlice.scheduler.is_paused),
          Boolean(stSlice.scheduler.night_mode_active),
          Boolean(stSlice.maintenance?.is_maintenance)
        );
      }
    }
    if (patch.social) {
      applySocialUpdatedEvent({ ...patch.social, revision: revs.social });
    }
    if (patch.notifications && patch.notifications.counts && typeof updateNotificationCounts === "function") {
      updateNotificationCounts(patch.notifications.counts, {
        revision: patch.notifications.revision || revs.notifications,
      });
    }
    if (activeDomains.includes("notifications") && typeof loadNotifications === "function") {
      const secNotif = document.getElementById("sec-notifications");
      if (secNotif && secNotif.classList.contains("active")) {
        scheduleDomainRefetch("notifications", () => loadNotifications(currentCatFilter));
      }
    }
    if ((activeDomains.includes("player") || activeDomains.includes("resources")) && typeof refreshState === "function") {
      scheduleDomainRefetch("player", () => refreshState());
    }
    if (activeDomains.includes("prisons") && typeof loadPrisons === "function") {
      const secPrisons = document.getElementById("sec-prisons");
      if (secPrisons && secPrisons.classList.contains("active")) {
        scheduleDomainRefetch("prisons", () => loadPrisons());
      }
    }
    if (activeDomains.includes("zaruby") && typeof loadZarubyState === "function") {
      const secZaruby = document.getElementById("sec-zaruby");
      if (secZaruby && secZaruby.classList.contains("active")) {
        scheduleDomainRefetch("zaruby", () => loadZarubyState());
      }
    }
    if (activeDomains.includes("sled") && typeof loadSledState === "function") {
      const secSled = document.getElementById("sec-sled");
      if (secSled && secSled.classList.contains("active")) {
        scheduleDomainRefetch("sled", () => loadSledState());
      }
    }
    if (activeDomains.includes("menyala") && typeof loadMenyalaState === "function") {
      scheduleDomainRefetch("menyala", () => loadMenyalaState());
    }
    if (activeDomains.includes("boss") && typeof loadBoss === "function") {
      if (patch.boss && typeof patch.boss === "object" && typeof renderBossData === "function") {
        const mergedBoss = { ...(liveSlices.data.boss || { success: true }), ...patch.boss };
        renderBossData(mergedBoss);
      } else if (!patch.boss) {
        scheduleDomainRefetch("boss", () => loadBoss());
      }
    }
    if (activeDomains.includes("routine") && !patch.routine && typeof loadRoutine === "function") {
      scheduleDomainRefetch("routine", () => loadRoutine());
    }
    if ((activeDomains.includes("combo") || (patch && patch.combo_updated)) && typeof window.refreshAutoComboProgress === "function") {
      scheduleDomainRefetch("combo", () => window.refreshAutoComboProgress());
    }
  }

  function resyncActiveSection() {
    if (typeof refreshState === "function") refreshState();
    const activeSec = document.querySelector(".section-pane.active");
    const secId = activeSec ? activeSec.id : "";
    if (secId === "sec-notifications" && typeof loadNotifications === "function") {
      loadNotifications(currentCatFilter);
    } else if (secId === "sec-zaruby" && typeof loadZarubyState === "function") {
      loadZarubyState();
    } else if (secId === "sec-sled" && typeof loadSledState === "function") {
      loadSledState();
    } else if (secId === "sec-bosses" && typeof loadBoss === "function") {
      loadBoss();
    } else if (secId === "sec-prisons" && typeof loadPrisons === "function") {
      loadPrisons();
    } else if (secId === "sec-friends" && typeof loadFriendsSummary === "function") {
      loadFriendsSummary(true);
      if (typeof loadFriendRequests === "function") loadFriendRequests();
    }
    if (typeof loadMenyalaState === "function") {
      loadMenyalaState();
    }
  }

  function handleRealtimeEvent(eventType, payload) {
    if (payload && typeof payload === "object") {
      if (payload.account_id !== undefined && typeof currentAccountId !== "undefined" && Number(payload.account_id) !== Number(currentAccountId)) {
        return;
      }
      if (payload.hub_epoch) {
        syncHubEpoch(payload.hub_epoch);
      }
      if (payload.server_now_ts) {
        syncServerClock(payload.server_now_ts);
      }
    }
    if (eventType === "notification") {
      prependRealtimeNotification(payload);
    } else if (eventType === "slice_update") {
      if (payload) handleIncomingSlice(payload.slice, payload.data, payload.version);
    } else if (eventType === "social_updated") {
      if (typeof applySocialUpdatedEvent === "function") applySocialUpdatedEvent(payload);
    } else if (eventType === "domain_sync") {
      if ((payload?.asset_version || payload?.frontend_hash) && typeof checkUiAssetVersion === "function") {
        checkUiAssetVersion(payload?.asset_version, payload?.frontend_hash);
      }
      applyDomainSyncEvent(payload);
    } else if (eventType === "snapshot" && payload) {
      const vers = payload.versions || {};
      const slices = payload.slices || {};
      Object.entries(slices).forEach(([slice, data]) => {
        handleIncomingSlice(slice, data, vers[slice]);
      });
    }
  }

  let _lastFocusResyncAt = 0;
  function _triggerReturnSync(minAgeMs = 1500) {
    const nowMs = Date.now();
    if (nowMs - _lastFocusResyncAt < minAgeMs) return;
    _lastFocusResyncAt = nowMs;
    flushPending();
    if (!evtSource || evtSource.readyState === 2) {
      connect();
    }
    if (typeof pollDeltaFallback === "function") pollDeltaFallback();
    resyncActiveSection();
  }

  document.addEventListener("visibilitychange", () => {
    if (document.hidden) {
      lastHiddenAt = Date.now();
    } else {
      const hiddenElapsed = lastHiddenAt > 0 ? (Date.now() - lastHiddenAt) : 0;
      lastHiddenAt = 0;
      if (hiddenElapsed >= 1000) {
        _triggerReturnSync(1000);
      } else {
        flushPending();
      }
    }
  });

  window.addEventListener("focus", () => {
    if (!document.hidden) _triggerReturnSync(2500);
  });

  window.addEventListener("pageshow", () => {
    if (!document.hidden) _triggerReturnSync(2000);
  });

  function flushPending() {
    if (pendingUpdates.size === 0) return;
    const entries = Array.from(pendingUpdates.entries());
    pendingUpdates.clear();
    requestAnimationFrame(() => {
      entries.forEach(([slice, payload]) => applyLiveSlice(slice, payload.data, payload.version));
    });
  }

  function handleIncomingSlice(slice, data, version) {
    if (document.hidden) {
      pendingUpdates.set(slice, { data, version });
      return;
    }
    applyLiveSlice(slice, data, version);
  }

  async function pollDeltaFallback() {
    if (document.hidden) return;
    try {
      const vParam = encodeURIComponent(JSON.stringify(liveSlices.versions || {}));
      const res = await apiFetch(`/live/delta?versions=${vParam}`);
      if (!res || !res.success) return;
      if (res.hub_epoch) {
        syncHubEpoch(res.hub_epoch);
      }
      const changed = res.changed || {};
      const vers = res.versions || {};
      Object.entries(changed).forEach(([slice, data]) => {
        handleIncomingSlice(slice, data, vers[slice]);
      });
    } catch (e) {
      console.debug("Delta fallback error:", e);
    }
  }

  function startDeltaFallback() {
    if (deltaTimer) return;
    deltaTimer = setInterval(pollDeltaFallback, 10000);
  }

  function stopDeltaFallback() {
    if (deltaTimer) {
      clearInterval(deltaTimer);
      deltaTimer = null;
    }
  }

  async function buildStreamUrl() {
    try {
      const resp = await fetch(`${API_BASE}/live/ticket`, {
        method: "POST",
        headers: getAuthHeaders(),
      });
      if (resp.status === 401 || resp.status === 403) {
        const hasTgInit = Boolean(
          typeof window.getTelegramInitData === "function"
            ? window.getTelegramInitData()
            : (window.Telegram && window.Telegram.WebApp && window.Telegram.WebApp.initData)
        );
        if (hasTgInit) {
          started = false;
          stopDeltaFallback();
          if (typeof _obClearLocalAccountCaches === "function") _obClearLocalAccountCaches();
          if (typeof checkOnboardingGate === "function") checkOnboardingGate();
          return "__ABORT_SSE__";
        }
        if (typeof window.showAuthRecoveryModal === "function") {
          started = false;
          stopDeltaFallback();
          window.showAuthRecoveryModal();
          return "__ABORT_SSE__";
        }
      }
      if (resp.ok) {
        const data = await resp.json();
        if (data && data.ticket) {
          return `${API_BASE}/live/stream?ticket=${encodeURIComponent(data.ticket)}`;
        }
      }
    } catch (e) {
      console.debug("SSE ticket request failed:", e);
    }
    return null;
  }

  async function connect() {
    if (evtSource) {
      try { evtSource.close(); } catch (e) { }
      evtSource = null;
    }
    if (reconnectTimer) {
      clearTimeout(reconnectTimer);
      reconnectTimer = null;
    }

    try {
      const streamUrl = await buildStreamUrl();
      if (streamUrl === "__ABORT_SSE__") {
        return;
      }
      if (!streamUrl) {
        startDeltaFallback();
        return;
      }
      evtSource = new EventSource(streamUrl);

      evtSource.addEventListener("snapshot", e => {
        const wasReconnect = retryDelayMs > 2000;
        retryDelayMs = 2000;
        stopDeltaFallback();
        try {
          handleRealtimeEvent("snapshot", JSON.parse(e.data));
          if (wasReconnect) resyncActiveSection();
        } catch (err) {
          console.debug("SSE snapshot parse error:", err);
        }
      });

      evtSource.addEventListener("slice_update", e => {
        try {
          handleRealtimeEvent("slice_update", JSON.parse(e.data));
        } catch (err) {
          console.debug("SSE slice_update parse error:", err);
        }
      });

      evtSource.addEventListener("notification", e => {
        try {
          handleRealtimeEvent("notification", JSON.parse(e.data));
        } catch (err) {
          console.debug("SSE notification parse error:", err);
        }
      });

      evtSource.addEventListener("social_updated", e => {
        try {
          handleRealtimeEvent("social_updated", JSON.parse(e.data));
        } catch (err) {
          console.debug("SSE social_updated parse error:", err);
        }
      });

      evtSource.addEventListener("domain_sync", e => {
        try {
          handleRealtimeEvent("domain_sync", JSON.parse(e.data));
        } catch (err) {
          console.debug("SSE domain_sync parse error:", err);
        }
      });

      evtSource.addEventListener("subscription_status", e => {
        try {
          const payload = JSON.parse(e.data);
          if (typeof renderSubscriptionPauseOverlay === "function") {
            renderSubscriptionPauseOverlay(payload);
          } else if (typeof window !== "undefined" && typeof window.renderSubscriptionPauseOverlay === "function") {
            window.renderSubscriptionPauseOverlay(payload);
          }
        } catch (err) {
          console.debug("SSE subscription_status parse error:", err);
        }
      });

      evtSource.addEventListener("account_deleted", () => {
        if (typeof liveSyncClient !== "undefined" && typeof liveSyncClient.stop === "function") {
          liveSyncClient.stop();
        }
        if (typeof _obClearLocalAccountCaches === "function") _obClearLocalAccountCaches();
        if (typeof checkOnboardingGate === "function") checkOnboardingGate();
      });

      evtSource.onerror = () => {
        try { evtSource.close(); } catch (e) { }
        evtSource = null;
        startDeltaFallback();
        if (!document.hidden && !reconnectTimer) {
          reconnectTimer = setTimeout(() => {
            reconnectTimer = null;
            connect();
          }, retryDelayMs);
          retryDelayMs = Math.min(30000, Math.round(retryDelayMs * 1.7));
        }
      };
    } catch (err) {
      console.warn("EventSource init failed, falling back to delta polling:", err);
      startDeltaFallback();
    }
  }

  return {
    start() {
      if (started) return;
      started = true;
      connect();
    },
    stop() {
      started = false;
      stopDeltaFallback();
      if (reconnectTimer) {
        clearTimeout(reconnectTimer);
        reconnectTimer = null;
      }
      if (evtSource) {
        try { evtSource.close(); } catch (e) { }
        evtSource = null;
      }
    },
    handleRealtimeEvent,
    onVisibilityChange() {
      if (!document.hidden) {
        flushPending();
        if (!evtSource || evtSource.readyState === 2) {
          retryDelayMs = 2000;
          connect();
        }
        pollDeltaFallback();
      }
    },
    applyLiveSlice,
    handleRealtimeEvent,
    syncHubEpoch,
  };
})();
if (typeof window !== "undefined") {
  window.liveSyncClient = liveSyncClient;
}

function tickAllTimers() {
  updateMeleeTimers();
  updateBusinessCountdown();
  updateEnergyTimer();
  updateToiletPaperTimer();
  if (typeof updateFartovyCountdownDom === "function") updateFartovyCountdownDom();
  if (typeof _updateZarubyTimerTick === "function") _updateZarubyTimerTick();
  if (typeof _updateSledBreathTimerTick === "function") _updateSledBreathTimerTick();
  if (typeof _updateMenyalaTimerDom === "function") _updateMenyalaTimerDom();
}

// 1-second unified local countdown & energy interpolation tick (0 network calls, leak-free)
if (typeof window !== "undefined" && !window.__prisonUnifiedTimerId) {
  window.__prisonUnifiedTimerId = setInterval(() => {
    if (document.hidden) return;
    tickAllTimers();
  }, 1000);
}

// 15-second sequential ping measurement (non-overlapping)
scheduleNextPing();

// Пауза / возобновление при сворачивании и возврате на вкладку браузера
document.addEventListener("visibilitychange", () => {
  if (!document.hidden) {
    measurePing();
    liveSyncClient.onVisibilityChange();
  }
});

// ============================================================================
// ACCORDIONS (Сворачивание длинных блоков: Таланты, Нычки, Усиления)
// ============================================================================
function initAccordions() {
  const cards = ["talents-card", "collections-card", "boss-buffs-card"];
  cards.forEach(cardId => {
    const card = document.getElementById(cardId);
    if (!card) return;
    const saved = localStorage.getItem("prison_accordion_" + cardId);
    // Collapsed by default: only expand if user explicitly chose "expanded" or "open"
    if (saved === "expanded" || saved === "open") {
      card.classList.remove("collapsed");
    } else {
      card.classList.add("collapsed");
    }
    const btn = card.querySelector(".accordion-toggle-btn");
    btn?.addEventListener("click", () => {
      card.classList.toggle("collapsed");
      const isNowCollapsed = card.classList.contains("collapsed");
      localStorage.setItem("prison_accordion_" + cardId, isNowCollapsed ? "collapsed" : "expanded");
      if (!isNowCollapsed && cardId === "collections-card") {
        const listEl = document.getElementById("collections-list");
        if (listEl && listEl.children.length === 0) {
          if (liveSlices.data.collections) renderCollectionsData(liveSlices.data.collections);
          else loadCollections();
        }
      }
    });
  });
}

// Init on load
window.addEventListener("DOMContentLoaded", async () => {
  // Preload token into input
  const storedToken = localStorage.getItem("prison_admin_token");
  if (storedToken && document.getElementById("input-admin-token")) {
    document.getElementById("input-admin-token").value = storedToken;
  }

  initAccordions();
  initBossPresetsUI();

  // Instant restoration of active section UI
  let savedSec = (window.location.hash || "").replace(/^#/, "").trim();
  if (savedSec === "home") savedSec = "main";
  if (!savedSec || !sectionTitles[savedSec]) {
    try {
      savedSec = localStorage.getItem("prison_active_section") || "main";
      if (savedSec === "home") savedSec = "main";
    } catch (e) {
      savedSec = "main";
    }
  }
  if (!sectionTitles[savedSec]) savedSec = "main";

  // Switch to restored section immediately so drawer and HUD title are updated at 0 ms
  switchSection(savedSec);

  if (typeof checkOnboardingGate === "function") {
    const gateRes = await checkOnboardingGate({
      onConnected: async () => {
        liveSyncClient.start();
        measurePing();
        await refreshState();
        await loadProfile();
      },
    });
    if (gateRes && gateRes.allowed === false) {
      return;
    }
  }

  // Start real-time LiveStateHub SSE sync
  liveSyncClient.start();

  // Quick health check
  measurePing();
  try {
    await Promise.all([refreshState(), loadProfile()]);
  } catch (startupErr) {
    console.warn("Initial load failed:", startupErr);
    const pingEl = document.getElementById("hud-ping");
    if (pingEl && pingEl.textContent === "-- мс") {
      pingEl.textContent = "Ошибка";
    }
    if (typeof showToast === "function") {
      showToast("Не удалось загрузить данные. Попробуйте обновить приложение.", "error");
    }
  }
  loadKatalaStatus();
  if (typeof loadMenyalaState === "function") loadMenyalaState();
  if (typeof loadPokerState === "function") loadPokerState();
  if (typeof loadFartovyState === "function") loadFartovyState();
  if (typeof loadWheelState === "function") loadWheelState();
  if (typeof loadZarubyState === "function") loadZarubyState();
  if (typeof loadSledState === "function") loadSledState();

  // Prioritize loading active section data first
  if (savedSec === "wardrobe") {
    await loadWardrobe();
  } else if (savedSec === "bosses") {
    await Promise.all([loadBoss(), loadBossBuffs()]);
  } else if (savedSec === "prisons") {
    await loadPrisons();
  } else if (savedSec === "routine") {
    await Promise.all([loadRoutine(), loadBauls()]);
  } else if (savedSec === "poker" && typeof loadPokerState === "function") {
    await loadPokerState();
  } else if (savedSec === "fartovy" && typeof loadFartovyState === "function") {
    await loadFartovyState();
  } else if (savedSec === "wheel" && typeof loadWheelState === "function") {
    await loadWheelState();
  } else if (savedSec === "zaruby" && typeof loadZarubyState === "function") {
    await loadZarubyState();
  } else if (savedSec === "sled" && typeof loadSledState === "function") {
    await loadSledState();
  } else if (savedSec === "friends") {
    await Promise.all([loadFriendsSummary(), loadFriendRequests(), loadFriendsAudit()]);
  } else if (savedSec === "raids") {
    await loadRaidsSection();
  }

  // Ленивая фоновая подгрузка общих справочников без перегрузки сети
  setTimeout(() => {
    loadCatalogs();
  }, 2000);
});


