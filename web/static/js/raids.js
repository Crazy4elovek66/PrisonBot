// ============================================================================
// SECTION: РЕЙДЫ И НОВОСТИ & РАДАР ДАМАГЕРОВ
// ============================================================================

let currentRaidsTab = "raids";
let radarPlayers = [];
let batchInProgress = false;
let stopBatchRequested = false;
let raidsInitialized = false;
let raidsSafetyStatus = null;
let configuredTgChannels = ["pro_prison", "pro_prison_chat"];
let guildScanCooldownTimer = null;
let tgScanCooldownTimer = null;

function initRaidsSection() {
  if (raidsInitialized) return;
  raidsInitialized = true;

  // Segment Tab switching
  document.querySelectorAll(".raids-segment-tab").forEach(btn => {
    btn.addEventListener("click", () => {
      const tab = btn.getAttribute("data-raids-tab");
      if (tab) switchRaidsTab(tab);
    });
  });

  // Action buttons
  document.getElementById("btn-refresh-raids")?.addEventListener("click", () => {
    loadRaids();
  });

  document.getElementById("btn-refresh-news")?.addEventListener("click", () => {
    loadNews();
  });

  document.getElementById("btn-refresh-radar")?.addEventListener("click", () => {
    loadActivePlayersRadar();
  });

  // Guild Scanner Button
  document.getElementById("btn-scan-guilds")?.addEventListener("click", async () => {
    const btn = document.getElementById("btn-scan-guilds");
    if (!btn || btn.disabled) return;
    btn.disabled = true;
    const oldText = btn.innerHTML;
    btn.innerHTML = '<div class="spinner-sm" style="display:inline-block; vertical-align:middle; margin-right:4px;"></div> Сканирование...';
    try {
      const tier = document.getElementById("radar-filter-tier")?.value || "accessible";
      const minAuth = Number(document.getElementById("radar-filter-min-auth")?.value || 0);
      const maxAuth = Number(document.getElementById("radar-filter-max-auth")?.value || 0);
      const res = await apiFetch("/raids/scan-guilds", {
        method: "POST",
        body: JSON.stringify({ tier, minAuthority: minAuth, maxAuthority: maxAuth }),
      });
      if (res.status === "cooldown") {
        showToast(res.message, "warning");
        if (res.cooldownSeconds) startGuildCooldownCountdown(res.cooldownSeconds);
      } else if (res.success) {
        showToast(res.message || "Сканирование бригад завершено!", "success");
        startGuildCooldownCountdown(300);
        await loadActivePlayersRadar();
      } else {
        showToast(res.message || "Ошибка сканирования", "error");
      }
    } catch (err) {
      showToast(`Ошибка: ${err.message}`, "error");
    } finally {
      if (!guildScanCooldownTimer) btn.disabled = false;
      btn.innerHTML = oldText;
      const badge = document.getElementById("badge-guild-cooldown");
      if (guildScanCooldownTimer && badge) badge.style.display = "inline";
    }
  });

  // TG Channels Scanner
  document.getElementById("btn-scan-channels")?.addEventListener("click", async () => {
    const btn = document.getElementById("btn-scan-channels");
    if (!btn || btn.disabled) return;
    btn.disabled = true;
    const oldText = btn.innerHTML;
    btn.innerHTML = '<div class="spinner-sm" style="display:inline-block; vertical-align:middle; margin-right:4px;"></div> Проверка...';
    try {
      const res = await apiFetch("/raids/scan-channels", {
        method: "POST",
        body: JSON.stringify({ channels: configuredTgChannels }),
      });
      if (res.status === "cooldown") {
        showToast(res.message, "warning");
        if (res.cooldownSeconds) startTgCooldownCountdown(res.cooldownSeconds);
      } else if (res.status === "flood_wait") {
        showToast(res.message, "warning");
        if (res.floodWaitSeconds) startTgCooldownCountdown(res.floodWaitSeconds);
      } else if (res.status === "tg_not_configured") {
        showToast(res.message, "warning");
      } else if (res.success) {
        showToast(res.message || `Найдено постов: ${res.foundPosts}`, "success");
        startTgCooldownCountdown(900);
        await loadRaids();
      } else {
        showToast(res.message || "Ошибка проверки каналов", "error");
      }
    } catch (err) {
      showToast(`Ошибка: ${err.message}`, "error");
    } finally {
      if (!tgScanCooldownTimer) btn.disabled = false;
      btn.innerHTML = oldText;
      const badge = document.getElementById("badge-tg-cooldown");
      if (tgScanCooldownTimer && badge) badge.style.display = "inline";
    }
  });

  // Add TG Channel Button
  document.getElementById("btn-add-tg-channel")?.addEventListener("click", async () => {
    const input = document.getElementById("input-new-tg-channel");
    if (!input) return;
    let val = (input.value || "").trim();
    val = val.replace(/^https?:\/\/t\.me\//i, "").replace(/^@/, "").split("/")[0].split("?")[0].trim();
    if (!val) {
      showToast("Укажите юзернейм канала", "warning");
      return;
    }
    if (configuredTgChannels.includes(val)) {
      showToast("Канал уже в списке", "info");
      return;
    }
    if (configuredTgChannels.length >= 10) {
      showToast("Максимум 10 каналов", "warning");
      return;
    }
    configuredTgChannels.push(val);
    input.value = "";
    renderTgChannelsChips();
    await saveTgChannelsConfig();
  });

  // Accordion for safe outreach
  document.getElementById("btn-toggle-outreach-accordion")?.addEventListener("click", () => {
    const body = document.getElementById("radar-outreach-accordion-body");
    const arrow = document.getElementById("icon-outreach-accordion-arrow");
    if (!body) return;
    const isHidden = body.style.display === "none" || !body.style.display;
    body.style.display = isHidden ? "block" : "none";
    if (arrow) arrow.textContent = isHidden ? "▲" : "▼";
  });

  document.getElementById("btn-save-outreach-cfg")?.addEventListener("click", async () => {
    await saveOutreachConfig();
  });

  // Radar Filter changes
  document.getElementById("radar-filter-source")?.addEventListener("change", () => {
    loadActivePlayersRadar();
  });

  document.getElementById("radar-filter-tier")?.addEventListener("change", async (e) => {
    const tier = e.target.value || "accessible";
    const minEl = document.getElementById("radar-filter-min-auth");
    const maxEl = document.getElementById("radar-filter-max-auth");
    const presets = {
      accessible: [0, 2000000],
      mid: [200000, 15000000],
      top: [15000000, 0],
    };
    if (presets[tier]) {
      if (minEl) minEl.value = presets[tier][0] > 0 ? String(presets[tier][0]) : "";
      if (maxEl) maxEl.value = presets[tier][1] > 0 ? String(presets[tier][1]) : "";
    }
    try {
      await apiFetch("/config", {
        method: "PATCH",
        body: JSON.stringify({
          friends_parser_tier: tier,
          friends_parser_min_authority: Number(minEl?.value || 0),
          friends_parser_max_authority: Number(maxEl?.value || 0),
        }),
      });
    } catch (err) { }
    loadActivePlayersRadar();
  });

  const onAuthFilterChange = async () => {
    const tierEl = document.getElementById("radar-filter-tier");
    if (tierEl) tierEl.value = "custom";
    const minA = Number(document.getElementById("radar-filter-min-auth")?.value || 0);
    const maxA = Number(document.getElementById("radar-filter-max-auth")?.value || 0);
    try {
      await apiFetch("/config", {
        method: "PATCH",
        body: JSON.stringify({
          friends_parser_tier: "custom",
          friends_parser_min_authority: minA,
          friends_parser_max_authority: maxA,
        }),
      });
    } catch (err) { }
    loadActivePlayersRadar();
  };
  document.getElementById("radar-filter-min-auth")?.addEventListener("change", onAuthFilterChange);
  document.getElementById("radar-filter-max-auth")?.addEventListener("change", onAuthFilterChange);

  document.getElementById("radar-filter-min-dmg")?.addEventListener("change", () => {
    loadActivePlayersRadar();
  });

  document.getElementById("radar-filter-max-dmg")?.addEventListener("change", () => {
    loadActivePlayersRadar();
  });

  document.getElementById("radar-filter-limit")?.addEventListener("change", () => {
    loadActivePlayersRadar();
  });

  document.getElementById("radar-filter-exclude-friends")?.addEventListener("change", () => {
    loadActivePlayersRadar();
  });

  // Batch actions
  document.getElementById("btn-radar-add-batch")?.addEventListener("click", () => {
    startRadarBatchAdd();
  });

  document.getElementById("btn-radar-stop-batch")?.addEventListener("click", () => {
    stopBatchRequested = true;
    showToast("Остановка отправки заявок...", "info");
  });

  // Parse raid text
  document.getElementById("btn-parse-raid-text")?.addEventListener("click", () => {
    parseRaidText();
  });
}

function switchRaidsTab(tabName, opts = {}) {
  initRaidsSection();
  currentRaidsTab = tabName;

  // Update tabs
  document.querySelectorAll(".raids-segment-tab").forEach(btn => {
    if (btn.getAttribute("data-raids-tab") === tabName) {
      btn.classList.add("active");
    } else {
      btn.classList.remove("active");
    }
  });

  // Update subviews
  document.querySelectorAll(".raids-subview").forEach(view => {
    view.classList.remove("active");
    view.style.display = "none";
  });

  const activeView = document.getElementById(`raids-view-${tabName}`);
  if (activeView) {
    activeView.classList.add("active");
    activeView.style.display = "block";
  }

  // Load data for active tab (strictly 2 tabs: raids & news)
  if (tabName === "news") {
    loadNews();
  } else {
    loadRaids();
    if (typeof loadUnifiedRaidsPlayers === "function") loadUnifiedRaidsPlayers();
  }
}

async function loadRaidsSection(opts = {}) {
  initRaidsSection();
  await loadSafetyStatus();
  switchRaidsTab(currentRaidsTab || "raids", opts);
}

// --- Safety Bar & Status ---
async function loadSafetyStatus() {
  try {
    const res = await apiFetch("/raids/safety-status");
    if (res && res.safety) {
      raidsSafetyStatus = res.safety;
      renderSafetyBar(res.safety);
    }
  } catch (err) {
    console.warn("Failed to load raids safety status:", err);
  }
}

function renderSafetyBar(safety) {
  if (!safety || typeof safety !== "object") return;
  // Update Guild Cooldown
  if (safety.guildScanCooldownSec && safety.guildScanCooldownSec > 0) {
    startGuildCooldownCountdown(safety.guildScanCooldownSec);
  }

  // Update TG Cooldown
  if (safety.tgScanCooldownSec && safety.tgScanCooldownSec > 0) {
    startTgCooldownCountdown(safety.tgScanCooldownSec);
  }
}

function startGuildCooldownCountdown(seconds) {
  if (guildScanCooldownTimer) clearInterval(guildScanCooldownTimer);
  let rem = seconds;
  const btn = document.getElementById("btn-scan-guilds");
  const badge = document.getElementById("badge-guild-cooldown");

  if (btn) btn.disabled = true;
  if (badge) {
    badge.style.display = "inline";
    badge.textContent = `(${rem}c)`;
  }

  guildScanCooldownTimer = setInterval(() => {
    rem--;
    if (rem <= 0) {
      clearInterval(guildScanCooldownTimer);
      guildScanCooldownTimer = null;
      if (btn) btn.disabled = false;
      if (badge) {
        badge.style.display = "none";
        badge.textContent = "";
      }
    } else if (badge) {
      badge.textContent = `(${rem}c)`;
    }
  }, 1000);
}

function startTgCooldownCountdown(seconds) {
  if (tgScanCooldownTimer) clearInterval(tgScanCooldownTimer);
  let rem = seconds;
  const btn = document.getElementById("btn-scan-channels");
  const badge = document.getElementById("badge-tg-cooldown");

  if (btn) btn.disabled = true;
  if (badge) {
    badge.style.display = "inline";
    badge.textContent = `(${rem}c)`;
  }

  tgScanCooldownTimer = setInterval(() => {
    rem--;
    if (rem <= 0) {
      clearInterval(tgScanCooldownTimer);
      tgScanCooldownTimer = null;
      if (btn) btn.disabled = false;
      if (badge) {
        badge.style.display = "none";
        badge.textContent = "";
      }
    } else if (badge) {
      badge.textContent = `(${rem}c)`;
    }
  }, 1000);
}

// --- TG Channels Manager ---
function renderTgChannelsChips() {
  const container = document.getElementById("tg-channels-chips");
  const countBadge = document.getElementById("badge-tg-count");
  if (!container) return;

  if (countBadge) countBadge.textContent = configuredTgChannels.length;

  if (configuredTgChannels.length === 0) {
    container.innerHTML = '<span style="font-size: 11px; color: var(--muted-foreground);">Каналы не настроены. Добавьте публичный канал.</span>';
    return;
  }

  container.innerHTML = "";
  configuredTgChannels.forEach((ch, idx) => {
    const chip = document.createElement("div");
    chip.className = "tg-channel-chip";
    chip.innerHTML = `
      <span>@${ch}</span>
      <span class="btn-remove-chip" data-idx="${idx}" title="Удалить">×</span>
    `;
    chip.querySelector(".btn-remove-chip")?.addEventListener("click", async (e) => {
      e.stopPropagation();
      configuredTgChannels.splice(idx, 1);
      renderTgChannelsChips();
      await saveTgChannelsConfig();
    });
    container.appendChild(chip);
  });
}

async function saveTgChannelsConfig() {
  try {
    await apiFetch("/config", {
      method: "PATCH",
      body: JSON.stringify({ raid_tg_channels: configuredTgChannels }),
    });
    showToast("Список Telegram-каналов обновлен", "info");
  } catch (err) {
    showToast(`Ошибка сохранения каналов: ${err.message}`, "error");
  }
}

// --- Outreach Accordion Config ---
async function loadOutreachConfig() {
  try {
    const cfg = window.currentBotConfig || (await apiFetch("/config")).config;
    if (cfg) {
      if (Array.isArray(cfg.raid_tg_channels) && cfg.raid_tg_channels.length > 0) {
        configuredTgChannels = [...cfg.raid_tg_channels];
        renderTgChannelsChips();
      }
      const autoEn = document.getElementById("cfg-auto-friend-outreach");
      const limitIn = document.getElementById("cfg-friend-outreach-daily-limit");
      const minDmgIn = document.getElementById("cfg-friend-outreach-min-damage");
      const maxDmgIn = document.getElementById("cfg-friend-outreach-max-damage");
      const onlyActIn = document.getElementById("cfg-friend-outreach-only-active");
      const badgeStatus = document.getElementById("badge-outreach-status");

      if (autoEn) autoEn.checked = Boolean(cfg.auto_friend_outreach);
      if (limitIn) limitIn.value = cfg.friend_outreach_daily_limit || 100;
      if (minDmgIn) minDmgIn.value = cfg.friend_outreach_min_damage || 0;
      if (maxDmgIn) maxDmgIn.value = cfg.friend_outreach_max_damage || 0;
      if (onlyActIn) onlyActIn.checked = cfg.friend_outreach_only_active !== undefined ? Boolean(cfg.friend_outreach_only_active) : true;

      if (badgeStatus) {
        if (cfg.auto_friend_outreach) {
          badgeStatus.textContent = "Вкл";
          badgeStatus.style.background = "rgba(52, 211, 153, 0.2)";
          badgeStatus.style.color = "#34d399";
        } else {
          badgeStatus.textContent = "Выкл";
          badgeStatus.style.background = "rgba(255, 255, 255, 0.1)";
          badgeStatus.style.color = "var(--muted-foreground)";
        }
      }
    }
  } catch (err) {
    console.warn("Failed to load outreach config:", err);
  }
}

async function saveOutreachConfig() {
  const autoEn = Boolean(document.getElementById("cfg-auto-friend-outreach")?.checked);
  const limitVal = parseInt(document.getElementById("cfg-friend-outreach-daily-limit")?.value || "50", 10);
  const minDmg = parseInt(document.getElementById("cfg-friend-outreach-min-damage")?.value || "0", 10);
  const maxDmg = parseInt(document.getElementById("cfg-friend-outreach-max-damage")?.value || "0", 10);
  const onlyAct = Boolean(document.getElementById("cfg-friend-outreach-only-active")?.checked);

  if (isNaN(limitVal) || limitVal < 1 || limitVal > 500) {
    showToast("Суточный лимит должен быть от 1 до 500 заявок", "warning");
    return;
  }

  try {
    const res = await apiFetch("/config", {
      method: "PATCH",
      body: JSON.stringify({
        auto_friend_outreach: autoEn,
        friend_outreach_daily_limit: limitVal,
        friend_outreach_min_damage: minDmg,
        friend_outreach_max_damage: maxDmg,
        friend_outreach_only_active: onlyAct,
      }),
    });
    if (res.success) {
      if (window.currentBotConfig) {
        window.currentBotConfig.friend_outreach_daily_limit = limitVal;
        window.currentBotConfig.auto_friend_outreach = autoEn;
        window.currentBotConfig.friend_outreach_min_damage = minDmg;
        window.currentBotConfig.friend_outreach_max_damage = maxDmg;
        window.currentBotConfig.friend_outreach_only_active = onlyAct;
      }
      if (raidsSafetyStatus) {
        const sent = raidsSafetyStatus.sentLast24h || 0;
        raidsSafetyStatus.dailyLimit = limitVal;
        raidsSafetyStatus.remaining24h = Math.max(0, limitVal - sent);
        renderSafetyBar(raidsSafetyStatus);
      }
      showToast("Настройки авто-набора сохранены!", "success");
      const badgeStatus = document.getElementById("badge-outreach-status");
      if (badgeStatus) {
        if (autoEn) {
          badgeStatus.textContent = "Вкл";
          badgeStatus.style.background = "rgba(52, 211, 153, 0.2)";
          badgeStatus.style.color = "#34d399";
        } else {
          badgeStatus.textContent = "Выкл";
          badgeStatus.style.background = "rgba(255, 255, 255, 0.1)";
          badgeStatus.style.color = "var(--muted-foreground)";
        }
      }
      await loadSafetyStatus();
    }
  } catch (err) {
    showToast(`Ошибка сохранения: ${err.message}`, "error");
  }
}

let _lastRaidsHash = "";
let _raidsFetchSeq = 0;

// --- Subview 1: Рейды ---
async function loadRaids() {
  const container = document.getElementById("raids-list-container");
  if (!container) return;

  const seq = ++_raidsFetchSeq;
  renderTgChannelsChips();

  const hasCards = Boolean(container.querySelector(".raid-card"));
  if (!hasCards && container.children.length === 0) {
    container.innerHTML = '<div style="color: var(--muted-foreground); text-align: center; padding: 24px; font-size: 12px;"><div class="spinner-sm" style="margin: 0 auto 8px auto;"></div>Загрузка рейдов...</div>';
  }

  try {
    const res = await apiFetch("/raids");
    if (seq !== _raidsFetchSeq) return;
    const raids = res.raids || [];
    const tgRaids = res.telegramRaids || [];

    const allRaidsToRender = [];
    tgRaids.forEach(tgr => {
      allRaidsToRender.push({
        id: `tg_${tgr.id}`,
        brigadeName: tgr.title || `Рейд из @${tgr.channelUsername}`,
        bossName: "Telegram Raid",
        isTelegram: true,
        channelUsername: tgr.channelUsername,
        postDate: tgr.postDate,
        rawPreview: tgr.rawPreview,
        participants: tgr.participants || [],
      });
    });

    raids.forEach(r => allRaidsToRender.push(r));

    if (allRaidsToRender.length === 0) {
      container.innerHTML = `
        <div style="text-align: center; padding: 20px 16px; color: var(--muted-foreground);">
          <div style="font-size: 28px; margin-bottom: 6px;"></div>
          <div style="font-weight: 700; color: #fff; font-size: 13px; margin-bottom: 4px;">Нет свежих рейдов из TG-каналов</div>
          <div style="font-size: 11px; max-width: 420px; margin: 0 auto; line-height: 1.4;">
            Нажмите «Проверить каналы» выше для сканирования Telegram-каналов или используйте блок «Активные игроки (единый поиск)» ниже.
          </div>
        </div>
      `;
      return;
    }

    renderRaidsList(allRaidsToRender, container);
  } catch (err) {
    container.innerHTML = `<div style="color: var(--destructive); text-align: center; padding: 20px; font-size: 12px;">Ошибка загрузки рейдов: ${err.message}</div>`;
  }
}

function renderRaidsList(raids, container) {
  const raidsHash = JSON.stringify(raids.map(r => [r.id, r.status, (r.participants || []).map(p => [p.userId, p.friendStatus])]));
  if (raidsHash === _lastRaidsHash && container.querySelectorAll(".raid-card").length === raids.length) {
    return;
  }
  _lastRaidsHash = raidsHash;

  const frag = document.createDocumentFragment();
  raids.forEach(r => {
    const card = document.createElement("div");
    card.className = "raid-card";

    const participants = r.participants || [];
    const minDmgStr = r.minDamage ? formatNum(r.minDamage) : "любой";

    let partHtml = "";
    participants.forEach(p => {
      let actionBtn = "";
      if (p.friendStatus === "friend") {
        actionBtn = '<button class="btn btn-sm btn-friend-added"disabled> В друзьях</button>';
      } else if (p.friendStatus === "sent") {
        actionBtn = '<button class="btn btn-sm btn-friend-sent"disabled> Заявка</button>';
      } else {
        actionBtn = `<button class="btn btn-primary btn-sm btn-add-friend" data-user-id="${p.userId}" data-nickname="${p.nickname || ''}">+ В друзья</button>`;
      }

      const dmgDisplay = p.damage ? formatNum(p.damage) : (p.claimedDamage ? formatNum(p.claimedDamage) : '');

      partHtml += `
        <div class="raid-participant-item">
          <div style="display: flex; align-items: center; gap: 8px; min-width: 0; flex: 1;">
            <div style="font-size: 12px; font-weight: 600; color: #fff;">${p.nickname || 'Игрок'}</div>
            <div style="font-size: 10px; color: var(--muted-foreground); font-family: monospace;">${p.userId}</div>
            <div style="font-size: 11px; color: #fbbf24; font-weight: 700;">${dmgDisplay ? ' ' + dmgDisplay : ''}</div>
          </div>
          <div>${actionBtn}</div>
        </div>
      `;
    });

    const isTg = r.isTelegram;
    const badgeHtml = isTg
      ? `<span class="badge" style="background: rgba(99, 102, 241, 0.2); color: #818cf8;">${typeof renderUiIcon === 'function' ? renderUiIcon('radar', 14) : ''} TG @${r.channelUsername || ''}</span>`
      : `<span class="badge" style="background: rgba(52, 211, 153, 0.2); color: #34d399;">${r.status || 'Активен'}</span>`;

    card.innerHTML = `
      <div class="raid-card-header">
        <div>
          <div class="raid-brigade-name">${r.brigadeName || "Бригадный рейд"}</div>
          <div class="raid-meta-row">
            <span>Босс: <strong style="color: #fff;">${r.bossName || r.bossId || 'Рейд'}</strong></span>
            <span>Мин. урон: <strong style="color: #fbbf24;">${minDmgStr}</strong></span>
            <span>Участников: <strong style="color: #fff;">${participants.length}</strong></span>
          </div>
        </div>
        <div>${badgeHtml}</div>
      </div>
      <div class="raid-participants-list">
        ${partHtml}
      </div>
    `;

    bindFriendshipButtons(card);
    frag.appendChild(card);
  });
  container.replaceChildren(frag);
}

let _lastNewsHash = "";
let _newsFetchSeq = 0;
let _newsRenderedIds = new Set();
let _newsRenderedHashes = new Set();

function computeNewsPostSignature(p) {
  const txt = String(p?.text || "").replace(/\s+/g, " ").trim().toLowerCase();
  const mediaKey = Array.isArray(p?.media) ? p.media.map(m => m?.id || m?.url || "").join(",") : "";
  return `${txt}|${mediaKey}`;
}

// --- Subview 2: Новости (@itheprison Telegram Dark + GIF/Video Optimization) ---
let _newsNextBefore = null;
let _newsVideoObserver = null;

function isSlowNetworkConnection() {
  try {
    const conn = navigator.connection || navigator.mozConnection || navigator.webkitConnection;
    if (!conn) return false;
    if (conn.saveData === true) return true;
    return ["slow-2g", "2g", "3g"].includes(String(conn.effectiveType || "").toLowerCase());
  } catch (e) {
    return false;
  }
}

function setupNewsVideoObserver(rootEl) {
  if (!rootEl || typeof IntersectionObserver === "undefined") return;
  if (_newsVideoObserver) _newsVideoObserver.disconnect();
  const slowNet = isSlowNetworkConnection();
  const videos = rootEl.querySelectorAll("video.news-gif-video");
  if (!videos.length) return;

  _newsVideoObserver = new IntersectionObserver((entries) => {
    entries.forEach(entry => {
      const vid = entry.target;
      if (entry.isIntersecting) {
        if (!slowNet) {
          if (!vid.getAttribute("src") && vid.dataset.src) {
            vid.src = vid.dataset.src;
          }
          vid.play?.().catch(() => { });
        }
      } else {
        vid.pause?.();
      }
    });
  }, { threshold: 0.25 });

  videos.forEach(v => _newsVideoObserver.observe(v));
}

function renderNewsPostCard(p) {
  const card = document.createElement("div");
  card.className = "news-post-card";
  if (p.post_id !== undefined && p.post_id !== null) {
    card.dataset.postId = String(p.post_id);
  }
  const mediaList = Array.isArray(p.media) ? p.media : [];
  const slowNet = isSlowNetworkConnection();

  let mediaHtml = "";
  if (mediaList.length > 0) {
    mediaHtml = mediaList.map(m => {
      const mUrl = resolveAppAssetUrl(m.url || "");
      const pUrl = m.poster_url ? resolveAppAssetUrl(m.poster_url) : "";
      if (m.type === "gif") {
        const bgHtml = pUrl ? `<img src="${escapeHtml(pUrl)}" class="news-media-backdrop" alt="" aria-hidden="true">` : "";
        return `
          <div class="news-media-wrap is-gif">
            ${bgHtml}
            <video class="news-gif-video" loop muted playsinline preload="none" ${pUrl ? `poster="${escapeHtml(pUrl)}"` : ""} data-src="${escapeHtml(mUrl)}"></video>
            <span class="news-gif-badge" style="z-index: 2;">GIF</span>
            ${slowNet ? `<button type="button" class="news-gif-play-btn" style="z-index: 2;" title="Воспроизвести GIF" aria-label="Воспроизвести GIF">${typeof renderUiSvgIcon === "function" ? renderUiSvgIcon("play", { size: 13, filled: true }) : ""} GIF</button>` : ""}
          </div>
        `;
      }
      return `
        <div class="news-media-wrap">
          <img src="${escapeHtml(mUrl)}" class="news-media-backdrop" alt="" aria-hidden="true">
          <img src="${escapeHtml(mUrl)}" class="news-post-img" loading="lazy" decoding="async" alt="Фото" onerror="this.closest('.news-media-wrap')?.remove()">
        </div>
      `;
    }).join("");
  }

  const dateStr = p.published_at ? (formatMoscowTime(p.published_at) || p.published_at) : "";
  const viewsHtml = p.views ? `<span>${typeof renderUiIcon === 'function' ? renderUiIcon('dot', 14) : ''} ${escapeHtml(p.views)}</span>` : "";
  const linkUrl = p.url ? escapeHtml(p.url) : "https://t.me/itheprison";

  card.innerHTML = `
    ${mediaHtml}
    <div class="news-post-body">${p.html ? (typeof sanitizeNewsHtml === "function" ? sanitizeNewsHtml(p.html) : p.html) : escapeHtml(p.text || "")}</div>
    <div class="news-post-footer">
      <div style="display: flex; gap: 10px; align-items: center;">
        <span>${escapeHtml(dateStr)}</span>
        ${viewsHtml}
      </div>
      <a href="${linkUrl}" target="_blank" rel="noopener noreferrer" style="color: #6ab2f2; text-decoration: none; font-weight: 600;">Открыть в Telegram ↗</a>
    </div>
  `;

  card.querySelectorAll(".news-gif-play-btn").forEach(btn => {
    btn.addEventListener("click", () => {
      const wrap = btn.closest(".news-media-wrap");
      const vid = wrap?.querySelector("video.news-gif-video");
      if (vid && vid.dataset.src) {
        vid.src = vid.dataset.src;
        vid.play?.().catch(() => { });
        btn.remove();
      }
    });
  });

  card.querySelectorAll("video.news-gif-video").forEach(vid => {
    vid.addEventListener("error", () => {
      const poster = vid.getAttribute("poster");
      const wrap = vid.closest(".news-media-wrap");
      if (!wrap) return;
      if (poster) {
        wrap.classList.remove("is-gif");
        wrap.innerHTML = `<img src="${escapeHtml(poster)}" class="news-post-img" loading="lazy" decoding="async" alt="Фото" onerror="this.closest('.news-media-wrap')?.remove()">`;
      } else {
        wrap.remove();
      }
    });
  });

  return card;
}

async function loadNews(opts = {}) {
  const container = document.getElementById("news-list-container");
  if (!container) return;

  const isMore = Boolean(opts.before);
  const seq = ++_newsFetchSeq;
  if (!isMore && !container.querySelector(".news-post-card")) {
    container.innerHTML = '<div style="color: var(--muted-foreground); text-align: center; padding: 24px; font-size: 12px;"><div class="spinner-sm" style="margin: 0 auto 8px auto;"></div>Загрузка новостей @itheprison...</div>';
  }

  try {
    const q = new URLSearchParams({ limit: "12" });
    if (opts.before) q.set("before", String(opts.before));
    if (opts.refresh) q.set("refresh", "1");
    const res = await apiFetch(`/news?${q.toString()}`);
    if (seq !== _newsFetchSeq) return;
    const posts = res.posts || res.news || res.items || [];

    if (!isMore && posts.length === 0) {
      container.innerHTML = '<div style="color: var(--muted-foreground); text-align: center; padding: 24px; font-size: 12px;">Новостей в @itheprison пока нет</div>';
      return;
    }

    if (!isMore) {
      container.innerHTML = "";
      _newsRenderedIds.clear();
      _newsRenderedHashes.clear();
    } else {
      container.querySelector("#btn-news-load-more")?.remove();
    }

    const frag = document.createDocumentFragment();
    let addedCount = 0;
    posts.forEach(p => {
      const pid = p?.post_id !== undefined && p?.post_id !== null ? String(p.post_id) : "";
      const sig = computeNewsPostSignature(p);
      if ((pid && _newsRenderedIds.has(pid)) || (sig && _newsRenderedHashes.has(sig))) {
        return;
      }
      if (pid) _newsRenderedIds.add(pid);
      if (sig) _newsRenderedHashes.add(sig);
      frag.appendChild(renderNewsPostCard(p));
      addedCount += 1;
    });

    if (res.has_more && posts.length > 0) {
      const minId = posts[posts.length - 1].post_id;
      _newsNextBefore = minId;
      const moreBtn = document.createElement("button");
      moreBtn.id = "btn-news-load-more";
      moreBtn.className = "btn btn-secondary btn-sm";
      moreBtn.style.cssText = "width: 100%; margin-top: 6px;";
      moreBtn.textContent = "Показать еще";
      moreBtn.addEventListener("click", () => loadNews({ before: _newsNextBefore }));
      frag.appendChild(moreBtn);
    }

    container.appendChild(frag);
    setupNewsVideoObserver(container);
  } catch (err) {
    if (!isMore) {
      container.innerHTML = `<div style="color: var(--destructive); text-align: center; padding: 20px; font-size: 12px;">Ошибка загрузки новостей: ${escapeHtml(err.message)}</div>`;
    }
  }
}

async function loadUnifiedRaidsPlayers() {
  const container = document.getElementById("unified-raids-players-list");
  if (!container) return;
  const sortEl = document.getElementById("raids-players-sort");
  const srcEl = document.getElementById("raids-players-source");
  const sortVal = sortEl ? sortEl.value : "fresh";
  const srcVal = srcEl ? srcEl.value : "all";

  try {
    const res = await apiFetch(`/raids/players?sort=${encodeURIComponent(sortVal)}&source=${encodeURIComponent(srcVal)}`);
    renderUnifiedRaidsPlayers(res);
  } catch (err) {
    container.innerHTML = `<div style="color: var(--destructive); font-size: 12px; padding: 8px;">Ошибка загрузки игроков: ${escapeHtml(err.message)}</div>`;
  }
}

const OUTREACH_ALL_SOURCES = ["weekly_top", "achievements", "tg_raids", "brigades"];
const OUTREACH_SOURCE_LABELS = {
  weekly_top: "Топ недели",
  achievements: "Топ ачивок",
  tg_raids: "TG-каналы",
  brigades: "Бригады",
};
const _OUTREACH_SOURCE_ALIASES = {
  weekly_top: "weekly_top",
  weekly: "weekly_top",
  achievements: "achievements",
  ach: "achievements",
  boss_top: "achievements",
  tg_raids: "tg_raids",
  tg_channel: "tg_raids",
  tg_channels: "tg_raids",
  telegram: "tg_raids",
  channel: "tg_raids",
  brigades: "brigades",
  brigade: "brigades",
  guild: "brigades",
  guild_scan: "brigades",
  clan: "brigades",
};

function normalizeOutreachSourceJs(raw) {
  const s = String(raw || "weekly_top").trim().toLowerCase();
  return _OUTREACH_SOURCE_ALIASES[s] || s;
}

let _outreachCriteriaExpanded = false;
let savedCriteria = {
  enabled: false,
  daily_limit: 100,
  min_damage: 0,
  max_damage: 0,
  min_authority: 0,
  max_authority: 0,
  sources: [...OUTREACH_ALL_SOURCES],
  sort_by: "fresh",
  obshak_filter: "any",
  exclude_keywords: "",
};
let draftCriteria = { ...savedCriteria, sources: [...savedCriteria.sources] };
let outreachCriteriaDirty = false;
let _outreachAllPlayersCache = [];
let _outreachSourceCounts = { weekly_top: 0, achievements: 0, tg_raids: 0, brigades: 0 };
let _outreachLastServerPayload = null;
let _outreachViewState = { search: "", statusFilter: "all", applyCriteria: true };
let _outreachReqSeq = 0;
let _outreachDebounceTimer = null;

function _criteriaEqual(a, b) {
  if (!a || !b) return false;
  const sa = [...(a.sources || [])].map(normalizeOutreachSourceJs).sort().join(",");
  const sb = [...(b.sources || [])].map(normalizeOutreachSourceJs).sort().join(",");
  return (
    Number(a.daily_limit || 100) === Number(b.daily_limit || 100) &&
    Number(a.min_damage || 0) === Number(b.min_damage || 0) &&
    Number(a.max_damage || 0) === Number(b.max_damage || 0) &&
    Number(a.min_authority || 0) === Number(b.min_authority || 0) &&
    Number(a.max_authority || 0) === Number(b.max_authority || 0) &&
    String(a.sort_by || "fresh") === String(b.sort_by || "fresh") &&
    String(a.obshak_filter || "any") === String(b.obshak_filter || "any") &&
    String(a.exclude_keywords || "").trim() === String(b.exclude_keywords || "").trim() &&
    sa === sb
  );
}

function updateOutreachDirtyUI() {
  outreachCriteriaDirty = !_criteriaEqual(draftCriteria, savedCriteria);
  const badge = document.getElementById("outreach-dirty-badge");
  const saveBtn = document.getElementById("btn-save-outreach-criteria");
  if (badge) badge.style.display = outreachCriteriaDirty ? "inline-block" : "none";
  if (saveBtn) saveBtn.classList.toggle("btn-save-dirty", outreachCriteriaDirty);
}

function toggleOutreachCriteriaAccordion(forceState) {
  const acc = document.getElementById("outreach-criteria-accordion");
  const body = document.getElementById("outreach-criteria-body");
  const arrow = document.getElementById("outreach-criteria-arrow");
  const next = typeof forceState === "boolean" ? forceState : !_outreachCriteriaExpanded;
  _outreachCriteriaExpanded = next;
  if (acc) acc.setAttribute("data-expanded", next ? "true" : "false");
  if (body) body.style.display = next ? "flex" : "none";
  if (arrow) arrow.textContent = next ? "▴" : "▾";
}

function _evaluatePlayerLocally(p, crit) {
  const ost = String(p.outreach_status || p.status || "none").toLowerCase();
  if (ost === "already_friend" || ost === "friend") {
    return { outreach_status: "already_friend", filter_reason: p.filter_reason || "Уже в друзьях", matches_criteria: false };
  }
  if (ost === "sent" || ost === "already_pending" || ost === "privacy_blocked" || ost === "ignored") {
    return {
      outreach_status: ost,
      filter_reason: p.filter_reason || (ost === "ignored" ? "Заявка проигнорирована (ранее отправлялась)" : (ost === "privacy_blocked" ? "Закрыты заявки" : "Заявка отправлена")),
      matches_criteria: false,
    };
  }
  const allowedSet = new Set((crit.sources || []).map(normalizeOutreachSourceJs));
  const pSources = (Array.isArray(p.sources) && p.sources.length ? p.sources : [p.source]).map(normalizeOutreachSourceJs);
  if (!pSources.some(s => allowedSet.has(s))) {
    return { outreach_status: "filtered_out", filter_reason: "Источник отключен", matches_criteria: false };
  }
  const dmg = Number(p.damage || 0);
  if (dmg < Number(crit.min_damage || 0)) {
    return { outreach_status: "filtered_out", filter_reason: "Урон ниже порога", matches_criteria: false };
  }
  if (Number(crit.max_damage || 0) > 0 && dmg > Number(crit.max_damage)) {
    return { outreach_status: "filtered_out", filter_reason: "Урон выше порога", matches_criteria: false };
  }
  const auth = Number(p.authority || 0);
  if (auth < Number(crit.min_authority || 0) || (Number(crit.max_authority || 0) > 0 && auth > Number(crit.max_authority))) {
    return { outreach_status: "filtered_out", filter_reason: "Авторитет вне диапазона", matches_criteria: false };
  }
  const kws = String(crit.exclude_keywords || "").split(",").map(x => x.trim().toLowerCase()).filter(Boolean);
  if (kws.length > 0) {
    const lowNick = String(p.nickname || "").toLowerCase();
    const hit = kws.find(k => lowNick.includes(k));
    if (hit) {
      return { outreach_status: "filtered_out", filter_reason: `Исключен по слову «${hit}»`, matches_criteria: false };
    }
  }
  const obFlt = String(crit.obshak_filter || "any").toLowerCase();
  const pOb = String(p.obshak_type || "unknown").toLowerCase();
  const pHasOb = Boolean(p.has_obshak) || ["pacan", "blat", "avtoritet", "vor"].includes(pOb);
  if (obFlt === "has_obshak" && !pHasOb) {
    return { outreach_status: "filtered_out", filter_reason: "Нет общака (или не проверен)", matches_criteria: false };
  }
  if (obFlt === "no_obshak" && pOb !== "none") {
    return { outreach_status: "filtered_out", filter_reason: "Фильтр: без общака", matches_criteria: false };
  }
  if (["pacan", "blat", "avtoritet", "vor"].includes(obFlt) && pOb !== obFlt) {
    return { outreach_status: "filtered_out", filter_reason: `Требуется общак: ${obFlt}`, matches_criteria: false };
  }
  return { outreach_status: "matched", filter_reason: "", matches_criteria: true };
}

function updateOutreachSourceChipsCounts() {
  document.querySelectorAll("#outreach-sources-chips .chip-count").forEach(span => {
    const key = span.getAttribute("data-count-for");
    if (key && _outreachSourceCounts[key] !== undefined) {
      span.textContent = `(${_outreachSourceCounts[key]})`;
    }
  });
}

function syncToolbarWithDraftCriteria() {
  const sortSel = document.getElementById("raids-players-sort");
  if (sortSel && draftCriteria.sort_by) {
    sortSel.value = draftCriteria.sort_by;
  }
  const obSel = document.getElementById("raids-players-obshak");
  if (obSel && draftCriteria.obshak_filter) {
    obSel.value = draftCriteria.obshak_filter;
  }
  const srcSel = document.getElementById("raids-players-source");
  if (srcSel) {
    const srcs = (draftCriteria.sources || []).map(normalizeOutreachSourceJs);
    if (srcs.length === 1 && OUTREACH_ALL_SOURCES.includes(srcs[0])) {
      srcSel.value = srcs[0];
    } else {
      srcSel.value = "all";
    }
  }
  const srcSet = new Set((draftCriteria.sources || []).map(normalizeOutreachSourceJs));
  document.querySelectorAll("#outreach-sources-chips .outreach-chip").forEach(chip => {
    const s = chip.getAttribute("data-source");
    if (s) chip.classList.toggle("active", srcSet.has(s));
  });
}

function updateOutreachSummaryAndTelemetry(matchedCountOverride) {
  const res = _outreachLastServerPayload || {};
  const sent24 = Number(res.sent_24h ?? res.auto_invite?.sentLast24h ?? 0);
  const dailyLim = Number(draftCriteria.daily_limit ?? res.daily_limit ?? 50);
  const enabled = Boolean(savedCriteria.enabled);
  const matchedCnt = matchedCountOverride !== undefined ? matchedCountOverride : Number(res.matched_count ?? 0);

  const statusEl = document.getElementById("raids-auto-invite-status");
  if (statusEl) {
    const stWord = enabled ? "Вкл" : "Выкл";
    statusEl.textContent = `Авто-рассылка: ${stWord} (${sent24}/${dailyLim} за 24ч) • Подходит: ${matchedCnt}`;
  }

  const summaryEl = document.getElementById("outreach-criteria-summary");
  if (summaryEl) {
    const minD = Number(draftCriteria.min_damage || 0);
    const dmgLabel = minD > 0 ? `${formatNum(minD)}+` : "любой";
    const srcCount = Array.isArray(draftCriteria.sources) ? draftCriteria.sources.length : 0;
    summaryEl.textContent = `Лимит: ${dailyLim}/24ч • Урон: ${dmgLabel} • Источников: ${srcCount}`;
  }

  const telEl = document.getElementById("outreach-telemetry-line");
  if (telEl) {
    const wStatus = res.worker_status || res.outreach_status?.worker_status || (enabled ? "Активен" : "Выключен");
    const lastTs = Number(res.last_run_ts || res.outreach_status?.last_run_ts || 0);
    const timeStr = lastTs > 0 ? new Date(lastTs * 1000).toLocaleTimeString("ru-RU") : "--:--:--";
    const errPart = (res.last_error || res.outreach_status?.last_error) ? ` • ${res.last_error || res.outreach_status?.last_error}` : "";
    telEl.textContent = `Отправлено за 24ч: ${sent24}/${dailyLim} • Подходит сейчас: ${matchedCnt} • Цикл: ${timeStr} • ${wStatus}${errPart}`;
  }
}

function updateObshakCoverageUI(cov, inProgressFlag) {
  if (!cov || typeof cov !== "object") return;
  const total = Number(cov.total || 0);
  const checked = Number(cov.checked || 0);
  const unknown = Number(cov.unknown || 0);
  const running = Boolean(cov.in_progress || inProgressFlag);

  const pill = document.getElementById("obshak-coverage-pill");
  if (pill) {
    pill.classList.remove("is-done", "is-running");
    if (total === 0) {
      pill.textContent = "Общак проверен: 0/0";
    } else if (unknown === 0) {
      pill.textContent = `Общак: все ${total} проверены`;
      pill.classList.add("is-done");
    } else if (running) {
      pill.textContent = `Авто-проверка общака: ${checked}/${total}...`;
      pill.classList.add("is-running");
    } else {
      pill.textContent = `Общак проверен: ${checked}/${total}`;
    }
  }

  const bt = cov.by_type || {};
  const hasAnyCnt = Number(bt.pacan || 0) + Number(bt.blat || 0) + Number(bt.avtoritet || 0) + Number(bt.vor || 0);
  const updateSelectLabels = (selId, isToolbar) => {
    const sel = document.getElementById(selId);
    if (!sel) return;
    const mapLabels = {
      has_obshak: `${isToolbar ? "Есть общак" : "Есть общак (любой)"} (${hasAnyCnt})`,
      vor: `${isToolbar ? "Воровской" : "Только Воровской"} (${Number(bt.vor || 0)})`,
      avtoritet: `${isToolbar ? "Авторитетный" : "Только Авторитетный"} (${Number(bt.avtoritet || 0)})`,
      blat: `${isToolbar ? "Блатной" : "Только Блатной"} (${Number(bt.blat || 0)})`,
      pacan: `${isToolbar ? "Пацанский" : "Только Пацанский"} (${Number(bt.pacan || 0)})`,
      no_obshak: `Без общака (${Number(bt.none || 0)})`,
    };
    Array.from(sel.options || []).forEach(opt => {
      if (mapLabels[opt.value]) opt.textContent = mapLabels[opt.value];
    });
  };
  updateSelectLabels("raids-players-obshak", true);
  updateSelectLabels("outreach-obshak-filter", false);
}

function applyOutreachStatusData(res) {
  if (!res || typeof res !== "object") return;
  _outreachLastServerPayload = res;
  if (res.obshak_coverage) {
    updateObshakCoverageUI(res.obshak_coverage, res.enrichment_in_progress);
  }
  if (res.source_counts && typeof res.source_counts === "object") {
    _outreachSourceCounts = { ..._outreachSourceCounts, ...res.source_counts };
    updateOutreachSourceChipsCounts();
  }
  const crit = res.criteria || {};
  const normalizedCrit = {
    enabled: crit.enabled !== undefined ? Boolean(crit.enabled) : Boolean(res.auto_invite?.enabled),
    daily_limit: Number(crit.daily_limit ?? res.daily_limit ?? res.auto_invite?.dailyLimit ?? 50),
    min_damage: Number(crit.min_damage ?? 0),
    max_damage: Number(crit.max_damage ?? 0),
    min_authority: Number(crit.min_authority ?? 0),
    max_authority: Number(crit.max_authority ?? 0),
    sources: Array.isArray(crit.sources) ? crit.sources.map(normalizeOutreachSourceJs) : [...OUTREACH_ALL_SOURCES],
    sort_by: String(crit.sort_by || "fresh"),
    obshak_filter: String(crit.obshak_filter || "any"),
    exclude_keywords: String(crit.exclude_keywords || ""),
  };
  savedCriteria = { ...normalizedCrit, sources: [...normalizedCrit.sources] };

  const toggleEl = document.getElementById("raids-auto-invite-toggle");
  if (toggleEl) toggleEl.checked = savedCriteria.enabled;

  // При SSE не затираем несохраненные правки пользователя
  if (!outreachCriteriaDirty) {
    draftCriteria = { ...normalizedCrit, sources: [...normalizedCrit.sources] };
    const setVal = (id, v) => {
      const el = document.getElementById(id);
      if (el && document.activeElement !== el && v !== undefined) el.value = String(v);
    };
    setVal("outreach-min-damage", draftCriteria.min_damage);
    setVal("outreach-max-damage", draftCriteria.max_damage);
    setVal("outreach-min-authority", draftCriteria.min_authority);
    setVal("outreach-max-authority", draftCriteria.max_authority);
    setVal("outreach-daily-limit", draftCriteria.daily_limit);
    setVal("outreach-sort-by", draftCriteria.sort_by);
    setVal("outreach-obshak-filter", draftCriteria.obshak_filter);
    setVal("outreach-exclude-keywords", draftCriteria.exclude_keywords);
    syncToolbarWithDraftCriteria();
  }

  updateOutreachDirtyUI();
  updateOutreachSummaryAndTelemetry(res.matched_count);
  toggleOutreachCriteriaAccordion(_outreachCriteriaExpanded);
}

function renderOutreachPlayersTableFromCache() {
  const container = document.getElementById("unified-raids-players-list");
  const evaluated = (_outreachAllPlayersCache || []).map(p => {
    const ev = _evaluatePlayerLocally(p, draftCriteria);
    return { ...p, ...ev };
  });

  const matchedCount = (!outreachCriteriaDirty && _outreachLastServerPayload && _outreachLastServerPayload.matched_count !== undefined)
    ? Number(_outreachLastServerPayload.matched_count)
    : evaluated.filter(p => p.matches_criteria).length;
  updateOutreachSummaryAndTelemetry(matchedCount);
  if (!container) return;

  const allowedSet = new Set((draftCriteria.sources || []).map(normalizeOutreachSourceJs));
  const kwList = String(draftCriteria.exclude_keywords || "").split(",").map(x => x.trim().toLowerCase()).filter(Boolean);
  const searchQ = String(_outreachViewState.search || "").trim().toLowerCase();
  const stFilter = String(_outreachViewState.statusFilter || "all");
  const applyCrit = Boolean(_outreachViewState.applyCriteria);

  let list = evaluated.filter(p => {
    const pSources = (Array.isArray(p.sources) && p.sources.length ? p.sources : [p.source]).map(normalizeOutreachSourceJs);
    if (!pSources.some(s => allowedSet.has(s))) return false;

    if (applyCrit) {
      if (Number(p.damage || 0) < Number(draftCriteria.min_damage || 0)) return false;
      if (Number(draftCriteria.max_damage || 0) > 0 && Number(p.damage || 0) > Number(draftCriteria.max_damage)) return false;
      if (Number(p.authority || 0) < Number(draftCriteria.min_authority || 0)) return false;
      if (Number(draftCriteria.max_authority || 0) > 0 && Number(p.authority || 0) > Number(draftCriteria.max_authority)) return false;
      if (kwList.length > 0 && kwList.some(k => String(p.nickname || "").toLowerCase().includes(k))) return false;
      const obFlt = String(draftCriteria.obshak_filter || "any").toLowerCase();
      const pOb = String(p.obshak_type || "unknown").toLowerCase();
      const pHasOb = Boolean(p.has_obshak) || ["pacan", "blat", "avtoritet", "vor"].includes(pOb);
      if (obFlt === "has_obshak" && !pHasOb) return false;
      if (obFlt === "no_obshak" && pOb !== "none") return false;
      if (["pacan", "blat", "avtoritet", "vor"].includes(obFlt) && pOb !== obFlt) return false;
    }

    if (searchQ) {
      if (!String(p.nickname || "").toLowerCase().includes(searchQ) && !String(p.userId).includes(searchQ)) return false;
    }

    const ost = p.outreach_status;
    if (stFilter === "matched" && ost !== "matched") return false;
    if (stFilter === "sent" && !["sent", "already_pending", "ignored"].includes(ost)) return false;
    if (stFilter === "already_friend" && ost !== "already_friend") return false;
    if (stFilter === "excluded" && !["filtered_out", "privacy_blocked", "ignored"].includes(ost)) return false;
    return true;
  });

  const sortBy = String(draftCriteria.sort_by || "fresh");
  list.sort((a, b) => {
    if (sortBy === "damage") return (b.damage - a.damage) || (b.authority - a.authority);
    if (sortBy === "authority") return (b.authority - a.authority) || (b.damage - a.damage);
    return String(b.last_seen_at || "").localeCompare(String(a.last_seen_at || "")) || (b.damage - a.damage);
  });

  if (list.length === 0) {
    const onlyTg = allowedSet.size === 1 && allowedSet.has("tg_raids");
    if (onlyTg && Number(_outreachSourceCounts.tg_raids || 0) === 0) {
      container.innerHTML = `
        <div style="text-align: center; padding: 16px; color: var(--muted-foreground); font-size: 12px;">
          <div style="margin-bottom: 8px;">В источнике «TG-каналы» пока нет игроков</div>
          <button type="button"id="btn-empty-scan-tg"class="btn btn-primary btn-sm"> Проверить TG-каналы сейчас</button>
        </div>
      `;
      document.getElementById("btn-empty-scan-tg")?.addEventListener("click", async () => {
        const b = document.getElementById("btn-empty-scan-tg");
        if (b) { b.disabled = true; b.textContent = "Сканирование..."; }
        try {
          await apiFetch("/raids/scan-channels", { method: "POST", body: JSON.stringify({ force: true }) });
          await loadUnifiedRaidsPlayers();
        } catch (err) {
          showToast(`Ошибка сканирования TG: ${err.message}`, "error");
        }
      });
      return;
    }
    container.innerHTML = '<div style="color: var(--muted-foreground); font-size: 12px; text-align: center; padding: 12px;">По текущим фильтрам игроки не найдены</div>';
    return;
  }

  container.innerHTML = list.map(p => {
    const ost = p.outreach_status;
    let stLabel = "Подходит";
    let stColor = "#93c5fd";
    if (ost === "already_friend") {
      stLabel = "В друзьях";
      stColor = "#34d399";
    } else if (ost === "sent" || ost === "already_pending") {
      stLabel = "Заявка отправлена";
      stColor = "#fbbf24";
    } else if (ost === "ignored") {
      stLabel = "Проигнорирована";
      stColor = "var(--muted-foreground)";
    } else if (ost === "privacy_blocked") {
      stLabel = "Закрыты заявки";
      stColor = "var(--muted-foreground)";
    } else if (ost === "filtered_out") {
      stLabel = p.filter_reason || "Не подходит";
      stColor = "#f87171";
    }

    const canonSrc = normalizeOutreachSourceJs(p.source);
    const srcLabel = p.source_label || OUTREACH_SOURCE_LABELS[canonSrc] || canonSrc;
    const obType = String(p.obshak_type || "unknown").toLowerCase();
    const obLabel = p.obshak_label || (obType === "none" ? "Без общака" : "Не проверен");
    const obIconHtml = p.obshak_icon ? `<img src="/prison/static/${escapeHtml(p.obshak_icon)}" alt="">` : "";
    const obBadgeHtml = `<span class="obshak-badge obshak-badge--${escapeHtml(obType)}" title="Статус общака">${obIconHtml}${escapeHtml(obLabel)}</span>`;
    const brigadeBadgeHtml = p.brigade_name ? `<span class="brigade-badge" title="Бригада">${escapeHtml(p.brigade_name)}</span>` : "";
    const canInvite = ost === "matched" || ost === "filtered_out";
    const rowOpacity = ost === "filtered_out" ? "opacity: 0.72;" : "";
    return `
      <div class="friend-card" data-user-id="${p.userId}" style="padding: 8px 10px; ${rowOpacity}">
        <div style="display: flex; justify-content: space-between; align-items: center; gap: 8px;">
          <div style="min-width: 0;">
            <div style="display: flex; align-items: center; gap: 6px; flex-wrap: wrap;">
              <span style="font-weight: 700; font-size: 12px; color: #fff;">${escapeHtml(p.nickname || `Игрок #${p.userId}`)}</span>
              <span class="source-badge">${escapeHtml(srcLabel)}</span>
              ${brigadeBadgeHtml}
              ${obBadgeHtml}
            </div>
            <div style="font-size: 10px; color: var(--muted-foreground);">Урон: ${formatNum(p.damage || 0)} · Авторитет: ${formatNum(p.authority || 0)}</div>
          </div>
          <div style="display: flex; align-items: center; gap: 6px; flex-shrink: 0;">
            <span style="font-size: 10px; font-weight: 700; color: ${stColor};" title="${escapeHtml(p.filter_reason || '')}">${escapeHtml(stLabel)}</span>
            ${canInvite ? `<button type="button" class="btn btn-primary btn-sm btn-unified-invite" data-user-id="${p.userId}">+ В друзья</button>` : ""}
          </div>
        </div>
      </div>
    `;
  }).join("");

  container.querySelectorAll(".btn-unified-invite").forEach(btn => {
    btn.addEventListener("click", async () => {
      const uid = Number(btn.getAttribute("data-user-id"));
      if (!uid) return;
      btn.disabled = true;
      btn.textContent = "...";
      try {
        await apiFetch("/raids/invite", { method: "POST", body: JSON.stringify({ userId: uid }) });
        btn.textContent = "Отправлено";
      } catch (e) {
        btn.disabled = false;
        btn.textContent = "+ В друзья";
      }
    });
  });
}

async function loadUnifiedRaidsPlayers() {
  const container = document.getElementById("unified-raids-players-list");
  if (!container) return;
  const seq = ++_outreachReqSeq;
  const params = new URLSearchParams({
    sources: (draftCriteria.sources || []).join(","),
    min_damage: String(draftCriteria.min_damage || 0),
    max_damage: String(draftCriteria.max_damage || 0),
    min_authority: String(draftCriteria.min_authority || 0),
    max_authority: String(draftCriteria.max_authority || 0),
    exclude_keywords: String(draftCriteria.exclude_keywords || ""),
    obshak_filter: String(draftCriteria.obshak_filter || "any"),
    sort_by: String(draftCriteria.sort_by || "fresh"),
    search: String(_outreachViewState.search || ""),
    status_filter: String(_outreachViewState.statusFilter || "all"),
    apply_criteria: _outreachViewState.applyCriteria ? "true" : "false",
    limit: "200",
  });

  try {
    const res = await apiFetch(`/raids/players?${params.toString()}`);
    if (seq !== _outreachReqSeq) return;
    renderUnifiedRaidsPlayers(res);
  } catch (err) {
    container.innerHTML = `<div style="color: var(--destructive); font-size: 12px; padding: 8px;">Ошибка загрузки игроков: ${escapeHtml(err.message)}</div>`;
  }
}

function renderUnifiedRaidsPlayers(res) {
  if (!res || typeof res !== "object") return;
  _outreachAllPlayersCache = Array.isArray(res.players) ? res.players : [];
  applyOutreachStatusData(res);
  renderOutreachPlayersTableFromCache();
}

function onDraftCriteriaChanged(opts = { fetchServer: true, debounce: false }) {
  draftCriteria = {
    ...draftCriteria,
    daily_limit: Math.max(1, Math.min(100, parseInt(document.getElementById("outreach-daily-limit")?.value || "100", 10) || 100)),
    min_damage: Math.max(0, parseInt(document.getElementById("outreach-min-damage")?.value || "0", 10) || 0),
    max_damage: Math.max(0, parseInt(document.getElementById("outreach-max-damage")?.value || "0", 10) || 0),
    min_authority: Math.max(0, parseInt(document.getElementById("outreach-min-authority")?.value || "0", 10) || 0),
    max_authority: Math.max(0, parseInt(document.getElementById("outreach-max-authority")?.value || "0", 10) || 0),
    sort_by: document.getElementById("outreach-sort-by")?.value || draftCriteria.sort_by || "fresh",
    obshak_filter: document.getElementById("outreach-obshak-filter")?.value || draftCriteria.obshak_filter || "any",
    exclude_keywords: document.getElementById("outreach-exclude-keywords")?.value || "",
  };
  syncToolbarWithDraftCriteria();
  updateOutreachDirtyUI();
  renderOutreachPlayersTableFromCache();

  if (opts.fetchServer) {
    if (_outreachDebounceTimer) clearTimeout(_outreachDebounceTimer);
    if (opts.debounce) {
      _outreachDebounceTimer = setTimeout(() => loadUnifiedRaidsPlayers(), 150);
    } else {
      loadUnifiedRaidsPlayers();
    }
  }
}

async function saveOutreachCriteria() {
  onDraftCriteriaChanged({ fetchServer: false });
  try {
    const res = await apiFetch("/outreach/criteria", {
      method: "PATCH",
      body: JSON.stringify({
        daily_limit: draftCriteria.daily_limit,
        min_damage: draftCriteria.min_damage,
        max_damage: draftCriteria.max_damage,
        min_authority: draftCriteria.min_authority,
        max_authority: draftCriteria.max_authority,
        sort_by: draftCriteria.sort_by,
        obshak_filter: draftCriteria.obshak_filter,
        sources: draftCriteria.sources,
        exclude_keywords: draftCriteria.exclude_keywords,
      }),
    });
    outreachCriteriaDirty = false;
    applyOutreachStatusData(res);
    showToast(`Критерии сохранены (подходит сейчас: ${res.matched_count || 0})`, "success");
    loadUnifiedRaidsPlayers();
  } catch (err) {
    showToast(`Ошибка сохранения критериев: ${err.message}`, "error");
  }
}

async function runOutreachNow() {
  const btn = document.getElementById("btn-run-outreach-now");
  if (btn) btn.disabled = true;
  try {
    const res = await apiFetch("/outreach/run-now", { method: "POST" });
    applyOutreachStatusData(res);
    showToast(`Цикл рассылки завершён: отправлено ${res.sent_count || 0}`, "success");
    loadUnifiedRaidsPlayers();
  } catch (err) {
    showToast(`Ошибка запуска рассылки: ${err.message}`, "error");
  } finally {
    if (btn) btn.disabled = false;
  }
}

document.getElementById("outreach-criteria-toggle")?.addEventListener("click", () => toggleOutreachCriteriaAccordion());
document.querySelectorAll(".outreach-dmg-preset").forEach(btn => {
  btn.addEventListener("click", () => {
    const val = btn.getAttribute("data-dmg");
    const inp = document.getElementById("outreach-min-damage");
    if (inp && val !== null) {
      inp.value = val;
      onDraftCriteriaChanged({ fetchServer: true, debounce: false });
    }
  });
});
document.querySelectorAll("#outreach-sources-chips .outreach-chip").forEach(chip => {
  chip.addEventListener("click", () => {
    chip.classList.toggle("active");
    const nextSources = [];
    document.querySelectorAll("#outreach-sources-chips .outreach-chip.active").forEach(ch => {
      const s = ch.getAttribute("data-source");
      if (s) nextSources.push(normalizeOutreachSourceJs(s));
    });
    draftCriteria.sources = nextSources;
    syncToolbarWithDraftCriteria();
    updateOutreachDirtyUI();
    renderOutreachPlayersTableFromCache();
    loadUnifiedRaidsPlayers();
  });
});
["outreach-min-damage", "outreach-max-damage", "outreach-min-authority", "outreach-max-authority", "outreach-daily-limit", "outreach-exclude-keywords"].forEach(id => {
  document.getElementById(id)?.addEventListener("input", () => onDraftCriteriaChanged({ fetchServer: true, debounce: true }));
});
document.getElementById("outreach-sort-by")?.addEventListener("change", () => onDraftCriteriaChanged({ fetchServer: true, debounce: false }));
document.getElementById("outreach-obshak-filter")?.addEventListener("change", () => onDraftCriteriaChanged({ fetchServer: true, debounce: false }));
document.getElementById("btn-save-outreach-criteria")?.addEventListener("click", saveOutreachCriteria);
document.getElementById("btn-run-outreach-now")?.addEventListener("click", runOutreachNow);

document.getElementById("raids-players-sort")?.addEventListener("change", (e) => {
  draftCriteria.sort_by = String(e.target.value || "fresh");
  const topSort = document.getElementById("outreach-sort-by");
  if (topSort) topSort.value = draftCriteria.sort_by;
  updateOutreachDirtyUI();
  renderOutreachPlayersTableFromCache();
  loadUnifiedRaidsPlayers();
});
document.getElementById("raids-players-obshak")?.addEventListener("change", (e) => {
  draftCriteria.obshak_filter = String(e.target.value || "any");
  const topOb = document.getElementById("outreach-obshak-filter");
  if (topOb) topOb.value = draftCriteria.obshak_filter;
  updateOutreachDirtyUI();
  renderOutreachPlayersTableFromCache();
  loadUnifiedRaidsPlayers();
});
document.getElementById("btn-scan-brigades-top")?.addEventListener("click", async () => {
  const btn = document.getElementById("btn-scan-brigades-top");
  if (btn) { btn.disabled = true; btn.textContent = "Сбор..."; }
  try {
    const res = await apiFetch("/raids/brigades/scan", { method: "POST", body: JSON.stringify({ top_brigades_limit: 15 }) });
    showToast(`Бригады: обработано ${res.guilds_scanned || 0}, добавлено/обновлено ${res.players_saved || 0}`, "success");
    await loadUnifiedRaidsPlayers();
  } catch (err) {
    showToast(`Ошибка сбора из бригад: ${err.message}`, "error");
  } finally {
    if (btn) { btn.disabled = false; btn.textContent = "Из топа бригад"; }
  }
});
document.getElementById("btn-check-obshak")?.addEventListener("click", async () => {
  const btn = document.getElementById("btn-check-obshak");
  if (btn) { btn.disabled = true; btn.textContent = "Проверка..."; }
  try {
    const uids = (_outreachAllPlayersCache || []).slice(0, 15).map(p => Number(p.userId)).filter(Boolean);
    const res = await apiFetch("/raids/players/check-obshak", { method: "POST", body: JSON.stringify({ user_ids: uids, max_profiles: 15 }) });
    showToast(`Проверено профилей: ${res.checked || 0} (с общаком: ${res.with_obshak || 0})`, "success");
    await loadUnifiedRaidsPlayers();
  } catch (err) {
    showToast(`Ошибка проверки общака: ${err.message}`, "error");
  } finally {
    if (btn) { btn.disabled = false; btn.textContent = "Проверить общак"; }
  }
});
document.getElementById("raids-players-source")?.addEventListener("change", (e) => {
  const val = String(e.target.value || "all");
  draftCriteria.sources = val === "all" ? [...OUTREACH_ALL_SOURCES] : [normalizeOutreachSourceJs(val)];
  syncToolbarWithDraftCriteria();
  updateOutreachDirtyUI();
  renderOutreachPlayersTableFromCache();
  loadUnifiedRaidsPlayers();
});
document.getElementById("raids-players-search")?.addEventListener("input", (e) => {
  _outreachViewState.search = String(e.target.value || "");
  renderOutreachPlayersTableFromCache();
});
document.getElementById("raids-apply-criteria")?.addEventListener("change", (e) => {
  _outreachViewState.applyCriteria = Boolean(e.target.checked);
  renderOutreachPlayersTableFromCache();
  loadUnifiedRaidsPlayers();
});
document.querySelectorAll("#raids-status-tabs .raids-status-tab").forEach(tab => {
  tab.addEventListener("click", () => {
    document.querySelectorAll("#raids-status-tabs .raids-status-tab").forEach(t => t.classList.remove("active"));
    tab.classList.add("active");
    _outreachViewState.statusFilter = String(tab.getAttribute("data-status-filter") || "all");
    renderOutreachPlayersTableFromCache();
  });
});
document.getElementById("btn-refresh-unified-players")?.addEventListener("click", loadUnifiedRaidsPlayers);
document.getElementById("raids-auto-invite-toggle")?.addEventListener("change", async (e) => {
  const checked = Boolean(e.target.checked);
  try {
    await apiFetch("/config", { method: "PATCH", body: JSON.stringify({ auto_friend_outreach: checked }) });
    if (botConfig) botConfig.auto_friend_outreach = checked;
    showToast(checked ? "Авто-рассылка заявок включена" : "Авто-рассылка заявок выключена", "info");
    loadUnifiedRaidsPlayers();
  } catch (err) {
    e.target.checked = !checked;
    showToast(`Ошибка: ${err.message}`, "error");
  }
});

// --- Subview 3: Радар активных дамагеров ---
let _radarFetchSeq = 0;
let _isLoadingRadar = false;
let _lastRadarFingerprint = "";

function renderActivePlayersRadarFromData(res) {
  const container = document.getElementById("radar-players-container");
  const statsText = document.getElementById("radar-stats-text");
  const dbStatsEl = document.getElementById("radar-db-stats");
  if (!container || !res) return;

  liveSlices.data.radar = res;
  radarPlayers = res.players || [];

  setTextIfChanged(statsText, `Найдено активных игроков: ${radarPlayers.length}`);

  const activeCount = radarPlayers.filter(p => p.isActiveRecently || (p.authorityDelta && p.authorityDelta > 0)).length;
  setTextIfChanged(dbStatsEl, `Отобрано: ${radarPlayers.length} игроков (${activeCount} активных за 24ч)`);

  if (res.safety) {
    raidsSafetyStatus = res.safety;
    renderSafetyBar(res.safety);
  }

  if (radarPlayers.length === 0) {
    _lastRadarFingerprint = "empty";
    container.innerHTML = '<div style="color: var(--muted-foreground); text-align: center; padding: 24px; font-size: 12px;">Игроков с заданными параметрами не найдено. Нажмите «Сканировать бригады» для наполнения базы!</div>';
    return;
  }

  const fingerprint = JSON.stringify(
    radarPlayers.map((p, i) => [
      p.userId, p.rank || (i + 1), p.nickname, p.level, p.authority, p.authorityDelta,
      p.damage, p.damageDelta, p.score, p.poisonDamage, p.gunshotDamage, p.knifeDamage,
      p.talents, p.friendStatus, p.source, p.guildName,
    ])
  );

  if (fingerprint === _lastRadarFingerprint && container.querySelectorAll(".radar-player-row[data-user-id]").length === radarPlayers.length) {
    return;
  }
  _lastRadarFingerprint = fingerprint;
  renderRadarPlayers(radarPlayers, container);
}

async function loadActivePlayersRadar(opts = {}) {
  const container = document.getElementById("radar-players-container");
  const statsText = document.getElementById("radar-stats-text");
  if (!container) return;

  if (_isLoadingRadar && opts.silent) return;
  _isLoadingRadar = true;
  const seq = ++_radarFetchSeq;

  const hasRows = Boolean(container.querySelector(".radar-player-row[data-user-id]"));
  if (!hasRows && !liveSlices.data.radar) {
    container.innerHTML = '<div style="color: var(--muted-foreground); text-align: center; padding: 24px; font-size: 12px;"><div class="spinner-sm" style="margin: 0 auto 8px auto;"></div>Сканирование кандидатов и активных игроков...</div>';
    if (statsText) statsText.textContent = "Загрузка игроков...";
  } else if (hasRows && !opts.silent && statsText) {
    statsText.innerHTML = `Найдено активных игроков: ${radarPlayers.length} <span class="radar-sync-pill">${typeof renderUiIcon === 'function' ? renderUiIcon('dot', 14) : ''} Синхронизация...</span>`;
  }

  const source = document.getElementById("radar-filter-source")?.value || "all";
  const tier = document.getElementById("radar-filter-tier")?.value || "";
  const minDmg = document.getElementById("radar-filter-min-dmg")?.value || "0";
  const maxDmg = document.getElementById("radar-filter-max-dmg")?.value || "0";
  const minAuth = document.getElementById("radar-filter-min-auth")?.value || "0";
  const maxAuth = document.getElementById("radar-filter-max-auth")?.value || "0";
  const limit = document.getElementById("radar-filter-limit")?.value || "30";
  const excludeFriends = Boolean(document.getElementById("radar-filter-exclude-friends")?.checked);

  try {
    await loadOutreachConfig();
    const qs = new URLSearchParams({
      source,
      minDamage: minDmg || "0",
      maxDamage: maxDmg || "0",
      minAuthority: minAuth || "0",
      maxAuthority: maxAuth || "0",
      limit,
      excludeFriends: String(excludeFriends),
    });
    if (tier) qs.set("tier", tier);
    const res = await apiFetch(`/raids/active-players?${qs.toString()}`);
    if (seq !== _radarFetchSeq) return;
    renderActivePlayersRadarFromData(res);
  } catch (err) {
    if (!hasRows) {
      container.innerHTML = `<div style="color: var(--destructive); text-align: center; padding: 20px; font-size: 12px;">Ошибка сканирования игроков: ${err.message}</div>`;
    }
    if (statsText) statsText.textContent = hasRows ? `Найдено активных игроков: ${radarPlayers.length}` : "Ошибка загрузки";
  } finally {
    if (seq === _radarFetchSeq) {
      _isLoadingRadar = false;
    }
  }
}

const loadRadarPlayers = loadActivePlayersRadar;

function _buildRadarRowData(p, idx) {
  const rank = p.rank || (idx + 1);
  let rankCls = "";
  if (rank === 1) rankCls = "rank-top1";
  else if (rank === 2) rankCls = "rank-top2";
  else if (rank === 3) rankCls = "rank-top3";

  const authVal = p.authority || 0;
  let lvlVal = p.level || 0;
  if ((!lvlVal || lvlVal <= 1) && authVal > 0) {
    lvlVal = Math.max(1, Math.floor((-40 + Math.sqrt(1600 + 80 * authVal)) / 40));
  }
  const levelDisplay = lvlVal > 0 ? `Ур. ${lvlVal}` : "Ур. 1";

  const dmgVal = p.damage || p.weeklyDamage || 0;
  const dmgStr = dmgVal > 0 ? formatNum(dmgVal) : "-";

  const isAct = p.isActiveRecently || (p.authorityDelta && p.authorityDelta > 0);
  const deltaStr = p.authorityDelta && p.authorityDelta > 0 ? ` (+${formatNum(p.authorityDelta)})` : "";
  const activeBadge = isAct ? `<span class="radar-badge-active">${typeof renderUiIcon === 'function' ? renderUiIcon('flame', 14) : ''} Активен${deltaStr}</span>` : "";

  const dmgDeltaBadge = (p.damageDelta && p.damageDelta > 0)
    ? `<span class="radar-badge-delta" style="color: #22c55e; font-weight: 700; font-size: 11px; background: rgba(34, 197, 94, 0.15); padding: 1px 5px; border-radius: 4px;">+Δ ${formatNum(p.damageDelta)}</span>`
    : "";

  const srcLabel = SOURCE_LABELS[p.source] || (p.source ? String(p.source) : "");
  const srcBadge = srcLabel ? `<span class="radar-badge-source" style="background: rgba(59, 130, 246, 0.2); color: #93c5fd; padding: 1px 5px; border-radius: 4px; font-size: 10px;">${srcLabel}</span>` : "";

  const scoreBadge = (p.score !== undefined && p.score !== null)
    ? `<span class="radar-badge-score" style="background: rgba(168, 85, 247, 0.2); color: #c084fc; font-weight: 700; padding: 1px 6px; border-radius: 4px; font-size: 11px;">${typeof renderUiIcon === 'function' ? renderUiIcon('zap', 14) : ''} Score ${p.score}</span>`
    : "";

  const talentsBadge = (p.talents && p.talents > 0)
    ? `<span class="radar-stat-badge radar-stat-talents">${typeof renderUiIcon === 'function' ? renderUiIcon('dot', 14) : ''} ${p.talents} тал.</span>`
    : "";

  const guildBadge = p.guildName
    ? `<span class="radar-badge-guild" title="Бригада">${typeof renderUiIcon === 'function' ? renderUiIcon('castle', 14) : ''} ${p.guildName}</span>`
    : "";

  const poisonVal = p.poisonDamage > 0 ? formatNum(p.poisonDamage) : "—";
  const gunshotVal = p.gunshotDamage > 0 ? formatNum(p.gunshotDamage) : "—";
  const knifeVal = p.knifeDamage > 0 ? formatNum(p.knifeDamage) : "—";

  let actionBtn = "";
  if (p.friendStatus === "friend") {
    actionBtn = '<button class="btn btn-sm btn-friend-added"disabled> В друзьях</button>';
  } else if (p.friendStatus === "sent") {
    actionBtn = '<button class="btn btn-sm btn-friend-sent"disabled> Заявка</button>';
  } else {
    actionBtn = `<button class="btn btn-primary btn-sm btn-add-friend" data-user-id="${p.userId}" data-nickname="${p.nickname || ''}">+ В друзья</button>`;
  }

  return {
    rank, rankCls, levelDisplay, dmgStr, authStr: formatNum(authVal),
    poisonVal, gunshotVal, knifeVal,
    scoreBadge, srcBadge, dmgDeltaBadge, activeBadge, guildBadge, talentsBadge,
    actionBtn, friendStatus: p.friendStatus || "none",
  };
}

function renderRadarPlayers(players, container) {
  const existingRows = Array.from(container.querySelectorAll(".radar-player-row[data-user-id]"));
  const sameOrder =
    existingRows.length === players.length &&
    players.every((p, i) => existingRows[i].getAttribute("data-user-id") === String(p.userId));

  // Keyed in-place DOM patching (zero flicker, preserves avatars & weapon icon elements)
  if (sameOrder) {
    players.forEach((p, idx) => {
      const row = existingRows[idx];
      const d = _buildRadarRowData(p, idx);

      const rankEl = row.querySelector(".radar-player-rank");
      if (rankEl) {
        const nextRankText = `#${d.rank}`;
        const nextRankClass = `radar-player-rank ${d.rankCls}`.trim();
        if (rankEl.textContent !== nextRankText) rankEl.textContent = nextRankText;
        if (rankEl.className !== nextRankClass) rankEl.className = nextRankClass;
      }

      const badgesRow = row.querySelector(".radar-player-name-row");
      if (badgesRow) {
        const nextBadges = `
          <span style="font-weight: 700; color: #fff;">${escapeHtml(p.nickname || 'Арестант')}</span>
          <span style="font-size: 10px; background: rgba(255,255,255,0.08); padding: 1px 5px; border-radius: 4px;">${d.levelDisplay}</span>
          ${d.scoreBadge}${d.srcBadge}${d.dmgDeltaBadge}${d.activeBadge}${d.guildBadge}
        `;
        if (badgesRow.dataset.sig !== nextBadges) {
          badgesRow.innerHTML = nextBadges;
          badgesRow.dataset.sig = nextBadges;
        }
      }

      const dmgEl = row.querySelector(".radar-val-damage");
      if (dmgEl && dmgEl.textContent !== d.dmgStr) dmgEl.textContent = d.dmgStr;
      const authEl = row.querySelector(".radar-val-auth");
      if (authEl && authEl.textContent !== d.authStr) authEl.textContent = d.authStr;
      const pEl = row.querySelector(".radar-val-poison");
      if (pEl && pEl.textContent !== d.poisonVal) pEl.textContent = d.poisonVal;
      const gEl = row.querySelector(".radar-val-gunshot");
      if (gEl && gEl.textContent !== d.gunshotVal) gEl.textContent = d.gunshotVal;
      const kEl = row.querySelector(".radar-val-knife");
      if (kEl && kEl.textContent !== d.knifeVal) kEl.textContent = d.knifeVal;

      const statsWrap = row.querySelector(".radar-player-stats");
      if (statsWrap) {
        const existingTal = statsWrap.querySelector(".radar-stat-talents");
        if (d.talentsBadge) {
          if (existingTal) {
            const nextTxt = ` ${p.talents} тал.`;
            if (existingTal.textContent !== nextTxt) existingTal.textContent = nextTxt;
          } else {
            statsWrap.insertAdjacentHTML("beforeend", d.talentsBadge);
          }
        } else if (existingTal) {
          existingTal.remove();
        }
      }

      const actWrap = row.querySelector(".radar-player-action");
      if (actWrap && actWrap.dataset.status !== d.friendStatus) {
        actWrap.innerHTML = d.actionBtn;
        actWrap.dataset.status = d.friendStatus;
        bindFriendshipButtons(actWrap);
      }
    });
    return;
  }

  // Atomic fragment swap when order or membership changed
  const frag = document.createDocumentFragment();
  players.forEach((p, idx) => {
    const row = document.createElement("div");
    row.className = "radar-player-row";
    row.id = `radar-player-${p.userId}`;
    row.setAttribute("data-user-id", String(p.userId));

    const d = _buildRadarRowData(p, idx);
    const initial = (p.nickname || "А")[0].toUpperCase();
    const rawAvatar = String(p.photoUrl || p.avatarUrl || "").trim();
    const safeAvatarUrl = typeof resolvePlayerAvatarUrl === "function" ? resolvePlayerAvatarUrl(rawAvatar) : "";
    const avatarHtml = safeAvatarUrl
      ? `<img src="${escapeHtml(safeAvatarUrl)}" data-avatar-src="${escapeHtml(rawAvatar)}" alt="Аватар" loading="lazy" decoding="async" referrerpolicy="no-referrer" onerror="if(typeof handlePlayerAvatarError==='function'){handlePlayerAvatarError(this,this.dataset.avatarSrc,'${escapeHtml(initial)}');}else{this.onerror=null;this.style.display='none';if(this.nextElementSibling)this.nextElementSibling.style.display='inline';}"><span class="avatar-fallback-initial" style="display:none;">${escapeHtml(initial)}</span>`
      : escapeHtml(initial);

    row.innerHTML = `
      <div class="radar-player-left">
        <div class="radar-player-rank ${d.rankCls}">#${d.rank}</div>
        <div class="radar-player-avatar">${avatarHtml}</div>
        <div class="radar-player-info">
          <div class="radar-player-name-row" style="display: flex; align-items: center; gap: 6px; flex-wrap: wrap;">
            <span style="font-weight: 700; color: #fff;">${escapeHtml(p.nickname || 'Арестант')}</span>
            <span style="font-size: 10px; background: rgba(255,255,255,0.08); padding: 1px 5px; border-radius: 4px;">${d.levelDisplay}</span>
            ${d.scoreBadge}${d.srcBadge}${d.dmgDeltaBadge}${d.activeBadge}${d.guildBadge}
          </div>
          <div class="radar-player-id">ID: ${p.userId}</div>
          <div class="radar-player-stats">
            <span class="radar-stat-badge radar-stat-damage"title="Боевой урон"> <span class="radar-val-damage">${d.dmgStr}</span></span>
            <span class="radar-stat-badge radar-stat-auth" title="Авторитет"><img src="/static/assets/icons/authority.webp" class="radar-stat-icon" alt="Авторитет"> <span class="radar-val-auth">${d.authStr}</span></span>
            <span class="radar-stat-badge radar-stat-weapon" title="Урон ядом"><img src="/static/assets/icons/poison.webp" class="radar-weapon-icon" alt="Яд"> <span class="radar-val-poison">${d.poisonVal}</span></span>
            <span class="radar-stat-badge radar-stat-weapon" title="Урон самопалом"><img src="/static/assets/icons/gunshot.webp" class="radar-weapon-icon" alt="Самопал"> <span class="radar-val-gunshot">${d.gunshotVal}</span></span>
            <span class="radar-stat-badge radar-stat-weapon" title="Урон финкой"><img src="/static/assets/icons/knife.webp" class="radar-weapon-icon" alt="Финка"> <span class="radar-val-knife">${d.knifeVal}</span></span>
            ${d.talentsBadge}
          </div>
        </div>
      </div>
      <div class="radar-player-action" data-status="${d.friendStatus}">
        ${d.actionBtn}
      </div>
    `;

    bindFriendshipButtons(row);
    frag.appendChild(row);
  });
  container.replaceChildren(frag);
}

