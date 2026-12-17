// --- 4.3 Live Boss (Боссы) ---
function renderBossData(data) {
  if (!data || !data.success) return;
  liveSlices.data.boss = data;
  bossData = data;
  if (data.bosses && Array.isArray(data.bosses)) {
    bossCatalog = data.bosses;
    bossCatalogMap = new Map(bossCatalog.map(b => [String(b.id), b.name]));
  }
  const session = data.session;
  const activeCard = document.getElementById("boss-active-card");
  const claimBtn = document.getElementById("btn-boss-claim");
  const manualAttackCard = document.getElementById("boss-manual-attack-card") || document.getElementById("boss-single-attack-card");
  const slotTop = document.getElementById("boss-attack-slot-top");
  const slotBottom = document.getElementById("boss-attack-slot-bottom");

  const idleTalentsCard = document.getElementById("boss-talents-idle-card");
  if (session && session.currentHp > 0) {
    if (activeCard) activeCard.style.display = "block";
    if (idleTalentsCard) idleTalentsCard.style.display = "none";
    window._bossBattleActive = true;
    if (manualAttackCard && slotBottom && manualAttackCard.parentElement !== slotBottom) {
      slotBottom.appendChild(manualAttackCard);
    }
    if (manualAttackCard) manualAttackCard.style.display = "block";

    const bossTitleEl = document.getElementById("boss-title");
    const bossTitleTextEl = document.getElementById("boss-title-text");
    const bossName = String(session.title || session.bossName || ("Босс #" + session.bossId));
    if (bossTitleTextEl) {
      setTextIfChanged(bossTitleTextEl, bossName);
    } else if (bossTitleEl) {
      let titleSpan = bossTitleEl.querySelector("#boss-title-text, .boss-title-text");
      if (!titleSpan) {
        bossTitleEl.innerHTML = `<img class="boss-battle-icon" src="${resolveAppAssetUrl("assets/icons/boss.webp")}" alt="Босс"> <span class="boss-title-text"></span>`;
        titleSpan = bossTitleEl.querySelector(".boss-title-text");
      }
      if (titleSpan) setTextIfChanged(titleSpan, bossName);
    }
    const bossModes = {
      pacansky: "Пацанский",
      blotnoy: "Блатной",
      avtoritetny: "Авторитетный",
      vorovskoy: "Воровской",
      odin: "В одного",
      brigade: "Бригадный",
    };
    const isSoloBattle = Boolean(data.isSolo || session.isSolo || String(session.mode || "").toLowerCase() === "odin");
    const modeLabel = bossModes[session.mode] || session.mode || "Пацанский";
    const modeBadgeEl = document.getElementById("boss-mode-badge");
    if (modeBadgeEl) {
      if (isSoloBattle) {
        modeBadgeEl.innerHTML = `<img src="${resolveAppAssetUrl("/static/assets/icons/icon_Solo.png")}" class="game-icon-xs" alt="В одного" style="vertical-align: -2px; margin-right: 4px;">Режим: В одного (Соло)`;
      } else {
        setTextIfChanged(modeBadgeEl, `Режим: ${modeLabel}`);
      }
    }

    const sessKey = String(session.sessionId || session.bossId || "");
    let curHp = Number(session.currentHp || 0);
    const maxHp = Math.max(1, Number(session.maxHp || 1));
    if (sessKey && window._lastBossHpGuard && window._lastBossHpGuard.key === sessKey) {
      if (curHp > window._lastBossHpGuard.hp) {
        curHp = window._lastBossHpGuard.hp;
      }
    }
    if (sessKey) {
      window._lastBossHpGuard = { key: sessKey, hp: curHp };
    }
    const hpPct = Math.max(0, Math.min(100, Math.round((curHp / maxHp) * 100)));

    setTextIfChanged(document.getElementById("boss-hp-numbers"), `${formatNum(curHp)} / ${formatNum(maxHp)}`);
    setTextIfChanged(document.getElementById("boss-hp-percent"), `${hpPct}%`);
    setWidthIfChanged(document.getElementById("boss-hp-fill"), `${hpPct}%`);
    setTextIfChanged(document.getElementById("boss-personal-damage"), formatNum(session.personalDamage || 0));

    if (claimBtn) {
      claimBtn.style.display = data.hasReward ? "inline-flex" : "none";
    }
  } else {
    if (activeCard) activeCard.style.display = "none";
    if (idleTalentsCard) idleTalentsCard.style.display = "block";
    window._bossBattleActive = false;
    window._lastBossHpGuard = null;
    const bossTitleTextEl = document.getElementById("boss-title-text");
    if (bossTitleTextEl) setTextIfChanged(bossTitleTextEl, "Поиск активного рейда...");
    if (manualAttackCard && slotTop && manualAttackCard.parentElement !== slotTop) {
      slotTop.appendChild(manualAttackCard);
    }
    if (manualAttackCard) manualAttackCard.style.display = "block";
  }
  if (window._lastTalentsState) {
    renderBossTalentsWidget(window._lastTalentsState);
  }

  const wepDmgs = data.weaponDamages || {};
  const setDmg = (id, val) => {
    const el = document.getElementById(id);
    if (!el) return;
    const valNode = el.querySelector(".weapon-dmg-val");
    if (valNode) {
      const nextText = String(val);
      if (valNode.textContent !== nextText) valNode.textContent = nextText;
      return;
    }
    const html = `${typeof renderUiIcon === 'function' ? renderUiIcon('sword', 16) : ''}<span class="weapon-dmg-val">${val}</span>`;
    if (el.innerHTML !== html) el.innerHTML = html;
  };
  setDmg("boss-poison-damage", wepDmgs.poison || 250);
  setDmg("boss-gunshot-damage", wepDmgs.gunshot || 60);
  setDmg("boss-knife-damage", wepDmgs.knife || 30);

  updateMeleeTimers();
  try {
    if (botConfig) updateBossQueueUI(botConfig.boss_targets || []);
  } catch (err) {
    console.warn("updateBossQueueUI error in renderBossData:", err);
  }
  loadBossPresets();
}

async function loadBoss(force = false) {
  try {
    const data = await apiFetch(force ? "/live/boss?force=true" : "/live/boss");
    renderBossData(data);
    if (!window._lastTalentsState || Date.now() - (window._lastTalentsFetchTs || 0) > 10000) {
      loadTalents();
    }
  } catch (err) {
    console.warn("loadBoss error:", err);
  }
}

function updateMeleeTimers() {
  if (!bossData || !bossData.meleeTimestamps) return;
  const nowSec = getSyncedNowMs() / 1000;

  const attacks = [
    { key: "punchChest", timeKey: "lastPunchChestTime", cdKey: "punchChestCooldownSec" },
    { key: "kickBalls", timeKey: "lastKickBallsTime", cdKey: "kickBallsCooldownSec" },
    { key: "pokeEyes", timeKey: "lastPokeEyesTime", cdKey: "pokeEyesCooldownSec" },
    { key: "kneeEar", timeKey: "lastKneeEarTime", cdKey: "kneeEarCooldownSec" },
  ];

  attacks.forEach(att => {
    const timerEl = document.getElementById(`timer-${att.key}`);
    const btnEl = document.querySelector(`.btn-melee-hit[data-weapon="${att.key}"]`);
    if (!timerEl) return;

    const lastTimeStr = bossData.meleeTimestamps[att.timeKey];
    const cdSec = (bossData.cooldowns && bossData.cooldowns[att.cdKey]) || 28800;

    if (!lastTimeStr) {
      timerEl.textContent = "Готов!";
      timerEl.className = "attack-timer attack-ready";
      if (btnEl) btnEl.disabled = false;
      return;
    }

    const lastSec = new Date(lastTimeStr).getTime() / 1000;
    const diff = (lastSec + cdSec) - nowSec;

    if (diff <= 0) {
      timerEl.textContent = "Готов!";
      timerEl.className = "attack-timer attack-ready";
      if (btnEl) btnEl.disabled = false;
    } else {
      timerEl.textContent = formatCountdown(diff);
      timerEl.className = "attack-timer";
      if (btnEl) btnEl.disabled = true;
    }
  });

  // Boss remaining timer
  const bossTimerEl = document.getElementById("boss-timer");
  if (bossTimerEl && bossData.session?.endsAt) {
    const endsSec = new Date(bossData.session.endsAt).getTime() / 1000;
    const diff = endsSec - nowSec;
    bossTimerEl.textContent = diff > 0 ? formatCountdown(diff) : "Бой завершен";
  }
}

// --- 4.4 Live Prisons (Ходки и Мастера) ---
let _prisonsLoadSeq = 0;
let _prisonTargetLockSeq = 0;
let _prisonTargetPending = false;
let _masterTargetLockSeq = 0;
let _masterTargetPending = false;

