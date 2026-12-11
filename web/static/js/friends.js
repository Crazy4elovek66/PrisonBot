const SOURCE_LABELS = {
  radar: "Радар",
  radar_batch: "Радар (пакет)",
  guild: "Из бригад",
  weekly_top: "Топ недели",
  achievements: "Достижения",
  news_ad: "Новости",
  tg_channel: "ТГ-каналы",
  auto_outreach: "Авто-набор",
  raid: "Рейд",
  import: "Импорт",
  manual: "Вручную",
  search: "Поиск",
  top: "Топ",
  accessible: "Доступные",
};

// --- 4.8.1 Friends Summary (Счетчик, Дельта 24ч, Конверсия) ---
function renderFriendsSummaryData(data) {
  const countEl = document.getElementById("friends-total-count");
  const deltaBadge = document.getElementById("friends-delta-badge");
  const baseInfo = document.getElementById("friends-baseline-info");
  const tbody = document.getElementById("friends-conversion-table-body");
  if (!countEl || !data) return;

  liveSlices.data.friends = data;
  const total = (data.totalFriends !== undefined ? data.totalFriends : data.friendsCount) || 0;
  const delta = data.delta24h || 0;
  const base = data.baselineCount !== undefined ? data.baselineCount : total;

  setTextIfChanged(countEl, formatNum(total));

  if (deltaBadge) {
    if (delta > 0) {
      deltaBadge.className = "friends-delta-pos";
      setTextIfChanged(deltaBadge, `(+${delta})`);
    } else if (delta < 0) {
      deltaBadge.className = "friends-delta-neg";
      setTextIfChanged(deltaBadge, `(${delta})`);
    } else {
      deltaBadge.className = "friends-delta-zero";
      setTextIfChanged(deltaBadge, "(0)");
    }
    const timeStr = data.baselineAt ? formatMoscowDateTime(data.baselineAt) : "";
    deltaBadge.title = `Изменение за 24ч (база: ${base} корешей, замер: ${timeStr})`;
  }

  if (baseInfo) {
    setTextIfChanged(baseInfo, data.has24hHistory ? `База 24ч: ${formatNum(base)}` : `База: ${formatNum(base)} (история <24ч)`);
  }

  if (tbody) {
    const sources = data.conversionBySource || [];
    reconcileKeyedList(
      tbody,
      sources,
      s => s.source,
      s => `${s.source}|${s.sent}|${s.accepted}|${s.conversionRate}|${s.totalDamage || 0}|${s.avgDamage}`,
      s => {
        const extraSrcLabels = {
          outreach_news_raids: "Исходящие заявки",
          incoming: "Входящие заявки",
          brigades: "Бригады",
          weekly_top: "Топ недели",
          achievements: "Топ ачивок",
          tg_raids: "TG-каналы",
        };
        const isOutreachRow = s.source === "outreach_news_raids";
        const srcName = isOutreachRow
          ? "Исходящие заявки"
          : (s.source_label || extraSrcLabels[s.source] || SOURCE_LABELS[s.source] || s.source || "Неизвестно");
        const srcSub = isOutreachRow ? '<div style="font-size: 10px; font-weight: 400; color: var(--muted-foreground);">Новости и рейды</div>' : "";
        const dmgVal = isOutreachRow
          ? (Number(s.totalDamage) > 0 ? Number(s.totalDamage) : (Number(s.avgDamage) > 0 ? Number(s.avgDamage) : 0))
          : (Number(s.avgDamage) || 0);
        const dmgTitle = isOutreachRow
          ? `Урон от принятых корешей: ${formatNum(Number(s.totalDamage) || 0)}`
          : "";
        const tr = document.createElement("tr");
        if (isOutreachRow) tr.className = "friends-outreach-source-row";
        tr.innerHTML = `
          <td class="col-src" style="text-align: left; font-weight: 600;">${escapeHtml(srcName)}${srcSub}</td>
          <td class="col-sent" style="text-align: right;">${s.sent}</td>
          <td class="col-acc" style="text-align: right; color: #22c55e;">${s.accepted}</td>
          <td class="col-rate" style="text-align: right; font-weight: 700;">${s.conversionRate}%</td>
          <td class="col-dmg" style="text-align: right; color: #fbbf24;" title="${escapeHtml(dmgTitle)}">${dmgVal > 0 ? formatNum(dmgVal) : '-'}</td>
        `;
        return tr;
      },
      (tr, s) => {
        const isOutreachRow = s.source === "outreach_news_raids";
        const dmgVal = isOutreachRow
          ? (Number(s.totalDamage) > 0 ? Number(s.totalDamage) : (Number(s.avgDamage) > 0 ? Number(s.avgDamage) : 0))
          : (Number(s.avgDamage) || 0);
        setTextIfChanged(tr.querySelector(".col-sent"), s.sent);
        setTextIfChanged(tr.querySelector(".col-acc"), s.accepted);
        setTextIfChanged(tr.querySelector(".col-rate"), `${s.conversionRate}%`);
        setTextIfChanged(tr.querySelector(".col-dmg"), dmgVal > 0 ? formatNum(dmgVal) : '-');
      },
      '<tr><td colspan="5" style="text-align: center; color: var(--muted-foreground); padding: 8px;">Нет данных по отправленным заявкам</td></tr>'
    );
  }
}