function bindFriendshipButtons(parentEl) {
  parentEl.querySelectorAll(".btn-add-friend").forEach(btn => {
    btn.addEventListener("click", async (e) => {
      e.stopPropagation();
      const userId = btn.getAttribute("data-user-id");
      const nickname = btn.getAttribute("data-nickname");
      if (!userId) return;
      await sendFriendRequestSingle(userId, nickname, btn);
    });
  });
}

async function sendFriendRequestSingle(userId, nickname, btnEl) {
  btnEl.disabled = true;
  btnEl.textContent = "Отправка...";

  try {
    const res = await apiFetch("/actions/friendship/send", {
      method: "POST",
      body: JSON.stringify({ toUserId: Number(userId), nickname: nickname, source: "radar" }),
    });

    if (res.success) {
      btnEl.className = "btn btn-sm btn-friend-sent";
      btnEl.textContent = "Отправлено";
      showToast(`Заявка отправлена игроку ${nickname || userId}!`, "success");
      await loadSafetyStatus();
    } else {
      btnEl.disabled = false;
      btnEl.textContent = "+ В друзья";
      showToast(res.message || "Не удалось отправить заявку", "warning");
      await loadSafetyStatus();
    }
  } catch (err) {
    btnEl.disabled = false;
    btnEl.textContent = "+ В друзья";
    showToast(`Ошибка: ${err.message}`, "error");
    await loadSafetyStatus();
  }
}