function renderPrisonsData(data) {
  if (!data || !data.success) return;
  liveSlices.data.prisons = data;
  prisonsData = data;
  if (!_prisonTargetPending && data.targetId !== undefined && data.targetId !== null) {
    currentPrisonId = Number(data.targetId) || 1;
  }
  currentIsDay = Boolean(data.isDay);

  const btnDay = document.getElementById("btn-shift-day");
  const btnNight = document.getElementById("btn-shift-night");
  if (btnDay && btnNight) {
    btnDay.className = currentIsDay ? "btn btn-sm btn-primary" : "btn btn-sm btn-secondary";
    btnNight.className = currentIsDay ? "btn btn-sm btn-secondary" : "btn btn-sm btn-primary";
  }

  const currentPrison = (data.prisons || []).find(p => p.id === currentPrisonId);
  const pName = currentPrison?.name || `Тюрьма #${currentPrisonId}`;
  setTextIfChanged(document.getElementById("current-prison-name"), ` ${pName}`);

  const cps = data.checkpoints || [];
  const stateObj = (data.state && typeof data.state === "object" && data.state.data) ? data.state.data : (data.state || {});
  const pInfo = data.progressInfo || null;

  const totalCps = pInfo ? Number(pInfo.totalCheckpoints || 0) : cps.length;
  const completedCps = pInfo
    ? Number(pInfo.completedCheckpoints || 0)
    : Number((currentIsDay ? stateObj.dayCurrentCheckpoint : stateObj.nightCurrentCheckpoint) || 0);
  const currentClicks = pInfo
    ? Number(pInfo.currentClicks || 0)
    : Number((currentIsDay ? stateObj.dayClicksInCheckpoint : stateObj.nightClicksInCheckpoint) || 0);

  let reqClicks = pInfo ? Number(pInfo.requiredClicks || 1) : 1;
  let energyCost = pInfo ? Number(pInfo.energyCost || 5) : 5;
  if (!pInfo && totalCps > 0) {
    const activeIdx = Math.min(Math.max(completedCps, 0), totalCps - 1);
    const activeCp = cps[activeIdx] || {};
    reqClicks = Number(activeCp.clicksRequired || 1);
    energyCost = Number(activeCp.energyCost || 5);
  }

  let cpPct = 0;
  let cpText = "0 / 0";
  if (pInfo && typeof pInfo.progressPercent === "number") {
    cpPct = Math.max(0, Math.min(100, Math.round(pInfo.progressPercent * 10) / 10));
  } else if (totalCps > 0) {
    if (completedCps >= totalCps) {
      cpPct = 100;
    } else {
      cpPct = Math.max(0, Math.min(100, Math.round(((completedCps + (currentClicks / Math.max(reqClicks, 1))) / totalCps) * 1000) / 10));
    }
  }
  if (totalCps > 0) {
    const curStage = Math.min(totalCps, completedCps + 1);
    const shiftWord = currentIsDay ? "День" : "Ночь";
    cpText = `${shiftWord} ${curStage} / ${totalCps} (шаг ${currentClicks}/${reqClicks})`;
  }

  setTextIfChanged(document.getElementById("prison-checkpoint-text"), cpText);
  setTextIfChanged(document.getElementById("prison-checkpoint-percent"), `${cpPct}%`);
  setWidthIfChanged(document.getElementById("prison-checkpoint-fill"), `${cpPct}%`);

  const workOneBtn = document.getElementById("btn-prison-work-one");
  if (workOneBtn) {
    setTextIfChanged(workOneBtn, `Выполнить 1 действие ( ${energyCost})`);
  }

  if (!_masterTargetPending && data.targetMasterId) {
    currentMasterId = Number(data.targetMasterId);
  }
  renderPrisonsGrid(data.prisons || []);
  renderMastersSection(data.masters || []);
}

async function loadPrisons(opts = {}) {
  const reqSeq = ++_prisonsLoadSeq;
  try {
    const q = opts.force ? "?force=1" : "";
    const data = await apiFetch(`/live/prisons${q}`);
    if (reqSeq !== _prisonsLoadSeq) return;
    renderPrisonsData(data);
  } catch (err) {
    console.warn("loadPrisons error:", err);
  }
}

const _prisonsEnergyCache = {};
const _mastersEnergyCache = {};
let currentMasterId = 1;

function _stabilizePrisonEnergy(p) {
  if (!p || p.id == null) return p;
  const pid = Number(p.id);
  const prev = _prisonsEnergyCache[pid] || {};
  const dFull = Number(p.day_full_energy || 0) > 0 ? Number(p.day_full_energy) : Number(prev.day_full_energy || 0);
  const nFull = Number(p.night_full_energy || 0) > 0 ? Number(p.night_full_energy) : Number(prev.night_full_energy || 0);
  const dRem = Number(p.day_full_energy || 0) > 0 ? Number(p.day_remaining_energy || 0) : Number(prev.day_remaining_energy || 0);
  const nRem = Number(p.night_full_energy || 0) > 0 ? Number(p.night_remaining_energy || 0) : Number(prev.night_remaining_energy || 0);
  if (dFull > 0 || nFull > 0) {
    _prisonsEnergyCache[pid] = {
      day_full_energy: dFull,
      night_full_energy: nFull,
      day_remaining_energy: dRem,
      night_remaining_energy: nRem,
    };
  }
  return Object.assign({}, p, {
    day_full_energy: dFull,
    night_full_energy: nFull,
    day_remaining_energy: dRem,
    night_remaining_energy: nRem,
  });
}

function _stabilizeMasterEnergy(m) {
  if (!m || m.id == null) return m;
  const mid = Number(m.id);
  const prev = _mastersEnergyCache[mid] || {};
  const fullE = Number(m.full_cycle_energy || 0) > 0 ? Number(m.full_cycle_energy) : Number(prev.full_cycle_energy || 0);
  const remE = Number(m.full_cycle_energy || 0) > 0 ? Number(m.remaining_cycle_energy || 0) : Number(prev.remaining_cycle_energy || 0);
  const stepE = Number(m.step_energy || 0) > 0 ? Number(m.step_energy) : Number(prev.step_energy || 0);
  if (fullE > 0) {
    _mastersEnergyCache[mid] = {
      full_cycle_energy: fullE,
      remaining_cycle_energy: remE,
      step_energy: stepE,
    };
  }
  return Object.assign({}, m, {
    full_cycle_energy: fullE,
    remaining_cycle_energy: remE,
    step_energy: stepE,
  });
}

function renderPrisonsGrid(prisons) {
  const container = document.getElementById("prisons-catalog-grid");
  if (!container) return;
  const stablePrisons = (prisons || []).map(_stabilizePrisonEnergy);

  const patchTile = (tile, p) => {
    const isSelected = Number(p.id) === Number(currentPrisonId);
    const isUnlocked = p.isUnlocked !== false;
    tile.className = `prison-tile ${isSelected ? 'selected' : ''} ${!isUnlocked ? 'locked' : ''}`;
    tile.setAttribute("data-prison-id", String(p.id));
    setTextIfChanged(tile.querySelector(".prison-tile-name"), p.name || `Тюрьма #${p.id}`);
    const pLockEl = tile.querySelector(".prison-tile-lock");
    if (pLockEl) {
      const pLockHtml = isUnlocked ? "" : (typeof renderUiSvgIcon === "function" ? renderUiSvgIcon("lock", { size: 12 }) : "");
      if (pLockEl.innerHTML !== pLockHtml) pLockEl.innerHTML = pLockHtml;
    }
    const unlockReq = p.unlockRequirement || p.unlock_requirement || (p.requiredLevel ? `Требуется ур. ${p.requiredLevel}` : "Пройдите предыдущую тюрьму");
    const runsInfo = isUnlocked
      ? `День: ${p.dayRuns || 0}  |   Ночь: ${p.nightRuns || 0}`
      : ` ${unlockReq}`;
    setTextIfChanged(tile.querySelector(".prison-tile-meta"), runsInfo);
    const energyEl = tile.querySelector(".prison-tile-energy");
    if (energyEl) {
      if (isUnlocked && (p.day_full_energy > 0 || p.night_full_energy > 0)) {
        const dTxt = p.day_full_energy > 0 ? `День: ${formatNum(p.day_full_energy)}` : "День: -";
        const nTxt = p.night_full_energy > 0 ? `Ночь: ${formatNum(p.night_full_energy)}` : "Ночь: -";
        const energyHtml = `${gameIcon("energy", "${typeof renderUiIcon === 'function' ? renderUiIcon('zap', 14) : ''}", "game-icon-sm")} <span>${dTxt} / ${nTxt}</span>`;
        if (energyEl.innerHTML !== energyHtml) energyEl.innerHTML = energyHtml;
        energyEl.title = `Полный круг: День ${p.day_full_energy || 0} (осталось ${p.day_remaining_energy || 0}), Ночь ${p.night_full_energy || 0} (осталось ${p.night_remaining_energy || 0})`;
        energyEl.style.display = "flex";
      } else {
        energyEl.style.display = "none";
      }
    }
  };

  reconcileKeyedList(
    container,
    stablePrisons,
    p => p.id,
    p => `${p.id}|${p.name}|${Number(p.id) === Number(currentPrisonId)}|${p.isUnlocked !== false}|${p.unlockRequirement || p.unlock_requirement || p.requiredLevel || ''}|${p.dayRuns || 0}|${p.nightRuns || 0}|${p.day_full_energy || 0}|${p.night_full_energy || 0}`,
    p => {
      const tile = document.createElement("div");
      tile.setAttribute("data-prison-id", String(p.id));
      tile.innerHTML = `
        <div style="display: flex; justify-content: space-between; align-items: center;">
          <span class="prison-tile-name" style="font-weight: 700; font-size: 12px; color: #fff;"></span>
          <span class="prison-tile-lock"></span>
        </div>
        <div class="prison-tile-meta" style="font-size: 10px; color: var(--muted-foreground);"></div>
        <div class="prison-tile-energy" style="display: none; align-items: center; gap: 4px; font-size: 10px; color: #fbbf24; margin-top: 2px;"></div>
      `;
      tile.addEventListener("click", async () => {
        if (tile.classList.contains("locked")) return;
        const mySeq = ++_prisonTargetLockSeq;
        _prisonTargetPending = true;
        currentPrisonId = Number(p.id);
        renderPrisonsGrid(prisonsData.prisons || stablePrisons);
        try {
          const patchRes = await apiFetch("/config", {
            method: "PATCH",
            body: JSON.stringify({ prison_target_id: p.id }),
          });
          if (patchRes && patchRes.config) {
            botConfig = patchRes.config;
            currentPrisonId = Number(patchRes.config.prison_target_id || p.id);
          }
          showToast(`Выбрана тюрьма: ${p.name}`, "info");
        } catch (err) {
          showToast(`Ошибка выбора тюрьмы: ${err.message}`, "error");
        } finally {
          if (mySeq === _prisonTargetLockSeq) _prisonTargetPending = false;
        }
        loadPrisons({ force: true });
      });
      patchTile(tile, p);
      return tile;
    },
    (tile, p) => patchTile(tile, p),
    '<div style="color: var(--muted-foreground); font-size: 11px;">Нет доступных тюрем</div>'
  );
}

