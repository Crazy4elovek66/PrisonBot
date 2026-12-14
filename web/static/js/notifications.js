// --- 4.7 Notifications (Центр дропов) ---
async function loadNotifications(category = "all") {
  currentCatFilter = category;
  const container = document.getElementById("notifications-list");
  if (!container) return;

  try {
    const data = await apiFetch(`/notifications?category=${category}&limit=50`);
    if (!data.success) return;

    updateNotificationCounts(data.counts || {}, {
      revision: data.revision,
    });
    container.innerHTML = "";

    const notifs = data.notifications || [];
    if (notifs.length === 0) {
      const isPaused = Boolean(botConfig && botConfig.is_paused);
      const activeAutos = autoConfigKeys.filter(k => botConfig && botConfig[k]).length;
      container.innerHTML = `
        <div class="card" style="text-align: center; color: var(--muted-foreground); padding: 32px 16px;">
          <div style="font-size: 28px; margin-bottom: 8px;"></div>
          <div style="font-weight: 700; font-size: 14px; color: #fff; margin-bottom: 4px;">
            ${isPaused ? 'Бот на паузе' : 'Бот активен'}
          </div>
          <div style="font-size: 11px; margin-bottom: 12px; color: var(--muted-foreground);">
            Включено авто-функций: <b style="color: var(--primary);">${activeAutos}</b>. Лента наполняется при выполнении действий и завершении циклов.
          </div>
          <button id="btn-check-events-now" class="btn btn-primary btn-sm" style="display: inline-flex; align-items: center; gap: 6px; margin: 0 auto;">
             Проверить события сейчас
          </button>
        </div>
      `;

      document.getElementById("btn-check-events-now")?.addEventListener("click", async () => {
        const btn = document.getElementById("btn-check-events-now");
        if (btn) {
          btn.disabled = true;
          btn.textContent = "Проверка событий...";
        }
        try {
          const res = await apiFetch("/actions/run-now", { method: "POST" });
          if (res.success) {
            showToast("События проверены", "success");
            loadNotifications(currentCatFilter);
          }
        } catch (err) {
          showToast(`Ошибка проверки: ${err.message}`, "error");
        } finally {
          if (btn) {
            btn.disabled = false;
            btn.textContent = "Проверить события сейчас";
          }
        }
      });
      return;
    }

    notifs.forEach(n => {
      container.appendChild(buildNotificationCard(n));
    });
  } catch (err) {
    console.warn("loadNotifications error:", err);
  }
}

