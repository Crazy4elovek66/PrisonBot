// ============================================================================
// BOSS MENU & QUEUE MANAGEMENT
// ============================================================================
let bossCatalog = [];
let bossPlayerStats = {};
let bossCatalogMap = new Map();
let bossTargetsWorkingCopy = [];
let bossQueueLastConfirmed = [];
let currentBossCategoryFilter = "all";
let bossSearchQuery = "";
let bossQueueSaveInFlight = false;
let bossQueuePendingSave = false;
let bossQueueRequestSeq = 0;
let bossQueueLimitDebounceTimer = null;
let bossQueueActiveSavePromise = null;
let bossQueueLastMovedId = null;
let bossQueueMovedTimer = null;
let _bossMenuDirty = false;
let _bossMenuSaving = false;

window.isBossMenuEditing = function isBossMenuEditing() {
  const modal = document.getElementById("modal-boss-menu");
  const isOpen = Boolean(modal && modal.style.display && modal.style.display !== "none");
  return Boolean(
    isOpen
    || _bossMenuDirty
    || _bossMenuSaving
    || bossQueueSaveInFlight
    || bossQueuePendingSave
    || bossQueueLimitDebounceTimer !== null
  );
};

function syncBossMenuCardsInPlace() {
  const container = document.getElementById("boss-menu-list");
  if (!container) return;
  const enabledQueue = getEnabledBossQueue(bossTargetsWorkingCopy);
  const queuePosMap = new Map();
  enabledQueue.forEach((t, idx) => queuePosMap.set(String(t.bossId), idx));

  container.querySelectorAll(".boss-menu-item[data-boss-id]").forEach((card) => {
    const bIdStr = String(card.dataset.bossId || "");
    const pos = queuePosMap.has(bIdStr) ? queuePosMap.get(bIdStr) : -1;
    const isEnabled = pos !== -1;
    card.classList.toggle("in-queue", isEnabled);
    const chk = card.querySelector(".boss-queue-toggle");
    if (chk && chk.checked !== isEnabled) {
      chk.checked = isEnabled;
    }
    const posBadge = card.querySelector(".boss-queue-pos-badge");
    if (posBadge) {
      posBadge.textContent = isEnabled ? `#${pos + 1}` : "";
      posBadge.style.display = isEnabled ? "" : "none";
    }
    const upBtn = card.querySelector(".boss-move-up");
    if (upBtn) upBtn.disabled = !isEnabled || pos <= 0;
    const downBtn = card.querySelector(".boss-move-down");
    if (downBtn) downBtn.disabled = !isEnabled || pos >= enabledQueue.length - 1;
  });
}

const BOSS_MODE_SHORT_LABELS = {
  pacansky: "Пац",
  blotnoy: "Блат",
  avtoritetny: "Авторитет",
};

function getBossModeShortLabel(mode) {
  return BOSS_MODE_SHORT_LABELS[mode] || mode || "Пац";
}

function getBossDisplayName(target) {
  if (!target) return "Босс";
  const bId = target.bossId !== undefined ? target.bossId : (target.boss_id !== undefined ? target.boss_id : target.id);
  return target.name || target.bossName || bossCatalogMap.get(String(bId)) || `Босс #${bId}`;
}

function getEnabledBossQueue(targets) {
  return Array.isArray(targets)
    ? targets.filter(t => {
        if (!t || t.enabled === false) return false;
        const rawId = t.bossId !== undefined ? t.bossId : (t.boss_id !== undefined ? t.boss_id : t.id);
        return Number(rawId) !== 1;
      })
    : [];
}

function normalizeBossTargetsWorkingCopy(targets) {
  const queue = getEnabledBossQueue(targets);
  const modeAliases = { authority: "avtoritetny", blatnoy: "blotnoy", pacan: "pacansky" };
  return queue.map((t, idx) => {
    const rawId = t.bossId !== undefined ? t.bossId : (t.boss_id !== undefined ? t.boss_id : t.id);
    const rawLimit = t.limit !== undefined ? t.limit : t.daily_limit;
    const rawMode = String(t.mode || "pacansky").toLowerCase();
    return {
      bossId: Number(rawId),
      name: getBossDisplayName(t),
      mode: modeAliases[rawMode] || rawMode,
      limit: Math.max(1, Math.min(50, parseInt(rawLimit, 10) || 7)),
      enabled: true,
      priority: idx,
    };
  }).filter(t => Number.isFinite(t.bossId));
}

function setBossQueueSyncStatus(state, text) {
  const el = document.getElementById("boss-queue-sync-status");
  if (!el) return;
  el.className = "boss-sync-status" + (state && state !== "idle" ? ` ${state}` : "");
  el.textContent = text || "";
}

function focusBossCardInMenu(bossId) {
  const bIdStr = String(bossId);
  let card = document.querySelector(`#boss-menu-list .boss-menu-item[data-boss-id="${bIdStr}"]`);
  if (!card) {
    bossSearchQuery = "";
    const searchInput = document.getElementById("boss-menu-search");
    if (searchInput) searchInput.value = "";
    currentBossCategoryFilter = "all";
    document.querySelectorAll("#boss-category-tabs .filter-pill").forEach(p => {
      p.classList.toggle("active", p.getAttribute("data-bcat") === "all");
    });
    renderBossMenuList();
    card = document.querySelector(`#boss-menu-list .boss-menu-item[data-boss-id="${bIdStr}"]`);
  }
  if (card) {
    card.scrollIntoView({ behavior: "smooth", block: "center" });
    card.classList.add("boss-card-focus-highlight");
    setTimeout(() => card.classList.remove("boss-card-focus-highlight"), 1300);
  }
}

function renderBossStrategyPanel(targets, movedBossId = null) {
  const titleEl = document.getElementById("boss-modal-strategy-title");
  const chainEl = document.getElementById("boss-modal-strategy-chain");
  if (!chainEl) return;

  const queue = getEnabledBossQueue(targets);
  if (titleEl) {
    titleEl.textContent = `Порядок ротации (${queue.length}):`;
  }

  if (queue.length === 0) {
    chainEl.innerHTML = '<span class="boss-strategy-empty">Очередь пуста - выберите боссов для автоатаки</span>';
    return;
  }

  const parts = [];
  queue.forEach((t, idx) => {
    const bName = escapeHtml(getBossDisplayName(t));
    const modeKey = t.mode || "pacansky";
    const mLabel = escapeHtml(getBossModeShortLabel(modeKey));
    const isMoved = movedBossId !== null && String(t.bossId) === String(movedBossId);
    if (idx > 0) {
      parts.push('<span class="boss-strategy-arrow" aria-hidden="true">→</span>');
    }
    const cmKey = t.combo_mode || t.comboMode || "";
    const cmShort = cmKey ? `· ${cmKey === "avtoritetny" ? "Авт-комбо" : (cmKey === "blotnoy" ? "Блат-комбо" : "Пац-комбо")}` : "";
    parts.push(
      `<button type="button" class="boss-strategy-chip${isMoved ? " strategy-chip--moved" : ""}" data-boss-id="${t.bossId}" title="Перейти к боссу ${bName}">` +
      `<span class="boss-strategy-num">#${idx + 1}</span>` +
      `<span class="boss-strategy-name">${bName}</span>` +
      `<span class="boss-strategy-mode mode-${escapeHtml(modeKey)}">[${mLabel}${cmShort ? " " + escapeHtml(cmShort) : ""}]</span>` +
      `</button>`
    );
  });

  chainEl.innerHTML = parts.join("");
  chainEl.querySelectorAll(".boss-strategy-chip").forEach(chip => {
    chip.addEventListener("click", () => {
      const targetId = chip.getAttribute("data-boss-id");
      if (targetId) focusBossCardInMenu(targetId);
    });
  });

  if (movedBossId !== null) {
    if (bossQueueMovedTimer) clearTimeout(bossQueueMovedTimer);
    bossQueueMovedTimer = setTimeout(() => {
      bossQueueLastMovedId = null;
      chainEl.querySelectorAll(".strategy-chip--moved").forEach(el => el.classList.remove("strategy-chip--moved"));
    }, 650);
  }
}

function updateBossQueueUI(targets) {
  const queue = getEnabledBossQueue(targets);
  const count = queue.length;

  const countBadge = document.getElementById("badge-boss-queue-count");
  if (countBadge) {
    countBadge.textContent = `выбрано: ${count}`;
  }

  const headerBadge = document.getElementById("boss-menu-header-badge");
  if (headerBadge) {
    headerBadge.textContent = `В очереди: ${count}`;
  }
  const queuedCatCount = document.getElementById("boss-cat-queued-count");
  if (queuedCatCount) {
    queuedCatCount.textContent = String(count);
  }

  const summaryEl = document.getElementById("boss-active-queue-summary");
  if (summaryEl) {
    if (count === 0) {
      summaryEl.textContent = "Очередь автоатаки пуста. Нажмите «Меню боссов», чтобы настроить список целей.";
      summaryEl.style.color = "var(--muted-foreground)";
    } else {
      const items = queue.map(t => {
        const bName = escapeHtml(getBossDisplayName(t));
        const mLabel = escapeHtml(getBossModeShortLabel(t.mode));
        return `${bName} [${mLabel}]`;
      });
      summaryEl.innerHTML = `<span class="boss-queue-prefix" style="color: #60a5fa; font-weight: 600;">В очереди (${count}):</span> <span style="color: var(--foreground);">${items.join(" → ")}</span>`;
    }
  }

  try {
    renderBossStrategyPanel(queue, bossQueueLastMovedId);
  } catch (err) {
    console.warn("renderBossStrategyPanel error:", err);
  }
}

