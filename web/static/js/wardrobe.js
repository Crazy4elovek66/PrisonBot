// ============================================================================
// 5. WARDROBE CONTROLLER & FITTING ROOM
// ============================================================================

async function loadWardrobe() {
  try {
    const data = await apiFetch("/wardrobe/overview");
    if (!data.success) return;
    wardrobeData = data;
    renderWardrobe();
  } catch (err) {
    console.warn("loadWardrobe error:", err);
  }
}

function renderWardrobe() {
  if (!wardrobeData) return;

  // Изоляция Слепого кольщика: скрываем Одежда и Хаты, оставляем только Татуировки
  const isBlindKolsik = wardrobeTab === "blind_kolsik";
  document.querySelectorAll(".wardrobe-subtab").forEach(s => {
    const sub = s.getAttribute("data-wsub");
    if (isBlindKolsik) {
      if (sub === "tattoos") {
        s.style.display = "";
        s.classList.add("active");
      } else {
        s.style.display = "none";
        s.classList.remove("active");
      }
    } else {
      s.style.display = "";
      if (sub === wardrobeSubtab) {
        s.classList.add("active");
      } else {
        s.classList.remove("active");
      }
    }
  });

  if (isBlindKolsik) {
    wardrobeSubtab = "tattoos";
  }

  // Toggle subtab views
  const isCameras = wardrobeSubtab === "cameras";
  const filtersPane = document.getElementById("wardrobe-filters-pane");
  const summaryPane = document.getElementById("wardrobe-summary-pane");
  const setsList = document.getElementById("wardrobe-sets-list");
  const camerasPane = document.getElementById("wardrobe-cameras-pane");

  if (isCameras) {
    if (filtersPane) filtersPane.style.display = "none";
    if (summaryPane) summaryPane.style.display = "none";
    if (setsList) setsList.style.display = "none";
    if (camerasPane) camerasPane.style.display = "block";
    renderWardrobeCameras();
    return;
  }

  if (filtersPane) filtersPane.style.display = "block";
  if (summaryPane) summaryPane.style.display = "block";
  if (setsList) setsList.style.display = "flex";
  if (camerasPane) camerasPane.style.display = "none";

  renderWardrobeSummary();
  renderWardrobeSets();
}