function buildNotificationCard(n) {
  const card = document.createElement("div");
  if (n.id !== undefined && n.id !== null) {
    card.dataset.notifId = String(n.id);
  }
  const meta = n.meta_json || {};
  const isDefeat = meta.type === "boss_defeat" || meta.outcome === "defeat";
  card.className = `notif-card notif-${n.category || 'other'}${isDefeat ? ' notif-defeat' : ''}${n.is_read ? ' is-read' : ''}`;

  const effectiveRewards = (Array.isArray(n.rewards) && n.rewards.length > 0)
    ? n.rewards
    : (Array.isArray(meta.rewards) ? meta.rewards.filter(r => !r.type || r.type === "currency") : []);
  let rewardsHtml = "";
  if (effectiveRewards.length > 0) {
    rewardsHtml = `
          <div style="display: flex; flex-wrap: wrap; gap: 6px; margin-top: 4px;">
            ${effectiveRewards.map(r => renderResourceBadge(r)).join("")}
          </div>
        `;
  }
  const hasValidDuration = !isDefeat
    && meta.duration_formatted
    && String(meta.duration_formatted).trim() !== "00:00:00"
    && (meta.duration_sec === undefined || meta.duration_sec === null || Number(meta.duration_sec) > 0);
  const durationLabel = (meta.type === "auto_combo_done" || meta.event_type === "auto_combo_done")
    ? "Серия продлилась"
    : "Бой продлился";
  const durationBadgeHtml = hasValidDuration
    ? `<div style="font-size: 10px; color: var(--muted-foreground); margin-top: 2px;">${typeof renderUiIcon === 'function' ? renderUiIcon('clock', 14) : ''} ${durationLabel}: ${meta.duration_formatted}</div>`
    : "";

  let defeatBarHtml = "";
  if (isDefeat) {
    const remHp = Number(meta.remaining_hp);
    const maxHp = Number(meta.max_hp);
    const hpKnown = meta.hp_known !== false && Number.isFinite(remHp) && remHp > 0 && Number.isFinite(maxHp) && maxHp > 1;
    if (hpKnown) {
      const rawPct = (meta.hp_percent !== undefined && meta.hp_percent !== null && Number.isFinite(Number(meta.hp_percent)))
        ? Number(meta.hp_percent)
        : Math.round((remHp / maxHp) * 1000) / 10;
      const pctText = rawPct < 0.1 ? "<0.1%" : `${rawPct}%`;
      const barWidth = Math.max(1, Math.min(100, rawPct));
      defeatBarHtml = `
            <div class="defeat-hp-wrap">
              <div class="defeat-hp-label">
                <span>Осталось HP: ${formatNum(remHp)} / ${formatNum(maxHp)}</span>
                <span>${pctText}</span>
              </div>
              <div class="defeat-hp-bar">
                <div class="defeat-hp-fill" style="width: ${barWidth}%;"></div>
              </div>
            </div>
          `;
    } else {
      const maxSuffix = (Number.isFinite(maxHp) && maxHp > 1) ? ` (из ${formatNum(maxHp)})` : "";
      defeatBarHtml = `
            <div class="defeat-hp-wrap">
              <div class="defeat-hp-label">
                <span>Осталось HP: нет данных${maxSuffix}</span>
              </div>
            </div>
          `;
    }
  }

  if (meta.outcome === "victory") {
    card.classList.add("notif-boss-victory");
  } else if (meta.outcome === "defeat") {
    card.classList.add("notif-boss-defeat");
  }
  const isAutoCombo = meta.event_type === "auto_combo_done"
    || meta.type === "auto_combo_done"
    || String(n.title || "").startsWith("Авто-комбо выполнено:");
  if (isAutoCombo) {
    card.classList.remove("notif-boss-victory", "notif-boss-defeat");
    card.classList.add("notif-boss-auto-combo");
  }

  const rawDrops = Array.isArray(n.drops) && n.drops.length > 0
    ? n.drops
    : (Array.isArray(meta.cosmetic_drops) ? meta.cosmetic_drops : []);

  function _cleanStashedGearLabel(raw) {
    let s = String(raw || "").trim();
    for (let i = 0; i < 8; i++) {
      const prev = s;
      s = s.replace(/^(?:заныканный\s+шмот|заныканый\s+шмот|нычка)\s*[:\-–—]?\s*/i, "").trim();
      s = s.replace(/\s*\((?:заныканный\s+шмот|заныканый\s+шмот|нычка)\)\s*$/i, "").trim();
      if (s === prev) break;
    }
    if (/^(?:заныканный\s+шмот|заныканый\s+шмот|нычка)$/i.test(s)) s = "";
    return s || "Предмет";
  }

  const completedSets = Array.isArray(meta.completed_sets) && meta.completed_sets.length > 0
    ? meta.completed_sets
    : rawDrops
      .filter((d) => d && d.set_completed === true)
      .map((d) => ({
        set_id: d.set_id || d.setId || d.set_name || d.setName,
        set_name: d.set_name || d.setName || d.title || "Комплект",
        owned_count: d.owned_count ?? d.setOwnedCount,
        total_parts: d.total_parts ?? d.setTotalCount,
        bonus_text: d.set_bonus_text || "",
        kind: d.kind || "tattoo",
      }));

  if (completedSets.length > 0 && card.classList) {
    card.classList.add("notif-card-set-completed");
  }

  let dropsHtml = "";
  const clickableDrops = [];
  if (rawDrops.length > 0) {
    dropsHtml = `
          <div style="display: flex; flex-wrap: wrap; gap: 6px; margin-top: 4px;">
            ${rawDrops.map((d, idx) => {
      const dropKind = String(d.kind || d.type || "").toLowerCase();
      const isCosmetic = isDropItemPreviewable(d);
      const isRare = isCosmetic && ["tattoo", "tattoo_set", "clothing", "clothing_set", "complect", "room", "camera"].includes(dropKind);
      if (isCosmetic) {
        clickableDrops.push({ idx, drop: d });
      }
      const iconHtml = getDropIconHtml(d);
      const isStashedGear = dropKind === "stashed_gear" || String(d.icon || "").toLowerCase().includes("stashed_gear.webp");
      if (isStashedGear) {
        const gearName = _cleanStashedGearLabel(d.item_name || d.name || d.title || "");
        return `
                <span class="drop-pill drop-pill-stashed-gear">
                  <span style="display:inline-flex;align-items:center;gap:4px;">${iconHtml} Заныканный шмот: ${escapeHtml(gearName)}</span>
                </span>
              `;
      }
      const isSetPiece = ["tattoo", "tattoo_set", "clothing", "clothing_set", "complect"].includes(dropKind);
      if (isSetPiece && (d.set_name || d.setName || d.set_progress || d.set_bonus_text)) {
        const sName = String(d.set_name || d.setName || d.title || d.name || "Комплект").replace(/\s*—\s*/g, " - ");
        const sProg = d.set_progress || (d.owned_count != null && d.total_parts ? `${d.owned_count}/${d.total_parts}` : (d.total_parts ? `${d.total_parts} шт.` : ""));
        const sBonus = String(d.set_bonus_text || "").replace(/\s*—\s*/g, " - ").trim();
        const pillTooltip = isCosmetic ? "Нажмите, чтобы примерить выпавший предмет" : "";
        return `
                <span class="drop-pill ${isRare ? 'drop-pill-rare ' : ''}${isCosmetic ? 'drop-pill-clickable' : ''}" ${isCosmetic ? `data-drop-idx="${idx}" title="${escapeHtml(pillTooltip)}"` : ''}>
                  <span style="display:inline-flex;align-items:center;gap:5px;flex-wrap:wrap;">
                    ${iconHtml}
                    <span>${escapeHtml(sName)}</span>
                    ${sProg ? `<span class="drop-set-progress">${escapeHtml(sProg)}</span>` : ''}
                    ${sBonus ? `<span class="drop-set-bonus">- ${escapeHtml(sBonus)}</span>` : ''}
                  </span>
                </span>
              `;
      }
      const rawTitle = String(d.title || d.name || "Дроп").replace(/\s*—\s*/g, " - ");
      const rawSub = d.subtitle ? String(d.subtitle) : "";
      const normTitle = normalizeSetName ? normalizeSetName(rawTitle) : rawTitle.toLowerCase();
      const normSub = normalizeSetName ? normalizeSetName(rawSub) : rawSub.toLowerCase();
      const showSub = rawSub && normSub && normSub !== normTitle && !normTitle.endsWith(normSub) && !normTitle.startsWith(normSub);
      const pillTooltip = isCosmetic ? "Нажмите, чтобы примерить выпавший предмет" : "";
      return `
                <span class="drop-pill ${isRare ? 'drop-pill-rare ' : ''}${isCosmetic ? 'drop-pill-clickable' : ''}" ${isCosmetic ? `data-drop-idx="${idx}" title="${escapeHtml(pillTooltip)}"` : ''}>
                  <span style="display:inline-flex;align-items:center;gap:4px;">${iconHtml} ${escapeHtml(rawTitle)}</span>
                  ${showSub ? `<span style="font-size: 9px; opacity: 0.85;">(${escapeHtml(rawSub)})</span>` : ''}
                </span>
              `;
    }).join("")}
          </div>
        `;
  }

  let completedBannerHtml = "";
  if (completedSets.length > 0) {
    const trophySvg = `<svg class="ui-svg-icon notif-set-trophy-svg" width="15" height="15" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M6 9H4.5a2.5 2.5 0 0 1 0-5H6"/><path d="M18 9h1.5a2.5 2.5 0 0 0 0-5H18"/><path d="M4 22h16"/><path d="M10 14.66V17c0 .55-.47.98-.97 1.21C7.85 18.75 7 20.24 7 22"/><path d="M14 14.66V17c0 .55.47.98.97 1.21C16.15 18.75 17 20.24 17 22"/><path d="M18 2H6v7a6 6 0 0 0 12 0V2Z"/></svg>`;
    const bannerRows = completedSets.map((cs) => {
      const sName = escapeHtml(String(cs.set_name || "Комплект"));
      const prog = cs.owned_count != null && cs.total_parts ? `(${cs.owned_count}/${cs.total_parts})` : (cs.total_parts ? `(${cs.total_parts}/${cs.total_parts})` : "");
      const bonus = String(cs.bonus_text || "").replace(/\s*—\s*/g, " - ").trim();
      return `<div class="notif-set-completed-line">Комплект собран до конца: <b>${sName} ${escapeHtml(prog)}</b>${bonus ? ` - <span>${escapeHtml(bonus)}</span>` : ""}</div>`;
    }).join("");
    completedBannerHtml = `<div class="notif-set-completed-banner">${trophySvg}<div class="notif-set-completed-text">${bannerRows}</div></div>`;
  }

  const timeStr = formatMoscowTime(n.created_at);

  card.innerHTML = `
        <div style="display: flex; justify-content: space-between; align-items: flex-start;">
          <div>
            <div style="font-weight: 700; font-size: 13px; color: #fff;">${escapeHtml(n.title || 'Событие')}</div>
            ${n.subtitle ? `<div class="notif-subtitle" style="font-size: 11px; color: var(--muted-foreground); white-space: pre-line;">${escapeHtml(n.subtitle)}</div>` : ''}
          </div>
          <span style="font-size: 10px; color: var(--muted-foreground);">${timeStr}</span>
        </div>
        ${defeatBarHtml}
        ${durationBadgeHtml}
        ${rewardsHtml}
        ${dropsHtml}
        ${completedBannerHtml}
      `;

  clickableDrops.forEach(({ idx, drop }) => {
    const pillEl = card.querySelector(`.drop-pill-clickable[data-drop-idx="${idx}"]`);
    pillEl?.addEventListener("click", () => {
      openNotificationDropPreview(drop);
    });
  });

  return card;
}