let _mastersCatalogCache = [];

function updateSelectedMasterCard() {
  const m = (_mastersCatalogCache || []).find(item => Number(item.id) === Number(currentMasterId)) || _mastersCatalogCache[0];
  const nameEl = document.getElementById("current-master-name");
  const subEl = document.getElementById("current-master-subtitle");
  const progTextEl = document.getElementById("master-progress-text");
  const progPctEl = document.getElementById("master-progress-percent");
  const progFillEl = document.getElementById("master-progress-fill");
  const infoEl = document.getElementById("master-cycle-energy-info");
  const trainBtn = document.getElementById("btn-master-train");

  if (!m) {
    if (infoEl) infoEl.style.display = "none";
    return;
  }

  const lvl = Number(m.level || 0);
  const fullE = Number(m.full_cycle_energy || 0);
  const remE = Number(m.remaining_cycle_energy || 0);
  const stepE = Number(m.step_energy || 2);
  const stepCur = Number(m.step_current || 0);
  const stepTot = Number(m.step_total || 0);
  const pct = Number(m.progress_pct || 0);
  const isLocked = Boolean(m.locked);

  setTextIfChanged(nameEl, ` ${m.name || 'Мастер #' + m.id} (ур. ${lvl})`);
  if (subEl) {
    setTextIfChanged(subEl, m.description || (isLocked ? (m.unlock_requirement || "Мастер закрыт") : "Тренировка характеристик у мастера"));
  }
  setTextIfChanged(progTextEl, stepTot > 0 ? `Круг ур. ${lvl} (шаг ${Math.min(stepTot, stepCur + 1)}/${stepTot})` : `Круг ур. ${lvl}`);
  setTextIfChanged(progPctEl, `${pct}%`);
  setWidthIfChanged(progFillEl, `${pct}%`);

  if (trainBtn) {
    setTextIfChanged(trainBtn, `Тренироваться ( ${stepE})`);
    trainBtn.disabled = isLocked;
  }
  const drainBtn = document.getElementById("btn-master-drain");
  if (drainBtn) drainBtn.disabled = isLocked;

  if (infoEl) {
    if (fullE > 0) {
      const remPart = remE < fullE ? ` (осталось ${formatNum(remE)})` : "";
      infoEl.innerHTML = `${gameIcon("energy", "${typeof renderUiIcon === 'function' ? renderUiIcon('zap', 14) : ''}", "game-icon-sm")} <span>Полный круг: <b>${formatNum(fullE)}</b> эн.${remPart}</span>`;
      infoEl.style.display = "flex";
    } else if (isLocked) {
      infoEl.innerHTML = `<span style="color: var(--muted-foreground);">${typeof renderUiIcon === 'function' ? renderUiIcon('lock', 14) : ''} ${m.unlock_requirement || "Мастер пока закрыт"}</span>`;
      infoEl.style.display = "flex";
    } else {
      infoEl.style.display = "none";
    }
  }
}

function renderMastersGrid(masters) {
  const container = document.getElementById("masters-catalog-grid");
  if (!container) return;

  const patchTile = (tile, m) => {
    const isSelected = Number(m.id) === Number(currentMasterId);
    const isUnlocked = m.locked !== true;
    const lvl = Number(m.level || 0);
    const pct = Number(m.progress_pct || 0);
    const fullE = Number(m.full_cycle_energy || 0);
    const stepE = Number(m.step_energy || 0);
    const unlockReq = m.unlock_requirement || `Заверши круг у мастера #${Math.max(1, Number(m.id) - 1)}`;

    tile.className = `master-tile ${isSelected ? 'selected' : ''} ${!isUnlocked ? 'locked' : ''}`;
    tile.setAttribute("data-master-id", String(m.id));
    setTextIfChanged(tile.querySelector(".master-tile-name"), m.name || `Мастер #${m.id}`);
    const mLockEl = tile.querySelector(".master-tile-lock");
    if (mLockEl) {
      const mLockHtml = isUnlocked ? "" : (typeof renderUiSvgIcon === "function" ? renderUiSvgIcon("lock", { size: 12 }) : "");
      if (mLockEl.innerHTML !== mLockHtml) mLockEl.innerHTML = mLockHtml;
    }

    const metaTxt = isUnlocked
      ? `Ур. ${lvl} • ${pct}%`
      : ` ${unlockReq}`;
    setTextIfChanged(tile.querySelector(".master-tile-meta"), metaTxt);

    const energyEl = tile.querySelector(".master-tile-energy");
    if (energyEl) {
      if (fullE > 0) {
        const stepPart = stepE > 0 ? ` • шаг: ${stepE}` : "";
        energyEl.innerHTML = `${gameIcon("energy", "${typeof renderUiIcon === 'function' ? renderUiIcon('zap', 14) : ''}", "game-icon-sm")} <span>Полный круг: ${formatNum(fullE)}${stepPart}</span>`;
        energyEl.title = `Полный круг: ${fullE} эн. (осталось ${m.remaining_cycle_energy || 0})`;
        energyEl.style.display = "flex";
      } else {
        energyEl.style.display = "none";
      }
    }
  };

  reconcileKeyedList(
    container,
    masters,
    m => m.id,
    m => `${m.id}|${m.name}|${Number(m.id) === Number(currentMasterId)}|${m.locked === true}|${m.level || 0}|${m.progress_pct || 0}|${m.full_cycle_energy || 0}|${m.step_energy || 0}`,
    m => {
      const tile = document.createElement("div");
      tile.setAttribute("data-master-id", String(m.id));
      tile.innerHTML = `
        <div style="display: flex; justify-content: space-between; align-items: center; gap: 4px;">
          <span class="master-tile-name" style="font-weight: 700; font-size: 12px; color: #fff;"></span>
          <span class="master-tile-lock"></span>
        </div>
        <div class="master-tile-meta" style="font-size: 10px; color: var(--muted-foreground);"></div>
        <div class="master-tile-energy" style="display: none; align-items: center; gap: 4px; font-size: 10px; color: #fbbf24; margin-top: 2px;"></div>
      `;
      tile.addEventListener("click", async () => {
        if (tile.classList.contains("locked")) return;
        const mySeq = ++_masterTargetLockSeq;
        _masterTargetPending = true;
        currentMasterId = Number(m.id);
        updateSelectedMasterCard();
        renderMastersGrid(_mastersCatalogCache);
        try {
          const patchRes = await apiFetch("/config", {
            method: "PATCH",
            body: JSON.stringify({ master_target_id: m.id }),
          });
          if (patchRes && patchRes.config) {
            botConfig = patchRes.config;
            currentMasterId = Number(patchRes.config.master_target_id || m.id);
          }
          showToast(`Выбран мастер: ${m.name}`, "info");
        } catch (err) {
          showToast(`Ошибка выбора мастера: ${err.message}`, "error");
        } finally {
          if (mySeq === _masterTargetLockSeq) _masterTargetPending = false;
        }
      });
      patchTile(tile, m);
      return tile;
    },
    (tile, m) => patchTile(tile, m),
    '<div style="color: var(--muted-foreground); font-size: 11px;">Нет доступных мастеров</div>'
  );
}

function renderMastersSection(masters) {
  const stableMasters = (Array.isArray(masters) ? masters : []).map(_stabilizeMasterEnergy);
  _mastersCatalogCache = stableMasters;
  if (stableMasters.length > 0 && !stableMasters.some(m => Number(m.id) === Number(currentMasterId))) {
    const firstUnlocked = stableMasters.find(m => m.locked !== true) || stableMasters[0];
    currentMasterId = Number(firstUnlocked.id);
  }
  updateSelectedMasterCard();
  renderMastersGrid(stableMasters);
}