async function loadFriendsSummary(opts = {}) {
  const countEl = document.getElementById("friends-total-count");
  if (!countEl) return;
  try {
    if (opts && opts.force) {
      const data = await apiFetch("/friends/summary?force=1");
      renderFriendsSummaryData(data);
    } else {
      await fetchWithSWR("friends_summary", () => apiFetch("/friends/summary"), data => renderFriendsSummaryData(data));
    }
  } catch (err) {
    console.warn("Failed to load friends summary:", err);
  }
}

// --- 4.8.2 Friends Audit & Cleanup ---
let currentAuditSort = (typeof localStorage !== "undefined" && localStorage.getItem("prisonbot_audit_sort")) || "damage_7d";
let currentAuditSortDir = (typeof localStorage !== "undefined" && localStorage.getItem("prisonbot_audit_sort_dir")) || "desc";
let currentAuditFilter = "all";
let currentAuditSearch = "";
let auditAllFriends = [];
let auditLastSummary = null;
const auditSelectedIds = new Set();

function getAuditStatusMeta(status) {
  const map = {
    active: { label: "Активный", cls: "audit-status-active" },
    low_damage: { label: "Слабый урон", cls: "audit-status-low_damage" },
    newbie_protected: { label: "Новичок", cls: "audit-status-newbie_protected" },
    whitelisted: { label: "В белом списке", cls: "audit-status-whitelisted" },
    candidate: { label: "Кандидат на чистку", cls: "audit-status-candidate" },
  };
  return map[status] || map.candidate;
}

function normalizeAuditColumnSort(sortKey, sortDir) {
  const dir = sortDir === "asc" ? "asc" : "desc";
  if (sortKey === "conversion_desc" || sortKey === "usefulness_desc") return { col: "conversion", dir: "desc" };
  if (sortKey === "conversion_asc" || sortKey === "usefulness_asc") return { col: "conversion", dir: "asc" };
  if (sortKey === "conversion") return { col: "conversion", dir };
  if (sortKey === "total_damage") return { col: "total_damage", dir };
  if (sortKey === "avg_damage") return { col: "avg_damage", dir };
  if (sortKey === "inactive" || sortKey === "inactive_days") return { col: "inactive", dir };
  return { col: null, dir };
}

function updateAuditSortColumnsUI() {
  const norm = normalizeAuditColumnSort(currentAuditSort, currentAuditSortDir);
  document.querySelectorAll(".audit-sort-col").forEach(btn => {
    const col = btn.getAttribute("data-sort-col");
    const isActive = norm.col === col;
    btn.classList.toggle("active", isActive);
    const arrowEl = btn.querySelector(".audit-sort-arrow");
    if (arrowEl) {
      arrowEl.textContent = isActive ? (norm.dir === "asc" ? "↑" : "↓") : "";
    }
  });
}

function toggleAuditColumnSort(colKey) {
  const norm = normalizeAuditColumnSort(currentAuditSort, currentAuditSortDir);
  if (norm.col === colKey) {
    currentAuditSortDir = norm.dir === "desc" ? "asc" : "desc";
  } else {
    currentAuditSortDir = "desc";
  }
  if (colKey === "conversion") {
    currentAuditSort = currentAuditSortDir === "asc" ? "conversion_asc" : "conversion_desc";
  } else {
    currentAuditSort = colKey;
  }
  try {
    localStorage.setItem("prisonbot_audit_sort", currentAuditSort);
    localStorage.setItem("prisonbot_audit_sort_dir", currentAuditSortDir);
  } catch (_) { }
  const sel = document.getElementById("audit-sort-select");
  if (sel) {
    const hasOpt = Array.from(sel.options || []).some(o => o.value === currentAuditSort);
    if (hasOpt) sel.value = currentAuditSort;
  }
  updateAuditSortColumnsUI();
  if (typeof liveSlices !== "undefined" && liveSlices?.data?.friends_stats) {
    renderFriendsAuditData(liveSlices.data.friends_stats);
  }
  return { sort: currentAuditSort, dir: currentAuditSortDir };
}

