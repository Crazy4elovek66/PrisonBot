/* ============================================================================
   CENTRALIZED MODAL SCROLL LOCK & TOUCH SCROLL-CHAINING GUARD (iOS + Android)
   ============================================================================ */
(function (globalScope) {
  const MODAL_SELECTOR = ".modal-overlay, #terms-modal-overlay, #auth-modal, #cleanup-modal, #drawer-overlay";
  const SCROLLABLE_CLASS_RE = /\b(boss-menu-list|modal-body|version-modal-body|terms-modal-body|boss-strategy-chain|drawer-nav)\b/;

  let _isLocked = false;
  let _savedScrollY = 0;
  let _lastTouchY = 0;
  let _observer = null;
  let _initialized = false;

  function _getDoc() {
    return globalScope.document || null;
  }

  function _isElementVisible(el) {
    if (!el) return false;
    try {
      if (el.classList && (el.classList.contains("is-open") || el.classList.contains("open"))) {
        return true;
      }
      const inlineDisplay = el.style ? String(el.style.display || "").trim().toLowerCase() : "";
      if (inlineDisplay && inlineDisplay !== "none") {
        return true;
      }
      if (inlineDisplay === "none") {
        return false;
      }
      if (typeof globalScope.getComputedStyle === "function") {
        const cs = globalScope.getComputedStyle(el);
        return Boolean(cs && cs.display && cs.display !== "none" && cs.visibility !== "hidden");
      }
    } catch (_) {}
    return false;
  }

  function hasOpenModal() {
    const doc = _getDoc();
    if (!doc || typeof doc.querySelectorAll !== "function") return false;
    const nodes = doc.querySelectorAll(MODAL_SELECTOR);
    for (let i = 0; i < nodes.length; i += 1) {
      if (_isElementVisible(nodes[i])) {
        return true;
      }
    }
    return false;
  }

  function _readScrollY(doc) {
    if (typeof globalScope.scrollY === "number") return globalScope.scrollY;
    if (typeof globalScope.pageYOffset === "number") return globalScope.pageYOffset;
    if (doc && doc.documentElement && typeof doc.documentElement.scrollTop === "number") {
      return doc.documentElement.scrollTop;
    }
    return 0;
  }

  function _applyLock(doc) {
    if (_isLocked) return;
    _isLocked = true;
    _savedScrollY = Math.max(0, Math.round(_readScrollY(doc)));
    if (doc.documentElement && doc.documentElement.classList) {
      doc.documentElement.classList.add("modal-open");
    }
    if (doc.body) {
      if (doc.body.classList) {
        doc.body.classList.add("modal-open");
      }
      if (doc.body.style) {
        doc.body.style.position = "fixed";
        doc.body.style.top = `${-_savedScrollY}px`;
        doc.body.style.left = "0";
        doc.body.style.right = "0";
        doc.body.style.width = "100%";
      }
    }
  }

  function _releaseLock(doc) {
    if (!_isLocked) return;
    _isLocked = false;
    const restoreY = _savedScrollY;
    if (doc.documentElement && doc.documentElement.classList) {
      doc.documentElement.classList.remove("modal-open");
    }
    if (doc.body) {
      if (doc.body.classList) {
        doc.body.classList.remove("modal-open");
      }
      if (doc.body.style) {
        doc.body.style.position = "";
        doc.body.style.top = "";
        doc.body.style.left = "";
        doc.body.style.right = "";
        doc.body.style.width = "";
      }
    }
    if (typeof globalScope.scrollTo === "function") {
      try {
        globalScope.scrollTo(0, restoreY);
      } catch (_) {}
    }
  }

  function syncModalScrollLock() {
    const doc = _getDoc();
    if (!doc) return false;
    const shouldLock = hasOpenModal();
    if (shouldLock && !_isLocked) {
      _applyLock(doc);
    } else if (!shouldLock && _isLocked) {
      _releaseLock(doc);
    }
    return _isLocked;
  }

  function _isScrollableNode(el) {
    if (!el || el.nodeType !== 1) return false;
    const cls = typeof el.className === "string" ? el.className : "";
    let overflowY = "";
    if (typeof globalScope.getComputedStyle === "function") {
      try {
        overflowY = String(globalScope.getComputedStyle(el).overflowY || "").toLowerCase();
      } catch (_) {}
    }
    if (!overflowY && el.style) {
      overflowY = String(el.style.overflowY || "").toLowerCase();
    }
    const isScrollOverflow = overflowY === "auto" || overflowY === "scroll";
    if (!isScrollOverflow && !SCROLLABLE_CLASS_RE.test(cls)) {
      return false;
    }
    const sh = Number(el.scrollHeight || 0);
    const ch = Number(el.clientHeight || 0);
    return sh > ch + 1;
  }

  function _findScrollableContainer(target, doc) {
    let cur = target;
    while (cur && cur !== doc && cur !== doc.body && cur !== doc.documentElement) {
      if (cur.matches && cur.matches(MODAL_SELECTOR)) {
        return null;
      }
      if (_isScrollableNode(cur)) {
        return cur;
      }
      cur = cur.parentElement || cur.parentNode;
    }
    return null;
  }

  function _onTouchStart(e) {
    if (!_isLocked) return;
    const t = e && e.touches && e.touches[0];
    if (t && typeof t.clientY === "number") {
      _lastTouchY = t.clientY;
    }
  }

  function _onTouchMove(e) {
    if (!_isLocked || !e) return;
    const doc = _getDoc();
    if (!doc) return;
    if (e.touches && e.touches.length > 1) return;

    const scrollable = _findScrollableContainer(e.target, doc);
    if (!scrollable) {
      if (typeof e.preventDefault === "function") e.preventDefault();
      return;
    }

    const t = e.touches && e.touches[0];
    if (t && typeof t.clientY === "number") {
      const deltaY = t.clientY - _lastTouchY;
      _lastTouchY = t.clientY;
      const top = Number(scrollable.scrollTop || 0);
      const ch = Number(scrollable.clientHeight || 0);
      const sh = Number(scrollable.scrollHeight || 0);
      const atTop = top <= 0 && deltaY > 0;
      const atBottom = top + ch >= sh - 1 && deltaY < 0;
      if (atTop || atBottom) {
        if (typeof e.preventDefault === "function") e.preventDefault();
      }
    }
  }

  function initModalScrollLock() {
    const doc = _getDoc();
    if (!doc || _initialized) return;
    _initialized = true;

    if (typeof doc.addEventListener === "function") {
      doc.addEventListener("touchstart", _onTouchStart, { passive: true });
      doc.addEventListener("touchmove", _onTouchMove, { passive: false });
      doc.addEventListener("keydown", (ev) => {
        if (ev && ev.key === "Escape") {
          setTimeout(syncModalScrollLock, 0);
        }
      });
    }

    if (typeof globalScope.MutationObserver === "function" && doc.body) {
      _observer = new globalScope.MutationObserver(() => {
        syncModalScrollLock();
      });
      _observer.observe(doc.body, {
        attributes: true,
        attributeFilter: ["style", "class"],
        subtree: true,
      });
    }

    syncModalScrollLock();
  }

  globalScope.syncModalScrollLock = syncModalScrollLock;
  globalScope.isModalScrollLocked = () => _isLocked;
  globalScope.ModalScrollLock = {
    init: initModalScrollLock,
    sync: syncModalScrollLock,
    hasOpenModal,
    isLocked: () => _isLocked,
    _onTouchStart,
    _onTouchMove,
  };

  const doc = _getDoc();
  if (doc) {
    if (doc.readyState === "loading" && typeof doc.addEventListener === "function") {
      doc.addEventListener("DOMContentLoaded", initModalScrollLock);
    } else {
      initModalScrollLock();
    }
  }
})(typeof window !== "undefined" ? window : globalThis);
