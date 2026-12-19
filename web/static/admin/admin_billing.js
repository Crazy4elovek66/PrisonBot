/* Раздел «Подписки» в админ-панели (без эмодзи, защита от XSS через textContent/escapeHtml). */
(function () {
  "use strict";

  const _state = {
    statusFilter: "all",
    search: "",
    payMode: "all",
    payStatus: "all",
    editTgId: null,
    searchTimer: null,
  };

  function _basePrefix() {
    if (typeof window === "undefined" || !window.location) return "";
    const path = window.location.pathname || "/";
    const idx = path.lastIndexOf("/admin");
    return idx <= 0 ? "" : path.slice(0, idx);
  }

  function _toast(msg, type) {
    if (typeof showToast === "function") {
      showToast(msg, type || "info");
      return;
    }
    console.log("[billing]", msg);
  }

  function _confirm(title, text) {
    if (typeof askConfirm === "function") {
      return askConfirm(title, text);
    }
    return Promise.resolve(window.confirm(text || title));
  }

  async function _billingFetch(path, opts) {
    if (typeof adminFetch === "function") {
      return adminFetch(`/billing${path}`, opts || {});
    }
    const options = opts || {};
    const url = `${_basePrefix()}/api/v1/admin/billing${path}`;
    const headers = Object.assign({}, options.headers || {});
    if (options.body && !headers["Content-Type"]) {
      headers["Content-Type"] = "application/json";
    }
    const res = await fetch(url, Object.assign({}, options, {
      headers,
      credentials: "same-origin",
    }));
    if ((res.status === 401 || res.status === 403) && typeof showLoginView === "function") {
      showLoginView();
    }
    let data = null;
    try {
      data = await res.json();
    } catch (_e) {
      data = null;
    }
    if (!res.ok) {
      const msg = (data && (data.detail || data.message)) || `HTTP ${res.status}`;
      throw new Error(msg);
    }
    return data;
  }

  function _fmtDateUtc(iso) {
    if (!iso) return "-";
    try {
      const s = String(iso);
      return s.replace("T", " ").slice(0, 16);
    } catch (_e) {
      return String(iso);
    }
  }

  function _statusBadgeMeta(status) {
    const st = String(status || "none").toLowerCase();
    if (st === "active") return { label: "Активна", cls: "admin-pill admin-pill-ok billing-status-pill" };
    if (st === "expiring") return { label: "Истекает", cls: "admin-pill admin-pill-warn billing-status-pill" };
    if (st === "expired") return { label: "Истекла", cls: "admin-pill admin-pill-err billing-status-pill" };
    if (st === "canceled") return { label: "Снята", cls: "admin-pill admin-pill-err billing-status-pill" };
    return { label: "Нет подписки", cls: "admin-pill billing-status-pill" };
  }

  function _payStatusMeta(status) {
    const st = String(status || "").toLowerCase();
    if (st === "paid") return { label: "paid", cls: "admin-pill admin-pill-ok billing-status-pill" };
    if (st === "pending") return { label: "pending", cls: "admin-pill admin-pill-warn billing-status-pill" };
    if (st === "failed") return { label: "failed", cls: "admin-pill admin-pill-err billing-status-pill" };
    return { label: st || "-", cls: "admin-pill billing-status-pill" };
  }

  function _setText(id, val) {
    const el = document.getElementById(id);
    if (el) el.textContent = String(val);
  }

  function _setPill(id, text, cls) {
    const el = document.getElementById(id);
    if (!el) return;
    el.textContent = text;
    el.className = cls;
  }

  async function loadOverview() {
    const data = await _billingFetch("/overview");
    const isTest = Boolean(data.robokassa_is_test);
    _setPill(
      "billing-badge-mode",
      isTest ? "Robokassa: TEST" : "Robokassa: LIVE",
      isTest ? "admin-pill admin-pill-warn" : "admin-pill admin-pill-ok"
    );
    const flags = data.flags || {};
    const billFlag = String(flags.subscriptions_billing || "off").toUpperCase();
    const enfFlag = String(flags.subscriptions_enforcement || "off").toUpperCase();
    _setPill(
      "billing-badge-flag-billing",
      `Оплата: ${billFlag}`,
      billFlag === "OFF" ? "admin-pill" : (billFlag === "BETA" ? "admin-pill admin-pill-warn" : "admin-pill admin-pill-ok")
    );
    _setPill(
      "billing-badge-flag-enforce",
      `Контроль: ${enfFlag}`,
      enfFlag === "OFF" ? "admin-pill" : (enfFlag === "BETA" ? "admin-pill admin-pill-warn" : "admin-pill admin-pill-ok")
    );

    _setText("billing-kpi-active", data.active_count || 0);
    _setText("billing-kpi-expiring", data.expiring_3d_count || 0);
    _setText("billing-kpi-expired", data.expired_or_canceled_count || 0);
    _setText("billing-kpi-revenue", `${data.live_revenue_rub || "0.00"} руб.`);
    _setText(
      "billing-kpi-revenue-sub",
      `Боевых: ${data.live_paid_count || 0} | Тестовых: ${data.test_paid_count || 0}`
    );
  }

  function _clearEl(el) {
    while (el && el.firstChild) {
      el.removeChild(el.firstChild);
    }
  }

  function _tdText(text, cls) {
    const td = document.createElement("td");
    if (cls) td.className = cls;
    td.textContent = text == null ? "-" : String(text);
    return td;
  }

  function _tdPill(text, cls) {
    const td = document.createElement("td");
    const span = document.createElement("span");
    span.className = cls;
    span.textContent = text;
    td.appendChild(span);
    return td;
  }

  async function loadSubscriptions() {
    const params = new URLSearchParams({
      search: _state.search || "",
      status: _state.statusFilter || "all",
      limit: "100",
      offset: "0",
    });
    const data = await _billingFetch(`/subscriptions?${params.toString()}`);
    _setText("billing-subs-total", data.total || 0);

    const tbody = document.getElementById("billing-subs-tbody");
    if (!tbody) return;
    _clearEl(tbody);

    const items = Array.isArray(data.items) ? data.items : [];
    if (items.length === 0) {
      const tr = document.createElement("tr");
      const td = document.createElement("td");
      td.colSpan = 7;
      td.style.textAlign = "center";
      td.style.color = "var(--muted)";
      td.textContent = "Записи не найдены";
      tr.appendChild(td);
      tbody.appendChild(tr);
      return;
    }

    items.forEach((row) => {
      const tr = document.createElement("tr");
      tr.appendChild(_tdText(row.telegram_id));

      const userParts = [];
      if (row.username) userParts.push(`@${row.username}`);
      if (row.nickname) userParts.push(row.nickname);
      const userLabel = userParts.length > 0 ? userParts.join(" / ") : "Без профиля";
      tr.appendChild(_tdText(`${userLabel} (${row.accounts_count || 0})`));

      const meta = _statusBadgeMeta(row.status);
      tr.appendChild(_tdPill(meta.label, meta.cls));
      tr.appendChild(_tdText(row.plan_code || "-"));
      tr.appendChild(_tdText(_fmtDateUtc(row.expires_at)));
      tr.appendChild(_tdText(row.days_left > 0 ? `${row.days_left} дн.` : "-"));

      const actionsTd = document.createElement("td");
      actionsTd.className = "billing-actions-cell";

      const btnPlus = document.createElement("button");
      btnPlus.type = "button";
      btnPlus.className = "admin-btn admin-btn-secondary admin-btn-sm";
      btnPlus.textContent = "+30д";
      btnPlus.addEventListener("click", () => quickGrant(row.telegram_id, 30, row.plan_code || "manual"));
      actionsTd.appendChild(btnPlus);

      const btnEdit = document.createElement("button");
      btnEdit.type = "button";
      btnEdit.className = "admin-btn admin-btn-secondary admin-btn-sm";
      btnEdit.textContent = "Изменить";
      btnEdit.addEventListener("click", () => openEditModal(row));
      actionsTd.appendChild(btnEdit);

      if (row.status !== "none" && row.status !== "canceled") {
        const btnRevoke = document.createElement("button");
        btnRevoke.type = "button";
        btnRevoke.className = "admin-btn admin-btn-danger admin-btn-sm";
        btnRevoke.textContent = "Снять";
        btnRevoke.addEventListener("click", () => revokeSub(row.telegram_id));
        actionsTd.appendChild(btnRevoke);
      }

      tr.appendChild(actionsTd);
      tbody.appendChild(tr);
    });
  }

  async function loadPayments() {
    const params = new URLSearchParams({
      status: _state.payStatus || "all",
      mode: _state.payMode || "all",
      limit: "50",
      offset: "0",
    });
    const data = await _billingFetch(`/payments?${params.toString()}`);
    _setText("billing-payments-total", data.total || 0);

    const tbody = document.getElementById("billing-payments-tbody");
    if (!tbody) return;
    _clearEl(tbody);

    const items = Array.isArray(data.items) ? data.items : [];
    if (items.length === 0) {
      const tr = document.createElement("tr");
      const td = document.createElement("td");
      td.colSpan = 9;
      td.style.textAlign = "center";
      td.style.color = "var(--muted)";
      td.textContent = "Платежей пока нет";
      tr.appendChild(td);
      tbody.appendChild(tr);
      return;
    }

    items.forEach((p) => {
      const tr = document.createElement("tr");
      tr.appendChild(_tdText(p.id));
      tr.appendChild(_tdText(p.telegram_id));
      tr.appendChild(_tdText(p.plan_code));
      tr.appendChild(_tdText(`${p.amount_rub} руб.`));
      const pMeta = _payStatusMeta(p.status);
      tr.appendChild(_tdPill(pMeta.label, pMeta.cls));
      tr.appendChild(
        _tdPill(
          p.is_test ? "TEST" : "LIVE",
          p.is_test ? "admin-pill admin-pill-warn billing-status-pill" : "admin-pill admin-pill-ok billing-status-pill"
        )
      );
      tr.appendChild(_tdText(p.source || "-"));
      tr.appendChild(_tdText(_fmtDateUtc(p.created_at)));
      tr.appendChild(_tdText(_fmtDateUtc(p.paid_at)));
      tbody.appendChild(tr);
    });
  }

  async function quickGrant(telegramId, days, planCode, reason) {
    try {
      await _billingFetch("/subscriptions/grant", {
        method: "POST",
        body: JSON.stringify({
          telegram_id: Number(telegramId),
          days: Number(days),
          plan_code: planCode || "manual",
          reason: reason || "",
        }),
      });
      _toast(`Подписка для ${telegramId} продлена на ${days} дн.`, "success");
      await refreshAll();
    } catch (err) {
      _toast(err.message || "Ошибка продления подписки", "error");
    }
  }

  async function revokeSub(telegramId) {
    const ok = await _confirm(
      "Снятие подписки",
      `Аннулировать подписку пользователя ${telegramId}? При включенном контроле его воркеры будут поставлены на паузу.`
    );
    if (!ok) return;
    try {
      await _billingFetch("/subscriptions/revoke", {
        method: "POST",
        body: JSON.stringify({
          telegram_id: Number(telegramId),
          reason: "Аннулировано из админ-панели",
        }),
      });
      _toast(`Подписка для ${telegramId} снята`, "success");
      await refreshAll();
    } catch (err) {
      _toast(err.message || "Ошибка снятия подписки", "error");
    }
  }

  function openEditModal(row) {
    _state.editTgId = Number(row.telegram_id);
    const modal = document.getElementById("billing-edit-modal");
    if (!modal) return;
    const subEl = document.getElementById("billing-edit-subtitle");
    if (subEl) {
      subEl.textContent = `Telegram ID: ${row.telegram_id} | Текущая дата окончания: ${_fmtDateUtc(row.expires_at)}`;
    }
    const planEl = document.getElementById("billing-edit-plan");
    if (planEl) planEl.value = row.plan_code || "manual";
    const reasonEl = document.getElementById("billing-edit-reason");
    if (reasonEl) reasonEl.value = "";
    const expEl = document.getElementById("billing-edit-expiry");
    if (expEl) {
      expEl.value = row.expires_at ? String(row.expires_at).slice(0, 16) : "";
    }
    modal.style.display = "flex";
  }

  function closeEditModal() {
    _state.editTgId = null;
    const modal = document.getElementById("billing-edit-modal");
    if (modal) modal.style.display = "none";
  }

  async function refreshAll() {
    try {
      await Promise.all([loadOverview(), loadSubscriptions(), loadPayments()]);
    } catch (err) {
      _toast(err.message || "Ошибка загрузки данных подписок", "error");
    }
  }

  function initBillingAdmin() {
    const refreshBtn = document.getElementById("btn-billing-refresh");
    if (refreshBtn) refreshBtn.addEventListener("click", () => refreshAll());

    document.querySelectorAll(".billing-preset-btn").forEach((btn) => {
      btn.addEventListener("click", () => {
        const d = btn.getAttribute("data-days");
        const input = document.getElementById("billing-grant-days");
        if (input && d) input.value = d;
      });
    });

    const grantForm = document.getElementById("billing-grant-form");
    if (grantForm) {
      grantForm.addEventListener("submit", async (e) => {
        e.preventDefault();
        const tgId = Number(document.getElementById("billing-grant-tg-id")?.value || 0);
        const days = Number(document.getElementById("billing-grant-days")?.value || 0);
        const plan = document.getElementById("billing-grant-plan")?.value || "manual";
        const reason = document.getElementById("billing-grant-reason")?.value || "";
        if (!tgId || tgId <= 0 || !days || days < 1 || days > 3650) {
          _toast("Проверьте Telegram ID и количество дней (1-3650)", "error");
          return;
        }
        await quickGrant(tgId, days, plan, reason);
        const reasonInput = document.getElementById("billing-grant-reason");
        if (reasonInput) reasonInput.value = "";
      });
    }

    const searchInput = document.getElementById("billing-subs-search");
    if (searchInput) {
      searchInput.addEventListener("input", () => {
        clearTimeout(_state.searchTimer);
        _state.searchTimer = setTimeout(() => {
          _state.search = searchInput.value.trim();
          loadSubscriptions().catch(() => {});
        }, 250);
      });
    }

    document.querySelectorAll("#billing-subs-filters button").forEach((btn) => {
      btn.addEventListener("click", () => {
        const st = btn.getAttribute("data-billing-status") || "all";
        _state.statusFilter = st;
        document.querySelectorAll("#billing-subs-filters button").forEach((b) => {
          b.classList.toggle("active", b === btn);
        });
        loadSubscriptions().catch(() => {});
      });
    });

    const payMode = document.getElementById("billing-pay-mode");
    if (payMode) {
      payMode.addEventListener("change", () => {
        _state.payMode = payMode.value || "all";
        loadPayments().catch(() => {});
      });
    }
    const payStatus = document.getElementById("billing-pay-status");
    if (payStatus) {
      payStatus.addEventListener("change", () => {
        _state.payStatus = payStatus.value || "all";
        loadPayments().catch(() => {});
      });
    }

    const cancelEdit = document.getElementById("btn-billing-edit-cancel");
    if (cancelEdit) cancelEdit.addEventListener("click", closeEditModal);

    const addDaysBtn = document.getElementById("btn-billing-edit-add-days");
    if (addDaysBtn) {
      addDaysBtn.addEventListener("click", async () => {
        if (!_state.editTgId) return;
        const days = Number(document.getElementById("billing-edit-days")?.value || 0);
        const plan = document.getElementById("billing-edit-plan")?.value || "manual";
        const reason = document.getElementById("billing-edit-reason")?.value || "";
        if (!days || days < 1 || days > 3650) {
          _toast("Введите число дней от 1 до 3650", "error");
          return;
        }
        await quickGrant(_state.editTgId, days, plan, reason);
        closeEditModal();
      });
    }

    const setExpiryBtn = document.getElementById("btn-billing-edit-set-expiry");
    if (setExpiryBtn) {
      setExpiryBtn.addEventListener("click", async () => {
        if (!_state.editTgId) return;
        const rawExp = document.getElementById("billing-edit-expiry")?.value || "";
        if (!rawExp) {
          _toast("Укажите дату и время окончания", "error");
          return;
        }
        const isoExp = rawExp.endsWith("Z") ? rawExp : `${rawExp}:00Z`;
        const plan = document.getElementById("billing-edit-plan")?.value || "manual";
        const reason = document.getElementById("billing-edit-reason")?.value || "";
        try {
          await _billingFetch("/subscriptions/set-expiry", {
            method: "POST",
            body: JSON.stringify({
              telegram_id: _state.editTgId,
              expires_at: isoExp,
              plan_code: plan,
              reason: reason,
            }),
          });
          _toast(`Дата окончания для ${_state.editTgId} обновлена`, "success");
          closeEditModal();
          await refreshAll();
        } catch (err) {
          _toast(err.message || "Ошибка обновления даты", "error");
        }
      });
    }
  }

  window.refreshAdminBillingTab = refreshAll;
  if (document.readyState === "loading") {
    document.addEventListener("DOMContentLoaded", initBillingAdmin);
  } else {
    initBillingAdmin();
  }
})();