// --- Batch Friend Request ---
async function startRadarBatchAdd() {
  if (batchInProgress) return;

  const candidates = radarPlayers.filter(p => p.friendStatus !== "friend" && p.friendStatus !== "sent");
  if (candidates.length === 0) {
    showToast("Все найденные игроки уже в друзьях или заявка отправлена", "info");
    return;
  }

  const batchBtn = document.getElementById("btn-radar-add-batch");
  const stopBtn = document.getElementById("btn-radar-stop-batch");
  const progressBox = document.getElementById("radar-batch-progress-box");
  const progressFill = document.getElementById("radar-batch-progress-fill");
  const progressLabel = document.getElementById("radar-batch-progress-label");

  const toSend = candidates.slice(0, 15);
  batchInProgress = true;
  stopBatchRequested = false;

  if (batchBtn) batchBtn.style.display = "none";
  if (stopBtn) stopBtn.style.display = "inline-flex";
  if (progressBox) progressBox.style.display = "block";
  if (progressFill) progressFill.style.width = "0%";
  if (progressLabel) progressLabel.textContent = `Отправка 0/${toSend.length}...`;

  let sentCount = 0;
  let failedCount = 0;

  for (let i = 0; i < toSend.length; i++) {
    if (stopBatchRequested) {
      showToast("Пакетная отправка остановлена пользователем", "info");
      break;
    }

    const p = toSend[i];
    const pct = Math.round((i / toSend.length) * 100);
    if (progressFill) progressFill.style.width = `${pct}%`;
    if (progressLabel) progressLabel.textContent = `Отправка ${i + 1}/${toSend.length} (${p.nickname || p.userId})...`;

    const playerRow = document.getElementById(`radar-player-${p.userId}`);
    const btn = playerRow?.querySelector(".btn-add-friend");
    if (btn) {
      btn.disabled = true;
      btn.textContent = "Отправка...";
    }

    try {
      const res = await apiFetch("/actions/friendship/send", {
        method: "POST",
        body: JSON.stringify({ toUserId: Number(p.userId), nickname: p.nickname, source: "radar_batch" }),
      });

      if (res.success) {
        sentCount++;
        p.friendStatus = "sent";
        if (btn) {
          btn.className = "btn btn-sm btn-friend-sent";
          btn.textContent = "Отправлено";
        }
      } else {
        failedCount++;
        if (btn) {
          btn.disabled = false;
          btn.textContent = "+ В друзья";
        }
        if (res.message && (res.message.includes("лимит") || res.message.includes("limit"))) {
          showToast("Достигнут игровой лимит друзей!", "warning");
          break;
        }
      }
    } catch (err) {
      failedCount++;
      if (btn) {
        btn.disabled = false;
        btn.textContent = "+ В друзья";
      }
      if (err.message && err.message.includes("429")) {
        showToast("Rate limit игрового сервера. Остановка.", "warning");
        break;
      }
    }

    if (i < toSend.length - 1 && !stopBatchRequested) {
      const delay = 1500 + Math.random() * 1000;
      await new Promise(r => setTimeout(r, delay));
    }
  }

  if (progressFill) progressFill.style.width = "100%";
  if (progressLabel) progressLabel.textContent = `Готово! Отправлено: ${sentCount}, Ошибок: ${failedCount}`;

  showToast(`Пакетная отправка завершена: отправлено ${sentCount} заявок`, sentCount > 0 ? "success" : "info");

  batchInProgress = false;
  if (batchBtn) batchBtn.style.display = "inline-flex";
  if (stopBtn) stopBtn.style.display = "none";
  setTimeout(() => {
    if (!batchInProgress && progressBox) progressBox.style.display = "none";
  }, 4000);

  await loadSafetyStatus();
}

