(function (globalScope) {
  "use strict";

  const _featureState = {
    is_beta_tester: false,
    is_demo: false,
    demo_expires_at: null,
    features: {},
    beta_build: 0,
    effective_ui_version: "",
  };

  function applyFeatureFlagsToDOM() {
    if (typeof document === "undefined") return;
    const nodes = document.querySelectorAll("[data-feature]");
    for (let i = 0; i < nodes.length; i++) {
      const el = nodes[i];
      const key = String(el.getAttribute("data-feature") || "").trim();
      if (!key) continue;
      const enabled = Boolean(_featureState.features && _featureState.features[key]);
      if (enabled) {
        const preferred = el.getAttribute("data-feature-display");
        el.style.display = preferred || (el.classList && el.classList.contains("hud-beta-badge") ? "inline-flex" : "");
      } else {
        el.style.display = "none";
      }
    }
  }

  function setFeatureContext(ctx) {
    if (!ctx || typeof ctx !== "object") return;
    if (typeof ctx.is_beta_tester === "boolean") {
      _featureState.is_beta_tester = ctx.is_beta_tester;
    }
    if (ctx.features && typeof ctx.features === "object") {
      _featureState.features = { ...ctx.features };
    }
    if (ctx.beta_build !== undefined && ctx.beta_build !== null) {
      _featureState.beta_build = Number(ctx.beta_build) || 0;
    }
    if (ctx.effective_ui_version !== undefined && ctx.effective_ui_version !== null) {
      _featureState.effective_ui_version = String(ctx.effective_ui_version);
    }
    if (typeof ctx.is_demo === "boolean") {
      setDemoModeContext(ctx.is_demo, ctx.demo_expires_at);
    }
    applyFeatureFlagsToDOM();
  }

  function setDemoModeContext(isDemo, expiresAt) {
    _featureState.is_demo = Boolean(isDemo);
    _featureState.demo_expires_at = expiresAt || null;
    if (typeof document !== "undefined") {
      const badge = document.getElementById("hud-demo-badge");
      if (badge) {
        badge.style.display = _featureState.is_demo ? "inline-flex" : "none";
        if (_featureState.is_demo && _featureState.demo_expires_at) {
          badge.title = `Гостевой демо-режим (только просмотр). Активен до ${_featureState.demo_expires_at}`;
        }
      }
    }
  }

  function isDemoMode() {
    return Boolean(_featureState.is_demo);
  }

  async function handleDemoForbiddenResponse(res) {
    if (!res || res.status !== 403) return null;
    let body = null;
    try {
      body = await res.clone().json();
    } catch (_) {
      body = null;
    }
    const detail = body && body.detail ? String(body.detail) : "";
    if ((body && body.is_demo) || detail.includes("Демо-режим") || _featureState.is_demo) {
      const msg = detail || "Демо-режим (только просмотр): изменение настроек и запуск действий отключены.";
      if (typeof globalScope.showToast === "function") {
        globalScope.showToast(msg, "warning");
      }
      return msg;
    }
    return null;
  }

  function isFeatureEnabled(featureKey) {
    if (!featureKey) return false;
    return Boolean(_featureState.features && _featureState.features[String(featureKey)]);
  }

  function isBetaTester() {
    return Boolean(_featureState.is_beta_tester);
  }

  function getFeatureContext() {
    return {
      is_beta_tester: Boolean(_featureState.is_beta_tester),
      features: { ...(_featureState.features || {}) },
      beta_build: Number(_featureState.beta_build || 0),
      effective_ui_version: String(_featureState.effective_ui_version || ""),
    };
  }

  globalScope.setFeatureContext = setFeatureContext;
  globalScope.setDemoModeContext = setDemoModeContext;
  globalScope.isDemoMode = isDemoMode;
  globalScope.handleDemoForbiddenResponse = handleDemoForbiddenResponse;
  globalScope.isFeatureEnabled = isFeatureEnabled;
  globalScope.isBetaTester = isBetaTester;
  globalScope.applyFeatureFlagsToDOM = applyFeatureFlagsToDOM;
  globalScope.getFeatureContext = getFeatureContext;
})(typeof window !== "undefined" ? window : globalThis);