function filterAndSortAuditFriends(friends, filterStatus, searchText, sortKey) {
  const sortDir = (arguments.length > 4 && arguments[4]) ? arguments[4] : "desc";
  const list = Array.isArray(friends) ? friends.slice() : [];
  const q = String(searchText || "").trim().toLowerCase();
  const dirMul = sortDir === "asc" ? -1 : 1;

  const filtered = list.filter(f => {
    if (filterStatus && filterStatus !== "all") {
      if (filterStatus === "active") {
        if (f.status !== "active" && f.status !== "low_damage") return false;
      } else if (f.status !== filterStatus) {
        return false;
      }
    }
    if (q) {
      const nick = String(f.nickname || "").toLowerCase();
      const uid = String(f.userId || "");
      if (!nick.includes(q) && !uid.includes(q)) return false;
    }
    return true;
  });

  if (sortKey === "candidates_first") {
    const order = { candidate: 0, low_damage: 1, newbie_protected: 2, active: 3, whitelisted: 4 };
    filtered.sort((a, b) => (order[a.status] ?? 9) - (order[b.status] ?? 9) || (Number(a.totalDamageToMyBosses) || 0) - (Number(b.totalDamageToMyBosses) || 0));
  } else if (sortKey === "conversion_desc" || sortKey === "usefulness_desc" || (sortKey === "conversion" && dirMul > 0)) {
    filtered.sort((a, b) => (Number(b.conversionPct) || 0) - (Number(a.conversionPct) || 0) || (Number(b.totalDamageToMyBosses) || 0) - (Number(a.totalDamageToMyBosses) || 0) || (Number(b.bossHitsCount) || 0) - (Number(a.bossHitsCount) || 0));
  } else if (sortKey === "conversion_asc" || sortKey === "usefulness_asc" || (sortKey === "conversion" && dirMul < 0)) {
    filtered.sort((a, b) => (Number(a.conversionPct) || 0) - (Number(b.conversionPct) || 0) || (Number(a.totalDamageToMyBosses) || 0) - (Number(b.totalDamageToMyBosses) || 0) || (Number(b.daysInactive) || 0) - (Number(a.daysInactive) || 0));
  } else if (sortKey === "total_damage") {
    filtered.sort((a, b) => dirMul * ((Number(b.totalDamageToMyBosses) || 0) - (Number(a.totalDamageToMyBosses) || 0)));
  } else if (sortKey === "avg_damage") {
    filtered.sort((a, b) => dirMul * ((Number(b.avgDamage) || 0) - (Number(a.avgDamage) || 0)));
  } else if (sortKey === "hits") {
    filtered.sort((a, b) => dirMul * ((Number(b.bossHitsCount) || 0) - (Number(a.bossHitsCount) || 0)));
  } else if (sortKey === "authority") {
    filtered.sort((a, b) => dirMul * ((Number(b.authority) || 0) - (Number(a.authority) || 0)));
  } else if (sortKey === "inactive" || sortKey === "inactive_days") {
    filtered.sort((a, b) => dirMul * ((Number(b.daysInactive) || 0) - (Number(a.daysInactive) || 0)));
  } else {
    filtered.sort((a, b) => (Number(b.damage7d) || 0) - (Number(a.damage7d) || 0) || (Number(b.totalDamageToMyBosses) || 0) - (Number(a.totalDamageToMyBosses) || 0));
  }
  return filtered;
}

function updateAuditSelectionButtons() {
  const candidatesCount = auditAllFriends.filter(f => f.status === "candidate" && !f.isWhitelisted).length;
  const selBtn = document.getElementById("btn-audit-select-candidates");
  if (selBtn) selBtn.textContent = `Выбрать кандидатов (${candidatesCount})`;

  const validSet = new Set(auditAllFriends.filter(f => !f.isWhitelisted).map(f => Number(f.userId)));
  for (const id of Array.from(auditSelectedIds)) {
    if (!validSet.has(id)) auditSelectedIds.delete(id);
  }

  const runBtn = document.getElementById("btn-run-cleanup");
  if (runBtn) {
    runBtn.textContent = `Удалить выбранных (${auditSelectedIds.size})`;
    runBtn.disabled = auditSelectedIds.size === 0;
  }
}

function openCleanupModal(targetIds) {
  const modal = document.getElementById("friends-cleanup-modal");
  const sumEl = document.getElementById("cleanup-modal-summary");
  const listEl = document.getElementById("cleanup-modal-list");
  const confirmBtn = document.getElementById("btn-cleanup-modal-confirm");
  if (!modal || !sumEl || !listEl || !confirmBtn) return;

  const ids = Array.from(new Set(targetIds.map(Number).filter(Boolean)));
  if (ids.length === 0) return;

  const byId = new Map(auditAllFriends.map(f => [Number(f.userId), f]));
  sumEl.textContent = `Будет удалено корешей: ${ids.length}. Защищённые и белосписочные игроки не затрагиваются.`;
  listEl.innerHTML = ids.map(id => {
    const f = byId.get(id);
    const name = f ? f.nickname : `ID ${id}`;
    const dmg = f ? (f.totalDamageToMyBosses || 0) : 0;
    const reason = f ? (f.statusReason || "") : "";
    return `<div style="padding: 4px 0; border-bottom: 1px solid rgba(255,255,255,0.06);"><b>${name}</b> (ID: ${id}) — урон: ${formatNum(dmg)}${reason ? ` · ${reason}` : ""}</div>`;
  }).join("");

  modal.dataset.pendingIds = JSON.stringify(ids);
  confirmBtn.disabled = false;
  confirmBtn.textContent = `Удалить (${ids.length})`;
  modal.style.display = "flex";
}