// --- Subview 4: Импорт текста рейда ---
async function parseRaidText() {
  const input = document.getElementById("import-raid-text");
  const container = document.getElementById("import-results-container");
  const btn = document.getElementById("btn-parse-raid-text");
  if (!input || !container) return;

  const text = (input.value || "").trim();
  if (!text) {
    showToast("Вставьте текст поста с рейдом", "warning");
    return;
  }

  btn.disabled = true;
  btn.textContent = "Распознавание...";

  try {
    const res = await apiFetch("/raids/parse-text", {
      method: "POST",
      body: JSON.stringify({ text: text }),
    });

    const parsed = res.result || {};
    const participants = parsed.participants || [];

    if (participants.length === 0) {
      container.style.display = "block";
      container.innerHTML = '<div class="card" style="padding: 16px; text-align: center; color: var(--muted-foreground); font-size: 12px;">Не удалось распознать участников или ID игроков из текста</div>';
      return;
    }

    container.style.display = "block";
    let partHtml = "";
    participants.forEach(p => {
      let actionBtn = "";
      if (p.friendStatus === "friend") {
        actionBtn = '<button class="btn btn-sm btn-friend-added"disabled> В друзьях</button>';
      } else if (p.friendStatus === "sent") {
        actionBtn = '<button class="btn btn-sm btn-friend-sent"disabled> Заявка</button>';
      } else {
        actionBtn = `<button class="btn btn-primary btn-sm btn-add-friend" data-user-id="${escapeHtml(p.userId)}" data-nickname="${escapeHtml(p.nickname || '')}">+ В друзья</button>`;
      }

      const dmgStr = p.declaredDamageText || (p.claimedDamage ? formatNum(p.claimedDamage) : (p.declaredDamage ? formatNum(p.declaredDamage) : "-"));

      partHtml += `
        <div class="raid-participant-item">
          <div style="display: flex; align-items: center; gap: 8px; min-width: 0; flex: 1;">
            <div style="font-size: 12px; font-weight: 600; color: #fff;">${escapeHtml(p.nickname || 'Участник')}</div>
            <div style="font-size: 10px; color: var(--muted-foreground); font-family: monospace;">${p.userId}</div>
            <div style="font-size: 11px; color: #fbbf24; font-weight: 700;"> ${dmgStr}</div>
          </div>
          <div>${actionBtn}</div>
        </div>
      `;
    });

    container.innerHTML = `
      <div class="card" style="padding: 12px;">
        <div class="card-header-row" style="margin-bottom: 8px;">
          <div>
            <div class="card-title">${parsed.title || "Распознанный рейд"}</div>
            <div class="card-subtitle">Распознано участников: ${participants.length}</div>
          </div>
          <button id="btn-import-add-all"class="btn btn-primary btn-sm"> Добавить всех подходящих</button>
        </div>
        <div class="raid-participants-list">
          ${partHtml}
        </div>
      </div>
    `;

    bindFriendshipButtons(container);

    // Bind batch add for import
    document.getElementById("btn-import-add-all")?.addEventListener("click", async () => {
      const candidates = participants.filter(p => p.friendStatus !== "friend" && p.friendStatus !== "sent");
      if (candidates.length === 0) {
        showToast("Все участники уже добавлены или в друзьях", "info");
        return;
      }
      const uids = candidates.map(c => Number(c.userId));
      showToast(`Отправка заявок (${uids.length} чел)...`, "info");
      try {
        const batchRes = await apiFetch("/actions/friendship/send-batch", {
          method: "POST",
          body: JSON.stringify({ userIds: uids, maxCount: 15, source: "import" }),
        });
        showToast(`Отправлено: ${batchRes.sentCount}, пропущено: ${batchRes.skippedCount}`, "success");
        candidates.forEach(c => {
          c.friendStatus = "sent";
        });
        container.querySelectorAll(".btn-add-friend").forEach(b => {
          b.className = "btn btn-sm btn-friend-sent";
          b.textContent = "Заявка";
        });
        await loadSafetyStatus();
      } catch (err) {
        showToast(`Ошибка пакетной отправки: ${err.message}`, "error");
      }
    });

  } catch (err) {
    showToast(`Ошибка парсинга: ${err.message}`, "error");
  } finally {
    btn.disabled = false;
    btn.textContent = "Распознавать участников";
  }
}