async function flushBossQueueSave() {
  if (bossQueueSaveInFlight) {
    bossQueuePendingSave = true;
    return bossQueueActiveSavePromise;
  }

  bossQueueSaveInFlight = true;
  _bossMenuSaving = true;
  bossQueueActiveSavePromise = (async () => {
    do {
      bossQueuePendingSave = false;
      const snapshot = normalizeBossTargetsWorkingCopy(bossTargetsWorkingCopy);
      const seq = ++bossQueueRequestSeq;
      setBossQueueSyncStatus("saving", "Сохранение...");

      try {
        const res = await apiFetch("/config", {
          method: "PATCH",
          body: JSON.stringify({ boss_targets: snapshot }),
        });

        if (seq === bossQueueRequestSeq) {
          const savedTargets = (res && res.config && Array.isArray(res.config.boss_targets))
            ? res.config.boss_targets
            : snapshot;
          bossQueueLastConfirmed = JSON.parse(JSON.stringify(savedTargets));
          if (botConfig) {
            botConfig.boss_targets = JSON.parse(JSON.stringify(savedTargets));
          }
          if (!bossQueuePendingSave) {
            bossTargetsWorkingCopy = JSON.parse(JSON.stringify(savedTargets));
            _bossMenuDirty = false;
            updateBossQueueUI(bossTargetsWorkingCopy);
            setBossQueueSyncStatus("saved", "Сохранено ");
          }
        }
      } catch (err) {
        if (seq === bossQueueRequestSeq) {
          bossQueuePendingSave = false;
          _bossMenuDirty = false;
          bossTargetsWorkingCopy = JSON.parse(JSON.stringify(bossQueueLastConfirmed || []));
          renderBossMenuList();
          updateBossQueueUI(bossTargetsWorkingCopy);
          setBossQueueSyncStatus("error", "Ошибка сохранения");
          showToast(`Ошибка сохранения очереди: ${err.message}`, "error");
        }
      }
    } while (bossQueuePendingSave);
  })();

  try {
    await bossQueueActiveSavePromise;
  } finally {
    bossQueueSaveInFlight = false;
    _bossMenuSaving = false;
  }
}

function scheduleBossQueueSave({ immediate = true, debounceMs = 280 } = {}) {
  if (bossQueueLimitDebounceTimer) {
    clearTimeout(bossQueueLimitDebounceTimer);
    bossQueueLimitDebounceTimer = null;
  }
  bossTargetsWorkingCopy = normalizeBossTargetsWorkingCopy(bossTargetsWorkingCopy);
  updateBossQueueUI(bossTargetsWorkingCopy);

  if (immediate) {
    return flushBossQueueSave();
  }

  setBossQueueSyncStatus("saving", "Сохранение...");
  return new Promise((resolve) => {
    bossQueueLimitDebounceTimer = setTimeout(async () => {
      bossQueueLimitDebounceTimer = null;
      await flushBossQueueSave();
      resolve();
    }, debounceMs);
  });
}

async function openBossMenu() {
  const modal = document.getElementById("modal-boss-menu");
  if (!modal) return;
  modal.style.display = "flex";

  if (!bossQueueSaveInFlight && !bossQueuePendingSave) {
    const currentTargets = (botConfig && botConfig.boss_targets) || [];
    bossTargetsWorkingCopy = normalizeBossTargetsWorkingCopy(currentTargets);
    bossQueueLastConfirmed = JSON.parse(JSON.stringify(bossTargetsWorkingCopy));
    setBossQueueSyncStatus("idle", "");
  }
  updateBossQueueUI(bossTargetsWorkingCopy);
  const listEl = document.getElementById("boss-menu-list");
  if (bossCatalog.length > 0) {
    renderBossMenuList();
    setBossQueueSyncStatus("saving", "Обновление...");
  } else if (listEl) {
    listEl.innerHTML = '<div style="color: var(--muted-foreground); text-align: center; padding: 24px; font-size: 12px;">Загрузка списка боссов...</div>';
  }

  try {
    const data = await apiFetch("/bosses/catalog");
    if (data.success) {
      bossCatalog = data.bosses || [];
      bossPlayerStats = data.playerStats || {};
      bossCatalogMap = new Map(bossCatalog.map(b => [String(b.id), b.name]));
      updateBossQueueUI(bossTargetsWorkingCopy);
      if (!_bossMenuDirty) setBossQueueSyncStatus("idle", "");
    }
  } catch (err) {
    console.warn("Error fetching boss catalog:", err);
  }

  renderBossMenuList();
}

function closeBossMenu() {
  if (bossQueueLimitDebounceTimer) {
    clearTimeout(bossQueueLimitDebounceTimer);
    bossQueueLimitDebounceTimer = null;
    flushBossQueueSave();
  } else if (_bossMenuDirty) {
    flushBossQueueSave();
  }
  const modal = document.getElementById("modal-boss-menu");
  if (modal) modal.style.display = "none";
}

function renderBossDropHtml(b, mode) {
  const modeData = (b.modes && b.modes[mode]) || {};
  const currencies = modeData.currencies || [];
  const items = modeData.items || [];

  if (currencies.length === 0 && items.length === 0) {
    return '<div style="font-size: 10px; color: var(--muted-foreground);">Нет данных о дропе для этого режима</div>';
  }

  const curIcons = {
    authority: `/static/assets/icons/authority.webp?v=${ASSET_VERSION}`,
    cigarettes: `/static/assets/icons/cigarettes.webp?v=${ASSET_VERSION}`,
    sugar: `/static/assets/icons/sugar.webp?v=${ASSET_VERSION}`,
    keys: "/static/assets/icons/keys.webp",
    rubles: `/static/assets/icons/rubles.webp?v=${ASSET_VERSION}`,
    sprats: `/static/assets/icons/sprats.webp?v=${ASSET_VERSION}`,
    stew: `/static/assets/icons/stew.webp?v=${ASSET_VERSION}`,
    toiletPaper: "/static/assets/icons/paper.webp",
    paper: "/static/assets/icons/paper.webp?v=2",
    soap: `/static/assets/icons/soap.webp?v=${ASSET_VERSION}`,
  };

  let currenciesHtml = "";
  if (currencies.length > 0) {
    currenciesHtml = `
      <div class="boss-drop-currencies">
        ${currencies.map(c => {
      const rawCur = String(c.currency || "").trim();
      const normCur = rawCur.toLowerCase();
      const iconPath = curIcons[rawCur] || curIcons[normCur] || resolveResourceMeta(rawCur, c.label || rawCur).src;
      const labelText = escapeHtml(c.label || resolveResourceMeta(rawCur, rawCur).label || rawCur);
      if (!iconPath) {
        return `
            <span class="loot-currency" title="${labelText}">
              ${labelText} +${formatNum(c.amount)}
            </span>
          `;
      }
      const icon = resolveAppAssetUrl(iconPath);
      return `
            <span class="loot-currency" title="${labelText}">
              <img src="${icon}" alt="${labelText}" onerror="this.style.display='none'">
              +${formatNum(c.amount)}
            </span>
          `;
    }).join("")}
      </div>
    `;
  }

  let itemsHtml = "";
  if (items.length > 0) {
    itemsHtml = `
      <div class="boss-drop-items">
        ${items.map((it, idx) => {
      const fallbackIcon = resolveAppAssetUrl(
        it.kind === "stashed_gear"
          ? "/static/assets/icons/stashed_gear.webp"
          : (it.kind === "stash"
            ? "/static/assets/icons/stash.webp"
            : (it.kind === "camera" ? "/static/assets/icons/room_reward.webp" : "/static/assets/icons/complect.webp"))
      );
      const isCam = it.kind === "camera" || it.kind === "room";
      const thumb = it.previewUrl ? proxyAssetUrl(it.previewUrl, { thumb: isCam }) : fallbackIcon;
      const isOwned = Boolean(it.owned);
      const isPreviewable = (typeof isWardrobePreviewableReward === "function")
        ? isWardrobePreviewableReward(it)
        : !["stashed_gear", "stash_gear", "stashgear", "stashgear_reward", "stash", "nycka", "hides"].includes(String(it.kind || it.type || "").toLowerCase());
      const mTotal = Number(it.modeTotalCount ?? it.totalCount ?? 0);
      const mOwned = Number(it.modeOwnedCount ?? it.ownedCount ?? 0);
      const sTotal = Number(it.setTotalCount ?? 0);
      const sOwned = Number(it.setOwnedCount ?? 0);
      const isSetOrPool = it.kind === "tattoo_set" || it.kind === "clothing_set" || it.kind === "tattoo_pool" || it.kind === "clothing" || it.kind === "tattoo";
      let countBadge = "";
      if (it.kind === "camera") {
        countBadge = `<span class="boss-loot-parts-badge">${isOwned ? "Получена" : "Шанс"}</span>`;
      } else if (mTotal > 0 && (mTotal > 1 || isSetOrPool)) {
        countBadge = `<span class="boss-loot-parts-badge">${mOwned}/${mTotal}</span>`;
      }
      const setTotalNote = (sTotal > mTotal && mTotal > 0)
        ? `<span class="boss-loot-set-total">Всего в комплекте: ${sOwned}/${sTotal}</span>`
        : "";
      const detailLines = Array.isArray(it.itemsDetail) && it.itemsDetail.length
        ? it.itemsDetail.map(d => `${d.name || "#" + d.id}: ${d.owned ? "Получено" : "Не получено"}`).join("\n")
        : (isPreviewable ? "Кликните для примерки в Примерочной" : (it.bonusText || it.name || ""));
      const checkBadge = isOwned ? '<span class="boss-loot-owned-badge"></span>' : '';
      return `
            <div class="boss-loot-item-chip ${isOwned ? 'owned' : ''} ${isPreviewable ? 'boss-loot-item-chip-clickable' : ''}" data-boss-id="${b.id}" ${isPreviewable ? `data-item-idx="${idx}"` : ''} title="${escapeHtml(detailLines)}">
              <img src="${thumb}" class="boss-loot-item-thumb" loading="lazy" decoding="async" onerror="this.onerror=null;this.src='${fallbackIcon}'">
              <div class="boss-loot-item-info">
                <span class="boss-loot-item-name">${escapeHtml(it.name || "")}</span>
                <span class="boss-loot-item-bonus">${escapeHtml(it.bonusText || '')}</span>
                ${setTotalNote}
              </div>
              ${checkBadge}
              ${countBadge}
            </div>
          `;
    }).join("")}
      </div>
    `;
  }

  const soloHintHtml = (mode === "odin" || modeData.isSolo)
    ? `<div class="boss-solo-hint"><img src="${resolveAppAssetUrl("/static/assets/icons/icon_Solo.png")}" class="game-icon-xs" alt=""> <span>Соло: без урона друзей и бригады</span></div>`
    : "";

  return `${soloHintHtml}${currenciesHtml}${itemsHtml}`;
}