function renderFriendsAuditData(data) {
  const container = document.getElementById("friends-audit-list");
  if (!container || !data) return;
  liveSlices.data.friends_stats = data;
  auditAllFriends = Array.isArray(data.friends) ? data.friends : [];
  auditLastSummary = data.summary || null;

  if (auditLastSummary) {
    setTextIfChanged(document.getElementById("audit-sum-total"), formatNum(auditLastSummary.total || auditAllFriends.length));
    setTextIfChanged(document.getElementById("audit-sum-active"), formatNum((auditLastSummary.active || 0) + (auditLastSummary.low_damage || 0)));
    setTextIfChanged(document.getElementById("audit-sum-candidates"), formatNum(auditLastSummary.candidates || 0));
    setTextIfChanged(document.getElementById("audit-sum-battles"), formatNum(auditLastSummary.tracked_battles || 0));
    const updTime = auditLastSummary.updated_at ? formatMoscowTime(auditLastSummary.updated_at) : "";
    const ctxEl = document.getElementById("audit-context-line");
    if (ctxEl) {
      setTextIfChanged(
        ctxEl,
        `Обновлено: ${updTime || "сейчас"} · Защита новичков: ${auditLastSummary.grace_days || 14} дн. · Белый список: ${auditLastSummary.whitelisted || 0}`
      );
    }
  }

  updateAuditSelectionButtons();
  if (typeof activeSection !== "undefined" && activeSection !== "friends") {
    return;
  }
  const _sortDirSafe = (typeof currentAuditSortDir !== "undefined") ? currentAuditSortDir : "desc";
  const friends = filterAndSortAuditFriends(auditAllFriends, currentAuditFilter, currentAuditSearch, currentAuditSort, _sortDirSafe);

  const patchCard = (card, f) => {
    const isWl = Boolean(f.isWhitelisted);
    const uid = Number(f.userId);
    const stMeta = getAuditStatusMeta(f.status || "candidate");
    card.setAttribute("data-user-id", String(uid));
    card.style.border = isWl ? "1px solid rgba(168, 85, 247, 0.45)" : "1px solid var(--border-color, #383838)";
    const cb = card.querySelector(".audit-friend-cb");
    if (cb) {
      cb.disabled = isWl;
      cb.checked = !isWl && auditSelectedIds.has(uid);
    }
    setTextIfChanged(card.querySelector(".fa-nick"), f.nickname);
    const lvlTxt = f.level > 0 ? `Ур. ${f.level}` : "Ур. -";
    const authTxt = f.authority > 0 ? formatNum(f.authority) : "-";
    const metaEl = card.querySelector(".fa-meta");
    if (metaEl) {
      const authIcon = typeof gameIcon === "function" ? gameIcon("authority", "Авторитет", "game-icon-xs") : "Авт.";
      const metaHtml = `ID: ${uid} · ${escapeHtml(lvlTxt)} · <span class="fa-meta-auth">${authIcon} ${escapeHtml(authTxt)}</span>`;
      if (metaEl.innerHTML !== metaHtml) metaEl.innerHTML = metaHtml;
    }

    const stEl = card.querySelector(".fa-status-badge");
    if (stEl) {
      stEl.className = `audit-status-badge fa-status-badge ${stMeta.cls}`;
      setTextIfChanged(stEl, stMeta.label);
      stEl.title = f.statusReason || stMeta.label;
    }

    const btnWl = card.querySelector(".btn-toggle-whitelist");
    if (btnWl) {
      btnWl.className = `btn btn-xs btn-icon ${isWl ? "btn-warning btn-whitelist-active is-whitelisted is-active" : "btn-secondary"} btn-toggle-whitelist`;
      btnWl.setAttribute("data-whitelisted", String(isWl));
      btnWl.disabled = false;
      const wlLabel = isWl ? "Убрать из белого списка" : "Защитить от чистки";
      btnWl.title = wlLabel;
      btnWl.setAttribute("aria-label", wlLabel);
      const wlIconHtml = isWl
        ? renderUiSvgIcon("shield-check", { size: 14, filled: true })
        : renderUiSvgIcon("shield", { size: 14 });
      if (btnWl.innerHTML !== wlIconHtml) btnWl.innerHTML = wlIconHtml;
    }
    const btnDel = card.querySelector(".btn-audit-remove-one");
    if (btnDel) {
      btnDel.disabled = isWl;
      const delLabel = isWl ? "Сначала снимите защиту белого списка" : "Удалить кореша";
      btnDel.title = delLabel;
      btnDel.setAttribute("aria-label", delLabel);
      const delIconHtml = renderUiSvgIcon("trash", { size: 14 });
      if (btnDel.innerHTML !== delIconHtml) btnDel.innerHTML = delIconHtml;
    }

    setTextIfChanged(card.querySelector(".fa-dmgtot"), f.totalDamageToMyBosses > 0 ? formatNum(f.totalDamageToMyBosses) : "0");
    setTextIfChanged(card.querySelector(".fa-avgdmg"), f.avgDamage > 0 ? formatNum(f.avgDamage) : "0");
    const convStr = f.conversionPct > 0 ? ` (${f.conversionPct}%)` : "";
    setTextIfChanged(card.querySelector(".fa-hits"), `${f.bossHitsCount || 0}${convStr}`);
    const inactEl = card.querySelector(".fa-inact");
    if (inactEl) {
      setTextIfChanged(inactEl, `${f.daysInactive || 0} дн.`);
      inactEl.style.color = (f.daysInactive || 0) >= 14 ? "#f87171" : "var(--muted-foreground)";
    }
  };

  reconcileKeyedList(
    container,
    friends,
    f => f.userId,
    f => `${f.userId}|${f.nickname}|${f.level}|${f.authority}|${f.totalDamageToMyBosses}|${f.avgDamage}|${f.bossHitsCount}|${f.daysInactive}|${f.status}|${Boolean(f.isWhitelisted)}|${auditSelectedIds.has(Number(f.userId))}`,
    f => {
      const initial = escapeHtml((f.nickname || "К")[0].toUpperCase());
      const rawPhoto = String(f.photoUrl || f.avatarUrl || "").trim();
      const safeAvatarUrl = typeof resolvePlayerAvatarUrl === "function" ? resolvePlayerAvatarUrl(rawPhoto) : "";
      const avatarHtml = safeAvatarUrl
        ? `<span class="fa-avatar-wrap"><img src="${escapeHtml(safeAvatarUrl)}" data-avatar-src="${escapeHtml(rawPhoto)}" alt="" loading="lazy" decoding="async" referrerpolicy="no-referrer" style="width: 28px; height: 28px; border-radius: 50%; object-fit: cover;" onerror="if(typeof handlePlayerAvatarError==='function'){handlePlayerAvatarError(this,this.dataset.avatarSrc,'${initial}');}else{this.onerror=null;this.parentElement.textContent='${initial}';}"><span class="avatar-fallback-initial" style="display:none;">${initial}</span></span>`
        : `<span class="fa-avatar-wrap">${initial}</span>`;
      const isWl = Boolean(f.isWhitelisted);
      const card = document.createElement("div");
      card.className = "friend-card";
      card.setAttribute("data-user-id", String(f.userId));
      card.style.cssText = "display: flex; flex-direction: column; gap: 6px; padding: 10px;";
      card.innerHTML = `
        <div style="display: flex; justify-content: space-between; align-items: center; flex-wrap: wrap; gap: 6px;">
          <div style="display: flex; align-items: center; gap: 8px; min-width: 0;">
            <input type="checkbox" class="audit-friend-cb" data-user-id="${f.userId}" ${isWl ? 'disabled' : ''}>
            ${avatarHtml}
            <div style="min-width: 0;">
              <div style="display: flex; align-items: center; gap: 6px; flex-wrap: wrap;">
                <span class="fa-nick" style="font-weight: 700; font-size: 13px; color: #fff;"></span>
                <span class="audit-status-badge fa-status-badge"></span>
              </div>
              <div class="fa-meta" style="font-size: 10px; color: var(--muted-foreground);"></div>
            </div>
          </div>
          <div style="display: flex; gap: 4px; align-items: center;">
            <button type="button" class="btn btn-xs btn-icon btn-toggle-whitelist" data-user-id="${f.userId}" aria-label="Защитить от чистки">${renderUiSvgIcon("shield", { size: 14 })}</button>
            <button type="button" class="btn btn-xs btn-icon btn-secondary btn-danger-icon btn-audit-remove-one" data-user-id="${f.userId}" aria-label="Удалить кореша">${renderUiSvgIcon("trash", { size: 14 })}</button>
          </div>
        </div>
        <div class="audit-metrics-grid" style="display: grid; grid-template-columns: repeat(4, 1fr); gap: 6px; margin-top: 2px;">
          <div class="stat-chip" style="padding: 4px;" title="Суммарный урон по вашим боссам">
            <div class="stat-chip-lbl" style="font-size: 9px;">Сумм. урон</div>
            <div class="stat-chip-val fa-dmgtot" style="color: #fbbf24; font-size: 12px;"></div>
          </div>
          <div class="stat-chip" style="padding: 4px;" title="Средний урон за бой с участием кореша">
            <div class="stat-chip-lbl" style="font-size: 9px;">Ср. урон</div>
            <div class="stat-chip-val fa-avgdmg" style="color: #22c55e; font-size: 12px;"></div>
          </div>
          <div class="stat-chip" style="padding: 4px;" title="Участие в боях и процент от всех учтенных боев">
            <div class="stat-chip-lbl" style="font-size: 9px;">Бои (% конв)</div>
            <div class="stat-chip-val fa-hits" style="color: #60a5fa; font-size: 12px;"></div>
          </div>
          <div class="stat-chip" style="padding: 4px;" title="Дней без активности">
            <div class="stat-chip-lbl" style="font-size: 9px;">Неактивен</div>
            <div class="stat-chip-val fa-inact" style="font-size: 12px;"></div>
          </div>
        </div>
      `;
      const cb = card.querySelector(".audit-friend-cb");
      cb?.addEventListener("change", () => {
        const uid = Number(f.userId);
        if (cb.checked) auditSelectedIds.add(uid);
        else auditSelectedIds.delete(uid);
        updateAuditSelectionButtons();
      });
      const btnWl = card.querySelector(".btn-toggle-whitelist");
      btnWl?.addEventListener("click", async () => {
        btnWl.disabled = true;
        const curWl = btnWl.getAttribute("data-whitelisted") === "true";
        try {
          await apiFetch("/friends/whitelist", {
            method: "POST",
            body: JSON.stringify({ userId: f.userId, whitelisted: !curWl }),
          });
          if (!curWl) auditSelectedIds.delete(Number(f.userId));
          showToast(!curWl ? `Друг ${f.nickname} защищен от кика` : `Защита снята с ${f.nickname}`, "info");
          loadFriendsAudit(true);
        } catch (e) {
          showToast(`Ошибка: ${e.message}`, "error");
          btnWl.disabled = false;
        }
      });
      const btnDel = card.querySelector(".btn-audit-remove-one");
      btnDel?.addEventListener("click", () => {
        openCleanupModal([Number(f.userId)]);
      });
      patchCard(card, f);
      return card;
    },
    (card, f) => patchCard(card, f),
    '<div style="color: var(--muted-foreground); text-align: center; padding: 16px; font-size: 12px;">Нет корешей по выбранному фильтру.</div>'
  );
}