// --- Subview 4: Импорт текста рейда ---
async function parseRaidText() {
  const input = document.getElementById("import-raid-text");
  const container = document.getElementById("import-results-container");
  const btn = document.getElementById("btn-parse-raid-text");
  if (!input || !container) return;

  const text = (input.value || "").trim();
  if (!text) {
    showToast("Вставьте текст поста с рейдом", "warning");
    return;
  }

  btn.disabled = true;
  btn.textContent = "Распознавание...";

  try {
    const res = await apiFetch("/raids/parse-text", {
      method: "POST",
      body: JSON.stringify({ text: text }),
    });

    const parsed = res.result || {};
    const participants = parsed.participants || [];

    if (participants.length === 0) {
      container.style.display = "block";
      container.innerHTML = '<div class="card" style="padding: 16px; text-align: center; color: var(--muted-foreground); font-size: 12px;">Не удалось распознать участников или ID игроков из текста</div>';
      return;
    }

    container.style.display = "block";
    let partHtml = "";
    participants.forEach(p => {
      let actionBtn = "";
      if (p.friendStatus === "friend") {
        actionBtn = '<button class="btn btn-sm btn-friend-added"disabled> В друзьях</button>';
      } else if (p.friendStatus === "sent") {
        actionBtn = '<button class="btn btn-sm btn-friend-sent"disabled> Заявка</button>';
      } else {
        actionBtn = `<button class="btn btn-primary btn-sm btn-add-friend" data-user-id="${escapeHtml(p.userId)}" data-nickname="${escapeHtml(p.nickname || '')}">+ В друзья</button>`;
      }
    });

  } catch (err) {
    showToast(`Ошибка парсинга: ${err.message}`, "error");
  } finally {
    btn.disabled = false;
    btn.textContent = "Распознавать участников";
  }
}