// --- 4.9 Boss Buffs ( Усиления: Обычные и Бригадные) ---
let currentBuffsTab = "ordinary";

async function loadBossBuffs() {
  const ordContainer = document.getElementById("boss-buffs-list");
  const brigContainer = document.getElementById("boss-brigade-buffs-list");
  const chip = document.getElementById("buffs-summary-chip");
  if (!ordContainer) return;
  try {
    const data = await apiFetch("/boss/buffs");
    const rawBuffs = data.ordinary || data.buffs || [];
    const ordinary = Array.isArray(rawBuffs) ? rawBuffs : (Array.isArray(rawBuffs.buffs) ? rawBuffs.buffs : Object.values(rawBuffs));
    const brigade = data.brigade || [];

    // Summary chip calculations
    let activeCount = 0;
    let totalCount = 0;
    ordinary.forEach(b => {
      totalCount++;
      if (b.isActive) activeCount++;
    });
    brigade.forEach(group => {
      (group.items || []).forEach(b => {
        totalCount++;
        if (b.isActive) activeCount++;
      });
    });

    if (chip) {
      chip.textContent = `Активно: ${activeCount} | Доступно: ${totalCount}`;
    }

    // Render Ordinary Buffs (с DOM-diff по сигнатуре)
    const ordSig = JSON.stringify(ordinary.map(b => [b.id, Boolean(b.isActive), b.priceTp, b.title || b.titleRu || b.name]));
    if (ordContainer.dataset.renderSig !== ordSig) {
      ordContainer.dataset.renderSig = ordSig;
      if (ordinary.length === 0) {
        ordContainer.innerHTML = '<div style="color: var(--muted-foreground); font-size: 11px;">Нет доступных баффов</div>';
      } else {
        ordContainer.innerHTML = "";
        ordinary.forEach(b => {
        const card = document.createElement("div");
        card.className = `boss-buff-card ${b.isActive ? 'active' : ''}`;
        const isPermanent = b.category === "permanent";
        const catBadge = isPermanent
          ? '<span class="badge" style="background: rgba(168, 85, 247, 0.2); color: #c084fc; font-size: 9.5px;">Постоянный</span>'
          : '<span class="badge" style="background: rgba(59, 130, 246, 0.2); color: #60a5fa; font-size: 9.5px;">Временный (8 ч)</span>';

        const priceHtml = b.priceTp > 0
          ? `<span class="boss-buff-price" style="color: #fbbf24;"><img src="/static/assets/icons/paper.webp" class="game-icon-xs" alt="Бумага"> ${b.priceTp} шт.</span>`
          : '<span class="boss-buff-price" style="color: #34d399;">Бесплатно</span>';

        card.innerHTML = `
          <div class="boss-buff-card-header">
            <img src="${b.iconUrl || '/static/assets/icons/punchChest.webp'}" class="boss-buff-icon" alt="${b.title || ''}" onerror="this.src='/static/assets/icons/punchChest.webp'">
            <div class="boss-buff-content">
              <div class="boss-buff-title-row">
                <span class="boss-buff-title">${b.title || b.titleRu || b.name || 'Бафф'}</span>
                ${catBadge}
              </div>
              <div class="boss-buff-desc">${b.description || b.descriptionRu || ''}</div>
            </div>
          </div>
          <div class="boss-buff-footer">
            ${priceHtml}
            ${b.isActive
            ? '<button class="btn btn-secondary btn-sm"disabled style="background: rgba(52, 211, 153, 0.15); color: #34d399; border-color: rgba(52, 211, 153, 0.3);"> Активен</button>'
            : `<button class="btn btn-primary btn-sm btn-activate-buff" data-buff-id="${b.id}">Активировать</button>`
          }
          </div>
        `;

        card.querySelector(".btn-activate-buff")?.addEventListener("click", async () => {
          try {
            const res = await apiFetch("/actions/boss/buffs/activate", {
              method: "POST",
              body: JSON.stringify({ buffId: b.id }),
            });
            if (res.success) {
              showToast(`Усиление "${b.title || b.id}" успешно активировано!`, "success");
              loadBossBuffs();
              loadBoss();
            }
          } catch (e) {
            showToast(`Ошибка активации: ${e.message}`, "error");
          }
        });

        ordContainer.appendChild(card);
        });
      }
    }

    // Render Brigade Buffs (с DOM-diff по сигнатуре)
    if (brigContainer) {
      const brigSig = JSON.stringify(brigade.map(g => [g.id || g.title, (g.items || []).map(it => [it.id, Boolean(it.isActive), it.level, it.price])]));
      if (brigContainer.dataset.renderSig !== brigSig) {
        brigContainer.dataset.renderSig = brigSig;
        if (brigade.length === 0) {
          brigContainer.innerHTML = '<div style="color: var(--muted-foreground); font-size: 11px;">Нет данных о бригадных усилениях</div>';
        } else {
          brigContainer.innerHTML = "";
          brigade.forEach(group => {
          const groupCard = document.createElement("div");
          groupCard.className = "brigade-group-card";

          const itemsHtml = (group.items || []).map(b => {
            let itemClass = "brigade-buff-item";
            let btnHtml = "";
            let statusBadge = "";

            if (b.isActive) {
              itemClass += " buff-active";
              statusBadge = '<span class="badge badge-active"> Активно</span>';
              btnHtml = '<button class="btn btn-secondary btn-sm"disabled style="background: rgba(52, 211, 153, 0.15); color: #34d399;"> Активен</button>';
            } else if (b.isLocked) {
              itemClass += " buff-locked";
              statusBadge = `<span class="badge badge-locked">${typeof renderUiIcon === 'function' ? renderUiIcon('lock', 14) : ''} ${b.unlockReason || 'Закрыто'}</span>`;
              btnHtml = `<button class="btn btn-secondary btn-sm" disabled style="opacity: 0.5;">${typeof renderUiIcon === 'function' ? renderUiIcon('lock', 14) : ''} ${b.requirement || 'Закрыто'}</button>`;
            } else if (b.cooldownEndsAt) {
              itemClass += " buff-cooldown";
              statusBadge = '<span class="badge badge-cooldown"> Откат</span>';
              btnHtml = '<button class="btn btn-secondary btn-sm" disabled>Откат</button>';
            } else if (b.canActivate) {
              itemClass += " buff-available";
              btnHtml = `<button class="btn btn-primary btn-sm btn-activate-brigade-buff" data-buff-id="${b.id}">Активировать</button>`;
            } else {
              btnHtml = `<button class="btn btn-secondary btn-sm" disabled>${b.unlockReason || 'Недоступно'}</button>`;
            }

            return `
              <div class="${itemClass}" data-buff-id="${b.id}">
                <div class="brigade-buff-icon-wrapper">
                  <img src="${b.icon || b.iconUrl || '/static/assets/icons/punchChest.webp'}" alt="${b.title}" onerror="this.src='/static/assets/icons/punchChest.webp'">
                </div>
                <div class="brigade-buff-info">
                  <div style="display: flex; align-items: center; gap: 6px; flex-wrap: wrap;">
                    <span class="brigade-buff-title">${b.title}</span>
                    ${statusBadge}
                  </div>
                  <div class="brigade-buff-desc">${b.description}</div>
                  <div class="brigade-buff-req" style="color: ${b.isLocked ? '#f87171' : 'var(--muted-foreground)'};">${b.unlockReason || b.requirement || ''}</div>
                </div>
                <div>${btnHtml}</div>
              </div>
            `;
          }).join("");

          groupCard.innerHTML = `
            <div class="brigade-group-header">
              <div class="brigade-group-title"> ${group.categoryTitle || group.category}</div>
              <div class="brigade-group-subtitle">${group.description || ''}</div>
            </div>
            <div class="brigade-group-items">
              ${itemsHtml}
            </div>
          `;

          groupCard.querySelectorAll(".btn-activate-brigade-buff").forEach(btn => {
            btn.addEventListener("click", async () => {
              const bId = btn.getAttribute("data-buff-id");
              try {
                const res = await apiFetch("/actions/boss/buffs/activate", {
                  method: "POST",
                  body: JSON.stringify({ buffId: bId }),
                });
                if (res.success) {
                  showToast(`Бригадное усиление успешно активировано!`, "success");
                  loadBossBuffs();
                  loadBoss();
                }
              } catch (e) {
                showToast(`Ошибка активации: ${e.message}`, "error");
              }
            });
          });

          brigContainer.appendChild(groupCard);
        });
        }
      }
    }

  } catch (e) {
    console.warn("loadBossBuffs error:", e);
  }
}

// Subtabs inside  Усиления
document.getElementById("btn-buffs-tab-ordinary")?.addEventListener("click", () => {
  currentBuffsTab = "ordinary";
  document.getElementById("btn-buffs-tab-ordinary")?.classList.add("active");
  document.getElementById("btn-buffs-tab-brigade")?.classList.remove("active");
  const ord = document.getElementById("boss-buffs-ordinary-pane");
  const brig = document.getElementById("boss-buffs-brigade-pane");
  if (ord) ord.style.display = "block";
  if (brig) brig.style.display = "none";
});