function bindLootClickHandlers(cardEl, bossObj, modeKey) {
  const modeInfo = (bossObj.modes && bossObj.modes[modeKey]) || {};
  const items = modeInfo.items || [];
  cardEl.querySelectorAll(".boss-loot-item-chip-clickable[data-item-idx]").forEach(chip => {
    let prefetchTimer = null;
    chip.addEventListener("pointerenter", () => {
      prefetchTimer = setTimeout(() => {
        const idx = Number(chip.getAttribute("data-item-idx"));
        const itm = items[idx];
        if (itm && (typeof isWardrobePreviewableReward !== "function" || isWardrobePreviewableReward(itm))) {
          const urls = [
            itm.previewUrl,
            itm.imageUrl,
            ...(itm.previewParts || []).map(p => p.imageUrl),
          ].filter(Boolean);
          if (urls.length > 0) batchLoadAssets(urls);
        }
      }, 120);
    });
    chip.addEventListener("pointerleave", () => {
      if (prefetchTimer) clearTimeout(prefetchTimer);
    });

    chip.addEventListener("click", () => {
      const idx = Number(chip.getAttribute("data-item-idx"));
      const itm = items[idx];
      if (itm && (typeof isWardrobePreviewableReward !== "function" || isWardrobePreviewableReward(itm))) {
        openFittingRoom({ type: "loot", item: itm, boss: bossObj });
      }
    });
  });
}