async function loadFriendsAudit(force = false) {
  const container = document.getElementById("friends-audit-list");
  if (!container) return;
  try {
    const data = await apiFetch(`/friends/stats?sort=${currentAuditSort}&limit=500${force ? "&force=true" : ""}`);
    renderFriendsAuditData(data);
  } catch (err) {
    if (!container.querySelector(".friend-card")) {
      container.innerHTML = `<div style="color: var(--destructive); text-align: center; padding: 16px; font-size: 12px;">Ошибка загрузки аудита: ${err.message}</div>`;
    }
  }
}

// --- 4.8 Friend Requests (Кореша) ---
function getFriendRequestKey(r) {
  if (!r || typeof r !== "object") return "";
  const raw = r.userId ?? r.fromUserId ?? r.senderId ?? r.id;
  return raw !== undefined && raw !== null ? String(raw) : "";
}

let _frFilterMode = "all"; // "all" | "obshak"
let _frSortMode = "default"; // "default" | "obshak_desc"

function renderObshakBadgeHtml(r) {
  if (r && r.has_obshak && r.obshak_tier && r.obshak_tier !== "none") {
    const tier = String(r.obshak_tier);
    const label = String(r.obshak_label || tier);
    const iconRel = String(r.obshak_icon || `assets/icons/obshak_${tier}.webp`).replace(/^\/+/, "");
    const iconSrc = typeof resolveAppAssetUrl === "function" ? resolveAppAssetUrl(`/static/${iconRel}`) : iconRel;
    return `<span class="obshak-badge obshak-tier-${escapeHtml(tier)}" title="Общак: ${escapeHtml(label)}"><img src="${escapeHtml(iconSrc)}" class="obshak-badge-icon" alt="${escapeHtml(label)}">${escapeHtml(label)}</span>`;
  }
  return `<span class="obshak-badge obshak-tier-none">Без общака</span>`;
}