function renderWardrobeSummary() {
  // Суммарная статистика по всему гардеробу (в точности как сводная таблица @pro_prison_bot)
  const allStats = (wardrobeData && wardrobeData.summaryStats) || {};
  const totalSummary = {
    collected: { knife: 0, poison: 0, gunshot: 0, energy: 0, biceps: 0, punchChest: 0, kickBalls: 0, pokeEyes: 0, kneeEar: 0 },
    missing: { knife: 0, poison: 0, gunshot: 0, energy: 0, biceps: 0, punchChest: 0, kickBalls: 0, pokeEyes: 0, kneeEar: 0 },
    max: { knife: 0, poison: 0, gunshot: 0, energy: 0, biceps: 0, punchChest: 0, kickBalls: 0, pokeEyes: 0, kneeEar: 0 },
    special: { bossAttackLimit: { collected: 0, max: 1 }, comboSaveChance: { collected: 0, max: 5 } }
  };

  Object.values(allStats).forEach(st => {
    for (const [k, v] of Object.entries(st.collected || {})) {
      if (totalSummary.collected[k] !== undefined) totalSummary.collected[k] += Number(v);
    }
    for (const [k, v] of Object.entries(st.missing || {})) {
      if (totalSummary.missing[k] !== undefined) totalSummary.missing[k] += Number(v);
    }
    for (const [k, v] of Object.entries(st.max || {})) {
      if (totalSummary.max[k] !== undefined) totalSummary.max[k] += Number(v);
    }
  });

  const sublabel = document.getElementById("wardrobe-summary-sublabel");
  if (sublabel) {
    sublabel.textContent = "(Всего: Тату и Шмот)";
  }

  const col = totalSummary.collected || {};
  const mis = totalSummary.missing || {};
  const max = totalSummary.max || {};
  const spec = totalSummary.special || {};

  // Row Collected
  const elColKnife = document.getElementById("summ-col-knife");
  const elColPoison = document.getElementById("summ-col-poison");
  const elColGun = document.getElementById("summ-col-gunshot");
  const elColEnergy = document.getElementById("summ-col-energy");
  if (elColKnife) elColKnife.textContent = `+${formatNum(col.knife || 0)}`;
  if (elColPoison) elColPoison.textContent = `+${formatNum(col.poison || 0)}`;
  if (elColGun) elColGun.textContent = `+${formatNum(col.gunshot || 0)}`;
  if (elColEnergy) elColEnergy.textContent = `+${formatNum(col.energy || 0)}`;

  // Row Missing
  const elMisKnife = document.getElementById("summ-mis-knife");
  const elMisPoison = document.getElementById("summ-mis-poison");
  const elMisGun = document.getElementById("summ-mis-gunshot");
  const elMisEnergy = document.getElementById("summ-mis-energy");
  if (elMisKnife) elMisKnife.textContent = `+${formatNum(mis.knife || 0)}`;
  if (elMisPoison) elMisPoison.textContent = `+${formatNum(mis.poison || 0)}`;
  if (elMisGun) elMisGun.textContent = `+${formatNum(mis.gunshot || 0)}`;
  if (elMisEnergy) elMisEnergy.textContent = `+${formatNum(mis.energy || 0)}`;

  // Row Special
  const elSpecBoss = document.getElementById("summ-spec-boss-limit");
  const elSpecCombo = document.getElementById("summ-spec-combo-chance");
  const bossLim = spec.bossAttackLimit || {};
  const comboSave = spec.comboSaveChance || {};
  if (elSpecBoss) elSpecBoss.textContent = `+${bossLim.collected || 0} / ${bossLim.max || 1}`;
  if (elSpecCombo) elSpecCombo.textContent = `+${comboSave.collected || 0}% / ${comboSave.max || 5}%`;

  // Details
  const elDetBiceps = document.getElementById("summ-det-biceps");
  const elDetPunch = document.getElementById("summ-det-punch");
  const elDetKick = document.getElementById("summ-det-kick");
  const elDetPoke = document.getElementById("summ-det-poke");
  const elDetKnee = document.getElementById("summ-det-knee");
  if (elDetBiceps) elDetBiceps.textContent = `+${col.biceps || 0} / ${max.biceps || 0}`;
  if (elDetPunch) elDetPunch.textContent = `+${col.punchChest || 0} / ${max.punchChest || 0}`;
  if (elDetKick) elDetKick.textContent = `+${col.kickBalls || 0} / ${max.kickBalls || 0}`;
  if (elDetPoke) elDetPoke.textContent = `+${col.pokeEyes || 0} / ${max.pokeEyes || 0}`;
  if (elDetKnee) elDetKnee.textContent = `+${col.kneeEar || 0} / ${max.kneeEar || 0}`;
}