function renderBossMenuList() {
  const container = document.getElementById("boss-menu-list");
  if (!container) return;

  const enabledQueue = getEnabledBossQueue(bossTargetsWorkingCopy);
  const queuePosMap = new Map(enabledQueue.map((t, idx) => [String(t.bossId), idx]));
  updateBossQueueUI(bossTargetsWorkingCopy);

  let filtered = bossCatalog.slice();
  if (currentBossCategoryFilter === "queued") {
    filtered = filtered.filter(b => queuePosMap.has(String(b.id)));
  } else if (currentBossCategoryFilter !== "all") {
    filtered = filtered.filter(b => String(b.categoryId) === String(currentBossCategoryFilter));
  }
  if (bossSearchQuery.trim()) {
    const q = bossSearchQuery.trim().toLowerCase();
    filtered = filtered.filter(b => (b.name || "").toLowerCase().includes(q));
  }

  // Strict sorting by sortOrder (0..57)
  filtered.sort((a, b) => (a.sortOrder !== undefined ? a.sortOrder : 999) - (b.sortOrder !== undefined ? b.sortOrder : 999));

  if (filtered.length === 0) {
    container.innerHTML = '<div style="color: var(--muted-foreground); text-align: center; padding: 24px; font-size: 12px;">Боссы не найдены</div>';
    return;
  }

  container.innerHTML = "";

  filtered.forEach(b => {
    const bIdStr = String(b.id);
    const targetIdx = bossTargetsWorkingCopy.findIndex(t => String(t.bossId) === bIdStr);
    const target = targetIdx !== -1 ? bossTargetsWorkingCopy[targetIdx] : null;
    const isEnabled = Boolean(target && target.enabled !== false);
    const queuePos = isEnabled && queuePosMap.has(bIdStr) ? queuePosMap.get(bIdStr) : -1;
    const isFirstInQueue = queuePos <= 0;
    const isLastInQueue = queuePos === -1 || queuePos >= enabledQueue.length - 1;

    const hasPacansky = Boolean(b.modes && b.modes.pacansky);
    const hasBlotnoy = Boolean(b.modes && b.modes.blotnoy);
    const hasAvtoritetny = Boolean(b.modes && b.modes.avtoritetny);
    const hasOdin = Boolean(b.modes && b.modes.odin);

    let currentMode = (target && target.mode) || "pacansky";
    if (currentMode === "blotnoy" && !hasBlotnoy) currentMode = "pacansky";
    if (currentMode === "avtoritetny" && !hasAvtoritetny) currentMode = "pacansky";
    if (currentMode === "odin" && !hasOdin) currentMode = "pacansky";

    const winLimit = (target && target.limit !== undefined) ? target.limit : 7;

    const dailyWinsMap = bossPlayerStats.dailyWins || {};
    const keysMap = bossPlayerStats.keys || {};
    const dailyWins = dailyWinsMap[bIdStr] || b.dailyWins || 0;
    const totalWins = b.totalWins || 0;
    const reqKeyBossId = b.requiredKeyBossId !== undefined ? b.requiredKeyBossId : null;
    const keyReq = b.requiredKeysCount !== undefined ? b.requiredKeysCount : (b.keyRequirement || 0);
    const keyBoss = b.requiredKeyBossName || b.keyBoss || "";
    const heldKeys = (reqKeyBossId !== null && reqKeyBossId !== undefined)
      ? (keysMap[String(reqKeyBossId)] !== undefined ? keysMap[String(reqKeyBossId)] : (b.availableKeys !== undefined && b.availableKeys !== null ? b.availableKeys : 0))
      : (b.availableKeys !== undefined && b.availableKeys !== null ? b.availableKeys : 0);

    const modeData = (b.modes && b.modes[currentMode]) || (b.modes && b.modes.pacansky) || {};
    const currentHp = Number(modeData.hp || b.baseHp || b.hp || 0);
    const currentHpText = currentHp > 0 ? formatNum(currentHp) : "-";

    const isLocked = Boolean(b.isLocked);
    const item = document.createElement("div");
    item.className = `boss-menu-item ${isEnabled ? 'in-queue' : ''} ${isLocked ? 'boss-locked' : ''}`;
    item.dataset.bossId = b.id;

    item.innerHTML = `
      <div style="display: flex; align-items: center; justify-content: space-between; gap: 8px;">
        <div style="display: flex; align-items: center; gap: 8px; min-width: 0; flex: 1;">
          <input type="checkbox" class="boss-queue-toggle" data-boss-id="${b.id}" ${isEnabled ? 'checked' : ''} ${isLocked ? 'disabled' : ''} style="width: 16px; height: 16px; cursor: pointer; accent-color: var(--primary);">
          <img src="${b.avatarUrl || '/static/assets/icons/boss.webp'}" class="game-icon-sm" alt="${b.name}" onerror="this.src='/static/assets/icons/boss.webp'">
          <div style="min-width: 0;">
            <div style="font-weight: 700; font-size: 13px; color: #fff; display: flex; align-items: center; gap: 6px; flex-wrap: wrap;">
              <span>${b.name}</span>
              <span style="font-size: 10px; padding: 1px 6px; border-radius: 4px; background: rgba(255,255,255,0.08); color: var(--muted-foreground);">${b.categoryName || 'Категория ' + b.categoryId}</span>
              ${isLocked ? `<span class="boss-locked-badge">${typeof renderUiIcon === 'function' ? renderUiIcon('lock', 14) : ''} Закрыт</span>` : ''}
              ${isLocked && b.progressText ? `<span class="boss-progress-pill">${b.progressText}</span>` : ''}
            </div>
            ${isLocked && b.unlockReason ? `<div class="boss-locked-reason"><span>${typeof renderUiIcon === 'function' ? renderUiIcon('alert', 14) : ''}</span> <span>${b.unlockReason}</span></div>` : ''}
            <div style="font-size: 11px; color: var(--muted-foreground); margin-top: 2px;">
              <span>HP: <b class="boss-hp-val" style="color: #f87171;">${currentHpText}</b></span>
              <span style="margin: 0 4px;">•</span>
              <span>Ключи: <b style="color: ${heldKeys >= keyReq || keyReq === 0 ? '#34d399' : '#fbbf24'};">${keyReq > 0 ? (heldKeys + '/' + keyReq + (keyBoss ? ' (от ' + keyBoss + ')' : '')) : `Бесплатно · ${dailyWins} / ${b.dailyLimit || 7} сегодня`}</b></span>
            </div>
          </div>
        </div>
        <div style="display: flex; gap: 4px; align-items: center;">
          ${queuePos !== -1 ? `<span class="boss-queue-pos-badge" title="Позиция в глобальной очереди (${queuePos + 1} из ${enabledQueue.length})">#${queuePos + 1}</span>` : ""}
          <button class="btn btn-secondary btn-sm boss-priority-btn btn-boss-up" data-boss-id="${b.id}" title="Повысить приоритет" aria-label="Повысить приоритет" ${!isEnabled || isLocked || isFirstInQueue ? 'disabled' : ''}>▲</button>
          <button class="btn btn-secondary btn-sm boss-priority-btn btn-boss-down" data-boss-id="${b.id}" title="Понизить приоритет" aria-label="Понизить приоритет" ${!isEnabled || isLocked || isLastInQueue ? 'disabled' : ''}>▼</button>
        </div>
      </div>

      <!-- Mode selection pills -->
      <div style="display: flex; gap: 4px; margin-top: 6px; flex-wrap: wrap;">
        <button class="boss-mode-pill ${currentMode === 'pacansky' ? 'active' : ''} ${!hasPacansky ? 'disabled' : ''}" data-boss-id="${b.id}" data-mode="pacansky" ${!hasPacansky ? 'disabled' : ''}>Пацанский</button>
        <button class="boss-mode-pill ${currentMode === 'blotnoy' ? 'active' : ''} ${!hasBlotnoy ? 'disabled' : ''}" data-boss-id="${b.id}" data-mode="blotnoy" ${!hasBlotnoy ? 'disabled' : ''}>Блатной</button>
        <button class="boss-mode-pill ${currentMode === 'avtoritetny' ? 'active' : ''} ${!hasAvtoritetny ? 'disabled' : ''}" data-boss-id="${b.id}" data-mode="avtoritetny" ${!hasAvtoritetny ? 'disabled' : ''}>Авторитетный</button>
        <button class="boss-mode-pill ${currentMode === 'odin' ? 'active' : ''} ${!hasOdin ? 'disabled' : ''}" data-boss-id="${b.id}" data-mode="odin" ${!hasOdin ? 'disabled' : ''} style="display: inline-flex; align-items: center; gap: 4px;">
          <img src="/static/assets/icons/icon_Solo.png?v=${ASSET_VERSION}" style="width: 14px; height: 14px; object-fit: contain;" alt="">
          <span>В одного</span>
        </button>
      </div>
      ${(() => {
        const cModes = b.combos || b.comboModes;
        if (!cModes || typeof cModes !== "object" || Object.keys(cModes).length === 0) return "";
        const savedCm = (target && (target.combo_mode || target.comboMode)) || "";
        return `
          <div style="display:flex;align-items:center;gap:6px;margin-top:6px;font-size:11px;">
            <span style="color:var(--muted-foreground);">Режим комбо:</span>
            <select class="boss-combo-mode-select btn btn-secondary btn-sm" data-boss-id="${b.id}" style="padding:2px 6px;font-size:11px;">
              <option value="" ${!savedCm ? "selected" : ""}>Без комбо</option>
              ${cModes.pacansky ? `<option value="pacansky" ${savedCm === "pacansky" ? "selected" : ""}>Пацанский</option>` : ""}
              ${cModes.blotnoy ? `<option value="blotnoy" ${savedCm === "blotnoy" ? "selected" : ""}>Блатной</option>` : ""}
              ${cModes.avtoritetny ? `<option value="avtoritetny" ${savedCm === "avtoritetny" ? "selected" : ""}>Авторитетный</option>` : ""}
            </select>
          </div>
        `;
      })()}

      <!-- Drop Block -->
      <div class="boss-drop-block" data-boss-id="${b.id}">
        ${renderBossDropHtml(b, currentMode)}
      </div>

      <!-- Bottom row: Win counters & limit input -->
      <div style="display: flex; justify-content: space-between; align-items: center; margin-top: 8px; padding-top: 6px; border-top: 1px solid rgba(255,255,255,0.05); gap: 8px; flex-wrap: wrap;">
        <div style="display: flex; gap: 6px; align-items: center;">
          <span class="badge" style="background: rgba(96, 165, 250, 0.15); color: #60a5fa; font-size: 11px; padding: 2px 6px;" title="Всего побед над боссом">Всего: <b>${totalWins}</b></span>
          <span class="badge" style="background: rgba(52, 211, 153, 0.15); color: #34d399; font-size: 11px; padding: 2px 6px;" title="Побед за сегодня / суточный лимит">За день: <b>${dailyWins}/${b.dailyLimit || 7}</b></span>
        </div>
        <div style="display: flex; align-items: center; gap: 6px; font-size: 11px; color: var(--muted-foreground); margin-left: auto;">
          <span>Лимит:</span>
          <input type="number" min="1" max="50" class="boss-limit-input btn btn-secondary btn-sm" data-boss-id="${b.id}" value="${winLimit}" style="width: 50px; text-align: center; padding: 2px 4px; font-size: 11px;">
        </div>
      </div>
    `;

    bindLootClickHandlers(item, b, currentMode);

    const chk = item.querySelector(".boss-queue-toggle");
    chk.addEventListener("change", () => {
      const checked = chk.checked;
      const idx = bossTargetsWorkingCopy.findIndex(t => String(t.bossId) === bIdStr);
      if (checked) {
        if (idx !== -1) {
          bossTargetsWorkingCopy[idx].enabled = true;
        } else {
          bossTargetsWorkingCopy.push({
            bossId: b.id,
            name: b.name,
            mode: currentMode,
            limit: winLimit,
            enabled: true,
          });
        }
        bossQueueLastMovedId = b.id;
      } else {
        if (idx !== -1) {
          bossTargetsWorkingCopy.splice(idx, 1);
        }
        if (String(bossQueueLastMovedId) === bIdStr) bossQueueLastMovedId = null;
      }
      _bossMenuDirty = true;
      syncBossMenuCardsInPlace();
      scheduleBossQueueSave({ immediate: false, debounceMs: 400 });
    });

    item.querySelectorAll(".boss-mode-pill").forEach(pBtn => {
      pBtn.addEventListener("click", () => {
        if (pBtn.classList.contains("disabled")) return;
        const newMode = pBtn.getAttribute("data-mode");
        item.querySelectorAll(".boss-mode-pill").forEach(m => m.classList.remove("active"));
        pBtn.classList.add("active");

        const newModeHp = Number((b.modes && b.modes[newMode] && b.modes[newMode].hp) || b.baseHp || b.hp || 0);
        const hpEl = item.querySelector(".boss-hp-val");
        if (hpEl) hpEl.textContent = newModeHp > 0 ? formatNum(newModeHp) : "-";

        const dropEl = item.querySelector(".boss-drop-block");
        if (dropEl) {
          dropEl.innerHTML = renderBossDropHtml(b, newMode);
          bindLootClickHandlers(item, b, newMode);
        }

        const idx = bossTargetsWorkingCopy.findIndex(t => String(t.bossId) === bIdStr);
        if (idx !== -1) {
          bossTargetsWorkingCopy[idx].mode = newMode;
          scheduleBossQueueSave({ immediate: true });
        } else if (chk.checked) {
          bossTargetsWorkingCopy.push({
            bossId: b.id,
            name: b.name,
            mode: newMode,
            limit: winLimit,
            enabled: true,
          });
          scheduleBossQueueSave({ immediate: true });
        }
      });
    });

    const comboSelect = item.querySelector(".boss-combo-mode-select");
    if (comboSelect) {
      comboSelect.addEventListener("change", () => {
        const cmVal = comboSelect.value || null;
        const idx = bossTargetsWorkingCopy.findIndex(t => String(t.bossId) === bIdStr);
        if (idx !== -1) {
          bossTargetsWorkingCopy[idx].combo_mode = cmVal;
          scheduleBossQueueSave({ immediate: true });
        } else if (chk.checked) {
          bossTargetsWorkingCopy.push({
            bossId: b.id,
            name: b.name,
            mode: currentMode,
            combo_mode: cmVal,
            limit: winLimit,
            enabled: true,
          });
          scheduleBossQueueSave({ immediate: true });
        }
      });
    }

    const limitInput = item.querySelector(".boss-limit-input");
    if (limitInput) {
      limitInput.addEventListener("input", () => {
        const parsed = parseInt(limitInput.value, 10);
        if (!Number.isFinite(parsed) || parsed < 1) return;
        const val = Math.max(1, Math.min(50, parsed));
        const idx = bossTargetsWorkingCopy.findIndex(t => String(t.bossId) === bIdStr);
        if (idx !== -1) {
          bossTargetsWorkingCopy[idx].limit = val;
          scheduleBossQueueSave({ immediate: false, debounceMs: 280 });
        }
      });
      limitInput.addEventListener("change", () => {
        const val = Math.max(1, Math.min(50, parseInt(limitInput.value, 10) || 7));
        limitInput.value = val;
        const idx = bossTargetsWorkingCopy.findIndex(t => String(t.bossId) === bIdStr);
        if (idx !== -1) {
          bossTargetsWorkingCopy[idx].limit = val;
          scheduleBossQueueSave({ immediate: true });
        }
      });
    }

    const btnUp = item.querySelector(".btn-boss-up");
    const btnDown = item.querySelector(".btn-boss-down");
    if (btnUp) {
      btnUp.addEventListener("click", () => {
        const queue = normalizeBossTargetsWorkingCopy(bossTargetsWorkingCopy);
        const idx = queue.findIndex(t => String(t.bossId) === bIdStr);
        if (idx > 0) {
          const temp = queue[idx];
          queue[idx] = queue[idx - 1];
          queue[idx - 1] = temp;
          bossTargetsWorkingCopy = queue;
          bossQueueLastMovedId = b.id;
          renderBossMenuList();
          scheduleBossQueueSave({ immediate: true });
        }
      });
    }
    if (btnDown) {
      btnDown.addEventListener("click", () => {
        const queue = normalizeBossTargetsWorkingCopy(bossTargetsWorkingCopy);
        const idx = queue.findIndex(t => String(t.bossId) === bIdStr);
        if (idx !== -1 && idx < queue.length - 1) {
          const temp = queue[idx];
          queue[idx] = queue[idx + 1];
          queue[idx + 1] = temp;
          bossTargetsWorkingCopy = queue;
          bossQueueLastMovedId = b.id;
          renderBossMenuList();
          scheduleBossQueueSave({ immediate: true });
        }
      });
    }

    container.appendChild(item);
  });
}

// Modal open/close and buttons setup
document.getElementById("btn-open-boss-menu")?.addEventListener("click", openBossMenu);
document.getElementById("btn-close-boss-menu")?.addEventListener("click", closeBossMenu);
document.getElementById("modal-boss-menu")?.addEventListener("click", (e) => {
  if (e.target.id === "modal-boss-menu") closeBossMenu();
});

document.getElementById("btn-clear-boss-queue")?.addEventListener("click", () => {
  bossTargetsWorkingCopy = [];
  bossQueueLastMovedId = null;
  renderBossMenuList();
  scheduleBossQueueSave({ immediate: true });
});

document.getElementById("btn-save-boss-queue")?.addEventListener("click", async () => {
  if (bossQueueLimitDebounceTimer) {
    clearTimeout(bossQueueLimitDebounceTimer);
    bossQueueLimitDebounceTimer = null;
    await flushBossQueueSave();
  } else if (bossQueueSaveInFlight || bossQueuePendingSave) {
    await bossQueueActiveSavePromise;
  }
  closeBossMenu();
});

document.getElementById("btn-toggle-strategy-expand")?.addEventListener("click", () => {
  const panel = document.getElementById("boss-modal-strategy-panel");
  const btn = document.getElementById("btn-toggle-strategy-expand");
  if (!panel) return;
  const expanded = panel.classList.toggle("is-expanded");
  if (btn) btn.textContent = expanded ? "Свернуть" : "Развернуть";
});

document.querySelectorAll("#boss-category-tabs .filter-pill").forEach(pill => {
  pill.addEventListener("click", () => {
    document.querySelectorAll("#boss-category-tabs .filter-pill").forEach(p => p.classList.remove("active"));
    pill.classList.add("active");
    currentBossCategoryFilter = pill.getAttribute("data-bcat") || "all";
    renderBossMenuList();
  });
});

document.getElementById("boss-menu-search")?.addEventListener("input", (e) => {
  bossSearchQuery = e.target.value || "";
  renderBossMenuList();
});

// ============================================================================
// SINGLE BOSS ATTACK (Атака босса: одиночный бой + режим «В одного»)
// ============================================================================
let selectedSingleBossId = null;
let selectedSingleBossMode = "pacansky";
let selectedSingleBossComboMode = null;
let singleBossSearchQuery = "";
let singleBossCategoryFilter = "all";

async function openSingleBossAttackModal() {
  const modal = document.getElementById("modal-single-boss-attack");
  if (!modal) return;
  modal.style.display = "flex";

  const sListEl = document.getElementById("single-boss-attack-list");
  if (bossCatalog.length > 0) {
    renderSingleBossAttackList();
  } else if (sListEl) {
    sListEl.innerHTML = '<div style="color: var(--muted-foreground); text-align: center; padding: 24px; font-size: 12px;">Загрузка списка боссов...</div>';
  }

  try {
    const data = await apiFetch("/bosses/catalog");
    if (data.success) {
      bossCatalog = data.bosses || [];
      bossPlayerStats = data.playerStats || {};
      bossCatalogMap = new Map(bossCatalog.map(b => [String(b.id), b.name]));
    }
  } catch (err) {
    console.warn("Error fetching boss catalog:", err);
  }

  // Pre-select first available boss if none selected
  if (!selectedSingleBossId && bossCatalog.length > 0) {
    const firstOpen = bossCatalog.find(b => !b.isLocked) || bossCatalog[0];
    selectedSingleBossId = firstOpen.id;
    selectedSingleBossMode = "pacansky";
  }

  renderSingleBossAttackList();
}

function closeSingleBossAttackModal() {
  const modal = document.getElementById("modal-single-boss-attack");
  if (modal) modal.style.display = "none";
}

function renderSingleBossAttackList() {
  const container = document.getElementById("single-boss-list");
  if (!container) return;

  const badgeEl = document.getElementById("single-boss-selected-badge");
  const execBtn = document.getElementById("btn-execute-single-boss-attack");

  let filtered = bossCatalog.slice();
  if (singleBossCategoryFilter !== "all") {
    filtered = filtered.filter(b => String(b.categoryId) === String(singleBossCategoryFilter));
  }
  if (singleBossSearchQuery.trim()) {
    const q = singleBossSearchQuery.trim().toLowerCase();
    filtered = filtered.filter(b => (b.name || "").toLowerCase().includes(q));
  }

  filtered.sort((a, b) => (a.sortOrder !== undefined ? a.sortOrder : 999) - (b.sortOrder !== undefined ? b.sortOrder : 999));

  if (filtered.length === 0) {
    container.innerHTML = '<div style="color: var(--muted-foreground); text-align: center; padding: 24px; font-size: 12px;">Боссы не найдены</div>';
    if (execBtn) execBtn.disabled = true;
    return;
  }

  container.innerHTML = "";

  const selectedBoss = bossCatalog.find(b => String(b.id) === String(selectedSingleBossId));
  if (badgeEl) {
    if (selectedBoss) {
      badgeEl.textContent = `Выбран: ${selectedBoss.name}`;
      badgeEl.style.background = selectedBoss.isLocked ? "rgba(239, 68, 68, 0.3)" : "var(--primary)";
      badgeEl.style.color = selectedBoss.isLocked ? "#f87171" : "#000";
    } else {
      badgeEl.textContent = "Выберите босса";
      badgeEl.style.background = "var(--secondary)";
      badgeEl.style.color = "#fff";
    }
  }

  if (execBtn) {
    execBtn.disabled = !selectedBoss || Boolean(selectedBoss.isLocked);
  }

  filtered.forEach(b => {
    const bIdStr = String(b.id);
    const isSelected = String(selectedSingleBossId) === bIdStr;
    const isLocked = Boolean(b.isLocked);

    const hasPacansky = Boolean(b.modes && b.modes.pacansky);
    const hasBlotnoy = Boolean(b.modes && b.modes.blotnoy);
    const hasAvtoritetny = Boolean(b.modes && b.modes.avtoritetny);
    const hasOdin = Boolean(b.modes && b.modes.odin);

    let currentMode = isSelected ? selectedSingleBossMode : "pacansky";
    if (currentMode === "blotnoy" && !hasBlotnoy) currentMode = "pacansky";
    if (currentMode === "avtoritetny" && !hasAvtoritetny) currentMode = "pacansky";
    if (currentMode === "odin" && !hasOdin) currentMode = "pacansky";

    const modeData = (b.modes && b.modes[currentMode]) || (b.modes && b.modes.pacansky) || {};
    const currentHp = Number(modeData.hp || b.baseHp || b.hp || 0);
    const currentHpText = currentHp > 0 ? formatNum(currentHp) : "-";

    const dailyWinsMap = bossPlayerStats.dailyWins || {};
    const keysMap = bossPlayerStats.keys || {};
    const dailyWins = dailyWinsMap[bIdStr] || b.dailyWins || 0;
    const totalWins = b.totalWins || 0;
    const reqKeyBossId = b.requiredKeyBossId;
    const keyReq = b.requiredKeysCount || 0;
    const keyBoss = b.requiredKeyBossName || "";
    const heldKeys = (reqKeyBossId !== null && reqKeyBossId !== undefined) ? (keysMap[String(reqKeyBossId)] || 0) : 0;

    const item = document.createElement("div");
    item.className = `boss-menu-item ${isSelected ? 'in-queue' : ''} ${isLocked ? 'boss-locked' : ''}`;
    item.dataset.bossId = b.id;

    const dropHtml = renderBossDropHtml(b, currentMode);

    item.innerHTML = `
      <div style="display: flex; align-items: center; justify-content: space-between; gap: 8px;">
        <div style="display: flex; align-items: center; gap: 8px; min-width: 0; flex: 1;">
          <input type="radio" name="single_boss_select" class="single-boss-radio" data-boss-id="${b.id}" ${isSelected ? 'checked' : ''} ${isLocked ? 'disabled' : ''} style="width: 18px; height: 18px; cursor: pointer; accent-color: var(--primary);">
          <img src="${b.avatarUrl || '/static/assets/icons/boss.webp'}" class="game-icon-sm" alt="${b.name}" onerror="this.src='/static/assets/icons/boss.webp'">
          <div style="min-width: 0;">
            <div style="font-weight: 700; font-size: 13px; color: #fff; display: flex; align-items: center; gap: 6px; flex-wrap: wrap;">
              <span>${b.name}</span>
              <span style="font-size: 10px; padding: 1px 6px; border-radius: 4px; background: rgba(255,255,255,0.08); color: var(--muted-foreground);">${b.categoryName || 'Категория ' + b.categoryId}</span>
              ${isLocked ? `<span class="boss-locked-badge">${typeof renderUiIcon === 'function' ? renderUiIcon('lock', 14) : ''} Закрыт</span>` : ''}
              ${isLocked && b.progressText ? `<span class="boss-progress-pill">${b.progressText}</span>` : ''}
            </div>
            <div style="font-size: 11px; color: var(--muted-foreground); margin-top: 2px;">
              <span>Побед: <b style="color: #60a5fa;">${dailyWins}/${b.dailyLimit || 7}</b> сег.</span>
              <span style="margin: 0 4px;">•</span>
              <span>Всего: <b style="color: #34d399;">${totalWins}</b></span>
            </div>
          </div>
        </div>
        <div style="text-align: right;">
          <div style="font-size: 13px; font-weight: 700; color: #f87171;"class="boss-hp-display"> ${currentHpText}</div>
          <div style="font-size: 10px; color: var(--muted-foreground);" class="boss-keys-info">
            ${keyReq > 0 ? `Ключи: <b style="color: ${heldKeys >= keyReq ? '#34d399' : '#f87171'};">${heldKeys}/${keyReq}</b>` : `<span style="color: #34d399;">Бесплатно · ${dailyWins} / ${b.dailyLimit || 7} сегодня</span>`}
          </div>
        </div>
      </div>

      ${isLocked && b.unlockReason ? `
        <div class="boss-locked-reason">
          <span></span> <span>${b.unlockReason}</span>
        </div>
      ` : ''}

      <!-- Mode Selector (включая В одного) -->
      <div style="display: flex; gap: 4px; margin-top: 8px; flex-wrap: wrap;" class="single-mode-selector">
        <button class="boss-mode-pill ${currentMode === 'pacansky' ? 'active' : ''} ${!hasPacansky || isLocked ? 'disabled' : ''}" data-boss-id="${b.id}" data-mode="pacansky" ${!hasPacansky || isLocked ? 'disabled' : ''}>Пацанский</button>
        <button class="boss-mode-pill ${currentMode === 'blotnoy' ? 'active' : ''} ${!hasBlotnoy || isLocked ? 'disabled' : ''}" data-boss-id="${b.id}" data-mode="blotnoy" ${!hasBlotnoy || isLocked ? 'disabled' : ''}>Блатной</button>
        <button class="boss-mode-pill ${currentMode === 'avtoritetny' ? 'active' : ''} ${!hasAvtoritetny || isLocked ? 'disabled' : ''}" data-boss-id="${b.id}" data-mode="avtoritetny" ${!hasAvtoritetny || isLocked ? 'disabled' : ''}>Авторитетный</button>
        <button class="boss-mode-pill ${currentMode === 'odin' ? 'active' : ''} ${!hasOdin || isLocked ? 'disabled' : ''}" data-boss-id="${b.id}" data-mode="odin" ${!hasOdin || isLocked ? 'disabled' : ''} style="display: inline-flex; align-items: center; gap: 4px;">
          <img src="/static/assets/icons/icon_Solo.png" style="width: 14px; height: 14px; object-fit: contain;">
          <span>В одного</span>
        </button>
      </div>
      ${(() => {
        const cModes = b.combos || b.comboModes;
        if (!cModes || typeof cModes !== "object" || Object.keys(cModes).length === 0) return "";
        const activeCm = isSelected ? (selectedSingleBossComboMode || "") : "";
        const cmReward = activeCm && cModes[activeCm] ? cModes[activeCm] : null;
        const cmDesc = cmReward
          ? `Награда комбо: +${cmReward.authority || 0} авт.${(cmReward.currencyChoice || []).map(c => `, +${c.amount} ${c.type}`).join("")}${cmReward.stash ? `, шмот x${cmReward.stash.count}` : ""}`
          : "";
        return `
          <div class="single-combo-mode-selector" style="display:flex;gap:4px;margin-top:6px;flex-wrap:wrap;align-items:center;">
            <span style="font-size:11px;color:var(--muted-foreground);margin-right:4px;">Комбо:</span>
            <button type="button" class="boss-combo-pill boss-mode-pill ${!activeCm ? 'active' : ''}" data-cmode="">Без комбо</button>
            ${cModes.pacansky ? `<button type="button" class="boss-combo-pill boss-mode-pill ${activeCm === 'pacansky' ? 'active' : ''}" data-cmode="pacansky">Пацанский</button>` : ""}
            ${cModes.blotnoy ? `<button type="button" class="boss-combo-pill boss-mode-pill ${activeCm === 'blotnoy' ? 'active' : ''}" data-cmode="blotnoy">Блатной</button>` : ""}
            ${cModes.avtoritetny ? `<button type="button" class="boss-combo-pill boss-mode-pill ${activeCm === 'avtoritetny' ? 'active' : ''}" data-cmode="avtoritetny">Авторитетный</button>` : ""}
          </div>
          ${cmDesc ? `<div style="font-size:11px;color:#fbbf24;margin-top:4px;">${escapeHtml(cmDesc)}</div>` : ""}
        `;
      })()}

      <!-- Loot Drop Section -->
      <div class="boss-drop-section" style="margin-top: 8px; border-top: 1px solid rgba(255,255,255,0.05); padding-top: 6px;">
        ${dropHtml}
      </div>
    `;

    // Radio change
    item.querySelector(".single-boss-radio")?.addEventListener("change", (e) => {
      if (e.target.checked && !isLocked) {
        selectedSingleBossId = b.id;
        selectedSingleBossMode = currentMode;
        renderSingleBossAttackList();
      }
    });

    item.addEventListener("click", (e) => {
      if (e.target.closest("button") || e.target.closest(".boss-loot-item-chip") || e.target.closest("input")) return;
      if (!isLocked) {
        selectedSingleBossId = b.id;
        selectedSingleBossMode = currentMode;
        renderSingleBossAttackList();
      }
    });

    // Mode buttons
    item.querySelectorAll(".single-mode-selector .boss-mode-pill").forEach(mBtn => {
      mBtn.addEventListener("click", (e) => {
        e.stopPropagation();
        if (isLocked) return;
        const m = mBtn.dataset.mode;
        selectedSingleBossId = b.id;
        selectedSingleBossMode = m;
        renderSingleBossAttackList();
      });
    });

    item.querySelectorAll(".single-combo-mode-selector .boss-combo-pill").forEach(cBtn => {
      cBtn.addEventListener("click", (e) => {
        e.stopPropagation();
        if (isLocked) return;
        const cm = cBtn.getAttribute("data-cmode") || null;
        selectedSingleBossId = b.id;
        selectedSingleBossComboMode = cm;
        renderSingleBossAttackList();
      });
    });

    bindLootClickHandlers(item, b, currentMode);
    container.appendChild(item);
  });
}

// Single Boss Attack Modal Event Listeners
document.getElementById("btn-open-single-boss-attack")?.addEventListener("click", openSingleBossAttackModal);
document.getElementById("btn-close-single-boss-attack")?.addEventListener("click", closeSingleBossAttackModal);
document.getElementById("btn-cancel-single-boss-attack")?.addEventListener("click", closeSingleBossAttackModal);
document.getElementById("modal-single-boss-attack")?.addEventListener("click", (e) => {
  if (e.target.id === "modal-single-boss-attack") closeSingleBossAttackModal();
});

let singleBossStartInFlight = false;
document.getElementById("btn-execute-single-boss-attack")?.addEventListener("click", async () => {
  if (!selectedSingleBossId || singleBossStartInFlight) return;
  const btn = document.getElementById("btn-execute-single-boss-attack");
  const prevText = btn ? btn.textContent : "";
  singleBossStartInFlight = true;
  if (btn) {
    btn.disabled = true;
    btn.textContent = "Запуск...";
  }
  try {
    const res = await apiFetch("/actions/boss/start", {
      method: "POST",
      body: JSON.stringify({
        bossId: selectedSingleBossId,
        mode: selectedSingleBossMode,
        comboMode: selectedSingleBossComboMode || null,
      }),
    });
    if (res.success) {
      showToast("Бой с боссом успешно запущен!", "success");
      closeSingleBossAttackModal();
      loadBoss(true);
      refreshState();
    } else {
      const msg = res.message || "Не удалось запустить бой";
      showToast(msg, res.code === "session_already_active" || res.code === "start_in_progress" ? "info" : "error");
      if (res.code === "session_already_active") {
        closeSingleBossAttackModal();
        loadBoss(true);
        refreshState();
      }
    }
  } catch (err) {
    showToast(`Ошибка запуска боя: ${err.message}`, "error");
  } finally {
    singleBossStartInFlight = false;
    if (btn) {
      btn.disabled = false;
      btn.textContent = prevText || "Начать бой";
    }
  }
});

document.querySelectorAll("#single-boss-category-tabs .filter-pill").forEach(pill => {
  pill.addEventListener("click", () => {
    document.querySelectorAll("#single-boss-category-tabs .filter-pill").forEach(p => p.classList.remove("active"));
    pill.classList.add("active");
    singleBossCategoryFilter = pill.getAttribute("data-sbcat") || "all";
    renderSingleBossAttackList();
  });
});

document.getElementById("single-boss-search")?.addEventListener("input", (e) => {
  singleBossSearchQuery = e.target.value || "";
  renderSingleBossAttackList();
});


// ============================================================================
// SECTION: ПРЕСЕТЫ БОССОВ С РАСПИСАНИЕМ МСК (UTC+3)
// ============================================================================
let bossPresets = [];
let editingPresetId = null;
let presetWorkingSteps = [];

async function loadBossPresets() {
  const container = document.getElementById("boss-presets-list");
  try {
    const res = await apiFetch("/boss/presets");
    if (!res || !res.success) {
      if (container) {
        container.innerHTML = '<div class="empty-state" style="padding:10px;font-size:12px;">Не удалось загрузить пресеты <button type="button" class="btn btn-secondary btn-sm" onclick="loadBossPresets()" style="margin-left:8px;">Повторить</button></div>';
      }
      return;
    }
    bossPresets = Array.isArray(res.presets) ? res.presets : [];
    renderBossPresets();
  } catch (err) {
    console.warn("loadBossPresets error:", err);
    if (container) {
      container.innerHTML = '<div class="empty-state" style="padding:10px;font-size:12px;">Ошибка загрузки пресетов <button type="button" class="btn btn-secondary btn-sm" onclick="loadBossPresets()" style="margin-left:8px;">Повторить</button></div>';
    }
  }
}

function renderBossPresets() {
  const container = document.getElementById("boss-presets-list");
  if (!container) return;

  const modeLabels = {
    pacansky: "Пацанский",
    blotnoy: "Блатной",
    avtoritetny: "Авторитетный",
    vorovskoy: "Воровской",
    odin: "В одного",
    brigade: "Бригадный"
  };

  const buildInnerHtml = preset => {
    const items = Array.isArray(preset.items) ? preset.items : [];
    const isRunning = Boolean(preset.is_running);
    const curIdx = Number(preset.current_step_index || 0);
    const totalSteps = Number(preset.totalSteps || preset.total_steps) || items.reduce((acc, s) => acc + Math.max(1, Number(s.count) || 1), 0) || items.length;
    let runningOffset = 0;
    const stepsChipsHtml = items.map((step, idx) => {
      const bId = step.bossId !== undefined ? step.bossId : step.boss_id;
      const bName = bossCatalogMap?.get(String(bId)) || (bossCatalog || []).find(b => String(b.id) === String(bId))?.name || step.bossName || `Босс #${bId}`;
      const mLabel = modeLabels[step.mode] || step.mode || "Пацанский";
      const count = Math.max(1, Number(step.count) || 1);
      const stepStart = runningOffset;
      const stepEnd = stepStart + count;
      runningOffset = stepEnd;
      const isCurrentStep = isRunning && curIdx >= stepStart && curIdx < stepEnd;
      return `<span class="preset-step-chip ${isCurrentStep ? 'active' : ''}">${idx + 1}. ${bName} (${mLabel}) × ${count}</span>`;
    }).join("");

    const displayStep = Math.min(totalSteps, curIdx + 1);
    return `
      <div style="display: flex; justify-content: space-between; align-items: center; gap: 8px; flex-wrap: wrap;">
        <div style="display: flex; align-items: center; gap: 8px; flex-wrap: wrap;">
          <span style="font-weight: 700; font-size: 13px; color: #fff;">${preset.name || 'Без названия'}</span>
          <span class="preset-time-badge"> ${preset.schedule_time_msk || '09:00'} МСК</span>
          ${preset.daily_enabled ? `<span class="badge" style="background: rgba(52, 211, 153, 0.15); color: #34d399; font-size: 10px;">Ежедневно</span>` : '<span class="badge" style="background: rgba(255, 255, 255, 0.08); color: var(--muted-foreground); font-size: 10px;">По вызову</span>'}
          ${isRunning ? `<span class="badge" style="background: rgba(239, 68, 68, 0.2); color: #f87171; font-size: 10px; font-weight: 700;">${gameIcon("boss", "Босс", "boss-battle-icon")} В процессе (${displayStep}/${totalSteps})</span>` : ''}
          ${preset.last_status ? `<span style="font-size: 10px; color: var(--muted-foreground); max-width: 220px; overflow: hidden; text-overflow: ellipsis; white-space: nowrap;" title="${preset.last_status}">${preset.last_status}</span>` : ''}
        </div>
        <div style="display: flex; gap: 6px; align-items: center;">
          ${isRunning ? `
            <button class="btn btn-danger btn-sm btn-stop-preset" data-preset-id="${preset.id}" style="padding: 4px 8px; font-size: 11px;">${renderUiSvgIcon("square", { size: 12 })} Стоп</button>
          ` : `
            <button class="btn btn-primary btn-sm btn-run-preset" data-preset-id="${preset.id}" style="padding: 4px 8px; font-size: 11px;">${renderUiSvgIcon("play", { size: 12 })} Запустить</button>
          `}
          <button class="btn btn-secondary btn-sm btn-icon btn-edit-preset" data-preset-id="${preset.id}" title="Редактировать" aria-label="Редактировать" style="padding: 4px 8px; font-size: 11px;">${renderUiSvgIcon("edit", { size: 13 })}</button>
          <button class="btn btn-secondary btn-sm btn-icon btn-danger-icon btn-delete-preset" data-preset-id="${preset.id}" title="Удалить" aria-label="Удалить" style="padding: 4px 8px; font-size: 11px; color: #f87171;">${renderUiSvgIcon("trash", { size: 13 })}</button>
        </div>
      </div>
      <div style="display: flex; gap: 4px; flex-wrap: wrap; margin-top: 8px;">
        ${stepsChipsHtml || '<span style="font-size: 11px; color: var(--muted-foreground);">Нет шагов</span>'}
      </div>
    `;
  };

  const bindPresetCard = (card, preset) => {
    card.className = `preset-card ${preset.is_running ? 'preset-running' : ''}`;
    card.dataset.presetId = String(preset.id);
    card.innerHTML = buildInnerHtml(preset);
    card.querySelector(".btn-run-preset")?.addEventListener("click", () => runPreset(preset.id));
    card.querySelector(".btn-stop-preset")?.addEventListener("click", () => stopPreset(preset.id));
    card.querySelector(".btn-edit-preset")?.addEventListener("click", () => openPresetModal(preset));
    card.querySelector(".btn-delete-preset")?.addEventListener("click", () => deletePreset(preset.id));
  };

  reconcileKeyedList(
    container,
    bossPresets || [],
    p => p.id,
    p => `${p.id}|${p.name}|${p.schedule_time_msk}|${Boolean(p.daily_enabled)}|${Boolean(p.is_running)}|${p.current_step_index}|${p.last_status}|${JSON.stringify(p.items || [])}`,
    preset => {
      const card = document.createElement("div");
      bindPresetCard(card, preset);
      return card;
    },
    (card, preset) => bindPresetCard(card, preset),
    `<div style="font-size: 11px; color: var(--muted-foreground); text-align: center; padding: 14px; background: rgba(0,0,0,0.1); border-radius: 6px; border: 1px dashed var(--border);">
      Нет созданных пресетов. Нажмите «+ Создать пресет», чтобы настроить цепочку атак боссов с ежедневным расписанием.
    </div>`
  );
}