document.getElementById("btn-buffs-tab-brigade")?.addEventListener("click", () => {
  currentBuffsTab = "brigade";
  document.getElementById("btn-buffs-tab-brigade")?.classList.add("active");
  document.getElementById("btn-buffs-tab-ordinary")?.classList.remove("active");
  const ord = document.getElementById("boss-buffs-ordinary-pane");
  const brig = document.getElementById("boss-buffs-brigade-pane");
  if (ord) ord.style.display = "none";
  if (brig) brig.style.display = "block";
});


// ============================================================================
// 5. ACTION HANDLERS
// ============================================================================

// --- 5.1 Melee Hit ---
document.querySelectorAll(".btn-melee-hit").forEach(btn => {
  btn.addEventListener("click", async () => {
    const weapon = btn.getAttribute("data-weapon");
    btn.disabled = true;
    let hitSucceeded = false;
    try {
      const res = await apiFetch("/actions/boss/hit", {
        method: "POST",
        body: JSON.stringify({ weapon, count: 1 }),
      });
      if (res.success) {
        hitSucceeded = true;
        const tsMap = {
          punchChest: "lastPunchChestTime",
          kickBalls: "lastKickBallsTime",
          pokeEyes: "lastPokeEyesTime",
          kneeEar: "lastKneeEarTime",
        };
        const timeKey = tsMap[weapon];
        if (bossData && timeKey) {
          bossData.meleeTimestamps = {
            ...(bossData.meleeTimestamps || {}),
            ...(res.meleeTimestamps || {}),
            [timeKey]: res.hitTimestamp || (res.meleeTimestamps && res.meleeTimestamps[timeKey]) || new Date(getSyncedNowMs()).toISOString(),
          };
          if (typeof updateMeleeTimers === "function") updateMeleeTimers();
        }
        showToast(`Удар нанесен!`, "success");
        await loadBoss(true);
        loadTalents();
      }
    } catch (e) {
      showToast(`Ошибка удара: ${e.message}`, "error");
    } finally {
      if (!hitSucceeded) {
        btn.disabled = false;
      } else if (typeof updateMeleeTimers === "function") {
        updateMeleeTimers();
      }
    }
  });
});

// --- 5.2 Paid Weapons Hit ---
document.querySelectorAll(".btn-weapon-hit").forEach(btn => {
  btn.addEventListener("click", async () => {
    const weapon = btn.getAttribute("data-weapon");
    if (typeof showInAppConfirm === "function") {
      const ans = await showInAppConfirm({
        title: "Подтверждение",
        message: `Использовать ${weapon}?`,
        confirmText: "Использовать",
      });
      if (!ans || !ans.confirmed) return;
    }
    btn.disabled = true;
    try {
      const res = await apiFetch("/actions/boss/hit", {
        method: "POST",
        body: JSON.stringify({ weapon, count: 1 }),
      });
      if (res.success) {
        showToast(`Оружие использовано!`, "success");
        loadBoss();
        loadProfile();
        loadTalents();
      }
    } catch (e) {
      showToast(`Ошибка: ${e.message}`, "error");
    } finally {
      btn.disabled = false;
    }
  });
});

// --- 5.4 Boss Claim Reward ---
document.getElementById("btn-boss-claim")?.addEventListener("click", async () => {
  try {
    const res = await apiFetch("/actions/boss/claim", { method: "POST" });
    if (res.success) {
      showToast("Награда за босса получена!", "success");
      loadBoss();
      loadProfile();
      refreshState();
    }
  } catch (e) {
    showToast(`Ошибка сбора: ${e.message}`, "error");
  }
});

// --- 5.5 Prison Work (1 Walk) ---
document.getElementById("btn-prison-work-one")?.addEventListener("click", async () => {
  try {
    const res = await apiFetch("/actions/prison/work", {
      method: "POST",
      body: JSON.stringify({ prisonId: currentPrisonId, isDay: currentIsDay, count: 1 }),
    });
    if (res.success) {
      showToast("Ходка завершена!", "success");
      loadPrisons();
      loadProfile();
      refreshState();
    }
  } catch (e) {
    showToast(`Ошибка ходки: ${e.message}`, "error");
  }
});

// --- 5.6 Prison Work (All Energy Drain) ---
document.getElementById("btn-prison-work-all")?.addEventListener("click", async () => {
  const btnAll = document.getElementById("btn-prison-work-all");
  const btnOne = document.getElementById("btn-prison-work-one");
  const origHtml = btnAll ? btnAll.innerHTML : "";
  if (btnAll) {
    btnAll.disabled = true;
    btnAll.textContent = "Сливаем энергию...";
  }
  if (btnOne) btnOne.disabled = true;

  try {
    const res = await apiFetch("/prisons/drain", {
      method: "POST",
      body: JSON.stringify({ prisonId: currentPrisonId, isDay: currentIsDay, collectPodogrev: false }),
    });
    if (res.success) {
      const runs = res.runsCompleted !== undefined ? res.runsCompleted : (res.works_done || 0);
      const remEn = res.remainingEnergy !== undefined ? res.remainingEnergy : (res.remaining_energy ?? 0);
      const stCost = res.stageCost || 0;

      if (playerProfile && playerProfile.profile) {
        playerProfile.profile.energy = remEn;
        updateEnergyTimer();
      }

      if (runs > 0) {
        showToast(`Выполнено ходок: ${runs} • Остаток энергии: ${remEn}`, "success");
      } else {
        showToast(`Недостаточно энергии: ${remEn}/${stCost} `, "info");
      }
      loadPrisons({ force: true });
      loadProfile();
      refreshState();
    } else {
      showToast(res.error || res.detail || "Не удалось слить энергию", "error");
    }
  } catch (e) {
    showToast(`Ошибка: ${e.message}`, "error");
  } finally {
    if (btnAll) {
      btnAll.disabled = false;
      btnAll.innerHTML = origHtml || "Слить всю энергию";
    }
    if (btnOne) btnOne.disabled = false;
  }
});

// --- 5.7 Day / Night Shift ---
document.getElementById("btn-shift-day")?.addEventListener("click", async () => {
  currentIsDay = true;
  await apiFetch("/config", {
    method: "PATCH",
    body: JSON.stringify({ prison_prefer_night: false }),
  });
  loadPrisons();
});

document.getElementById("btn-shift-night")?.addEventListener("click", async () => {
  currentIsDay = false;
  await apiFetch("/config", {
    method: "PATCH",
    body: JSON.stringify({ prison_prefer_night: true }),
  });
  loadPrisons();
});

// --- 5.8 Master Training ---
document.getElementById("btn-master-train")?.addEventListener("click", async () => {
  const masterId = currentMasterId || _mastersCatalogCache[0]?.id;
  if (!masterId) return;
  const btn = document.getElementById("btn-master-train");
  if (btn) {
    if (btn.disabled) return;
    btn.disabled = true;
  }
  try {
    const res = await apiFetch("/actions/master/work", {
      method: "POST",
      body: JSON.stringify({ masterId: parseInt(masterId) }),
    });
    if (res.success) {
      showToast("Тренировка у мастера завершена!", "success");
      loadPrisons({ force: true });
      loadProfile();
    }
  } catch (e) {
    showToast(`Ошибка тренировки: ${e.message}`, "error");
  } finally {
    if (btn) btn.disabled = false;
  }
});

document.getElementById("btn-master-drain")?.addEventListener("click", async () => {
  const masterId = currentMasterId || _mastersCatalogCache[0]?.id;
  if (!masterId) return;
  const btn = document.getElementById("btn-master-drain");
  if (btn) btn.disabled = true;
  try {
    const res = await apiFetch("/actions/master/drain", {
      method: "POST",
      body: JSON.stringify({ masterId: parseInt(masterId) }),
    });
    if (res.success) {
      showToast(`Тренировки у мастера: выполнено ${res.works_done || 0}`, "success");
      loadPrisons({ force: true });
      loadProfile();
    }
  } catch (e) {
    showToast(`Ошибка слива энергии у мастера: ${e.message}`, "error");
  } finally {
    if (btn) btn.disabled = false;
  }
});

// --- 5.9 Routine Collect Buttons ---
document.getElementById("btn-collect-business")?.addEventListener("click", async () => {
  try {
    const res = await apiFetch("/actions/routine/collect", {
      method: "POST",
      body: JSON.stringify({ target: "business" }),
    });
    if (res && res.success) {
      showToast("Прибыль с бизнесов собрана!", "success");
      loadProfile();
      refreshState();
    } else if (typeof showActionFeedbackToast === "function") {
      showActionFeedbackToast(res, "Прибыль с бизнесов еще копится");
    }
  } catch (e) {
    showToast(`Ошибка: ${e.message}`, "error");
  }
});