function renderWardrobeSets() {
  const container = document.getElementById("wardrobe-sets-list");
  if (!container || !wardrobeData) return;

  const rawSets = (wardrobeData.sets && wardrobeData.sets[wardrobeTab] && wardrobeData.sets[wardrobeTab][wardrobeSubtab]) || [];

  // Filter sets
  const filtered = rawSets.filter(s => {
    // Search query
    if (wardrobeSearchQuery) {
      const q = wardrobeSearchQuery.toLowerCase();
      const inName = (s.setName || "").toLowerCase().includes(q);
      const inDesc = (s.description || "").toLowerCase().includes(q);
      const inSrc = (s.sourceText || "").toLowerCase().includes(q);
      const inParts = (s.parts || []).some(p => (p.name || "").toLowerCase().includes(q));
      if (!inName && !inDesc && !inSrc && !inParts) return false;
    }

    // Status filter
    if (wardrobeFilterStatus === "owned" && s.ownedParts < s.totalParts) return false;
    if (wardrobeFilterStatus === "unowned" && s.ownedParts >= s.totalParts && s.totalParts > 0) return false;

    // Can buy filter
    if (wardrobeFilterCanBuy) {
      const hasCanBuyPart = (s.parts || []).some(p => p.canBuy);
      if (!hasCanBuyPart) return false;
    }

    // Bonus filter
    if (wardrobeFilterBonus !== "all") {
      const maxB = s.maxBonus || {};
      if (wardrobeFilterBonus === "special") {
        if (!maxB.bossLimit && !maxB.comboSaveChance && !maxB.punchChest && !maxB.kickBalls && !maxB.pokeEyes && !maxB.kneeEar) return false;
      } else {
        if (!maxB[wardrobeFilterBonus] || maxB[wardrobeFilterBonus] <= 0) return false;
      }
    }

    // Source filter
    if (wardrobeFilterSource !== "all") {
      if (s.sourceCategory !== wardrobeFilterSource) return false;
    }

    return true;
  });

  if (filtered.length === 0) {
    container.innerHTML = '<div style="color: var(--muted-foreground); font-size: 12px; text-align: center; padding: 24px;">По заданным фильтрам сеты не найдены</div>';
    return;
  }

  container.innerHTML = "";
  filtered.forEach(s => {
    const card = document.createElement("div");
    card.className = `wardrobe-set-card ${s.isComplete ? 'is-complete' : ''}`;

    let prefetchTimer = null;
    card.addEventListener("pointerenter", () => {
      prefetchTimer = setTimeout(() => {
        const urls = (s.parts || []).map(p => p.imageUrl || p.cardPreviewUrl || p.imageBackUrl).filter(Boolean);
        if (urls.length > 0) batchLoadAssets(urls);
      }, 120);
    });
    card.addEventListener("pointerleave", () => {
      if (prefetchTimer) clearTimeout(prefetchTimer);
    });

    const bonuses = [];
    const maxB = s.maxBonus || {};
    const colB = s.collectedBonus || {};
    ["knife", "poison", "gunshot", "energy", "biceps", "authority"].forEach(b => {
      if (maxB[b]) {
        bonuses.push(`
          <span class="set-bonus-badge ${colB[b] ? 'green' : 'gold'}">
            ${gameIcon(b, '', 'game-icon-sm')} +${formatNum(colB[b] || 0)}/${formatNum(maxB[b])}
          </span>
        `);
      }
    });

    const isAllOwned = s.totalParts > 0 && s.ownedParts === s.totalParts;
    const hasAnyEquipped = (s.parts || []).some(p => p.equipped);
    const ownedPartsList = (s.parts || []).filter(p => p.owned);

    const _escW = typeof escapeHtml === "function"
      ? escapeHtml
      : (v) => String(v ?? "").replace(/&/g, "&amp;").replace(/</g, "&lt;").replace(/>/g, "&gt;").replace(/"/g, "&quot;").replace(/'/g, "&#39;");
    card.innerHTML = `
      <div class="set-header">
        <div class="set-top-row">
          <div class="set-title-group">
            <div class="set-name">
              <span>${_escW(s.setName || 'Сет')}</span>
              ${s.isComplete ? '<span style="color: #34d399; font-size: 11px;"></span>' : ''}
            </div>
            ${s.sourceText ? `<span class="set-source-pill">${_escW(s.sourceText)}</span>` : ''}
          </div>
          <span class="set-progress-badge ${s.isComplete ? 'complete' : ''}">
            ${_escW(s.progress || '0/0')}
          </span>
        </div>

        <div class="set-bonuses-row">
          ${bonuses.join("")}
        </div>

        <div class="set-controls-row">
          <div style="display: flex; gap: 6px;">
            <button class="btn btn-primary btn-sm btn-equip-set" ${ownedPartsList.length === 0 ? 'disabled' : ''}>
              ${isAllOwned ? 'Надеть сет' : `Надеть (${ownedPartsList.length})`}
            </button>
            ${hasAnyEquipped ? '<button class="btn btn-secondary btn-sm btn-unequip-set">Снять</button>' : ''}
            <button class="btn btn-secondary btn-sm btn-preview-set" title="Примерить весь сет">
               Примерка
            </button>
          </div>
          <button class="btn btn-secondary btn-sm btn-toggle-parts" style="font-size: 11px;">
            Части (${s.totalParts}) ▼
          </button>
        </div>
      </div>

      <div class="set-parts-container" style="display: none;"></div>
    `;

    // Toggle accordion (ленивая отрисовка карточек частей)
    const toggleBtn = card.querySelector(".btn-toggle-parts");
    const partsCont = card.querySelector(".set-parts-container");
    toggleBtn?.addEventListener("click", () => {
      const isHidden = partsCont.style.display === "none";
      if (isHidden && !partsCont.hasChildNodes()) {
        renderLazySetParts(partsCont, s);
      }
      partsCont.style.display = isHidden ? "block" : "none";
      toggleBtn.textContent = isHidden ? `Части (${s.totalParts}) ▲` : `Части (${s.totalParts}) ▼`;
    });

    // Equip Set button
    card.querySelector(".btn-equip-set")?.addEventListener("click", async (ev) => {
      const btn = ev.currentTarget;
      const isTattoos = wardrobeSubtab === "tattoos";
      const kind = isTattoos ? "tattoo_set" : "clothing_set";
      const idKey = isTattoos ? "tattooId" : "clothingId";
      const zonesMap = {};
      ownedPartsList.forEach(p => {
        zonesMap[String(p.zone)] = {
          [idKey]: p.id,
          imageUrl: p.rawImageUrl || p.imageUrl,
        };
      });
      if (Object.keys(zonesMap).length === 0) {
        showToast("Нет собранных частей для надевания", "error");
        return;
      }
      const prevText = btn ? btn.textContent : "";
      if (btn) {
        btn.disabled = true;
        btn.textContent = "Применяем...";
      }
      try {
        const res = await apiFetch("/actions/wardrobe/equip", {
          method: "POST",
          body: JSON.stringify({ kind, setName: s.setName, zonesMap }),
        });
        if (res && res.ok !== false && res.success !== false) {
          showToast(res.message || `Сет «${s.setName}» надет!`, "success");
        } else {
          showToast(res?.message || `Не удалось надеть сет «${s.setName}»`, "error");
        }
        await loadWardrobe();
        loadProfile();
      } catch (e) {
        showToast(`Ошибка: ${e.message}`, "error");
      } finally {
        if (btn) {
          btn.disabled = false;
          btn.textContent = prevText;
        }
      }
    });

    // Unequip Set button
    card.querySelector(".btn-unequip-set")?.addEventListener("click", async () => {
      const equippedParts = (s.parts || []).filter(p => p.equipped);
      try {
        const kind = wardrobeSubtab === "tattoos" ? "tattoo" : "clothing";
        for (const p of equippedParts) {
          await apiFetch("/actions/wardrobe/equip", {
            method: "POST",
            body: JSON.stringify({ kind, action: "unequip", zone: p.zone }),
          });
        }
        showToast(`Сет «${s.setName}» снят`, "info");
        loadWardrobe();
        loadProfile();
      } catch (e) {
        showToast(`Ошибка: ${e.message}`, "error");
      }
    });

    // Preview Set in Fitting Room
    card.querySelector(".btn-preview-set")?.addEventListener("click", () => {
      openFittingRoom({ type: "set", set: s, kind: wardrobeSubtab });
    });

    container.appendChild(card);
  });
}

function renderLazySetParts(partsCont, s) {
  const _escW = typeof escapeHtml === "function"
    ? escapeHtml
    : (v) => String(v ?? "").replace(/&/g, "&amp;").replace(/</g, "&lt;").replace(/>/g, "&gt;").replace(/"/g, "&quot;").replace(/'/g, "&#39;");
  partsCont.innerHTML = `
    <div class="set-parts-grid">
      ${(s.parts || []).map(p => `
        <div class="set-part-card ${!p.owned ? 'dim' : ''}" data-part-id="${_escW(p.id)}">
          <div class="part-thumb-wrap" title="Нажмите для примерки">
            ${p.cardPreviewUrl || p.imageUrl ? `<img src="${_escW(p.cardPreviewUrl || p.imageUrl)}" class="part-thumb-img" alt="${_escW(p.name)}" loading="lazy" decoding="async" referrerpolicy="no-referrer">` : ''}
            ${p.equipped ? '<span class="part-status-badge equipped"></span>' : (p.owned ? '<span class="part-status-badge owned"></span>' : '')}
          </div>
          <div class="part-name" title="${_escW(p.name)}">${_escW(p.name)}</div>
          <div class="part-bonus-text">
            ${renderItemStatBadges(p.bonuses, true)}
          </div>
          <div style="margin-top: 4px;">
            ${p.equipped ? `
              <button class="btn btn-secondary btn-sm btn-part-action" data-action="unequip" data-id="${p.id}" data-zone="${p.zone}" style="width: 100%; font-size: 10px; padding: 2px 4px;">
                Снять
              </button>
            ` : (p.owned ? `
              <button class="btn btn-primary btn-sm btn-part-action" data-action="equip" data-id="${p.id}" data-zone="${p.zone}" data-img="${p.rawImageUrl || p.imageUrl || ''}" style="width: 100%; font-size: 10px; padding: 2px 4px;">
                Надеть
              </button>
            ` : (p.canBuy ? `
              <button class="btn btn-sm btn-part-buy" data-id="${p.id}" style="width: 100%; font-size: 10px; padding: 2px 4px; background: rgba(251, 191, 36, 0.15); border-color: #fbbf24; color: #fbbf24;">
                Купить ${p.price} ${gameIcon(p.currency, '', 'game-icon-sm')}
              </button>
            ` : `
              <span style="font-size: 9px; color: var(--muted-foreground); text-align: center; display: block;">Недоступно</span>
            `))}
          </div>
        </div>
      `).join("")}
    </div>
  `;

  // Навешиваем слушатели на кнопки части
  partsCont.querySelectorAll(".btn-part-action").forEach(btn => {
    btn.addEventListener("click", async (e) => {
      e.stopPropagation();
      const action = btn.getAttribute("data-action");
      const itemId = btn.getAttribute("data-id");
      const zone = btn.getAttribute("data-zone");
      const imageUrl = btn.getAttribute("data-img") || "";
      const kind = wardrobeSubtab === "tattoos" ? "tattoo" : "clothing";
      try {
        const res = await apiFetch("/actions/wardrobe/equip", {
          method: "POST",
          body: JSON.stringify({ kind, action, id: parseInt(itemId), zone: parseInt(zone), imageUrl }),
        });
        if (res && res.ok !== false && res.success !== false) {
          showToast(res.message || (action === "equip" ? "Предмет надет" : "Предмет снят"), "success");
        } else {
          showToast(res?.message || "Не удалось применить предмет", "error");
        }
        await loadWardrobe();
        loadProfile();
      } catch (err) {
        showToast(`Ошибка: ${err.message}`, "error");
      }
    });
  });

  partsCont.querySelectorAll(".btn-part-buy").forEach(btn => {
    btn.addEventListener("click", async (e) => {
      e.stopPropagation();
      const itemId = btn.getAttribute("data-id");
      const kind = wardrobeSubtab === "tattoos" ? "tattoo" : "clothing";
      if (typeof showInAppConfirm === "function") {
        const ans = await showInAppConfirm({
          title: "Подтверждение",
          message: "Купить этот предмет?",
          confirmText: "Купить",
        });
        if (!ans || !ans.confirmed) return;
      }
      try {
        const res = await apiFetch("/actions/wardrobe/buy", {
          method: "POST",
          body: JSON.stringify({ kind, id: parseInt(itemId) }),
        });
        if (res.success) {
          showToast("Предмет успешно куплен!", "success");
          loadWardrobe();
          loadProfile();
        }
      } catch (err) {
        showToast(`Ошибка покупки: ${err.message}`, "error");
      }
    });
  });

  partsCont.querySelectorAll(".part-thumb-wrap").forEach(thumb => {
    thumb.addEventListener("click", () => {
      const partCard = thumb.closest(".set-part-card");
      const pid = parseInt(partCard.getAttribute("data-part-id"));
      const part = (s.parts || []).find(p => p.id === pid);
      if (part) {
        openFittingRoom({ type: "item", item: part, kind: wardrobeSubtab });
      }
    });
  });
}

function renderWardrobeCameras() {
  const container = document.getElementById("wardrobe-cameras-grid");
  if (!container || !wardrobeData) return;

  const cameras = wardrobeData.cameras || [];
  const ownedCount = wardrobeData.ownedCamerasCount || 0;
  const totalCount = wardrobeData.totalCamerasCount || cameras.length;
  const pct = totalCount > 0 ? Math.round((ownedCount / totalCount) * 100) : 0;

  const progText = document.getElementById("cameras-progress-text");
  const progFill = document.getElementById("cameras-progress-fill");
  if (progText) progText.textContent = `${ownedCount} / ${totalCount}`;
  if (progFill) progFill.style.width = `${pct}%`;

  container.innerHTML = "";
  const _escW = typeof escapeHtml === "function"
    ? escapeHtml
    : (v) => String(v ?? "").replace(/&/g, "&amp;").replace(/</g, "&lt;").replace(/>/g, "&gt;").replace(/"/g, "&quot;").replace(/'/g, "&#39;");
  cameras.forEach(cam => {
    const card = document.createElement("div");
    card.className = `camera-card ${cam.equipped ? 'equipped' : ''}`;
    card.innerHTML = `
      <div class="camera-thumb-wrap" title="Нажмите для примерки">
        ${cam.imageUrl ? `<img src="${_escW(cam.imageUrl)}" class="camera-thumb-img" alt="${_escW(cam.name)}" loading="lazy" decoding="async" referrerpolicy="no-referrer">` : ''}
        ${cam.equipped ? '<span class="part-status-badge equipped" style="top:4px;right:4px;">Выбрана</span>' : ''}
      </div>
      <div class="camera-details">
        <div class="camera-name">${_escW(cam.name)}</div>
        <div style="margin-top: 6px;">
          ${cam.equipped ? `
            <button class="btn btn-secondary btn-sm" disabled style="width: 100%; font-size: 11px;">Выбрана</button>
          ` : (cam.owned ? `
            <button class="btn btn-primary btn-sm btn-select-camera" data-id="${cam.id}" style="width: 100%; font-size: 11px;">
              Выбрать
            </button>
          ` : (cam.price > 0 ? `
            <button class="btn btn-sm btn-buy-camera" data-id="${cam.id}" style="width: 100%; font-size: 11px; background: rgba(251, 191, 36, 0.15); border-color: #fbbf24; color: #fbbf24;">
              Купить (${cam.price} ${gameIcon(cam.currency, '', 'game-icon-sm')})
            </button>
          ` : `
            <button class="btn btn-secondary btn-sm" disabled style="width: 100%; font-size: 11px;">Недоступна</button>
          `))}
        </div>
      </div>
    `;

    card.querySelector(".camera-thumb-wrap")?.addEventListener("click", () => {
      openFittingRoom({ type: "camera", camera: cam });
    });

    card.querySelector(".btn-select-camera")?.addEventListener("click", async () => {
      try {
        const res = await apiFetch("/actions/wardrobe/equip", {
          method: "POST",
          body: JSON.stringify({ kind: "camera", id: cam.id }),
        });
        if (res.success) {
          showToast(`Хата «${cam.name}» выбрана!`, "success");
          loadWardrobe();
          loadProfile();
        }
      } catch (e) {
        showToast(`Ошибка: ${e.message}`, "error");
      }
    });

    card.querySelector(".btn-buy-camera")?.addEventListener("click", async () => {
      if (typeof showInAppConfirm === "function") {
        const ans = await showInAppConfirm({
          title: "Подтверждение",
          message: `Купить хату «${cam.name}»?`,
          confirmText: "Купить",
        });
        if (!ans || !ans.confirmed) return;
      }
      try {
        const res = await apiFetch("/actions/wardrobe/buy", {
          method: "POST",
          body: JSON.stringify({ kind: "camera", id: cam.id }),
        });
        if (res.success) {
          showToast(`Хата «${cam.name}» успешно куплена!`, "success");
          loadWardrobe();
          loadProfile();
        }
      } catch (e) {
        showToast(`Ошибка покупки: ${e.message}`, "error");
      }
    });

    container.appendChild(card);
  });
}

// ============================================================================
// FITTING ROOM MODAL & CANVAS RENDERER
// ============================================================================