function openPresetModal(preset = null) {
  const modal = document.getElementById("modal-boss-preset");
  if (!modal) return;
  modal.style.display = "flex";

  const titleEl = document.getElementById("preset-modal-title");
  const nameInput = document.getElementById("preset-input-name");
  const timeInput = document.getElementById("preset-input-time");
  const dailyInput = document.getElementById("preset-input-daily");

  if (preset) {
    editingPresetId = preset.id;
    if (titleEl) titleEl.textContent = "Редактирование пресета";
    if (nameInput) nameInput.value = preset.name || "";
    if (timeInput) timeInput.value = preset.schedule_time_msk || "09:00";
    if (dailyInput) dailyInput.checked = Boolean(preset.daily_enabled);
    presetWorkingSteps = (preset.items || []).map(s => ({
      boss_id: s.bossId !== undefined ? s.bossId : s.boss_id,
      mode: s.mode || "pacansky",
      count: s.count || 1
    }));
  } else {
    editingPresetId = null;
    if (titleEl) titleEl.innerHTML = `${typeof renderUiIcon === 'function' ? renderUiIcon("clipboard", 14) : ''} Новый пресет боссов`;
    if (nameInput) nameInput.value = "";
    if (timeInput) timeInput.value = "09:00";
    if (dailyInput) dailyInput.checked = true;
    const defaultBossId = bossCatalog && bossCatalog.length > 0 ? bossCatalog[0].id : 1;
    presetWorkingSteps = [{ boss_id: defaultBossId, mode: "pacansky", count: 1 }];
  }

  renderPresetModalSteps();
}