function prependRealtimeNotification(payload) {
  if (!payload || typeof payload !== "object") return false;
  const n = payload.notification || payload;
  if (!n || typeof n !== "object") return false;

  // 1. Обновление счетчиков и колокольчика
  if (payload.counts && typeof updateNotificationCounts === "function") {
    updateNotificationCounts(payload.counts, { revision: payload.revision, isNewNotif: true });
  } else {
    const bellBadge = document.getElementById("hud-bell-count") || document.getElementById("bell-badge");
    const drawerBadge = document.getElementById("drawer-unread-badge");
    const cntUnread = document.getElementById("cnt-unread");
    const cntAll = document.getElementById("cnt-all");
    const nextUnread = payload.unread_count !== undefined && payload.unread_count !== null
      ? Number(payload.unread_count)
      : (Number(bellBadge?.textContent || cntUnread?.textContent || 0) + 1);
    if (bellBadge) {
      bellBadge.textContent = String(nextUnread);
      bellBadge.style.display = nextUnread > 0 ? "flex" : "none";
    }
    if (drawerBadge) {
      drawerBadge.textContent = String(nextUnread);
      drawerBadge.style.display = nextUnread > 0 ? "inline-block" : "none";
    }
    if (cntUnread) cntUnread.textContent = String(nextUnread);
    if (cntAll) cntAll.textContent = String(Number(cntAll.textContent || 0) + 1);
    const cat = String(n.category || "other");
    const cntCat = document.getElementById(`cnt-${cat}`);
    if (cntCat) cntCat.textContent = String(Number(cntCat.textContent || 0) + 1);
  }

  // 2. Мгновенная вставка в открытый #notifications-list без перезагрузки и дублей
  const container = document.getElementById("notifications-list");
  if (!container) return true;
  const catFilter = typeof currentCatFilter === "string" ? currentCatFilter : "all";
  const nCat = String(n.category || "other");
  const matchesFilter = (catFilter === "all") || (catFilter === "unread" && !n.is_read) || (catFilter === nCat);
  if (!matchesFilter) return true;

  const nid = n.id !== undefined && n.id !== null ? String(n.id) : "";
  if (nid && container.querySelector(`.notif-card[data-notif-id="${nid}"]`)) {
    return false;
  }

  // Если был placeholder "Бот активен" без карточек — очищаем его
  if (!container.querySelector(".notif-card")) {
    container.innerHTML = "";
  }
  const card = buildNotificationCard(n);
  container.prepend(card);
  return true;
}

