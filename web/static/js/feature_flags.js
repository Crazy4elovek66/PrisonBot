(function (globalScope) {
  "use strict";

  const _featureState = {
    is_beta_tester: false,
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
    applyFeatureFlagsToDOM();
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
  globalScope.isFeatureEnabled = isFeatureEnabled;
  globalScope.isBetaTester = isBetaTester;
  globalScope.applyFeatureFlagsToDOM = applyFeatureFlagsToDOM;
  globalScope.getFeatureContext = getFeatureContext;
})(typeof window !== "undefined" ? window : globalThis);