document.querySelectorAll(".btn-routine-action").forEach(btn => {
  btn.addEventListener("click", async () => {
    const target = btn.getAttribute("data-target");
    btn.disabled = true;
    try {
      let res;
      let msg = "Действие успешно выполнено!";
      if (target === "toilet_paper") {
        res = await apiFetch("/daily/toilet-paper", { method: "POST" });
        const inner = res.result || {};
        if (res.success === false || res.already_done || inner.success === false) {
          msg = res.message || inner.message || "Туалетная бумага уже собрана сегодня";
          if (res.toiletPaper) updateToiletPaperState(res.toiletPaper);
          showToast(msg, "info");
          loadProfile();
          return;
        }
        if (res.toiletPaper) updateToiletPaperState(res.toiletPaper);
        msg = "Бесплатная туалетная бумага успешно получена!";
      } else if (target === "podogrev_send") {
        res = await apiFetch("/daily/podogrev-send", { method: "POST" });
        if (res && (res.success === false || res.already_done || res.notice_type === "info")) {
          if (typeof showActionFeedbackToast === "function") showActionFeedbackToast(res, "Подогревы уже отправлены сегодня");
          else showToast(res.message || "Подогревы уже отправлены сегодня", "info");
          loadProfile();
          return;
        }
        const cnt = res.result?.sent || res.result?.count || 0;
        msg = `Подогревы друзьям отправлены (отправлено: ${cnt})!`;
      } else if (target === "katala") {
        res = await apiFetch("/daily/katala-play", { method: "POST" });
        const r = res.result || {};
        if (r.status === "guard_tripped") {
          msg = r.message || "Авто-Катала заблокирована защитой рублей!";
        } else if (r.status === "already_played" || r.status === "paid_blocked" || r.skipped) {
          msg = r.message || "Бесплатная суточная партия уже была сыграна (платный старт заблокирован)!";
        } else {
          msg = `Партия у Каталы завершена! Комбинация: ${r.hand_name || r.reward || 'Успех'}`;
        }
      } else if (target === "monthly") {
        res = await apiFetch("/daily/monthly-claim", { method: "POST" });
        const claimed = (res.claimed || []).length;
        msg = claimed > 0 ? `Собрано ${claimed} наград месячных делюг!` : "Нет доступных для сбора наград месячных делюг.";
      } else {
        res = await apiFetch("/actions/routine/collect", {
          method: "POST",
          body: JSON.stringify({ target }),
        });
      }

      if (res && res.success !== false && !res.already_done && res.notice_type !== "info") {
        showToast(msg, "success");
        loadProfile();
        refreshState();
        if (target === "monthly") loadMonthlyState();
        if (target === "katala") loadKatalaStatus();
      } else if (typeof showActionFeedbackToast === "function") {
        showActionFeedbackToast(res, msg);
      } else if (res && res.message) {
        showToast(res.message, "info");
      }
    } catch (e) {
      showToast(`Ошибка: ${e.message}`, "error");
    } finally {
      btn.disabled = false;
    }
  });
});

// --- 5.10 Master Switch in HUD ---
const hudMasterSwitch = document.getElementById("hud-master-switch");
hudMasterSwitch?.addEventListener("change", async () => {
  const isPaused = !hudMasterSwitch.checked;
  const masterText = document.getElementById("hud-master-text");
  if (masterText) masterText.textContent = isPaused ? "БОТ: ВЫКЛ" : "БОТ: ВКЛ";
  await apiFetch("/config", {
    method: "PATCH",
    body: JSON.stringify({ is_paused: isPaused }),
  });
  showToast(isPaused ? "Бот выключен (пауза)" : "Бот включен (активен)", "info");
  refreshState();
});

// --- 5.12 Business Accordion Toggle ---
const btnToggleBiz = document.getElementById("btn-toggle-businesses");
btnToggleBiz?.addEventListener("click", () => {
  isBusinessesExpanded = !isBusinessesExpanded;
  const wrap = document.getElementById("businesses-collapsible");
  if (wrap) wrap.style.display = isBusinessesExpanded ? "block" : "none";
  const bizList = (playerProfile && playerProfile.businesses) || [];
  const textEl = document.getElementById("btn-toggle-biz-text");
  const iconEl = document.getElementById("btn-toggle-biz-icon");
  if (textEl) textEl.textContent = `(${bizList.length})`;
  if (iconEl) iconEl.textContent = isBusinessesExpanded ? "▴" : "▾";
});

// --- 5.13 Refresh Buttons for Hooks ---
document.getElementById("btn-refresh-buffs")?.addEventListener("click", () => {
  loadBossBuffs();
  showToast("Баффы обновляются...", "info");
});
document.getElementById("btn-refresh-talents")?.addEventListener("click", () => {
  loadTalents();
  showToast("Таланты обновляются...", "info");
});
document.getElementById("btn-refresh-collections")?.addEventListener("click", () => {
  loadCollections();
  showToast("Коллекции обновляются...", "info");
});
document.getElementById("btn-refresh-bauls")?.addEventListener("click", () => {
  loadBauls();
  showToast("Баулы обновляются...", "info");
});
document.getElementById("btn-refresh-friends")?.addEventListener("click", () => {
  loadFriendsSummary();
  loadFriendRequests();
  loadFriendsAudit();
  showToast("Заявки и статистика корешей обновляются...", "info");
});

document.getElementById("fr-filter-all")?.addEventListener("click", () => {
  _frFilterMode = "all";
  document.getElementById("fr-filter-all")?.classList.replace("btn-secondary", "btn-primary");
  document.getElementById("fr-filter-obshak")?.classList.replace("btn-primary", "btn-secondary");
  if (liveSlices.data.friend_requests) renderFriendRequestsData(liveSlices.data.friend_requests);
});

document.getElementById("fr-filter-obshak")?.addEventListener("click", () => {
  _frFilterMode = "obshak";
  document.getElementById("fr-filter-obshak")?.classList.replace("btn-secondary", "btn-primary");
  document.getElementById("fr-filter-all")?.classList.replace("btn-primary", "btn-secondary");
  if (liveSlices.data.friend_requests) renderFriendRequestsData(liveSlices.data.friend_requests);
});

document.getElementById("fr-sort-mode")?.addEventListener("change", (ev) => {
  _frSortMode = ev.target?.value || "default";
  if (liveSlices.data.friend_requests) renderFriendRequestsData(liveSlices.data.friend_requests);
});

document.getElementById("btn-refresh-friends-summary")?.addEventListener("click", () => {
  loadFriendsSummary();
  showToast("Сводка корешей обновлена", "info");
});

document.getElementById("btn-refresh-audit")?.addEventListener("click", async () => {
  const btn = document.getElementById("btn-refresh-audit");
  if (btn) btn.disabled = true;
  showToast("Синхронизация корешей с игрой...", "info");
  try {
    await loadFriendsAudit(true);
    await loadFriendsSummary(true);
    showToast("Список аудита синхронизирован", "success");
  } finally {
    if (btn) btn.disabled = false;
  }
});

document.getElementById("btn-filter-mode-and")?.addEventListener("click", async () => {
  document.getElementById("btn-filter-mode-and")?.classList.add("active");
  document.getElementById("btn-filter-mode-or")?.classList.remove("active");
  await apiFetch("/config", { method: "PATCH", body: JSON.stringify({ friend_filter_mode: "and" }) });
  showToast("Режим фильтра: Все пороги (И)", "success");
});

document.getElementById("btn-filter-mode-or")?.addEventListener("click", async () => {
  document.getElementById("btn-filter-mode-or")?.classList.add("active");
  document.getElementById("btn-filter-mode-and")?.classList.remove("active");
  await apiFetch("/config", { method: "PATCH", body: JSON.stringify({ friend_filter_mode: "or" }) });
  showToast("Режим фильтра: Любой порог (ИЛИ)", "success");
});

document.getElementById("cfg-auto_parse_news_raids")?.addEventListener("change", async (e) => {
  const val = e.target.checked;
  await apiFetch("/config", { method: "PATCH", body: JSON.stringify({ auto_parse_news_raids: val }) });
  showToast(val ? "Автопарсинг новостей включен" : "Автопарсинг новостей выключен", "info");
});

document.getElementById("cfg-auto_friend_cleanup")?.addEventListener("change", async (e) => {
  const val = e.target.checked;
  await apiFetch("/config", { method: "PATCH", body: JSON.stringify({ auto_friend_cleanup: val }) });
  showToast(val ? "Авточистка друзей включена" : "Авточистка друзей выключена", "info");
});

document.getElementById("cfg-friend_cleanup_inactive_days")?.addEventListener("change", async (e) => {
  const val = parseInt(e.target.value, 10);
  if (!isNaN(val) && val >= 1) {
    await apiFetch("/config", { method: "PATCH", body: JSON.stringify({ friend_cleanup_inactive_days: val }) });
    showToast("Дней неактивности сохранено", "success");
  }
});

document.getElementById("cfg-friend_cleanup_daily_limit")?.addEventListener("change", async (e) => {
  const val = parseInt(e.target.value, 10);
  if (!isNaN(val) && val >= 1 && val <= 50) {
    await apiFetch("/config", { method: "PATCH", body: JSON.stringify({ friend_cleanup_daily_limit: val }) });
    showToast("Лимит удалений сохранен", "success");
  }
});

