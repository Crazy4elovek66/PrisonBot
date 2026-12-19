(function () {
  "use strict";

  const CHECKOUT_POLL_MS = 15000;
  const CHECKOUT_WATCH_WINDOW_MS = 3 * 60 * 1000;
  const NORMAL_POLL_MS = 60 * 1000;
  const FOCUS_DEBOUNCE_MS = 5000;

  let _billingState = null;
  let _isSubscriptionBlocked = false;
  let _selectedPlanCode = null;
  let _checkoutInFlight = false;
  let _awaitingPaymentUntil = 0;
  let _baselineExpiresAt = null;
  let _baselineIsActive = false;
  let _lastFetchTs = 0;
  let _pollTimerId = null;
  let _inited = false;

  function _escHtml(val) {
    return String(val == null ? "" : val)
      .replace(/&/g, "&amp;")
      .replace(/</g, "&lt;")
      .replace(/>/g, "&gt;")
      .replace(/"/g, "&quot;")
      .replace(/'/g, "&#39;");
  }

  function _pad2(n) {
    return String(n).padStart(2, "0");
  }

  function _parseDate(iso) {
    if (!iso) return null;
    const d = new Date(iso);
    return Number.isNaN(d.getTime()) ? null : d;
  }

  function formatSubDayMonth(iso) {
    const d = _parseDate(iso);
    if (!d) return "-";
    return `${_pad2(d.getDate())}.${_pad2(d.getMonth() + 1)}`;
  }

  function formatSubShort(iso) {
    const d = _parseDate(iso);
    if (!d) return "-";
    return `${_pad2(d.getDate())}.${_pad2(d.getMonth() + 1)} ${_pad2(d.getHours())}:${_pad2(d.getMinutes())}`;
  }

  function formatSubFull(iso) {
    const d = _parseDate(iso);
    if (!d) return "-";
    return `${_pad2(d.getDate())}.${_pad2(d.getMonth() + 1)}.${d.getFullYear()} ${_pad2(d.getHours())}:${_pad2(d.getMinutes())}`;
  }

  function _formatRub(amount) {
    const num = Number(amount || 0);
    if (!Number.isFinite(num)) return "0";
    return Math.round(num).toString().replace(/\B(?=(\d{3})+(?!\d))/g, " ");
  }

  function _getBillingApiBase() {
    if (typeof API_BASE === "string" && API_BASE.endsWith("/api/v1")) {
      return API_BASE.slice(0, -3);
    }
    return "/api";
  }

  function _getHeaders() {
    if (typeof getAuthHeaders === "function") {
      return getAuthHeaders();
    }
    const headers = { "Content-Type": "application/json" };
    if (window.Telegram && window.Telegram.WebApp && window.Telegram.WebApp.initData) {
      headers["X-Telegram-Init-Data"] = window.Telegram.WebApp.initData;
    }
    return headers;
  }

  function openExternalUrl(url) {
    const absUrl = url.startsWith("http") ? url : `${window.location.origin}${url}`;
    if (window.Telegram && window.Telegram.WebApp && typeof window.Telegram.WebApp.openLink === "function") {
      window.Telegram.WebApp.openLink(absUrl);
      return;
    }
    window.open(absUrl, "_blank", "noopener,noreferrer");
  }

  function _showNotice(text, tone) {
    const el = document.getElementById("billing-notice");
    if (!el) return;
    if (!text) {
      el.textContent = "";
      el.className = "billing-notice";
      el.style.display = "none";
      return;
    }
    el.textContent = text;
    el.className = `billing-notice is-${tone || "info"}`;
    el.style.display = "block";
  }

  function _setElementVisibility(el, visible, displayVal) {
    if (!el) return;
    if (visible) {
      el.hidden = false;
      el.style.display = displayVal || "";
    } else {
      el.hidden = true;
      el.style.display = "none";
    }
  }

  function _getSelectedPlan() {
    const plans = (_billingState && Array.isArray(_billingState.plans)) ? _billingState.plans : [];
    if (!plans.length) return null;
    if (_selectedPlanCode) {
      const found = plans.find((p) => p.code === _selectedPlanCode);
      if (found) return found;
    }
    const popular = plans.find((p) => p.code === "plan_6m");
    const chosen = popular || plans[0];
    _selectedPlanCode = chosen.code;
    return chosen;
  }

  function _updateCheckoutButton() {
    const btn = document.getElementById("btn-billing-checkout");
    const cb = document.getElementById("billing-agree-checkbox");
    if (!btn) return;
    const plan = _getSelectedPlan();
    if (_checkoutInFlight) {
      btn.disabled = true;
      btn.textContent = "Создание счета...";
      return;
    }
    if (plan) {
      btn.textContent = `Оплатить ${_formatRub(plan.price_rub)} ₽ (${plan.months} мес.)`;
    } else {
      btn.textContent = "Оплатить";
    }
    btn.disabled = !plan || !(cb && cb.checked);
  }

  function _notifySubscriptionRequired() {
    const msg = "Требуется активная подписка";
    if (typeof showToast === "function") {
      showToast(msg, "warning");
    } else {
      _showNotice(msg, "error");
    }
    if (typeof switchSection === "function") {
      switchSection("billing");
    }
  }

  function syncBotToggleWithSubscription(blocked) {
    _isSubscriptionBlocked = Boolean(blocked);
    const sw = document.getElementById("hud-master-switch");
    const masterText = document.getElementById("hud-master-text");
    const wrap = sw ? sw.closest(".hud-master-toggle") : document.querySelector(".hud-master-toggle");
    if (wrap) {
      wrap.classList.toggle("is-sub-locked", _isSubscriptionBlocked);
    }
    if (_isSubscriptionBlocked) {
      if (sw) sw.checked = false;
      if (masterText) masterText.textContent = "БОТ: ВЫКЛ";
    }
  }

  function _guardMasterToggleEvent(event) {
    if (!_isSubscriptionBlocked) return;
    event.preventDefault();
    event.stopPropagation();
    if (typeof event.stopImmediatePropagation === "function") {
      event.stopImmediatePropagation();
    }
    const sw = document.getElementById("hud-master-switch");
    const masterText = document.getElementById("hud-master-text");
    if (sw) sw.checked = false;
    if (masterText) masterText.textContent = "БОТ: ВЫКЛ";
    if (event.type === "click") {
      _notifySubscriptionRequired();
    }
  }

  function renderHeaderPill(data) {
    const pill = document.getElementById("header-sub-pill");
    const menuItem = document.getElementById("drawer-item-billing");
    const enabled = Boolean(data && data.billing_enabled);

    _setElementVisibility(menuItem, enabled, "");
    _setElementVisibility(pill, enabled, "inline-flex");
    if (!enabled || !pill) return;

    const sub = (data && data.subscription) || {};
    const fullEl = pill.querySelector(".sub-pill-text-full");
    const shortEl = pill.querySelector(".sub-pill-text-short");
    pill.classList.remove("is-active", "is-expiring", "is-inactive");

    let fullText = "Подписка не активна";
    let shortText = "Нет";
    let tooltip = "Подписка не активна - нажмите, чтобы оформить";

    if (sub.is_active) {
      const daysLeft = Number(sub.days_left || 0);
      pill.classList.add(daysLeft <= 3 ? "is-expiring" : "is-active");
      fullText = `Подписка до: ${formatSubShort(sub.expires_at)}`;
      shortText = formatSubDayMonth(sub.expires_at);
      tooltip = `Подписка до: ${formatSubFull(sub.expires_at)}`;
    } else {
      pill.classList.add("is-inactive");
    }

    if (fullEl) fullEl.textContent = fullText;
    if (shortEl) shortEl.textContent = shortText;
    pill.setAttribute("title", tooltip);
    pill.setAttribute("aria-label", tooltip);
  }

  function renderBillingSection(data) {
    const statusCard = document.getElementById("billing-status-card");
    const plansGrid = document.getElementById("billing-plans-grid");
    const testBanner = document.getElementById("billing-test-banner");
    const testBadge = document.getElementById("billing-test-badge");
    if (!data || !data.billing_enabled) return;

    const isTest = Boolean(data.is_test);
    _setElementVisibility(testBanner, isTest, "block");
    _setElementVisibility(testBadge, isTest, "inline-flex");

    const sub = data.subscription || {};
    const plans = Array.isArray(data.plans) ? data.plans : [];
    const curPlan = plans.find((p) => p.code === sub.plan_code);
    const curPlanTitle = curPlan ? curPlan.title : (sub.plan_code || "-");

    if (statusCard) {
      let badgeCls = "is-inactive";
      let badgeText = "Не активна";
      let descText = "После активации подписки автоматизация будет доступна на выбранный период.";
      if (sub.is_active) {
        const daysLeft = Number(sub.days_left || 0);
        if (daysLeft <= 3) {
          badgeCls = "is-expiring";
          badgeText = "Скоро истекает";
          descText = "Рекомендуем продлить подписку заранее, чтобы не прерывать работу модулей.";
        } else {
          badgeCls = "is-active";
          badgeText = "Активна";
          descText = "Подписка активна. При продлении новые дни прибавляются к текущему сроку.";
        }
      } else if (sub.status === "expired") {
        badgeText = "Истекла";
      }

      const metaHtml = sub.is_active
        ? `<div class="billing-status-meta">
             <div><span>Действует до:</span> <strong>${_escHtml(formatSubFull(sub.expires_at))}</strong></div>
             <div><span>Остаток:</span> <strong>Осталось ${Number(sub.days_left || 0)} дн.</strong></div>
             <div><span>Текущий тариф:</span> <strong>${_escHtml(curPlanTitle)}</strong></div>
             <div><span>Лимит:</span> <strong>1 аккаунт Telegram = 1 игровой профиль</strong></div>
           </div>`
        : `<div class="billing-status-meta">
             <div><span>Лимит:</span> <strong>1 аккаунт Telegram = 1 игровой профиль</strong></div>
           </div>`;

      statusCard.innerHTML = `
        <div class="billing-status-head">
          <div class="card-title">Статус подписки</div>
          <span class="billing-status-badge ${badgeCls}">${_escHtml(badgeText)}</span>
        </div>
        <p class="billing-status-desc">${_escHtml(descText)}</p>
        ${metaHtml}
      `;
    }

    if (plansGrid) {
      const selected = _getSelectedPlan();
      plansGrid.innerHTML = plans
        .map((p) => {
          const isSelected = selected && p.code === selected.code;
          const isPopular = p.code === "plan_6m" || p.badge === "Популярный";
          const badgeText = p.badge || (isPopular ? "Популярный" : "");
          const savingsHtml = Number(p.savings_rub || 0) > 0
            ? `<div class="billing-plan-savings">Экономия ${_escHtml(_formatRub(p.savings_rub))} ₽ (-${Number(p.savings_pct || 0)}%)</div>`
            : `<div class="billing-plan-savings is-muted">Базовый тариф</div>`;
          return `
            <button type="button" class="billing-plan-card${isSelected ? " is-selected" : ""}${isPopular ? " is-popular" : ""}" data-billing-plan="${_escHtml(p.code)}" aria-pressed="${isSelected ? "true" : "false"}">
              ${badgeText ? `<span class="billing-plan-badge">${_escHtml(badgeText)}</span>` : ""}
              <div class="billing-plan-title">${_escHtml(p.title)}</div>
              <div class="billing-plan-price">${_escHtml(_formatRub(p.price_rub))} ₽</div>
              <div class="billing-plan-month">${_escHtml(_formatRub(p.per_month_rub))} ₽/мес</div>
              ${savingsHtml}
            </button>
          `;
        })
        .join("");

      plansGrid.querySelectorAll("[data-billing-plan]").forEach((card) => {
        card.addEventListener("click", () => {
          _selectedPlanCode = card.getAttribute("data-billing-plan");
          renderBillingSection(_billingState);
        });
      });
    }

    _updateCheckoutButton();
  }

  function _scheduleNextPoll() {
    if (_pollTimerId) {
      clearTimeout(_pollTimerId);
      _pollTimerId = null;
    }
    const now = Date.now();
    const isWatching = now < _awaitingPaymentUntil;
    const delay = isWatching ? CHECKOUT_POLL_MS : NORMAL_POLL_MS;
    _pollTimerId = setTimeout(() => {
      if (typeof document !== "undefined" && document.visibilityState === "visible") {
        loadBillingStatus({ silent: true });
      } else {
        _scheduleNextPoll();
      }
    }, delay);
  }

  async function loadBillingStatus(options) {
    const opts = options || {};
    const now = Date.now();
    if (opts.debounced && now - _lastFetchTs < FOCUS_DEBOUNCE_MS) {
      return _billingState;
    }
    _lastFetchTs = now;

    try {
      const res = await fetch(`${_getBillingApiBase()}/billing/status`, {
        headers: _getHeaders(),
        cache: "no-store",
      });
      if (!res.ok) {
        return _billingState;
      }
      const data = await res.json();
      const prevExpires = _baselineExpiresAt;
      const prevActive = _baselineIsActive;

      _billingState = data;
      const subForLock = (data && data.subscription) || {};
      const blocked = Boolean(data && data.enforcement_enabled && !subForLock.is_active);
      syncBotToggleWithSubscription(blocked);
      renderHeaderPill(data);
      if (data && data.billing_enabled) {
        renderBillingSection(data);
      }

      if (_awaitingPaymentUntil > 0) {
        const sub = (data && data.subscription) || {};
        const curExp = sub.expires_at || null;
        const curAct = Boolean(sub.is_active);
        const extended = (curAct && !prevActive) || (curExp && prevExpires && curExp !== prevExpires);
        if (extended) {
          _awaitingPaymentUntil = 0;
          _baselineExpiresAt = curExp;
          _baselineIsActive = curAct;
          _showNotice("Подписка успешно продлена", "success");
        } else if (Date.now() >= _awaitingPaymentUntil) {
          _awaitingPaymentUntil = 0;
        }
      } else if (data && data.subscription) {
        _baselineExpiresAt = data.subscription.expires_at || null;
        _baselineIsActive = Boolean(data.subscription.is_active);
      }
    } catch (err) {
      // Тихо пропускаем фоновый сбой сети
    } finally {
      _scheduleNextPoll();
    }
    return _billingState;
  }

  async function startBillingCheckout() {
    const plan = _getSelectedPlan();
    const cb = document.getElementById("billing-agree-checkbox");
    if (!plan || !(cb && cb.checked) || _checkoutInFlight) return;

    _checkoutInFlight = true;
    _showNotice("", "info");
    _updateCheckoutButton();

    try {
      const subBefore = (_billingState && _billingState.subscription) || {};
      _baselineExpiresAt = subBefore.expires_at || null;
      _baselineIsActive = Boolean(subBefore.is_active);

      const res = await fetch(`${_getBillingApiBase()}/billing/checkout`, {
        method: "POST",
        headers: _getHeaders(),
        body: JSON.stringify({ plan_code: plan.code }),
      });
      const data = await res.json().catch(() => ({}));
      if (!res.ok || !data.payment_url) {
        _showNotice(data.detail || "Не удалось создать счет на оплату. Попробуйте позже.", "error");
        return;
      }

      _awaitingPaymentUntil = Date.now() + CHECKOUT_WATCH_WINDOW_MS;
      _showNotice("Ожидаем подтверждение оплаты от Robokassa - статус обновится автоматически", "info");
      openExternalUrl(data.payment_url);
      _scheduleNextPoll();
    } catch (err) {
      _showNotice("Ошибка соединения при создании платежа. Попробуйте снова.", "error");
    } finally {
      _checkoutInFlight = false;
      _updateCheckoutButton();
    }
  }

  function initBillingUi() {
    if (_inited) return;
    _inited = true;

    const pill = document.getElementById("header-sub-pill");
    if (pill) {
      pill.addEventListener("click", () => {
        if (typeof switchSection === "function") {
          switchSection("billing");
        }
      });
    }

    const masterSwitch = document.getElementById("hud-master-switch");
    const masterWrap = masterSwitch ? masterSwitch.closest(".hud-master-toggle") : document.querySelector(".hud-master-toggle");
    if (masterSwitch) {
      masterSwitch.addEventListener("click", _guardMasterToggleEvent, true);
      masterSwitch.addEventListener("change", _guardMasterToggleEvent, true);
    }
    if (masterWrap) {
      masterWrap.addEventListener("click", _guardMasterToggleEvent, true);
    }

    const cb = document.getElementById("billing-agree-checkbox");
    if (cb) {
      cb.addEventListener("change", _updateCheckoutButton);
    }

    const payBtn = document.getElementById("btn-billing-checkout");
    if (payBtn) {
      payBtn.addEventListener("click", startBillingCheckout);
    }

    document.querySelectorAll("[data-billing-link]").forEach((link) => {
      link.addEventListener("click", (e) => {
        e.preventDefault();
        const url = link.getAttribute("data-billing-link");
        if (url) openExternalUrl(url);
      });
    });

    document.addEventListener("visibilitychange", () => {
      if (document.visibilityState === "visible") {
        loadBillingStatus({ silent: true, debounced: true });
      }
    });

    window.addEventListener("focus", () => {
      loadBillingStatus({ silent: true, debounced: true });
    });

    loadBillingStatus({ silent: true });
  }

  window.loadBillingStatus = loadBillingStatus;
  window.openBillingExternalUrl = openExternalUrl;

  if (document.readyState === "loading") {
    document.addEventListener("DOMContentLoaded", initBillingUi);
  } else {
    initBillingUi();
  }
})();