function closePresetModal() {
  const modal = document.getElementById("modal-boss-preset");
  if (modal) modal.style.display = "none";
  editingPresetId = null;
  presetWorkingSteps = [];
}

function renderPresetModalSteps() {
  const container = document.getElementById("preset-steps-container");
  if (!container) return;

  if (!presetWorkingSteps || presetWorkingSteps.length === 0) {
    container.innerHTML = `<div style="color: var(--muted-foreground); text-align: center; padding: 10px; font-size: 11px;">Шагов пока нет. Нажмите «+ Добавить шаг».</div>`;
    return;
  }

  container.innerHTML = "";

  const bossesList = Array.isArray(bossCatalog) && bossCatalog.length > 0 ? bossCatalog : [{ id: 1, name: "Кирпич" }];

  presetWorkingSteps.forEach((step, idx) => {
    const row = document.createElement("div");
    row.style.cssText = "display: flex; gap: 6px; align-items: center; background: rgba(255,255,255,0.03); padding: 6px 8px; border-radius: 6px; border: 1px solid rgba(255,255,255,0.06);";

    // Boss options
    const bossOpts = bossesList.map(b => {
      const isSel = String(b.id) === String(step.boss_id);
      const lockMark = b.isLocked ? " " : "";
      return `<option value="${b.id}" ${isSel ? 'selected' : ''}>${b.name}${lockMark}</option>`;
    }).join("");

    row.innerHTML = `
      <span style="font-size: 11px; font-weight: 700; color: var(--muted-foreground); width: 18px;">${idx + 1}.</span>
      <select class="btn btn-secondary btn-sm preset-step-boss-select" style="flex: 1; min-width: 110px; text-align: left; padding: 4px 6px; font-size: 11px;">
        ${bossOpts}
      </select>
      <select class="btn btn-secondary btn-sm preset-step-mode-select" style="width: 100px; padding: 4px 6px; font-size: 11px;">
        <option value="pacansky" ${step.mode === 'pacansky' ? 'selected' : ''}>Пацанский</option>
        <option value="blotnoy" ${step.mode === 'blotnoy' ? 'selected' : ''}>Блатной</option>
        <option value="avtoritetny" ${step.mode === 'avtoritetny' ? 'selected' : ''}>Авторитетный</option>
        <option value="odin" ${step.mode === 'odin' ? 'selected' : ''}>В одного</option>
      </select>
      <input type="number" min="1" max="100" class="btn btn-secondary btn-sm preset-step-count-input" value="${step.count || 1}" title="Количество боев" style="width: 48px; text-align: center; padding: 4px; font-size: 11px;">
      <button class="btn btn-secondary btn-sm preset-step-up" title="Вверх" ${idx === 0 ? 'disabled' : ''} style="padding: 2px 6px; font-size: 10px;">▲</button>
      <button class="btn btn-secondary btn-sm preset-step-down" title="Вниз" ${idx === presetWorkingSteps.length - 1 ? 'disabled' : ''} style="padding: 2px 6px; font-size: 10px;">▼</button>
      <button class="btn btn-secondary btn-sm btn-icon btn-danger-icon preset-step-del" title="Удалить шаг" aria-label="Удалить шаг" style="padding: 2px 6px; font-size: 10px; color: #f87171;">${renderUiSvgIcon("x", { size: 12 })}</button>
    `;

    row.querySelector(".preset-step-boss-select")?.addEventListener("change", (e) => {
      step.boss_id = parseInt(e.target.value, 10);
    });

    row.querySelector(".preset-step-mode-select")?.addEventListener("change", (e) => {
      step.mode = e.target.value;
    });

    row.querySelector(".preset-step-count-input")?.addEventListener("change", (e) => {
      step.count = Math.max(1, parseInt(e.target.value, 10) || 1);
      e.target.value = step.count;
    });

    row.querySelector(".preset-step-up")?.addEventListener("click", () => {
      if (idx > 0) {
        const tmp = presetWorkingSteps[idx];
        presetWorkingSteps[idx] = presetWorkingSteps[idx - 1];
        presetWorkingSteps[idx - 1] = tmp;
        renderPresetModalSteps();
      }
    });

    row.querySelector(".preset-step-down")?.addEventListener("click", () => {
      if (idx < presetWorkingSteps.length - 1) {
        const tmp = presetWorkingSteps[idx];
        presetWorkingSteps[idx] = presetWorkingSteps[idx + 1];
        presetWorkingSteps[idx + 1] = tmp;
        renderPresetModalSteps();
      }
    });

    row.querySelector(".preset-step-del")?.addEventListener("click", () => {
      presetWorkingSteps.splice(idx, 1);
      renderPresetModalSteps();
    });

    container.appendChild(row);
  });
}