document.getElementById("btn-preview-cleanup")?.addEventListener("click", async () => {
  const infoEl = document.getElementById("cleanup-preview-info");
  if (!infoEl) return;
  infoEl.style.display = "block";
  infoEl.innerHTML = "Поиск кандидатов на чистку...";

  try {
    const data = await apiFetch("/friends/cleanup/preview");
    const cands = data.candidates || [];
    infoEl.innerHTML = `
      <div style="font-weight: 600; margin-bottom: 4px; color: var(--foreground);">
        Кандидатов на удаление: ${data.totalEligible} (лимит сегодня: ${data.removedLast24h} / ${data.dailyLimit}, доступно к удалению: ${data.remainingDailyLimit})
      </div>
      ${cands.slice(0, 5).map(c => `<div>• ${escapeHtml(c.nickname)} (ID ${escapeHtml(c.userId)}) — неактивен ${escapeHtml(c.daysInactive)} дн., урон: 0</div>`).join("")}
      ${cands.length > 5 ? `<div style="font-style: italic;">... и еще ${cands.length - 5} друзей</div>` : ''}
    `;
  } catch (e) {
    infoEl.innerHTML = `<span style="color: var(--destructive);">Ошибка предпросмотра: ${escapeHtml(e.message)}</span>`;
  }
});

document.getElementById("btn-run-cleanup")?.addEventListener("click", () => {
  const ids = Array.from(auditSelectedIds);
  if (ids.length === 0) return;
  openCleanupModal(ids);
});

document.getElementById("btn-cleanup-modal-cancel")?.addEventListener("click", () => {
  const modal = document.getElementById("friends-cleanup-modal");
  if (modal) modal.style.display = "none";
});

document.getElementById("btn-cleanup-modal-confirm")?.addEventListener("click", async () => {
  const modal = document.getElementById("friends-cleanup-modal");
  const confirmBtn = document.getElementById("btn-cleanup-modal-confirm");
  if (!modal || !confirmBtn) return;
  let userIds = [];
  try {
    userIds = JSON.parse(modal.dataset.pendingIds || "[]");
  } catch (e) { }
  if (!userIds.length) {
    modal.style.display = "none";
    return;
  }

  confirmBtn.disabled = true;
  confirmBtn.textContent = "Удаление...";
  try {
    const res = await apiFetch("/friends/cleanup/run", {
      method: "POST",
      body: JSON.stringify({ userIds }),
    });
    (res.removedIds || userIds).forEach(id => auditSelectedIds.delete(Number(id)));
    showToast(res.message || `Удалено: ${res.removedCount}`, "success");
    modal.style.display = "none";
    await loadFriendsSummary(true);
    await loadFriendsAudit(true);
  } catch (e) {
    showToast(`Ошибка удаления: ${e.message}`, "error");
  } finally {
    confirmBtn.disabled = false;
  }
});

document.getElementById("btn-sync-top")?.addEventListener("click", async () => {
  const btn = document.getElementById("btn-sync-top");
  if (btn) btn.disabled = true;
  showToast("Синхронизация с Топом и Достижениями...", "info");
  try {
    const res = await apiFetch("/raids/sync-top", { method: "POST", body: JSON.stringify({ force: true }) });
    showToast(res.message || "Синхронизация завершена", res.success ? "success" : "info");
    await loadActivePlayersRadar({ silent: true });
  } catch (e) {
    showToast(`Ошибка синхронизации: ${e.message}`, "error");
  } finally {
    if (btn) btn.disabled = false;
  }
});

document.getElementById("btn-scan-news")?.addEventListener("click", async () => {
  const btn = document.getElementById("btn-scan-news");
  if (btn) btn.disabled = true;
  showToast("Парсинг постов новостей...", "info");
  try {
    const res = await apiFetch("/raids/scan-news", { method: "POST" });
    showToast(res.message || "Парсинг новостей завершен", res.success ? "success" : "info");
    await loadActivePlayersRadar({ silent: true });
  } catch (e) {
    showToast(`Ошибка парсинга новостей: ${e.message}`, "error");
  } finally {
    if (btn) btn.disabled = false;
  }
});

// --- 5.14 Config Toggles & Inputs Auto-Save ---
const autoConfigKeys = [
  "is_paused", "sleep_mode_enabled", "auto_toilet_paper", "auto_business",
  "auto_beard", "auto_podogrev", "auto_podogrev_send", "auto_katala", "auto_monthly_tasks",
  "auto_poker_enabled", "auto_fartovy_enabled", "auto_zaruby_enabled",
  "auto_biceps", "auto_spit_balanda", "auto_throw_yeast",
  "auto_boss_enabled", "auto_boss_hits", "auto_boss_summon", "boss_auto_melee",
  "boss_allow_paid_weapons", "boss_auto_buy_keys", "auto_prison", "auto_masters", "auto_gifts",
  "auto_friends", "auto_events", "friend_accept_all", "friend_auto_decline_below",
  "auto_kolsik"
];

autoConfigKeys.forEach(k => {
  const el = document.getElementById(`cfg-${k}`);
  if (el) {
    el.addEventListener("change", async () => {
      const val = el.checked;
      let conflictEl = null;
      let prevConflict = false;
      if (val && k === "auto_prison") {
        conflictEl = document.getElementById("cfg-auto_masters");
        if (conflictEl) {
          prevConflict = conflictEl.checked;
          conflictEl.checked = false;
        }
      } else if (val && k === "auto_masters") {
        conflictEl = document.getElementById("cfg-auto_prison");
        if (conflictEl) {
          prevConflict = conflictEl.checked;
          conflictEl.checked = false;
        }
      }
      try {
        await apiFetch("/config", {
          method: "PATCH",
          body: JSON.stringify({ [k]: val }),
        });
        if (val && k === "auto_prison" && prevConflict) {
          showToast("Авто-тренировка у мастеров отключена: энергия направлена на ходки/бунт", "info");
        } else if (val && k === "auto_masters" && prevConflict) {
          showToast("Авто-ходки отключены: энергия направлена на обучение у мастера", "info");
        } else {
          showToast("Настройка сохранена", "info");
        }
        refreshState();
      } catch (e) {
        el.checked = !val;
        if (conflictEl) conflictEl.checked = prevConflict;
        showToast(`Ошибка сохранения настройки: ${e.message}`, "error");
      }
    });
  }
});

// Kolsik currency selector
document.querySelectorAll('input[name="kolsik_currency"]').forEach(radio => {
  radio.addEventListener("change", async () => {
    const currency = radio.value;
    try {
      await apiFetch("/config", {
        method: "PATCH",
        body: JSON.stringify({ kolsik_currency: currency }),
      });
      showToast(`Валюта Кольщика: ${currency === "paper" ? "Туалетная бумага" : "Рубли"}`, "info");
      refreshState();
    } catch (e) {
      showToast(`Ошибка сохранения валюты: ${e.message}`, "error");
    }
  });
});

function syncBossAutoBuyKeysUI(cfg) {
  if (!cfg) return;
  const rawIds = cfg.boss_auto_buy_keys_ids;
  let idSet = new Set();
  if (Array.isArray(rawIds)) {
    idSet = new Set(rawIds.map(x => Number(x)));
  } else if (typeof rawIds === "string") {
    try {
      const parsed = JSON.parse(rawIds);
      if (Array.isArray(parsed)) idSet = new Set(parsed.map(x => Number(x)));
    } catch (_) { }
  }
  document.querySelectorAll(".boss-buy-key-cb").forEach(cb => {
    const val = Number(cb.value);
    cb.checked = idSet.has(val);
    cb.closest(".boss-buy-chip")?.classList.toggle("active", cb.checked);
  });
  const minRubEl = document.getElementById("cfg-boss_auto_buy_min_rubles");
  if (minRubEl && cfg.boss_auto_buy_min_rubles !== undefined) {
    minRubEl.value = String(Math.max(0, Number(cfg.boss_auto_buy_min_rubles) || 0));
  }
  const minPapEl = document.getElementById("cfg-boss_auto_buy_min_paper");
  if (minPapEl && cfg.boss_auto_buy_min_paper !== undefined) {
    minPapEl.value = String(Math.max(0, Number(cfg.boss_auto_buy_min_paper) || 0));
  }
}

document.querySelectorAll(".boss-buy-key-cb").forEach(cb => {
  cb.addEventListener("change", async () => {
    const selectedIds = [];
    document.querySelectorAll(".boss-buy-key-cb:checked").forEach(el => {
      const v = Number(el.value);
      if (!Number.isNaN(v)) selectedIds.push(v);
    });
    cb.closest(".boss-buy-chip")?.classList.toggle("active", cb.checked);
    try {
      await apiFetch("/config", {
        method: "PATCH",
        body: JSON.stringify({ boss_auto_buy_keys_ids: selectedIds }),
      });
      showToast("Список автодокупа ключей сохранён", "info");
      refreshState();
    } catch (e) {
      cb.checked = !cb.checked;
      cb.closest(".boss-buy-chip")?.classList.toggle("active", cb.checked);
      showToast(`Ошибка сохранения автодокупа: ${e.message}`, "error");
    }
  });
});