function renderFriendRequestsData(data) {
  const container = document.getElementById("friend-requests-list");
  if (!container || !data) return;
  liveSlices.data.friend_requests = data;
  const rawReqs = Array.isArray(data.requests || data.items) ? (data.requests || data.items) : [];
  const obshakCount = rawReqs.filter(r => Boolean(r && r.has_obshak)).length;
  const obshakCntEl = document.getElementById("friend-requests-obshak-count");
  if (obshakCntEl) setTextIfChanged(obshakCntEl, obshakCount);

  const countEl = document.getElementById("friend-requests-count");
  const badgeEl = document.getElementById("drawer-friends-badge");
  setTextIfChanged(countEl, rawReqs.length);
  if (badgeEl) {
    setTextIfChanged(badgeEl, rawReqs.length);
    badgeEl.style.display = rawReqs.length > 0 ? "inline-block" : "none";
  }

  const frFilter = typeof _frFilterMode !== "undefined" ? _frFilterMode : "all";
  const frSort = typeof _frSortMode !== "undefined" ? _frSortMode : "default";
  let reqs = frFilter === "obshak" ? rawReqs.filter(r => Boolean(r && r.has_obshak)) : rawReqs.slice();
  if (frSort === "obshak_desc") {
    reqs.sort((a, b) => Number(b?.obshak_rank || 0) - Number(a?.obshak_rank || 0));
  }

  reconcileKeyedList(
    container,
    reqs,
    r => getFriendRequestKey(r),
    r => `${getFriendRequestKey(r)}|${r.authority}|${r.level || r.lvl}|${r.talentsCount || r.talents}|${r.obshak_tier || "none"}|${r.obshak_rank || 0}`,
    r => {
      const uId = r.userId ?? r.fromUserId ?? r.senderId ?? r.id;
      const reqKey = getFriendRequestKey(r);
      const nick = r.nickname || `Игрок #${uId}`;
      const talents = r.talents !== undefined ? r.talents : (r.talentsCount || r.TalentsCount || 0);
      const wDmg = r.weaponDamage || r.WeaponDamage || {};
      const poison = r.poisonDamage !== undefined ? r.poisonDamage : (wDmg.poison || wDmg.Poison || 0);
      const gunshot = r.gunshotDamage !== undefined ? r.gunshotDamage : (wDmg.gunshot || wDmg.Gunshot || 0);
      const knife = r.knifeDamage !== undefined ? r.knifeDamage : (wDmg.knife || wDmg.Knife || 0);
      const lvl = Number(r.level !== undefined ? r.level : (r.lvl || 0));
      const auth = Number(r.authority !== undefined ? r.authority : 0);
      const lvlText = lvl > 0 ? String(lvl) : "—";
      const authText = auth > 0 ? formatNum(auth) : "—";
      const biceps = (r.biceps !== null && r.biceps !== undefined && r.biceps > 0) ? r.biceps : null;
      const bicepsHtml = biceps !== null ? `
        <div class="stat-chip"><div class="stat-chip-lbl">${gameIcon('biceps', '', 'game-icon-sm')} Бицуха</div><div class="stat-chip-val" style="color: #f97316;">${formatNum(biceps)}</div></div>
      ` : '';

      const obshakBadgeHtml = typeof renderObshakBadgeHtml === "function"
        ? renderObshakBadgeHtml(r)
        : (r && r.has_obshak && r.obshak_tier && r.obshak_tier !== "none"
          ? `<span class="obshak-badge obshak-tier-${escapeHtml(String(r.obshak_tier))}">${escapeHtml(String(r.obshak_label || r.obshak_tier))}</span>`
          : `<span class="obshak-badge obshak-tier-none">Без общака</span>`);

      const card = document.createElement("div");
      card.className = "friend-card";
      card.setAttribute("data-user-id", String(uId));
      card.innerHTML = `
        <div class="friend-header">
          <div class="friend-name">
            <span style="background: var(--primary); color: #000; width: 22px; height: 22px; border-radius: 50%; display: inline-flex; align-items: center; justify-content: center; font-size: 11px; font-weight: 800;">${nick[0].toUpperCase()}</span>
            <span>${nick}</span>
            <span style="font-size: 10px; background: rgba(255,255,255,0.1); padding: 1px 5px; border-radius: 4px;">Ур. ${lvlText}</span>
            ${obshakBadgeHtml}
          </div>
          <span style="font-size: 10px; color: var(--muted-foreground);">ID: ${uId}</span>
        </div>
        <div class="friend-stats-grid">
          <div class="stat-chip"><div class="stat-chip-lbl">Уровень</div><div class="stat-chip-val" style="color: #a78bfa;">${lvlText}</div></div>
          <div class="stat-chip"><div class="stat-chip-lbl">${gameIcon('authority', '', 'game-icon-sm')} Авторитет</div><div class="stat-chip-val" style="color: #fbbf24;">${authText}</div></div>
          ${bicepsHtml}
          <div class="stat-chip"><div class="stat-chip-lbl">${gameIcon('talents', '', 'game-icon-sm')} Таланты</div><div class="stat-chip-val" style="color: #60a5fa;">${formatNum(talents)}</div></div>
          <div class="stat-chip"><div class="stat-chip-lbl">${gameIcon('knife', '', 'game-icon-sm')} Финка</div><div class="stat-chip-val" style="color: #f87171;">${formatNum(knife)}</div></div>
          <div class="stat-chip"><div class="stat-chip-lbl">${gameIcon('poison', '', 'game-icon-sm')} Яд</div><div class="stat-chip-val" style="color: #34d399;">${formatNum(poison)}</div></div>
          <div class="stat-chip"><div class="stat-chip-lbl">${gameIcon('gunshot', '', 'game-icon-sm')} Самопал</div><div class="stat-chip-val" style="color: #fbbf24;">${formatNum(gunshot)}</div></div>
        </div>
        <div class="friend-actions">
          <button class="btn btn-primary btn-sm btn-accept-friend" data-user-id="${uId}" style="flex: 1;">${typeof renderUiSvgIcon === "function" ? renderUiSvgIcon("check", { size: 13 }) : ""} Принять</button>
          <button class="btn btn-secondary btn-sm btn-decline-friend" data-user-id="${uId}" style="flex: 1; color: var(--destructive);">${typeof renderUiSvgIcon === "function" ? renderUiSvgIcon("x", { size: 13 }) : ""} Отклонить</button>
        </div>
      `;

      const btnAccept = card.querySelector(".btn-accept-friend");
      const btnDecline = card.querySelector(".btn-decline-friend");

      const syncFriendRequestRemoval = () => {
        const curSlice = liveSlices.data.friend_requests || { success: true, requests: [], total: 0 };
        const curList = Array.isArray(curSlice.requests) ? curSlice.requests : [];
        const nextReqs = curList.filter(item => getFriendRequestKey(item) !== reqKey);
        liveSlices.data.friend_requests = { ...curSlice, requests: nextReqs, total: nextReqs.length };
        if (countEl) setTextIfChanged(countEl, nextReqs.length);
        if (badgeEl) {
          setTextIfChanged(badgeEl, nextReqs.length);
          badgeEl.style.display = nextReqs.length > 0 ? "inline-block" : "none";
        }
        return nextReqs.length;
      };

      const animateCardRemoval = () => {
        const remainingCount = syncFriendRequestRemoval();
        card.style.transition = "opacity 0.25s ease, transform 0.25s ease";
        card.style.opacity = "0";
        card.style.transform = "translateY(-6px)";
        setTimeout(() => {
          if (card.parentNode) card.remove();
          if (remainingCount === 0 && container.children.length === 0) {
            container.innerHTML = '<div style="color: var(--muted-foreground); font-size: 12px; text-align: center; padding: 16px;">Входящих заявок в друзья нет</div>';
            container.dataset.emptySig = "empty";
          }
        }, 250);
      };

      async function handleFriendRequestAction(action) {
        if (card.dataset.busy === "1") return;
        card.dataset.busy = "1";
        const targetBtn = action === "accept" ? btnAccept : btnDecline;
        const origHtml = targetBtn.innerHTML;
        btnAccept.disabled = true;
        btnDecline.disabled = true;
        targetBtn.textContent = "...";
        let removed = false;
        try {
          const endpoint = action === "accept" ? "/actions/friendship/accept" : "/actions/friendship/decline";
          const res = await apiFetch(endpoint, {
            method: "POST",
            body: JSON.stringify({ fromUserId: uId }),
          });
          if (res && res.success) {
            showToast(action === "accept" ? `Заявка от ${nick} принята` : `Заявка от ${nick} отклонена`, action === "accept" ? "success" : "info");
            removed = true;
            animateCardRemoval();
            if (action === "accept") {
              const nextCnt = res.friendsCount !== undefined ? res.friendsCount : res.friends_count;
              if (nextCnt !== undefined && nextCnt !== null) {
                const cntEl = document.getElementById("friends-total-count");
                if (cntEl) setTextIfChanged(cntEl, formatNum(nextCnt));
              }
              loadFriendsSummary({ force: true });
              loadFriendsAudit();
            }
          } else {
            const msg = (res && (res.message || res.error || res.detail)) || "Не удалось обработать заявку";
            showToast(msg, "error");
            if (res && res.remove_from_list) {
              removed = true;
              animateCardRemoval();
            }
          }
        } catch (e) {
          showToast(`Ошибка: ${e.message}`, "error");
        } finally {
          card.dataset.busy = "0";
          if (!removed) {
            btnAccept.disabled = false;
            btnDecline.disabled = false;
            targetBtn.innerHTML = origHtml;
          }
        }
      }

      btnAccept.addEventListener("click", () => handleFriendRequestAction("accept"));
      btnDecline.addEventListener("click", () => handleFriendRequestAction("decline"));

      return card;
    },
    () => { },
    '<div style="color: var(--muted-foreground); font-size: 12px; text-align: center; padding: 16px;">Входящих заявок в друзья нет</div>'
  );
}