async function savePreset() {
  const nameInput = document.getElementById("preset-input-name");
  const timeInput = document.getElementById("preset-input-time");
  const dailyInput = document.getElementById("preset-input-daily");

  const nameVal = (nameInput?.value || "").trim();
  if (!nameVal) {
    showToast("Укажите название пресета", "error");
    return;
  }

  const timeVal = (timeInput?.value || "09:00").trim();
  const timeRegex = /^([01]\d|2[0-3]):[0-5]\d$/;
  if (!timeRegex.test(timeVal)) {
    showToast("Время должно быть в формате ЧЧ:ММ (00:00 - 23:59)", "error");
    return;
  }

  if (!presetWorkingSteps || presetWorkingSteps.length === 0) {
    showToast("Добавьте хотя бы одного босса в пресет", "error");
    return;
  }

  const payload = {
    name: nameVal,
    schedule_time_msk: timeVal,
    daily_enabled: Boolean(dailyInput?.checked),
    items: presetWorkingSteps.map(s => {
      const bIdNum = parseInt(s.boss_id !== undefined ? s.boss_id : s.bossId, 10);
      const bObj = (bossCatalog || []).find(b => b.id === bIdNum);
      return {
        bossId: bIdNum,
        boss_id: bIdNum,
        bossName: bObj?.name || `Босс #${bIdNum}`,
        mode: s.mode || "pacansky",
        count: Math.max(1, parseInt(s.count, 10) || 1)
      };
    })
  };

  try {
    let res;
    if (editingPresetId) {
      res = await apiFetch(`/boss/presets/${editingPresetId}`, {
        method: "PATCH",
        body: JSON.stringify(payload)
      });
    } else {
      res = await apiFetch("/boss/presets", {
        method: "POST",
        body: JSON.stringify(payload)
      });
    }

    if (res.success) {
      showToast(editingPresetId ? "Пресет обновлен" : "Пресет успешно создан", "success");
      closePresetModal();
      loadBossPresets();
    } else {
      showToast(res.error || "Ошибка сохранения пресета", "error");
    }
  } catch (err) {
    showToast(`Ошибка сохранения: ${err.message}`, "error");
  }
}