// Notification Filter Pills
document.querySelectorAll(".filter-pill").forEach(pill => {
  pill.addEventListener("click", () => {
    document.querySelectorAll(".filter-pill").forEach(p => p.classList.remove("active"));
    pill.classList.add("active");
    const cat = pill.getAttribute("data-cat") || "all";
    loadNotifications(cat);
  });
});

document.getElementById("btn-read-all-notifs")?.addEventListener("click", async () => {
  const res = await apiFetch("/notifications/read-all", { method: "POST" });
  document.querySelectorAll("#notifications-list .notif-card").forEach(el => el.classList.add("is-read"));
  if (window._notifSyncState) {
    window._notifSyncState.lastReadAllAt = Date.now();
  } else {
    window._notifSyncState = { revision: 0, lastReadAllAt: Date.now() };
  }
  if (typeof updateNotificationCounts === "function") {
    updateNotificationCounts((res && res.counts) || { unread: 0 }, {
      revision: res && res.revision,
      force: true,
    });
  }
  showToast("Все уведомления прочитаны", "info");
  loadNotifications(currentCatFilter);
});

document.getElementById("btn-clear-notifs")?.addEventListener("click", async () => {
  await apiFetch("/notifications?read_only=true", { method: "DELETE" });
  showToast("Прочитанные уведомления очищены", "info");
  loadNotifications(currentCatFilter);
});