["boss_auto_buy_min_rubles", "boss_auto_buy_min_paper"].forEach(field => {
  const el = document.getElementById(`cfg-${field}`);
  if (!el) return;
  el.addEventListener("change", async () => {
    const val = Math.max(0, parseInt(el.value || "0", 10) || 0);
    el.value = String(val);
    try {
      await apiFetch("/config", {
        method: "PATCH",
        body: JSON.stringify({ [field]: val }),
      });
      showToast("Несгораемый остаток сохранён", "info");
      refreshState();
    } catch (e) {
      showToast(`Ошибка сохранения остатка: ${e.message}`, "error");
    }
  });
});

// Kolsik manual roll button
document.getElementById("btn-kolsik-roll")?.addEventListener("click", async () => {
  const btn = document.getElementById("btn-kolsik-roll");
  if (btn) btn.disabled = true;
  const selRadio = document.querySelector('input[name="kolsik_currency"]:checked');
  const currency = selRadio ? selRadio.value : "paper";
  try {
    const res = await apiFetch("/actions/kolsik/roll", {
      method: "POST",
      body: JSON.stringify({ currency }),
    });
    if (res.success) {
      const dropTitle = res.parsed?.drops?.[0]?.title || "Наколка набита!";
      showToast(`Кольщик: ${dropTitle}`, "success");
      loadNotifications(currentCatFilter);
      loadProfile();
      refreshState();
    }
  } catch (e) {
    showToast(`Ошибка у Кольщика: ${e.message}`, "error");
  } finally {
    if (btn) btn.disabled = false;
  }
});

// Auto-friends toggle in friends section
const autoFriendsSec = document.getElementById("cfg-auto_friends_sec");
if (autoFriendsSec) {
  autoFriendsSec.addEventListener("change", async () => {
    const val = autoFriendsSec.checked;
    try {
      await apiFetch("/config", {
        method: "PATCH",
        body: JSON.stringify({ auto_friends: val }),
      });
      showToast(`Авто-прием заявок: ${val ? 'ВКЛ' : 'ВЫКЛ'}`, "info");
      refreshState();
    } catch (e) {
      autoFriendsSec.checked = !val;
      showToast(`Ошибка сохранения: ${e.message}`, "error");
    }
  });
}

// Friend filter thresholds inputs
const friendFilterIds = [
  "cfg-friend_min_talents", "cfg-friend_min_poison_damage",
  "cfg-friend_min_level", "cfg-friend_min_authority", "cfg-friend_min_biceps"
];
friendFilterIds.forEach(id => {
  const el = document.getElementById(id);
  if (el) {
    el.addEventListener("change", async () => {
      const key = id.replace("cfg-", "");
      const val = parseInt(el.value) || 0;
      await apiFetch("/config", {
        method: "PATCH",
        body: JSON.stringify({ [key]: val }),
      });
      showToast(`Фильтр друзей обновлен`, "info");
      refreshState();
    });
  }
});

const reqObshakChk = document.getElementById("cfg-friend_require_obshak");
if (reqObshakChk) {
  reqObshakChk.addEventListener("change", async () => {
    const val = Boolean(reqObshakChk.checked);
    try {
      await apiFetch("/config", {
        method: "PATCH",
        body: JSON.stringify({ friend_require_obshak: val }),
      });
      showToast("Фильтр общака обновлен", "info");
      refreshState();
    } catch (e) {
      reqObshakChk.checked = !val;
      showToast(`Ошибка сохранения: ${e.message}`, "error");
    }
  });
}

const minObshakSel = document.getElementById("cfg-friend_min_obshak_type");
if (minObshakSel) {
  minObshakSel.addEventListener("change", async () => {
    try {
      await apiFetch("/config", {
        method: "PATCH",
        body: JSON.stringify({ friend_min_obshak_type: String(minObshakSel.value || "pacan") }),
      });
      showToast("Минимальный уровень общака обновлен", "info");
      refreshState();
    } catch (e) {
      showToast(`Ошибка сохранения: ${e.message}`, "error");
    }
  });
}

// Sleep hours change
["cfg-sleep_start_hour", "cfg-sleep_end_hour"].forEach(id => {
  const el = document.getElementById(id);
  if (el) {
    el.addEventListener("change", async () => {
      const k = id.replace("cfg-", "");
      await apiFetch("/config", {
        method: "PATCH",
        body: JSON.stringify({ [k]: parseInt(el.value) || 0 }),
      });
      showToast(`Интервал сна обновлен`, "info");
    });
  }
});

// Full Run Now Button
document.getElementById("btn-run-all-workers")?.addEventListener("click", async () => {
  await apiFetch("/actions/run-now", { method: "POST" });
  showToast("Запущена проверка всех модулей!", "success");
});

// Telegram Notification Modules (Main Switch + Per-Module Toggles)
const tgMainSwitch = document.getElementById("cfg-tg_notifications_enabled");
if (tgMainSwitch) {
  tgMainSwitch.addEventListener("change", async () => {
    const enabled = Boolean(tgMainSwitch.checked);
    const listEl = document.getElementById("tg-notify-modules-list");
    if (listEl) listEl.classList.toggle("is-collapsed", !enabled);
    document.querySelectorAll(".tg-notify-module-cb").forEach((cb) => {
      const mKey = cb.getAttribute("data-module");
      const bossesCb = document.querySelector('.tg-notify-module-cb[data-module="bosses"]');
      cb.disabled = !enabled || (mKey === "boss_auto_combo" && bossesCb && !bossesCb.checked);
    });
    try {
      await apiFetch("/config", {
        method: "PATCH",
        body: JSON.stringify({ tg_notifications_enabled: enabled }),
      });
      showToast(enabled ? "Оповещения в Telegram включены" : "Оповещения в Telegram отключены", "info");
      refreshState();
    } catch (e) {
      tgMainSwitch.checked = !enabled;
      if (listEl) listEl.classList.toggle("is-collapsed", enabled);
      document.querySelectorAll(".tg-notify-module-cb").forEach((cb) => {
        const mKey = cb.getAttribute("data-module");
        const bossesCb = document.querySelector('.tg-notify-module-cb[data-module="bosses"]');
        cb.disabled = enabled || (mKey === "boss_auto_combo" && bossesCb && !bossesCb.checked);
      });
      showToast(`Ошибка сохранения: ${e.message}`, "error");
    }
  });
}

document.querySelectorAll(".tg-notify-module-cb").forEach((cb) => {
  cb.addEventListener("change", async () => {
    const mainOn = tgMainSwitch ? Boolean(tgMainSwitch.checked) : true;
    const bossesCb = document.querySelector('.tg-notify-module-cb[data-module="bosses"]');
    const acCb = document.querySelector('.tg-notify-module-cb[data-module="boss_auto_combo"]');
    if (acCb) {
      acCb.disabled = !mainOn || (bossesCb && !bossesCb.checked);
    }
    const payloadMods = {};
    document.querySelectorAll(".tg-notify-module-cb").forEach((el) => {
      const k = el.getAttribute("data-module");
      if (k) payloadMods[k] = Boolean(el.checked);
    });
    try {
      await apiFetch("/config", {
        method: "PATCH",
        body: JSON.stringify({ tg_notify_modules: payloadMods }),
      });
      showToast("Настройки оповещений сохранены", "info");
      refreshState();
    } catch (e) {
      cb.checked = !cb.checked;
      showToast(`Ошибка сохранения: ${e.message}`, "error");
    }
  });
});

// Profile Refresh Button
document.getElementById("btn-refresh-profile")?.addEventListener("click", () => {
  loadProfile();
  loadKatalaStatus();
  showToast("Профиль обновляется...", "info");
});

// Token Save
document.getElementById("btn-save-token")?.addEventListener("click", () => {
  const val = document.getElementById("input-admin-token")?.value;
  if (val) {
    localStorage.setItem("prison_admin_token", val.trim());
    showToast("Токен сохранен!", "success");
    refreshState();
    loadProfile();
  }
});

document.getElementById("btn-logout-token")?.addEventListener("click", () => {
  if (typeof window.showAuthRecoveryModal === "function") {
    window.showAuthRecoveryModal({ inTelegram: false });
  } else {
    const modal = document.getElementById("auth-modal");
    if (modal) modal.style.display = "flex";
  }
});

document.getElementById("btn-auth-modal-reload")?.addEventListener("click", () => {
  if (typeof window.reloadMiniAppPreservingContext === "function") {
    window.reloadMiniAppPreservingContext();
  } else {
    location.reload();
  }
});

document.getElementById("btn-auth-modal-show-token")?.addEventListener("click", () => {
  const box = document.getElementById("auth-modal-token-box");
  const btn = document.getElementById("btn-auth-modal-show-token");
  if (box) box.style.display = "block";
  if (btn) btn.style.display = "none";
  document.getElementById("auth-modal-token")?.focus();
});

// Auth Modal Submit
document.getElementById("btn-auth-modal-submit")?.addEventListener("click", () => {
  const val = document.getElementById("auth-modal-token")?.value;
  if (val) {
    localStorage.setItem("prison_admin_token", val.trim());
    document.getElementById("auth-modal").style.display = "none";
    location.reload();
  }
});