async function loadFriendRequests() {
  const container = document.getElementById("friend-requests-list");
  if (!container) return;
  try {
    const data = await apiFetch("/friendship/requests");
    renderFriendRequestsData(data);
  } catch (err) {
    console.warn("loadFriendRequests error:", err);
  }
}

document.querySelectorAll("#audit-filter-tabs [data-audit-filter]").forEach(btn => {
  btn.addEventListener("click", () => {
    currentAuditFilter = btn.getAttribute("data-audit-filter") || "all";
    document.querySelectorAll("#audit-filter-tabs [data-audit-filter]").forEach(b => b.classList.remove("active"));
    btn.classList.add("active");
    if (liveSlices.data.friends_stats) renderFriendsAuditData(liveSlices.data.friends_stats);
  });
});

document.getElementById("audit-search-input")?.addEventListener("input", (e) => {
  currentAuditSearch = e.target.value || "";
  if (liveSlices.data.friends_stats) renderFriendsAuditData(liveSlices.data.friends_stats);
});

const _auditSortSel = document.getElementById("audit-sort-select");
if (_auditSortSel && currentAuditSort) _auditSortSel.value = currentAuditSort;
_auditSortSel?.addEventListener("change", (e) => {
  currentAuditSort = e.target.value || "damage_7d";
  currentAuditSortDir = currentAuditSort === "conversion_asc" ? "asc" : "desc";
  try {
    localStorage.setItem("prisonbot_audit_sort", currentAuditSort);
    localStorage.setItem("prisonbot_audit_sort_dir", currentAuditSortDir);
  } catch (_) { }
  updateAuditSortColumnsUI();
  if (liveSlices.data.friends_stats) renderFriendsAuditData(liveSlices.data.friends_stats);
});

document.querySelectorAll(".audit-sort-col").forEach(btn => {
  btn.addEventListener("click", () => {
    const col = btn.getAttribute("data-sort-col");
    if (col) toggleAuditColumnSort(col);
  });
});
updateAuditSortColumnsUI();

document.getElementById("btn-audit-select-candidates")?.addEventListener("click", () => {
  auditAllFriends
    .filter(f => f.status === "candidate" && !f.isWhitelisted)
    .forEach(f => auditSelectedIds.add(Number(f.userId)));
  if (liveSlices.data.friends_stats) renderFriendsAuditData(liveSlices.data.friends_stats);
});

document.getElementById("btn-audit-clear-selection")?.addEventListener("click", () => {
  auditSelectedIds.clear();
  if (liveSlices.data.friends_stats) renderFriendsAuditData(liveSlices.data.friends_stats);
});