async function runPreset(presetId) {
  try {
    const res = await apiFetch(`/boss/presets/${presetId}/run`, {
      method: "POST"
    });
    if (res.success) {
      showToast("Пресет запущен!", "success");
      loadBossPresets();
      loadBoss();
    } else {
      showToast(res.error || "Не удалось запустить пресет", "error");
    }
  } catch (err) {
    showToast(`Ошибка запуска пресета: ${err.message}`, "error");
  }
}

async function stopPreset(presetId) {
  try {
    const res = await apiFetch(`/boss/presets/${presetId}/stop`, {
      method: "POST"
    });
    if (res.success) {
      showToast("Пресет остановлен", "info");
      loadBossPresets();
    } else {
      showToast(res.error || "Не удалось остановить пресет", "error");
    }
  } catch (err) {
    showToast(`Ошибка остановки пресета: ${err.message}`, "error");
  }
}

async function deletePreset(presetId) {
  if (typeof showInAppConfirm === "function") {
    const ans = await showInAppConfirm({
      title: "Подтверждение",
      message: "Удалить этот пресет?",
      confirmText: "Удалить",
    });
    if (!ans || !ans.confirmed) return;
  }
  try {
    const res = await apiFetch(`/boss/presets/${presetId}`, {
      method: "DELETE"
    });
    if (res.success) {
      showToast("Пресет удален", "success");
      loadBossPresets();
    } else {
      showToast(res.error || "Ошибка удаления пресета", "error");
    }
  } catch (err) {
    showToast(`Ошибка удаления: ${err.message}`, "error");
  }
}

function initBossPresetsUI() {
  document.getElementById("btn-create-preset")?.addEventListener("click", () => openPresetModal(null));
  document.getElementById("btn-close-preset-modal")?.addEventListener("click", closePresetModal);
  document.getElementById("btn-cancel-preset")?.addEventListener("click", closePresetModal);
  document.getElementById("modal-boss-preset")?.addEventListener("click", (e) => {
    if (e.target.id === "modal-boss-preset") closePresetModal();
  });

  document.getElementById("btn-preset-add-step")?.addEventListener("click", () => {
    const defaultBossId = bossCatalog && bossCatalog.length > 0 ? bossCatalog[0].id : 1;
    presetWorkingSteps.push({ boss_id: defaultBossId, mode: "pacansky", count: 1 });
    renderPresetModalSteps();
  });

  document.getElementById("btn-save-preset")?.addEventListener("click", savePreset);
}