// --- Subview 4: Импорт текста рейда ---
async function parseRaidText() {
  const input = document.getElementById("import-raid-text");
  const container = document.getElementById("import-results-container");
  const btn = document.getElementById("btn-parse-raid-text");
  if (!input || !container) return;

  const text = (input.value || "").trim();
  if (!text) {
    showToast("Вставьте текст поста с рейдом", "warning");
    return;
  }

  btn.disabled = true;
  btn.textContent = "Распознавание...";

  try {
    const res = await apiFetch("/raids/parse-text", {
      method: "POST",
      body: JSON.stringify({ text: text }),
    });

    const parsed = res.result || {};
    const participants = parsed.participants || [];

    if (participants.length === 0) {
      container.style.display = "block";
      container.innerHTML = '<div class="card" style="padding: 16px; text-align: center; color: var(--muted-foreground); font-size: 12px;">Не удалось распознать участников или ID игроков из текста</div>';
      return;
    }

    container.style.display = "block";
    let partHtml = "";
    participants.forEach(p => {
      let actionBtn = "";
      if (p.friendStatus === "friend") {
        actionBtn = '<button class="btn btn-sm btn-friend-added"disabled> В друзьях</button>';
      } else if (p.friendStatus === "sent") {
        actionBtn = '<button class="btn btn-sm btn-friend-sent"disabled> Заявка</button>';
      } else {
        actionBtn = `<button class="btn btn-primary btn-sm btn-add-friend" data-user-id="${escapeHtml(p.userId)}" data-nickname="${escapeHtml(p.nickname || '')}">+ В друзья</button>`;
      }

      const dmgStr = p.declaredDamageText || (p.claimedDamage ? formatNum(p.claimedDamage) : (p.declaredDamage ? formatNum(p.declaredDamage) : "-"));

      partHtml += `
        <div class="raid-participant-item">
          <div style="display: flex; align-items: center; gap: 8px; min-width: 0; flex: 1;">
            <div style="font-size: 12px; font-weight: 600; color: #fff;">${escapeHtml(p.nickname || 'Участник')}</div>
            <div style="font-size: 10px; color: var(--muted-foreground); font-family: monospace;">${p.userId}</div>
            <div style="font-size: 11px; color: #fbbf24; font-weight: 700;"> ${dmgStr}</div>
          </div>
          <div>${actionBtn}</div>
        </div>
      `;
    });

    container.innerHTML = `
      <div class="card" style="padding: 12px;">
        <div class="card-header-row" style="margin-bottom: 8px;">
          <div>
            <div class="card-title">${parsed.title || "Распознанный рейд"}</div>
            <div class="card-subtitle">Распознано участников: ${participants.length}</div>
          </div>
          <button id="btn-import-add-all"class="btn btn-primary btn-sm"> Добавить всех подходящих</button>
        </div>
        <div class="raid-participants-list">
          ${partHtml}
        </div>
      </div>
    `;

    bindFriendshipButtons(container);

    // Bind batch add for import
    document.getElementById("btn-import-add-all")?.addEventListener("click", async () => {
      const candidates = participants.filter(p => p.friendStatus !== "friend" && p.friendStatus !== "sent");
      if (candidates.length === 0) {
        showToast("Все участники уже добавлены или в друзьях", "info");
        return;
      }
      const uids = candidates.map(c => Number(c.userId));
      showToast(`Отправка заявок (${uids.length} чел)...`, "info");
      try {
        const batchRes = await apiFetch("/actions/friendship/send-batch", {
          method: "POST",
          body: JSON.stringify({ userIds: uids, maxCount: 15, source: "import" }),
        });
        showToast(`Отправлено: ${batchRes.sentCount}, пропущено: ${batchRes.skippedCount}`, "success");
        // Update statuses
        candidates.forEach(c => {
          c.friendStatus = "sent";
        });
        container.querySelectorAll(".btn-add-friend").forEach(b => {
          b.className = "btn btn-sm btn-friend-sent";
          b.textContent = "Заявка";
        });
      } catch (err) {
        showToast(`Ошибка пакетной отправки: ${err.message}`, "error");
      }
    });

  } catch (err) {
    showToast(`Ошибка парсинга: ${err.message}`, "error");
  } finally {
    btn.disabled = false;
    btn.textContent = "Распознать участников";
  }
}

if (typeof navigator !== "undefined" && "serviceWorker" in navigator) {
  window.addEventListener("load", () => {
    try {
      navigator.serviceWorker.register("sw.js").catch(() => { });
    } catch (e) { }
  });
}

