/**
 * PRISONBOT WEBAPP CONTROLLER
 * Full SPA controller for player profile, bosses, prisons, routine, notifications & settings.
 */

const API_BASE = "/api/v1";
const ASSET_VERSION = "20261201_01";

function escapeHtml(str) {
  if (str === null || str === undefined) return "";
  return String(str)
    .replace(/&/g, "&amp;")
    .replace(/</g, "&lt;")
    .replace(/>/g, "&gt;")
    .replace(/"/g, "&quot;")
    .replace(/'/g, "&#39;");
}

function sanitizeNewsHtml(rawHtml) {
  if (!rawHtml) return "";
  const tpl = document.createElement("template");
  tpl.innerHTML = String(rawHtml);
  const allowedTags = new Set(["B", "STRONG", "I", "EM", "U", "S", "CODE", "PRE", "BLOCKQUOTE", "BR", "P", "A"]);
  const walk = (node) => {
    for (const child of Array.from(node.childNodes)) {
      if (child.nodeType === 1) {
        if (!allowedTags.has(child.tagName)) {
          const text = document.createTextNode(child.textContent || "");
          node.replaceChild(text, child);
          continue;
        }
        for (const attr of Array.from(child.attributes)) {
          const aname = attr.name.toLowerCase();
          if (child.tagName === "A" && aname === "href") {
            const hrefVal = (attr.value || "").trim();
            if (!/^(https?:\/\/|tg:\/\/)/i.test(hrefVal)) {
              child.removeAttribute("href");
            } else {
              child.setAttribute("target", "_blank");
              child.setAttribute("rel", "noopener noreferrer");
            }
          } else if (child.tagName === "A" && (aname === "target" || aname === "rel")) {
            continue;
          } else {
            child.removeAttribute(attr.name);
          }
        }
        walk(child);
      } else if (child.nodeType !== 3) {
        node.removeChild(child);
      }
    }
  };
  walk(tpl.content);
  return tpl.innerHTML;
}

// Original Game Assets Icons Map
const GAME_ICONS = {
  rubles: `/static/assets/icons/rubles.webp?v=${ASSET_VERSION}`,
  soap: `/static/assets/icons/soap.webp?v=${ASSET_VERSION}`,
  sugar: `/static/assets/icons/sugar.webp?v=${ASSET_VERSION}`,
  cigarettes: `/static/assets/icons/cigarettes.webp?v=${ASSET_VERSION}`,
  sprats: `/static/assets/icons/sprats.webp?v=${ASSET_VERSION}`,
  stew: `/static/assets/icons/stew.webp?v=${ASSET_VERSION}`,
  paper: "/static/assets/icons/paper.webp?v=2",
  knife: "/static/assets/icons/knife.webp",
  poison: "/static/assets/icons/poison.webp",
  gunshot: "/static/assets/icons/gunshot.webp",
  energy: "/static/assets/icons/energy.webp",
  authority: `/static/assets/icons/authority.webp?v=${ASSET_VERSION}`,
  respect: "/static/assets/icons/respect.webp",
  rating: "/static/assets/icons/respect.webp",
  biceps: `/static/assets/icons/game_biceps.webp?v=${ASSET_VERSION}`,
  keys: "/static/assets/icons/keys.webp",
  talents: "/static/assets/icons/talents.webp?v=2",
  boss: `/static/assets/icons/boss.webp?v=${ASSET_VERSION}`,
  vote: "/static/assets/icons/vote.webp",
  punchChest: "/static/assets/icons/punchChest.webp",
  kickBalls: "/static/assets/icons/kickBalls.webp",
  pokeEyes: "/static/assets/icons/pokeEyes.webp",
  kneeEar: "/static/assets/icons/kneeEar.webp",
  kolsik: "/static/assets/icons/kolsik.webp",
  baul: "/static/assets/icons/baul.webp",
  stash: `/static/assets/icons/stash.webp?v=${ASSET_VERSION}`,
  stashed_gear: `/static/assets/icons/stashed_gear.webp?v=${ASSET_VERSION}`,
  complect: `/static/assets/icons/complect.webp?v=${ASSET_VERSION}`,
  room_reward: `/static/assets/icons/room_reward.webp?v=${ASSET_VERSION}`,
  podogrev: `/static/assets/icons/podogrev.webp?v=${ASSET_VERSION}`,
  combo: "/static/assets/icons/combo.webp",
};

const UI_SVG_ICONS = {
  check: '<path d="M20 6 9 17l-5-5"/>',
  checkDouble: '<path d="M18 6 7 17l-5-5"/><path d="m22 10-7.5 7.5L13 16"/>',
  x: '<path d="M18 6 6 18"/><path d="m6 6 12 12"/>',
  trash: '<path d="M3 6h18"/><path d="M19 6v14c0 1-1 2-2 2H7c-1 0-2-1-2-2V6"/><path d="M8 6V4c0-1 1-2 2-2h4c1 0 2 1 2 2v2"/><line x1="10" x2="10" y1="11" y2="17"/><line x1="14" x2="14" y1="11" y2="17"/>',
  clock: '<circle cx="12" cy="13" r="8"/><path d="M12 9v4l2 2"/><path d="M9 2h6"/>',
  bell: '<path d="M6 8a6 6 0 0 1 12 0c0 7 3 9 3 9H3s3-2 3-9"/><path d="M10.3 21a1.94 1.94 0 0 0 3.4 0"/>',
  lock: '<rect width="18" height="11" x="3" y="11" rx="2" ry="2"/><path d="M7 11V7a5 5 0 0 1 10 0v4"/>',
  unlock: '<rect width="18" height="11" x="3" y="11" rx="2" ry="2"/><path d="M7 11V7a5 5 0 0 1 9.9-1"/>',
  alert: '<path d="m21.73 18-8-14a2 2 0 0 0-3.48 0l-8 14A2 2 0 0 0 4 21h16a2 2 0 0 0 1.73-3Z"/><path d="M12 9v4"/><path d="M12 17h.01"/>',
  "alert-triangle": '<path d="m21.73 18-8-14a2 2 0 0 0-3.48 0l-8 14A2 2 0 0 0 4 21h16a2 2 0 0 0 1.73-3Z"/><path d="M12 9v4"/><path d="M12 17h.01"/>',
  gift: '<rect x="3" y="8" width="18" height="4" rx="1"/><path d="M12 8v13"/><path d="M19 12v7a2 2 0 0 1-2 2H7a2 2 0 0 1-2-2v-7"/>',
  dice: '<rect width="12" height="12" x="2" y="10" rx="2"/><path d="m17.92 14 3.5-3.5a2.24 2.24 0 0 0 0-3l-5-4.92a2.24 2.24 0 0 0-3 0L10 6"/>',
  cards: '<rect width="12" height="16" x="4" y="4" rx="2"/><path d="m16 6 4 2-3 12-4-1"/>',
  flame: '<path d="M8.5 14.5A2.5 2.5 0 0 0 11 12c0-1.38-.5-2-1-3-1.072-2.143-.224-4.054 2-6 .5 2.5 2 4.9 4 6.5 2 1.6 3 3.5 3 5.5a7 7 0 1 1-14 0c0-1.153.433-2.294 1-3a2.5 2.5 0 0 0 2.5 2.5z"/>',
  trophy: '<path d="M6 9H4.5a2.5 2.5 0 0 1 0-5H6"/><path d="M18 9h1.5a2.5 2.5 0 0 0 0-5H18"/><path d="M4 22h16"/><path d="M18 2H6v7a6 6 0 0 0 12 0V2Z"/>',
  shield: '<path d="M12 22s8-4 8-10V5l-8-3-8 3v7c0 6 8 10 8 10z"/>',
  "shield-check": '<path d="M12 22s8-4 8-10V5l-8-3-8 3v7c0 6 8 10 8 10z"/><path d="m9 12 2 2 4-4"/>',
  crown: '<path d="m2 4 3 12h14l3-12-6 7-4-7-4 7-6-7zm3 16h14"/>',
  authority: '<path d="m2 4 3 12h14l3-12-6 7-4-7-4 7-6-7zm3 16h14"/>',
  zap: '<polygon points="13 2 3 14 12 14 11 22 21 10 12 10 13 2"/>',
  bolt: '<polygon points="13 2 3 14 12 14 11 22 21 10 12 10 13 2"/>',
  sun: '<circle cx="12" cy="12" r="4"/><path d="M12 2v2"/><path d="M12 20v2"/><path d="M2 12h2"/><path d="M20 12h2"/>',
  moon: '<path d="M12 3a6 6 0 0 0 9 9 9 9 0 1 1-9-9Z"/>',
  sword: '<polyline points="14.5 17.5 3 6 3 3 6 3 17.5 14.5"/><line x1="13" x2="19" y1="19" y2="13"/><line x1="16" x2="20" y1="16" y2="20"/>',
  swords: '<polyline points="14.5 17.5 3 6 3 3 6 3 17.5 14.5"/><line x1="13" x2="19" y1="19" y2="13"/><line x1="16" x2="20" y1="16" y2="20"/>',
  clipboard: '<rect width="8" height="4" x="8" y="2" rx="1" ry="1"/><path d="M16 4h2a2 2 0 0 1 2 2v14a2 2 0 0 1-2 2H6a2 2 0 0 1-2-2V6a2 2 0 0 1 2-2h2"/>',
  play: '<polygon points="6 3 20 12 6 21 6 3"/>',
  pause: '<rect width="4" height="16" x="6" y="4"/><rect width="4" height="16" x="14" y="4"/>',
  square: '<rect width="14" height="14" x="5" y="5" rx="2"/>',
  dot: '<circle cx="12" cy="12" r="5" fill="currentColor"/>',
  chain: '<path d="M10 13a5 5 0 0 0 7.54.54l3-3a5 5 0 0 0-7.07-7.07l-1.72 1.71"/><path d="M14 11a5 5 0 0 0-7.54-.54l-3 3a5 5 0 0 0 7.07 7.07l1.71-1.71"/>',
  radar: '<path d="M19.07 4.93A10 10 0 0 0 6.99 3.34"/><path d="M4 6h.01"/><path d="M2.29 9.62A10 10 0 1 0 21.31 8.35"/><circle cx="12" cy="12" r="2"/>',
  castle: '<path d="M22 20v-9H2v9a2 2 0 0 0 2 2h16a2 2 0 0 0 2-2Z"/><path d="M18 11V4H6v7"/>',
  news: '<path d="M4 22h16a2 2 0 0 0 2-2V4a2 2 0 0 0-2-2H8a2 2 0 0 0-2 2v16a2 2 0 0 1-2 2Zm0 0a2 2 0 0 1-2-2v-9c0-1.1.9-2 2-2h2"/>',
  ban: '<circle cx="12" cy="12" r="10"/><path d="m4.9 4.9 14.2 14.2"/>',
  user: '<path d="M19 21v-2a4 4 0 0 0-4-4H9a4 4 0 0 0-4 4v2"/><circle cx="12" cy="7" r="4"/>',
  "user-minus": '<path d="M16 21v-2a4 4 0 0 0-4-4H6a4 4 0 0 0-4 4v2"/><circle cx="9" cy="7" r="4"/><line x1="22" x2="16" y1="11" y2="11"/>',
  "user-plus": '<path d="M16 21v-2a4 4 0 0 0-4-4H6a4 4 0 0 0-4 4v2"/><circle cx="9" cy="7" r="4"/><line x1="19" x2="19" y1="8" y2="14"/><line x1="22" x2="16" y1="11" y2="11"/>',
  "user-check": '<path d="M16 21v-2a4 4 0 0 0-4-4H6a4 4 0 0 0-4 4v2"/><circle cx="9" cy="7" r="4"/><polyline points="16 11 18 13 22 9"/>',
  eye: '<path d="M2 12s3-7 10-7 10 7 10 7-3 7-10 7-10-7-10-7Z"/><circle cx="12" cy="12" r="3"/>',
  search: '<circle cx="11" cy="11" r="8"/><path d="m21 21-4.3-4.3"/>',
  filter: '<polygon points="22 3 2 3 10 12.46 10 19 14 21 14 12.46 22 3"/>',
  refresh: '<path d="M21 12a9 9 0 0 0-9-9 9.75 9.75 0 0 0-6.74 2.74L3 8"/><path d="M3 3v5h5"/><path d="M3 12a9 9 0 0 0 9 9 9.75 9.75 0 0 0 6.74-2.74L21 16"/><path d="M16 16h5v5"/>',
  pin: '<line x1="12" x2="12" y1="17" y2="22"/><path d="M5 17h14v-1.76a2 2 0 0 0-1.11-1.79l-1.78-.9A2 2 0 0 1 15 10.76V6h1a2 2 0 0 0 0-4H8a2 2 0 0 0 0 4h1v4.76a2 2 0 0 1-1.11 1.79l-1.78.9A2 2 0 0 0 5 15.24Z"/>',
  star: '<polygon points="12 2 15.09 8.26 22 9.27 17 14.14 18.18 21.02 12 17.77 5.82 21.02 7 14.14 2 9.27 8.91 8.26 12 2"/>',
  edit: '<path d="M17 3a2.85 2.83 0 1 1 4 4L7.5 20.5 2 22l1.5-5.5Z"/><path d="m15 5 4 4"/>',
  save: '<path d="M15.2 3a2 2 0 0 1 1.4.6l3.8 3.8a2 2 0 0 1 .6 1.4V19a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2V5a2 2 0 0 1 2-2z"/><path d="M17 21v-7a1 1 0 0 0-1-1H8a1 1 0 0 0-1 1v7"/><path d="M7 3v4a1 1 0 0 0 1 1h7"/>',
  copy: '<rect width="14" height="14" x="8" y="8" rx="2" ry="2"/><path d="M4 16c-1.1 0-2-.9-2-2V4c0-1.1.9-2 2-2h10c1.1 0 2 .9 2 2"/>',
  "external-link": '<path d="M15 3h6v6"/><path d="M10 14 21 3"/><path d="M18 13v6a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2V8a2 2 0 0 1 2-2h6"/>',
  calendar: '<rect width="18" height="18" x="3" y="4" rx="2"/><line x1="3" x2="21" y1="10" y2="10"/>',
  settings: '<circle cx="12" cy="12" r="3"/><path d="M19.4 15a1.65 1.65 0 0 0 .33 1.82l.06.06a2 2 0 0 1-2.83 2.83l-.06-.06a1.65 1.65 0 0 0-1.82-.33 1.65 1.65 0 0 0-1 1.51V21a2 2 0 0 1-4 0v-.09A1.65 1.65 0 0 0 9 19.4a1.65 1.65 0 0 0-1.82.33l-.06.06a2 2 0 0 1-2.83-2.83l.06-.06a1.65 1.65 0 0 0 .33-1.82 1.65 1.65 0 0 0-1.51-1H3a2 2 0 0 1 0-4h.09A1.65 1.65 0 0 0 4.6 9a1.65 1.65 0 0 0-.33-1.82l-.06-.06a2 2 0 0 1 2.83-2.83l.06.06a1.65 1.65 0 0 0 1.82.33H9a1.65 1.65 0 0 0 1-1.51V3a2 2 0 0 1 4 0v.09a1.65 1.65 0 0 0 1 1.51 1.65 1.65 0 0 0 1.82-.33l.06-.06a2 2 0 0 1 2.83 2.83l-.06.06a1.65 1.65 0 0 0-.33 1.82V9a1.65 1.65 0 0 0 1.51 1H21a2 2 0 0 1 0 4h-.09a1.65 1.65 0 0 0-1.51 1z"/>',
  info: '<circle cx="12" cy="12" r="10"/><path d="M12 16v-4"/><path d="M12 8h.01"/>',
  "chevron-down": '<path d="m6 9 6 6 6-6"/>',
  "chevron-right": '<path d="m9 18 6-6-6-6"/>',
};
const UI_SVG_PATHS = UI_SVG_ICONS;

function renderUiSvgIcon(name, options = {}) {
  const opts = typeof options === "number" ? { size: options } : (options || {});
  const size = Number(opts.size) > 0 ? Number(opts.size) : 15;
  const className = opts.className ? `ui-svg-icon ${String(opts.className).trim()}` : "ui-svg-icon";
  const filled = Boolean(opts.filled);
  let paths = UI_SVG_ICONS[name];
  if (!paths) {
    if (typeof console !== "undefined" && typeof console.warn === "function") {
      console.warn("[UI_SVG_ICONS] Unknown icon:", name);
    }
    paths = '<circle cx="12" cy="12" r="8"/><circle cx="12" cy="12" r="2" fill="currentColor"/>';
  }
  const fillAttr = filled ? "currentColor" : "none";
  return `<svg class="${className}" width="${size}" height="${size}" viewBox="0 0 24 24" fill="${fillAttr}" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true">${paths}</svg>`;
}

function renderUiIcon(name, size = 14) {
  return renderUiSvgIcon(name, { size });
}

function getDropIconHtml(drop) {
  const k = String((drop && (drop.kind || drop.type)) || "").toLowerCase();
  if (k === "stashed_gear" || k === "stash_gear") {
    return gameIcon("stashed_gear", "Заныканный шмот", "game-icon-sm");
  }
  if (k === "stash" || k === "collection" || k === "nycka") {
    return gameIcon("stash", "Нычка", "game-icon-sm");
  }
  if (k === "tattoo" || k === "tattoo_set") {
    return gameIcon("kolsik", "Наколка", "game-icon-sm");
  }
  if (k === "clothing" || k === "clothing_set" || k === "complect") {
    return gameIcon("complect", "Шмот", "game-icon-sm");
  }
  if (k === "room" || k === "camera") {
    return gameIcon("room_reward", "Хата", "game-icon-sm");
  }
  return renderUiIcon("gift", 14);
}

function getAppBasePrefix() {
  if (typeof window !== "undefined" && window.location && (window.location.pathname === "/prison" || window.location.pathname.startsWith("/prison/"))) {
    return "/prison";
  }
  return "";
}

function resolveAppAssetUrl(rawUrl) {
  if (!rawUrl) return "";
  let u = String(rawUrl).trim();
  if (!u) return "";
  if (/^data:/i.test(u)) return u;

  const cdnPrefix = "https://oldprison-prod-assets-cdn-yandex.luckygem.online/";
  if (u.startsWith(cdnPrefix)) {
    u = "api/v1/assets/proxy?path=" + u.slice(cdnPrefix.length).replace(/^\/+/, "");
  } else if (/^https?:\/\//i.test(u)) {
    try {
      const parsed = new URL(u);
      if (typeof window !== "undefined" && window.location && parsed.origin === window.location.origin && (parsed.pathname.includes("assets/proxy") || parsed.pathname.includes("/prison/"))) {
        u = parsed.pathname + parsed.search + parsed.hash;
      } else {
        return u;
      }
    } catch (e) {
      return u;
    }
  }

  let cleanPath = u.replace(/^(?:\.\/)+/, "").replace(/^\/+/, "");
  while (/^prison(?:\/|$)/i.test(cleanPath)) {
    cleanPath = cleanPath.replace(/^prison\/?/i, "");
  }
  if (!cleanPath) return "";
  if (/(?:^|\/)assets\/icons\/[^?#]+\.(?:webp|png|ico|svg)(?:$|\?|#)/i.test(cleanPath) && !/assets\/proxy/i.test(cleanPath)) {
    const ver = (typeof ASSET_VERSION !== "undefined" ? ASSET_VERSION : "20261126_03");
    const [pathAndQuery, hashPart] = cleanPath.split("#");
    const qIdx = pathAndQuery.indexOf("?");
    const pathOnly = qIdx >= 0 ? pathAndQuery.slice(0, qIdx) : pathAndQuery;
    const rawQuery = qIdx >= 0 ? pathAndQuery.slice(qIdx + 1) : "";
    const params = new URLSearchParams(rawQuery);
    params.set("v", ver);
    cleanPath = `${pathOnly}?${params.toString()}${hashPart ? "#" + hashPart : ""}`;
  }
  const base = getAppBasePrefix();
  return `${base}/${cleanPath}`;
}

function resolveAssetUrl(rawUrl) {
  return resolveAppAssetUrl(rawUrl);
}

function gameIcon(key, alt = "", cls = "game-icon") {
  const src = GAME_ICONS[key];
  if (!src) return alt ? `<span>${alt}</span>` : "";
  const resolved = resolveAppAssetUrl(src);
  return `<img src="${resolved}" class="${cls}" alt="${alt}" onerror="this.onerror=null;this.replaceWith('${alt || ''}')">`;
}

// Unified Resource Icon Map (Делюги -> Список предприятий & Центр уведомлений)
const RESOURCE_ICON_MAP = {
  authority: { src: `/static/assets/icons/authority.webp?v=${ASSET_VERSION}`, label: "Авторитет" },
  respect: { src: "/static/assets/icons/respect.webp", label: "Уважение" },
  rating: { src: "/static/assets/icons/respect.webp", label: "Уважение" },
  cigarettes: { src: `/static/assets/icons/cigarettes.webp?v=${ASSET_VERSION}`, label: "Папиросы" },
  cigs: { src: `/static/assets/icons/cigarettes.webp?v=${ASSET_VERSION}`, label: "Папиросы" },
  rubles: { src: `/static/assets/icons/rubles.webp?v=${ASSET_VERSION}`, label: "Рубли" },
  coins: { src: `/static/assets/icons/rubles.webp?v=${ASSET_VERSION}`, label: "Рубли" },
  sugar: { src: `/static/assets/icons/sugar.webp?v=${ASSET_VERSION}`, label: "Сахар" },
  paper: { src: "/static/assets/icons/paper.webp", label: "Туалетная бумага" },
  toiletpaper: { src: "/static/assets/icons/paper.webp", label: "Туалетная бумага" },
  toilet_paper: { src: "/static/assets/icons/paper.webp", label: "Туалетная бумага" },
  soap: { src: `/static/assets/icons/soap.webp?v=${ASSET_VERSION}`, label: "Мыло" },
  sprats: { src: `/static/assets/icons/sprats.webp?v=${ASSET_VERSION}`, label: "Шпроты" },
  shproty: { src: `/static/assets/icons/sprats.webp?v=${ASSET_VERSION}`, label: "Шпроты" },
  stew: { src: `/static/assets/icons/stew.webp?v=${ASSET_VERSION}`, label: "Тушенка" },
  condensed_milk: { src: null, label: "Сгущёнка" },
  hides: { src: null, label: "Нычки" },
  armband_5: { src: null, label: "Повязки" },
  energy: { src: "/static/assets/icons/energy.webp", label: "Энергия" },
  biceps: { src: `/static/assets/icons/game_biceps.webp?v=${ASSET_VERSION}`, label: "Бицепс" },
  talents: { src: "/static/assets/icons/talents.webp?v=2", label: "Таланты" },
  intellect: { src: "/static/assets/icons/talents.webp?v=2", label: "Интеллект" },
  keys: { src: "/static/assets/icons/keys.webp", label: "Ключи" },
  stash: { src: `/static/assets/icons/stash.webp?v=${ASSET_VERSION}`, label: "Нычка" },
  stashes: { src: `/static/assets/icons/stash.webp?v=${ASSET_VERSION}`, label: "Нычка" },
  stashed_gear: { src: `/static/assets/icons/stashed_gear.webp?v=${ASSET_VERSION}`, label: "Заныканный шмот" },
  signet: { src: `/static/assets/icons/game_signet.webp?v=${ASSET_VERSION}`, label: "Перстень" },
  ore_signet: { src: `/static/assets/icons/game_ore.webp?v=${ASSET_VERSION}`, label: "Руда" },
  knife: { src: "/static/assets/icons/knife.webp", label: "Финка" },
  poison: { src: "/static/assets/icons/poison.webp", label: "Яд" },
  gunshot: { src: "/static/assets/icons/gunshot.webp", label: "Самопал" },
};

function resolveResourceMeta(key, fallbackLabel = "") {
  const norm = String(key || "").trim().toLowerCase();
  if (RESOURCE_ICON_MAP[norm]) return RESOURCE_ICON_MAP[norm];
  const noPrefix = norm.replace(/^reward/, "");
  if (RESOURCE_ICON_MAP[noPrefix]) return RESOURCE_ICON_MAP[noPrefix];
  return { src: null, label: fallbackLabel || key || "Ресурс" };
}

function renderResourceIcon(key, cls = "res-icon", fallbackLabel = "") {
  const meta = resolveResourceMeta(key, fallbackLabel);
  if (!meta.src) {
    return `<span class="res-fallback-label" title="${meta.label}">${meta.label}</span>`;
  }
  const resolved = resolveAppAssetUrl(meta.src);
  return `<img src="${resolved}" class="${cls}" title="${meta.label}" alt="${meta.label}" onerror="this.onerror=null;this.replaceWith('${meta.label}')">`;
}

function renderResourceBadge(reward) {
  if (!reward) return "";
  const rawKey = reward.currency || reward.type || reward.rewardType || "";
  const meta = resolveResourceMeta(rawKey, reward.label || rawKey);
  const amt = Number(reward.amount ?? reward.value ?? 0);
  const iconHtml = meta.src
    ? `<img src="${meta.src}" class="res-icon" title="${meta.label}" alt="${meta.label}">`
    : `<span style="color: var(--muted-foreground); font-size: 10px;">${meta.label}</span>`;
  return `
    <span class="res-badge" title="${meta.label}">
      ${iconHtml}
      <span class="res-amt">+${formatNum(amt)}</span>
    </span>
  `;
}

// Global App State
let activeSection = "main";
let botConfig = {};
let playerProfile = {};
let bossData = {};
let prisonsData = {};
let catalogsData = { bosses: [], prisons: [], masters: [] };
let currentCatFilter = "all";
let currentPrisonId = 1;
let currentIsDay = true;

// Wardrobe & Fitting Room State
let wardrobeData = null;
let wardrobeTab = "regular"; // "regular" or "blind_kolsik"
let wardrobeSubtab = "tattoos"; // "tattoos", "clothing", "cameras"
let wardrobeFilterStatus = "all"; // "all", "owned", "unowned"
let wardrobeFilterCanBuy = false;
let wardrobeFilterBonus = "all"; // "all", "knife", "poison", "gunshot", "energy", "biceps", "special"
let wardrobeFilterSource = "all";
let wardrobeSearchQuery = "";
let fittingRoomPreview = null; // item or set previewed
let imageCache = new Map();

// ============================================================================
// 1. TELEGRAM WEBAPP & AUTH
// ============================================================================

const tg = window.Telegram?.WebApp;
if (tg) {
  try {
    tg.ready();
    tg.expand();
    if (tg.enableClosingConfirmation) {
      tg.enableClosingConfirmation();
    }
  } catch (e) {
    console.warn("Telegram WebApp initialization error:", e);
  }
}

function getAuthHeaders() {
  const headers = { "Content-Type": "application/json" };
  const adminToken = localStorage.getItem("prison_admin_token") || localStorage.getItem("admin_token") || "";
  if (adminToken) {
    headers["X-Admin-Token"] = adminToken;
  }
  const tgInitData = tg?.initData;
  if (tgInitData && tgInitData.length > 0) {
    headers["X-Telegram-Init-Data"] = tgInitData;
  }
  return headers;
}

let serverClockOffsetMs = 0;
let hasServerClockSync = false;

function syncServerClock(serverNowTs) {
  const ts = Number(serverNowTs);
  if (!Number.isFinite(ts) || ts <= 0) return;
  const serverMs = ts > 1e12 ? ts : ts * 1000;
  const measuredOffset = serverMs - Date.now();
  if (!hasServerClockSync || Math.abs(measuredOffset - serverClockOffsetMs) > 2000) {
    serverClockOffsetMs = measuredOffset;
    hasServerClockSync = true;
  } else {
    serverClockOffsetMs = serverClockOffsetMs * 0.7 + measuredOffset * 0.3;
  }
}

function getSyncedNowMs() {
  return Date.now() + serverClockOffsetMs;
}

function getSyncedNowSec() {
  return Math.floor(getSyncedNowMs() / 1000);
}

async function apiFetch(endpoint, options = {}) {
  const headers = { ...getAuthHeaders(), ...(options.headers || {}) };
  try {
    const res = await fetch(`${API_BASE}${endpoint}`, { ...options, headers });

    if (res.status === 401 || res.status === 403) {
      document.getElementById("auth-modal").style.display = "flex";
      throw new Error("Unauthorized");
    }

    const data = await res.json();
    if (data && typeof data === "object" && data.server_now_ts) {
      syncServerClock(data.server_now_ts);
    }
    return data;
  } catch (err) {
    console.error(`API Error [${endpoint}]:`, err);
    throw err;
  }
}

function updatePing(ms, tooltipText = "") {
  const el = document.getElementById("hud-ping");
  if (el) {
    el.textContent = `${ms} мс`;
    if (tooltipText) el.title = tooltipText;
    if (ms < 150) {
      el.style.color = "#34d399";
    } else if (ms < 350) {
      el.style.color = "#fbbf24";
    } else {
      el.style.color = "#f87171";
    }
  }
}

let _pingInFlight = false;
let _pingAbort = null;
let _pingTimerId = null;

async function measurePing() {
  if (_pingInFlight) return;
  _pingInFlight = true;
  if (_pingAbort) {
    try { _pingAbort.abort(); } catch (e) { }
  }
  _pingAbort = new AbortController();
  const timer = setTimeout(() => {
    try { _pingAbort?.abort(); } catch (e) { }
  }, 4000);
  const t0 = performance.now();
  try {
    const res = await fetch(`${API_BASE}/ping`, {
      headers: getAuthHeaders(),
      signal: _pingAbort.signal,
    });
    if (res.ok) {
      const uiRtt = Math.round(performance.now() - t0);
      const data = await res.json();
      if (data && data.ok) {
        const gamePing = Number(data.game_ping_ms);
        const hasGamePing = Number.isFinite(gamePing) && gamePing > 0;
        const displayMs = hasGamePing ? Math.round(gamePing) : uiRtt;
        const tooltip = `Игра (VPS -> Сервер): ${hasGamePing ? Math.round(gamePing) + " мс" : "н/д"} | Интерфейс (Браузер <-> VPS): ${uiRtt} мс`;
        updatePing(displayMs, tooltip);
      }
    }
  } catch (e) {
    // silent fallback
  } finally {
    clearTimeout(timer);
    _pingInFlight = false;
  }
}

function scheduleNextPing() {
  if (_pingTimerId) clearTimeout(_pingTimerId);
  _pingTimerId = setTimeout(async () => {
    if (!document.hidden) {
      await measurePing();
    }
    scheduleNextPing();
  }, 15000);
}

function _toastSvgIcon(type) {
  if (type === "success") {
    return '<svg class="ui-svg-icon" width="16" height="16" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M22 11.08V12a10 10 0 1 1-5.93-9.14"/><polyline points="22 4 12 14.01 9 11.01"/></svg>';
  }
  if (type === "error") {
    return '<svg class="ui-svg-icon" width="16" height="16" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><circle cx="12" cy="12" r="10"/><line x1="15" y1="9" x2="9" y2="15"/><line x1="9" y1="9" x2="15" y2="15"/></svg>';
  }
  if (type === "warning") {
    return '<svg class="ui-svg-icon" width="16" height="16" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="m21.73 18-8-14a2 2 0 0 0-3.48 0l-8 14A2 2 0 0 0 4 21h16a2 2 0 0 0 1.73-3Z"/><path d="M12 9v4"/><path d="M12 17h.01"/></svg>';
  }
  return '<svg class="ui-svg-icon" width="16" height="16" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><circle cx="12" cy="12" r="10"/><path d="M12 16v-4"/><path d="M12 8h.01"/></svg>';
}

function showToast(message, type = "info") {
  const container = document.getElementById("toast-container");
  if (!container) return;
  while (container.children.length >= 3) {
    container.firstElementChild?.remove();
  }
  const toast = document.createElement("div");
  toast.className = `toast ${type}`;

  const iconEl = document.createElement("span");
  iconEl.className = "toast-icon";
  iconEl.innerHTML = _toastSvgIcon(type);

  const msgEl = document.createElement("span");
  msgEl.className = "toast-msg";
  msgEl.textContent = String(message || "");

  const closeBtn = document.createElement("button");
  closeBtn.type = "button";
  closeBtn.className = "toast-close";
  closeBtn.setAttribute("aria-label", "Закрыть");
  closeBtn.innerHTML = '<svg class="ui-svg-icon" width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M18 6 6 18"/><path d="m6 6 12 12"/></svg>';

  let removed = false;
  const dismiss = () => {
    if (removed) return;
    removed = true;
    toast.remove();
  };
  closeBtn.addEventListener("click", (e) => {
    e.stopPropagation();
    dismiss();
  });
  toast.addEventListener("click", dismiss);

  toast.appendChild(iconEl);
  toast.appendChild(msgEl);
  toast.appendChild(closeBtn);
  container.appendChild(toast);
  setTimeout(dismiss, 3500);
}

// ============================================================================
// STALE-WHILE-REVALIDATE (SWR) CACHE (Мгновенное переключение вкладок 0 мс)
// ============================================================================
const _swrMemoryCache = new Map();

async function fetchWithSWR(cacheKey, fetcher, onData) {
  let cachedEntry = _swrMemoryCache.get(cacheKey);

  if (!cachedEntry) {
    try {
      const stored = sessionStorage.getItem("prison_swr_" + cacheKey);
      if (stored) {
        cachedEntry = JSON.parse(stored);
        _swrMemoryCache.set(cacheKey, cachedEntry);
      }
    } catch (e) { }
  }

  // 1. Немедленный показ кэшированных данных (0 мс)
  if (cachedEntry && cachedEntry.data) {
    try {
      onData(cachedEntry.data, true /* fromCache */);
    } catch (e) {
      console.debug("SWR cached render error:", e);
    }
  }

  // 2. Фоновое обновление с предотвращением лишней перерисовки DOM
  try {
    const freshData = await fetcher();
    const freshJson = JSON.stringify(freshData);
    if (!cachedEntry || cachedEntry.json !== freshJson) {
      _swrMemoryCache.set(cacheKey, { ts: Date.now(), json: freshJson, data: freshData });
      try {
        sessionStorage.setItem("prison_swr_" + cacheKey, JSON.stringify({ ts: Date.now(), json: freshJson, data: freshData }));
      } catch (e) { }
      onData(freshData, false /* fromCache */);
    }
    return freshData;
  } catch (err) {
    if (!cachedEntry) throw err;
    console.warn("SWR background update failed:", err);
  }
}

// ============================================================================
// 2. NAVIGATION & DRAWER
// ============================================================================

const drawer = document.getElementById("drawer");
const drawerOverlay = document.getElementById("drawer-overlay");
const btnDrawerOpen = document.getElementById("btn-drawer-open");
const btnDrawerClose = document.getElementById("btn-drawer-close");
const btnBell = document.getElementById("btn-bell");
const hudSectionTitle = document.getElementById("hud-section-title");

function openDrawer() {
  drawer.classList.add("open");
  drawerOverlay.classList.add("open");
}

function closeDrawer() {
  drawer.classList.remove("open");
  drawerOverlay.classList.remove("open");
}

btnDrawerOpen?.addEventListener("click", openDrawer);
btnDrawerClose?.addEventListener("click", closeDrawer);
drawerOverlay?.addEventListener("click", closeDrawer);

const sectionTitles = {
  main: "Главная (Профиль)",
  bosses: "Боссы и Рейды",
  prisons: "Ходки и Мастера",
  wardrobe: "Тату и Шмот",
  routine: "Делюги",
  poker: "Покер",
  fartovy: "Фартовый",
  wheel: "Колесо фортуны",
  zaruby: "Зарубы",
  friends: "Кореша (Заявки в друзья)",
  raids: "Рейды и Новости",
  notifications: "Центр уведомлений",
  settings: "Настройки (Мозг)",
};

function setTextIfChanged(el, nextText) {
  if (!el) return;
  const s = String(nextText ?? "");
  if (el.textContent !== s) el.textContent = s;
}

function setWidthIfChanged(el, pctStr) {
  if (!el) return;
  if (el.style.width !== pctStr) el.style.width = pctStr;
}

/**
 * Ключевой патчер DOM-списков: обновляет только изменившиеся элементы,
 * сохраняя существующие узлы DOM, фокус, hover и позицию скролла без мерцания.
 */
function reconcileKeyedList(container, items, getKey, getFp, createEl, updateEl, emptyHtml = "") {
  if (!container) return;
  const list = Array.isArray(items) ? items : [];
  if (list.length === 0) {
    if (container.dataset.emptySig !== "empty" || container.children.length !== 1) {
      container.innerHTML = emptyHtml;
      container.dataset.emptySig = "empty";
    }
    return;
  }

  if (container.dataset.emptySig === "empty") {
    container.innerHTML = "";
  }
  container.dataset.emptySig = "";

  const existingMap = new Map();
  Array.from(container.children).forEach(child => {
    const k = child.getAttribute("data-item-key");
    if (k) {
      existingMap.set(k, child);
    } else {
      child.remove();
    }
  });

  const keepKeys = new Set();
  list.forEach((item, idx) => {
    keepKeys.add(String(getKey(item, idx)));
  });

  existingMap.forEach((el, k) => {
    if (!keepKeys.has(k)) {
      el.remove();
      existingMap.delete(k);
    }
  });

  list.forEach((item, idx) => {
    const key = String(getKey(item, idx));
    const fp = String(getFp(item, idx));
    let el = existingMap.get(key);
    if (el) {
      if (el.dataset.fp !== fp) {
        updateEl(el, item, idx);
        el.dataset.fp = fp;
      }
    } else {
      el = createEl(item, idx);
      el.setAttribute("data-item-key", key);
      el.dataset.fp = fp;
    }
    const curAtIdx = container.children[idx] || null;
    if (curAtIdx !== el) {
      container.insertBefore(el, curAtIdx);
    }
  });
}

// Global LiveStateHub cache (warm slices & versions)
const liveSlices = {
  versions: {},
  data: {},
};

// Switch section with instant 0 ms synchronous hydration from warm LiveStateHub slices
function switchSection(secName) {
  if (!sectionTitles[secName]) secName = "main";
  activeSection = secName;

  try {
    document.documentElement.setAttribute("data-active-sec", secName);
    localStorage.setItem("prison_active_section", secName);
    window.location.hash = secName;
  } catch (e) { }

  document.querySelectorAll(".drawer-item").forEach(item => {
    if (item.getAttribute("data-sec") === secName) {
      item.classList.add("active");
    } else {
      item.classList.remove("active");
    }
  });

  document.querySelectorAll(".section-pane").forEach(pane => {
    if (pane.id === `sec-${secName}`) {
      pane.classList.add("active");
    } else {
      pane.classList.remove("active");
    }
  });

  if (hudSectionTitle) {
    hudSectionTitle.textContent = sectionTitles[secName] || "PrisonBot";
  }

  closeDrawer();

  // Instant 0 ms synchronous render from warm LiveStateHub cache (if already warmed)
  if (secName === "main") {
    if (liveSlices.data.profile) renderProfileData(liveSlices.data.profile);
    else loadProfile();
    loadTalents();
    if (liveSlices.data.collections) {
      if (typeof renderCollectionsData === "function") renderCollectionsData(liveSlices.data.collections);
    } else {
      loadCollections();
    }
  }
  if (secName === "bosses") {
    if (liveSlices.data.boss) renderBossData(liveSlices.data.boss);
    else loadBoss();
    loadBossBuffs();
  }
  if (secName === "prisons") {
    if (liveSlices.data.prisons) renderPrisonsData(liveSlices.data.prisons);
    else loadPrisons();
  }
  if (secName === "wardrobe") loadWardrobe();
  if (secName === "routine") {
    renderBusinesses();
    if (liveSlices.data.monthly) renderMonthlyStateData(liveSlices.data.monthly);
    else loadMonthlyState();
    if (liveSlices.data.bauls) renderBaulsData(liveSlices.data.bauls);
    else loadBauls();
    loadKatalaStatus();
    if (typeof loadZarubyState === "function") loadZarubyState();
  }
  if (secName === "poker" && typeof loadPokerState === "function") loadPokerState();
  if (secName === "fartovy" && typeof loadFartovyState === "function") loadFartovyState();
  if (secName === "wheel" && typeof loadWheelState === "function") loadWheelState();
  if (secName === "zaruby" && typeof loadZarubyState === "function") loadZarubyState();
  if (secName === "friends") {
    if (liveSlices.data.friends) renderFriendsSummaryData(liveSlices.data.friends);
    else loadFriendsSummary();
    if (liveSlices.data.friend_requests) renderFriendRequestsData(liveSlices.data.friend_requests);
    else loadFriendRequests();
    if (liveSlices.data.friends_stats) renderFriendsAuditData(liveSlices.data.friends_stats);
    else loadFriendsAudit();
  }
  if (secName === "raids") {
    if (liveSlices.data.radar && typeof renderActivePlayersRadarFromData === "function") {
      renderActivePlayersRadarFromData(liveSlices.data.radar);
    }
    loadRaidsSection({ silent: Boolean(liveSlices.data.radar) });
  }
  if (secName === "notifications") loadNotifications(currentCatFilter);
}

document.querySelectorAll(".drawer-item").forEach(item => {
  item.addEventListener("click", () => {
    const sec = item.getAttribute("data-sec");
    if (sec) switchSection(sec);
  });
});

btnBell?.addEventListener("click", () => {
  switchSection("notifications");
});

// ============================================================================
// 3. NUMBER & TIME FORMATTERS
// ============================================================================

function formatNum(num) {
  if (num === null || num === undefined) return "-";
  return Number(num).toLocaleString("ru-RU");
}

function formatShopCurrencyRu(currency, amount = 0) {
  const key = String(currency || "").trim().toLowerCase();
  const n = Math.abs(Math.floor(Number(amount) || 0));
  const r100 = n % 100;
  const r10 = n % 10;
  const form = (r100 >= 11 && r100 <= 14) ? 2 : (r10 === 1 ? 0 : (r10 >= 2 && r10 <= 4 ? 1 : 2));
  const formsMap = {
    soap: ["мыла", "мыла", "мыла"],
    rubles: ["руб.", "руб.", "руб."],
    ruble: ["руб.", "руб.", "руб."],
    rub: ["руб.", "руб.", "руб."],
    coins: ["руб.", "руб.", "руб."],
    cigarettes: ["папирос", "папирос", "папирос"],
    cigs: ["папирос", "папирос", "папирос"],
    sugar: ["сахара", "сахара", "сахара"],
    paper: ["туал. бумаги", "туал. бумаги", "туал. бумаги"],
    toilet_paper: ["туал. бумаги", "туал. бумаги", "туал. бумаги"],
    toiletpaper: ["туал. бумаги", "туал. бумаги", "туал. бумаги"],
    tp: ["туал. бумаги", "туал. бумаги", "туал. бумаги"],
    signet: ["печатки", "печаток", "печаток"],
    signets: ["печатки", "печаток", "печаток"],
    vote: ["голоса", "голосов", "голосов"],
    votes: ["голоса", "голосов", "голосов"],
    energy: ["энергии", "энергии", "энергии"],
    chips: ["фишки", "фишек", "фишек"],
    gold: ["золота", "золота", "золота"],
    keys: ["ключа", "ключей", "ключей"],
    key: ["ключа", "ключей", "ключей"],
    authority: ["авторитета", "авторитета", "авторитета"],
    respect: ["уважения", "уважения", "уважения"],
  };
  if (formsMap[key]) return formsMap[key][form];
  return currency ? String(currency) : "";
}

function parseUtcOrIsoDate(raw) {
  if (!raw) return null;
  if (raw instanceof Date) return Number.isNaN(raw.getTime()) ? null : raw;
  let s = String(raw).trim();
  if (!s) return null;
  if (/^\d{4}-\d{2}-\d{2} \d{2}:\d{2}/.test(s)) {
    s = s.replace(" ", "T");
  }
  if (/^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}/.test(s) && !/(Z|[+-]\d{2}:?\d{2})$/i.test(s)) {
    s += "Z";
  }
  const d = new Date(s);
  return Number.isNaN(d.getTime()) ? null : d;
}

function formatMoscowTime(raw) {
  const d = parseUtcOrIsoDate(raw);
  if (!d) return "";
  return d.toLocaleTimeString("ru-RU", {
    timeZone: "Europe/Moscow",
    hour: "2-digit",
    minute: "2-digit",
  });
}

function formatMoscowDateTime(raw) {
  const d = parseUtcOrIsoDate(raw);
  if (!d) return "";
  return d.toLocaleString("ru-RU", {
    timeZone: "Europe/Moscow",
    day: "2-digit",
    month: "2-digit",
    hour: "2-digit",
    minute: "2-digit",
  });
}

function formatCountdown(totalSeconds, opts = {}) {
  const sec = Math.max(0, Math.floor(Number(totalSeconds) || 0));
  if (sec <= 0) return opts.compact ? "00:00" : "00:00:00";
  const d = Math.floor(sec / 86400);
  const rem = sec % 86400;
  const h = Math.floor(rem / 3600);
  const m = Math.floor((rem % 3600) / 60);
  const s = rem % 60;
  const hh = String(h).padStart(2, "0");
  const mm = String(m).padStart(2, "0");
  const ss = String(s).padStart(2, "0");
  if (d > 0) {
    return `${d}д ${hh}:${mm}:${ss}`;
  }
  if (opts.compact && h === 0) {
    return `${mm}:${ss}`;
  }
  return `${hh}:${mm}:${ss}`;
}

function getSplitFlapUrgency(remainingSec) {
  if (remainingSec === null || remainingSec === undefined) return "ended";
  const num = Number(remainingSec);
  if (!Number.isFinite(num) || num <= 0) return "ended";
  const sec = Math.floor(num);
  if (sec <= 600) return "critical";
  if (sec <= 3600) return "urgent";
  return "normal";
}

function formatSplitFlapParts(remainingSec) {
  if (remainingSec === null || remainingSec === undefined || !Number.isFinite(Number(remainingSec))) {
    return { days: null, h1: "-", h2: "-", m1: "-", m2: "-", s1: "-", s2: "-", hasDays: false, isEmpty: true };
  }
  const sec = Math.max(0, Math.floor(Number(remainingSec)));
  const d = Math.floor(sec / 86400);
  const rem = sec % 86400;
  const h = Math.floor(rem / 3600);
  const m = Math.floor((rem % 3600) / 60);
  const s = rem % 60;
  const hh = String(h).padStart(2, "0");
  const mm = String(m).padStart(2, "0");
  const ss = String(s).padStart(2, "0");
  return {
    days: d > 0 ? String(d) : null,
    h1: hh[0],
    h2: hh[1],
    m1: mm[0],
    m2: mm[1],
    s1: ss[0],
    s2: ss[1],
    hasDays: d > 0,
    isEmpty: false,
  };
}

function _triggerSplitFlapTick(slotEl) {
  if (!slotEl || !slotEl.classList) return;
  if (slotEl._ccTickTimer) {
    clearTimeout(slotEl._ccTickTimer);
    slotEl._ccTickTimer = null;
  }
  slotEl.classList.remove("cc-flap-tick");
  const addTick = () => {
    if (slotEl.classList) slotEl.classList.add("cc-flap-tick");
  };
  if (typeof requestAnimationFrame === "function") {
    requestAnimationFrame(addTick);
  } else {
    setTimeout(addTick, 0);
  }
  slotEl._ccTickTimer = setTimeout(() => {
    if (slotEl.classList) slotEl.classList.remove("cc-flap-tick");
    slotEl._ccTickTimer = null;
  }, 200);
}

function updateSplitFlapTimer(el, label, remainingSec, fallbackText) {
  if (!el) return;
  if (el.classList && !el.classList.contains("event-timer-host")) {
    el.classList.add("event-timer-host");
  }
  const urgency = getSplitFlapUrgency(remainingSec);
  const parts = formatSplitFlapParts(remainingSec);
  const safeLabel = String(label || "").trim();
  const safeFallback = String(fallbackText != null ? fallbackText : "—");
  const sig = parts.hasDays ? "d_hms" : "hms";

  if (el.dataset && el.dataset.urgency !== urgency) {
    el.dataset.urgency = urgency;
  }

  let isInitialBuild = false;
  if (!el._ccSplitBuilt || el._ccSplitSig !== sig) {
    isInitialBuild = true;
    el._ccSplitBuilt = true;
    el._ccSplitSig = sig;
    const daysHtml = parts.hasDays
      ? `<span class="cc-flap-group cc-flap-days-group"><span class="cc-flap-digit cc-flap-days" data-slot="days"></span><span class="cc-flap-unit">д</span></span>`
      : "";
    el.innerHTML =
      `<span class="theme-stock-only cc-split-stock-fallback"></span>` +
      `<span class="theme-cc-only cc-split-timer" aria-label="">` +
      `<span class="cc-split-label"></span>` +
      `<span class="cc-split-digits">` +
      daysHtml +
      `<span class="cc-flap-group"><span class="cc-flap-digit" data-slot="h1"></span><span class="cc-flap-digit" data-slot="h2"></span></span>` +
      `<span class="cc-flap-sep">:</span>` +
      `<span class="cc-flap-group"><span class="cc-flap-digit" data-slot="m1"></span><span class="cc-flap-digit" data-slot="m2"></span></span>` +
      `<span class="cc-flap-sep">:</span>` +
      `<span class="cc-flap-group"><span class="cc-flap-digit" data-slot="s1"></span><span class="cc-flap-digit" data-slot="s2"></span></span>` +
      `</span>` +
      `</span>`;
    const fallbackEl = el.querySelector(".cc-split-stock-fallback");
    const timerEl = el.querySelector(".cc-split-timer");
    const labelEl = el.querySelector(".cc-split-label");
    const slots = {};
    el.querySelectorAll(".cc-flap-digit[data-slot]").forEach((node) => {
      const k = node.getAttribute("data-slot");
      if (k) slots[k] = node;
    });
    el._ccSplitRefs = { fallbackEl, timerEl, labelEl, slots };
  }

  const refs = el._ccSplitRefs || {};
  if (!refs.timerEl && !refs.fallbackEl) {
    if (el.textContent !== safeFallback) el.textContent = safeFallback;
    return;
  }
  if (refs.fallbackEl && refs.fallbackEl.textContent !== safeFallback) {
    refs.fallbackEl.textContent = safeFallback;
  }
  if (refs.timerEl && refs.timerEl.getAttribute("aria-label") !== safeFallback) {
    refs.timerEl.setAttribute("aria-label", safeFallback);
  }
  if (refs.labelEl) {
    if (refs.labelEl.textContent !== safeLabel) {
      refs.labelEl.textContent = safeLabel;
    }
    const wantDisplay = safeLabel ? "" : "none";
    if (refs.labelEl.style && refs.labelEl.style.display !== wantDisplay) {
      refs.labelEl.style.display = wantDisplay;
    }
  }
  const slots = refs.slots || {};
  Object.keys(slots).forEach((key) => {
    const slotEl = slots[key];
    const nextChar = parts[key] != null ? String(parts[key]) : "";
    if (slotEl && slotEl.textContent !== nextChar) {
      slotEl.textContent = nextChar;
      if (!isInitialBuild) {
        _triggerSplitFlapTick(slotEl);
      }
    }
  });
}

// ============================================================================
// 4. DATA LOADERS & RENDERING
// ============================================================================

// --- 4.1 Base State & Config ---
function renderAppVersionBadge(verInfo) {
  if (!verInfo || typeof verInfo !== "object") return;
  const badge = document.getElementById("app-version-badge");
  if (!badge) return;
  const ver = String(verInfo.version || "3.0.0");
  const sha = verInfo.git_sha ? ` · #${String(verInfo.git_sha).slice(0, 7)}` : "";
  badge.textContent = `Автономный клиент · v${ver}`;
  badge.title = `Версия v${ver}${sha}${verInfo.deployed_at ? " (" + verInfo.deployed_at + ")" : ""}`;
  window._lastAppVersionInfo = verInfo;
}

function formatVersionDateMsk(isoString) {
  const raw = String(isoString || "").trim();
  if (!raw) return "—";
  const parsed = new Date(raw);
  if (Number.isNaN(parsed.getTime())) return raw;
  const msk = new Date(parsed.getTime() + 3 * 3600 * 1000);
  const pad = (n) => String(n).padStart(2, "0");
  const dd = pad(msk.getUTCDate());
  const mm = pad(msk.getUTCMonth() + 1);
  const yyyy = msk.getUTCFullYear();
  const hh = pad(msk.getUTCHours());
  const mi = pad(msk.getUTCMinutes());
  const ss = pad(msk.getUTCSeconds());
  return `${dd},${mm},${yyyy} ${hh}.${mi}.${ss} МСК`;
}

function renderVersionChangelogModalHtml(info) {
  if (!info || typeof info !== "object") {
    return '<div style="font-size: 12px; color: var(--muted-foreground);">Нет данных о версии</div>';
  }
  const ver = escapeHtml(info.version || "3.0.0");
  const bump = escapeHtml(String(info.last_bump_type || "patch").toUpperCase());
  const deployedMsk = escapeHtml(
    typeof formatVersionDateMsk === "function"
      ? formatVersionDateMsk(info.deployed_at)
      : String(info.deployed_at || "—")
  );
  const _fmtMsk = (iso) => {
    if (typeof formatVersionDateMsk === "function") return formatVersionDateMsk(iso);
    const raw = String(iso || "").trim();
    if (!raw) return "—";
    const d = new Date(raw);
    if (Number.isNaN(d.getTime())) return raw;
    const m = new Date(d.getTime() + 3 * 3600 * 1000);
    const p = (n) => String(n).padStart(2, "0");
    return `${p(m.getUTCDate())},${p(m.getUTCMonth() + 1)},${m.getUTCFullYear()} ${p(m.getUTCHours())}.${p(m.getUTCMinutes())}.${p(m.getUTCSeconds())} МСК`;
  };
  const deployedMskFinal = escapeHtml(_fmtMsk(info.deployed_at));
  const history = Array.isArray(info.history) ? info.history : [];
  const histHtml = history.length
    ? history.map(h => `
        <div class="version-history-item">
          <div class="version-history-top">
            <span class="version-history-ver">v${escapeHtml(h.version || "")}</span>
            <span class="version-bump-tag version-bump-${escapeHtml(String(h.type || "patch").toLowerCase())}">${escapeHtml(String(h.type || "patch").toUpperCase())}</span>
            <span class="version-history-meta">${escapeHtml(_fmtMsk(h.date))}</span>
          </div>
          <div class="version-history-summary">${escapeHtml(h.summary || "")}</div>
        </div>
      `).join("")
    : '<div style="font-size: 11px; color: var(--muted-foreground);">История релизов пока пуста</div>';
  return `
    <div class="version-current-box">
      <div><strong>Текущая версия:</strong> v${ver} <span class="version-bump-tag version-bump-${escapeHtml(String(info.last_bump_type || "patch").toLowerCase())}">${bump}</span></div>
      <div style="font-size: 11px; color: var(--muted-foreground); margin-top: 4px;">Обновлено: ${deployedMskFinal}</div>
      <div class="version-semver-hint">SemVer: <b>MAJOR</b> (крупные изменения) · <b>MINOR</b> (новые фичи/режимы) · <b>PATCH</b> (фиксы)</div>
    </div>
    <div class="version-history-title">История релизов</div>
    <div class="version-history-list">${histHtml}</div>
  `;
}

async function openVersionChangelogModal() {
  const modal = document.getElementById("version-changelog-modal");
  const body = document.getElementById("version-modal-body");
  if (!modal || !body) return;
  modal.style.display = "flex";
  if (window._lastAppVersionInfo) {
    body.innerHTML = renderVersionChangelogModalHtml(window._lastAppVersionInfo);
  }
  try {
    const res = await apiFetch("/version");
    if (res && res.success) {
      renderAppVersionBadge(res);
      body.innerHTML = renderVersionChangelogModalHtml(res);
    }
  } catch (e) {
    if (!window._lastAppVersionInfo) {
      body.innerHTML = `<div style="font-size: 12px; color: var(--danger);">Ошибка загрузки версии: ${escapeHtml(e.message || e)}</div>`;
    }
  }
}

document.getElementById("app-version-badge")?.addEventListener("click", openVersionChangelogModal);
document.getElementById("btn-version-modal-close")?.addEventListener("click", () => {
  const modal = document.getElementById("version-changelog-modal");
  if (modal) modal.style.display = "none";
});
document.getElementById("version-changelog-modal")?.addEventListener("click", (e) => {
  if (e.target && e.target.id === "version-changelog-modal") {
    e.target.style.display = "none";
  }
});

function applyStateData(data) {
  if (!data || !data.success) return;
  liveSlices.data.state = data;
  if (data.app_version) {
    renderAppVersionBadge(data.app_version);
  }

  botConfig = data.config || {};
  updateConfigUI(botConfig);
  updateNightModeBanner(botConfig, data.scheduler || {});
  if (data.maintenance) {
    renderMaintenanceOverlay(data.maintenance);
  }
  if (data.katala_guard && data.katala_guard.rubles_guard_tripped) {
    renderKatalaFreeStatus({ success: true, guard_tripped: true, free_available: false });
  }
  if (data.parcels_progress && typeof renderParcelsProgress === "function") {
    renderParcelsProgress(data.parcels_progress);
  }
  if (data.resource_deltas && typeof renderResourceDeltas === "function") {
    renderResourceDeltas(data.resource_deltas, data.snapshot || null);
  }
  if (data.snapshot && data.snapshot.stew !== undefined) {
    setTextIfChanged(document.getElementById("cur-stew"), formatNum(data.snapshot.stew));
  }
  if (data.game_resources && typeof renderHomeGameResources === "function") {
    renderHomeGameResources(data.game_resources);
    if (typeof renderRoutineGameBadges === "function") {
      renderRoutineGameBadges(data.game_resources);
    }
  }
  if (data.domain_revisions && typeof handleDomainRevisionsSync === "function") {
    handleDomainRevisionsSync(data.domain_revisions);
  }

  const isPaused = Boolean(data.scheduler?.is_paused);
  const isSleeping = Boolean(data.scheduler?.night_mode_active);
  const isError = Boolean(data.maintenance?.is_maintenance);
  const badge = document.getElementById("hud-status-badge");
  const drawerState = document.getElementById("drawer-scheduler-state");
  if (badge) {
    const beacon = badge.querySelector?.(".status-beacon");
    const label = badge.querySelector?.(".status-beacon-label");
    let stateClass = "is-active";
    let labelText = "Активен";
    if (isError) {
      stateClass = "is-error";
      labelText = "Техработы";
    } else if (isPaused) {
      stateClass = "is-paused";
      labelText = "Пауза";
    } else if (isSleeping) {
      stateClass = "is-sleeping";
      labelText = "Сон";
    }
    badge.classList?.toggle("paused", isPaused && !isError);
    badge.classList?.toggle("sleeping", isSleeping && !isPaused && !isError);
    badge.classList?.toggle("error", isError);
    if (beacon) {
      beacon.classList?.remove("is-active", "is-paused", "is-sleeping", "is-error");
      beacon.classList?.add(stateClass);
    }
    if (label) {
      setTextIfChanged(label, labelText);
    } else {
      setTextIfChanged(badge, labelText);
    }
  }
  if (drawerState) {
    setTextIfChanged(drawerState, isPaused ? "Планировщик: На паузе" : "Планировщик: Активен");
  }

  updateNotificationCounts(data.counts || {});
  if (data.asset_version) {
    checkUiAssetVersion(data.asset_version);
  }
}

let _dismissedAssetVersion = null;
function checkUiAssetVersion(serverAssetVersion) {
  const srv = String(serverAssetVersion || "").trim();
  const banner = typeof document !== "undefined" ? document.getElementById("ui-update-banner") : null;
  if (!banner) return;
  if (!srv || srv === ASSET_VERSION || _dismissedAssetVersion === srv) {
    banner.style.display = "none";
    return;
  }
  banner.dataset.serverAssetVersion = srv;
  banner.style.display = "flex";
}

async function applyUiUpdateNow() {
  const btn = document.getElementById("btn-ui-update-apply");
  if (btn) btn.disabled = true;
  try {
    if ("serviceWorker" in navigator) {
      const reg = await navigator.serviceWorker.getRegistration();
      if (reg) {
        await reg.update().catch(() => { });
        const swWaiting = reg.waiting;
        if (swWaiting) {
          await new Promise((resolve) => {
            let done = false;
            const finish = () => {
              if (!done) {
                done = true;
                resolve();
              }
            };
            navigator.serviceWorker.addEventListener("controllerchange", finish, { once: true });
            swWaiting.postMessage({ type: "SKIP_WAITING" });
            setTimeout(finish, 1500);
          });
        }
      }
      if (typeof caches !== "undefined" && caches.keys) {
        const keys = await caches.keys().catch(() => []);
        await Promise.all(
          keys.filter((k) => k.startsWith("prisonbot-assets-")).map((k) => caches.delete(k).catch(() => { }))
        );
      }
    }
  } catch (e) {
    console.debug("applyUiUpdateNow:", e);
  }
  window.location.reload();
}

function openSleepSettings() {
  if (typeof switchTab === "function") {
    switchTab("settings");
  }
  setTimeout(() => {
    const el = document.getElementById("settings-sleep-section");
    if (!el) return;
    el.scrollIntoView({ behavior: "smooth", block: "center" });
    el.classList.remove("highlight-focus-pulse");
    void el.offsetWidth;
    el.classList.add("highlight-focus-pulse");
    setTimeout(() => {
      el.classList.remove("highlight-focus-pulse");
    }, 2000);
  }, 60);
}

async function refreshState() {
  try {
    const data = await apiFetch("/state");
    applyStateData(data);
    if (!liveSlices.data.monthly) {
      loadMonthlyState();
    }
  } catch (err) {
    console.warn("refreshState error:", err);
  }
}

function updateNotificationCounts(counts) {
  const unread = counts.unread || 0;
  const bellBadge = document.getElementById("hud-bell-count");
  const drawerBadge = document.getElementById("drawer-unread-badge");

  if (bellBadge) {
    bellBadge.textContent = unread;
    bellBadge.style.display = unread > 0 ? "flex" : "none";
  }
  if (drawerBadge) {
    drawerBadge.textContent = unread;
    drawerBadge.style.display = unread > 0 ? "inline-block" : "none";
  }

  // Update pills badges
  ["all", "unread", "bosses", "prisons", "business", "other"].forEach(cat => {
    const el = document.getElementById(`cnt-${cat}`);
    if (el) el.textContent = counts[cat] || 0;
  });
}

function updateNightModeBanner(cfg, scheduler) {
  const banner = document.getElementById("boss-night-mode-banner");
  const textEl = document.getElementById("boss-night-mode-text");
  if (!banner || !textEl) return;
  const active = Boolean(scheduler && scheduler.night_mode_active);
  if (!active) {
    banner.style.display = "none";
    return;
  }
  const endHour = Number(cfg?.sleep_end_hour ?? 7) % 24;
  const endStr = String(endHour).padStart(2, "0") + ":00";
  setTextIfChanged(textEl, `Ночной режим до ${endStr} МСК (автобой боссов на паузе)`);
  banner.style.display = "block";
}

let _maintenancePollTimer = null;
let _maintenanceTickTimer = null;
let _maintenanceStartedAtMs = null;
let _maintenanceActive = false;

function formatMaintenanceDuration(seconds) {
  const sec = Math.max(0, Math.floor(Number(seconds) || 0));
  if (sec < 60) return "Длится меньше минуты";
  if (sec < 3600) {
    return `Длится ${Math.floor(sec / 60)} мин`;
  }
  const h = Math.floor(sec / 3600);
  const m = Math.floor((sec % 3600) / 60);
  return `Длится ${h} ч ${m} мин`;
}

function stopMaintenanceTimers() {
  if (_maintenancePollTimer) {
    clearInterval(_maintenancePollTimer);
    _maintenancePollTimer = null;
  }
  if (_maintenanceTickTimer) {
    clearInterval(_maintenanceTickTimer);
    _maintenanceTickTimer = null;
  }
}

function renderMaintenanceOverlay(maintenanceState) {
  const isActive = Boolean(maintenanceState && (maintenanceState.active || maintenanceState.is_maintenance));
  const wasActive = _maintenanceActive;
  _maintenanceActive = isActive;

  let durText = "";
  let metaText = "";
  if (isActive) {
    let durSec = Number(maintenanceState.duration_sec || 0);
    if (maintenanceState.started_at) {
      const parsedMs = Date.parse(maintenanceState.started_at);
      if (!Number.isNaN(parsedMs)) {
        _maintenanceStartedAtMs = parsedMs;
        durSec = Math.max(durSec, Math.floor((Date.now() - parsedMs) / 1000));
      }
    } else if (_maintenanceStartedAtMs == null) {
      _maintenanceStartedAtMs = Date.now() - durSec * 1000;
    }
    durText = formatMaintenanceDuration(durSec);
    const attempts = Number(maintenanceState.check_attempts || 0);
    metaText = `Проверок: ${attempts} · автопроверка каждые 10 сек`;
  } else {
    _maintenanceStartedAtMs = null;
  }

  if (typeof document !== "undefined") {
    const overlay = document.getElementById("maintenance-overlay");
    const durEl = document.getElementById("maintenance-duration");
    const metaEl = document.getElementById("maintenance-meta");
    if (overlay) {
      overlay.style.display = isActive ? "flex" : "none";
    }
    if (isActive) {
      if (durEl) durEl.textContent = durText;
      if (metaEl) {
        metaEl.textContent = metaText;
        metaEl.title = maintenanceState.reason ? String(maintenanceState.reason) : "";
      }
      if (!_maintenanceTickTimer && typeof setInterval === "function") {
        _maintenanceTickTimer = setInterval(() => {
          if (_maintenanceStartedAtMs != null && durEl) {
            const s = Math.max(0, Math.floor((Date.now() - _maintenanceStartedAtMs) / 1000));
            durEl.textContent = formatMaintenanceDuration(s);
          }
        }, 1000);
      }
      if (!_maintenancePollTimer && typeof setInterval === "function" && typeof apiFetch === "function") {
        _maintenancePollTimer = setInterval(async () => {
          try {
            const st = await apiFetch("/server-health");
            renderMaintenanceOverlay(st);
          } catch (e) { }
        }, 5000);
      }
    } else {
      stopMaintenanceTimers();
      if (wasActive && typeof refreshState === "function") {
        if (typeof showToast === "function") showToast("Игра ожила! Все воркеры возобновлены", "success");
        refreshState();
        if (typeof loadProfile === "function") loadProfile();
        if (typeof switchSection === "function" && typeof activeSection !== "undefined") {
          switchSection(activeSection);
        }
      }
    }
  }

  return { active: isActive, durText, metaText, recovered: Boolean(wasActive && !isActive) };
}

document.getElementById("btn-maintenance-recheck")?.addEventListener("click", async () => {
  const btn = document.getElementById("btn-maintenance-recheck");
  if (!btn || btn.disabled) return;
  btn.disabled = true;
  const orig = btn.textContent;
  btn.textContent = "Проверяем...";
  try {
    const res = await apiFetch("/server-health/check", { method: "POST" });
    renderMaintenanceOverlay(res);
    if (res && res.active) {
      showToast("Игровой сервер пока не отвечает", "info");
    }
  } catch (e) {
    showToast("Ошибка проверки сервера", "error");
  } finally {
    btn.disabled = false;
    btn.textContent = orig;
  }
});

let _katalaStatusSeq = 0;

function formatKatalaWaitTime(secondsLeft) {
  const sec = Math.max(0, Math.floor(Number(secondsLeft) || 0));
  if (sec <= 0) return "";
  if (sec >= 3600) {
    const h = Math.floor(sec / 3600);
    const m = Math.floor((sec % 3600) / 60);
    return `${h}ч ${String(m).padStart(2, "0")}м`;
  }
  const m = Math.floor(sec / 60);
  const s = sec % 60;
  return `${m}м ${String(s).padStart(2, "0")}с`;
}

function renderKatalaFreeStatus(statusData) {
  let text = "";
  let color = "#9ca3af";
  let disabled = true;
  let title = "";

  if (!statusData || statusData.success === false) {
    text = "Статус Каталы не проверен (запуск заблокирован)";
    color = "#fbbf24";
    disabled = true;
    title = statusData && statusData.error ? String(statusData.error) : "";
  } else if (statusData.guard_tripped === true) {
    text = "Авто-Катала остановлена защитой рублей";
    color = "#f87171";
    disabled = true;
    title = (statusData.guard && statusData.guard.guard_reason) ? String(statusData.guard.guard_reason) : "";
  } else if (statusData.free_available === true) {
    text = "Бесплатная игра доступна (0 ₽)";
    color = "#34d399";
    disabled = false;
  } else {
    disabled = true;
    color = "#f59e0b";
    const waitStr = formatKatalaWaitTime(statusData.seconds_left);
    if (waitStr) {
      text = `Бесплатная игра использована · следующая через ${waitStr}`;
    } else {
      text = "Бесплатная игра сегодня уже использована";
    }
    title = [statusData.next_free_at_msk, statusData.reason].filter(Boolean).join(" · ");
  }

  if (typeof document !== "undefined") {
    const el = document.getElementById("katala-free-status-badge");
    if (el) {
      if (typeof setTextIfChanged === "function") setTextIfChanged(el, text);
      else el.textContent = text;
      el.style.color = color;
      el.title = title;
    }
    const btn = document.getElementById("btn-katala-play") || document.querySelector('button[data-target="katala"]');
    if (btn) {
      btn.disabled = disabled;
    }
  }

  return { text, color, disabled, title };
}

async function loadKatalaStatus() {
  const seq = ++_katalaStatusSeq;
  try {
    const data = await apiFetch("/daily/katala-status");
    if (seq !== _katalaStatusSeq) return null;
    renderKatalaFreeStatus(data);
    return data;
  } catch (e) {
    if (seq !== _katalaStatusSeq) return null;
    renderKatalaFreeStatus({ success: false, free_available: false, error: e.message });
    return null;
  }
}

function updateConfigUI(cfg) {
  // Sync HUD Master Switch
  const isPaused = Boolean(cfg.is_paused);
  const masterSwitch = document.getElementById("hud-master-switch");
  const masterText = document.getElementById("hud-master-text");
  if (masterSwitch) masterSwitch.checked = !isPaused;
  if (masterText) masterText.textContent = isPaused ? "БОТ: ВЫКЛ" : "БОТ: ВКЛ";

  // Sync checkboxes
  const checkboxKeys = [
    "is_paused", "sleep_mode_enabled", "auto_toilet_paper", "auto_business",
    "auto_beard", "auto_podogrev", "auto_podogrev_send", "auto_katala", "auto_monthly_tasks",
    "auto_poker_enabled", "auto_fartovy_enabled", "auto_zaruby_enabled",
    "auto_biceps", "auto_spit_balanda", "auto_throw_yeast",
    "auto_boss_enabled", "auto_boss_hits", "auto_boss_summon", "boss_auto_melee",
    "boss_allow_paid_weapons", "boss_auto_buy_keys", "auto_prison", "auto_masters", "auto_gifts",
    "auto_friends", "auto_events", "friend_accept_all", "friend_auto_decline_below",
    "auto_kolsik"
  ];
  checkboxKeys.forEach(k => {
    const el = document.getElementById(`cfg-${k}`);
    if (el && cfg[k] !== undefined) {
      el.checked = Boolean(cfg[k]);
    }
  });

  // Sync Boss Queue UI
  updateBossQueueUI(cfg.boss_targets || []);

  // Sync Boss Auto-Buy Keys UI
  syncBossAutoBuyKeysUI(cfg);

  // Sync Kolsik Currency
  if (cfg.kolsik_currency) {
    const isRub = cfg.kolsik_currency === "rubles";
    const rubRadio = document.getElementById("kolsik-cur-rubles");
    const papRadio = document.getElementById("kolsik-cur-paper");
    if (rubRadio) rubRadio.checked = isRub;
    if (papRadio) papRadio.checked = !isRub;
  }

  const autoFriendsSec = document.getElementById("cfg-auto_friends_sec");
  if (autoFriendsSec && cfg.auto_friends !== undefined) {
    autoFriendsSec.checked = Boolean(cfg.auto_friends);
  }

  const zarubyTierEl = document.getElementById("cfg-auto_zaruby_tier");
  if (zarubyTierEl && cfg.auto_zaruby_tier) {
    zarubyTierEl.value = cfg.auto_zaruby_tier;
  }

  // Filter mode AND / OR
  const filterMode = cfg.friend_filter_mode || "and";
  document.getElementById("btn-filter-mode-and")?.classList.toggle("active", filterMode === "and");
  document.getElementById("btn-filter-mode-or")?.classList.toggle("active", filterMode === "or");

  // Auto-parse news toggle
  const autoParseNewsEl = document.getElementById("cfg-auto_parse_news_raids");
  if (autoParseNewsEl && cfg.auto_parse_news_raids !== undefined) {
    autoParseNewsEl.checked = Boolean(cfg.auto_parse_news_raids);
  }

  // Auto-cleanup controls
  const autoCleanupEl = document.getElementById("cfg-auto_friend_cleanup");
  if (autoCleanupEl && cfg.auto_friend_cleanup !== undefined) {
    autoCleanupEl.checked = Boolean(cfg.auto_friend_cleanup);
  }
  const inactDaysEl = document.getElementById("cfg-friend_cleanup_inactive_days");
  if (inactDaysEl && cfg.friend_cleanup_inactive_days !== undefined) {
    inactDaysEl.value = cfg.friend_cleanup_inactive_days;
  }
  const dailyLimEl = document.getElementById("cfg-friend_cleanup_daily_limit");
  if (dailyLimEl && cfg.friend_cleanup_daily_limit !== undefined) {
    dailyLimEl.value = cfg.friend_cleanup_daily_limit;
  }

  // Sleep hours
  const startEl = document.getElementById("cfg-sleep_start_hour");
  const endEl = document.getElementById("cfg-sleep_end_hour");
  if (startEl && cfg.sleep_start_hour !== undefined) startEl.value = cfg.sleep_start_hour;
  if (endEl && cfg.sleep_end_hour !== undefined) endEl.value = cfg.sleep_end_hour;

  // Friend filter thresholds
  const friendInputs = [
    "friend_min_talents", "friend_min_poison_damage",
    "friend_min_level", "friend_min_authority", "friend_min_biceps"
  ];
  friendInputs.forEach(k => {
    const el = document.getElementById(`cfg-${k}`);
    if (el && cfg[k] !== undefined) {
      el.value = cfg[k];
    }
  });
}

// --- 4.2 Live Profile (Главная) ---
function renderProfileData(data) {
  if (!data || !data.success) return;
  liveSlices.data.profile = data;
  playerProfile = data;
  if (data.characterLayers) {
    window.characterLayers = data.characterLayers;
  }
  const prof = data.profile || {};
  const cur = data.currencies || {};
  const wep = data.weapons || {};

  setTextIfChanged(document.getElementById("player-nickname"), prof.nickname || "Арестант");
  setTextIfChanged(document.getElementById("player-level-badge"), `Ур. ${prof.level || 1}`);
  setTextIfChanged(document.getElementById("player-avatar-badge"), (prof.nickname || "П")[0].toUpperCase());

  setTextIfChanged(document.getElementById("stat-authority"), formatNum(prof.authority));
  setTextIfChanged(document.getElementById("stat-biceps"), formatNum(prof.biceps));
  const totalTalents = window.totalTalentsCached || prof.talentPointsTotal || prof.talents || 0;
  setTextIfChanged(document.getElementById("stat-talents"), formatNum(totalTalents));

  const curEnergy = prof.energy || 0;
  const maxEnergy = prof.maxEnergy || 50;
  setTextIfChanged(document.getElementById("stat-energy"), `${curEnergy}/${maxEnergy}`);
  setTextIfChanged(document.getElementById("prison-stat-energy"), `${curEnergy}/${maxEnergy}`);
  const energyPct = Math.min(100, Math.round((curEnergy / maxEnergy) * 100));
  setWidthIfChanged(document.getElementById("energy-progress-fill"), `${energyPct}%`);
  setWidthIfChanged(document.getElementById("prison-energy-progress-fill"), `${energyPct}%`);
  updateEnergyTimer();

  setTextIfChanged(document.getElementById("cur-cigs"), formatNum(cur.cigarettes));
  setTextIfChanged(document.getElementById("cur-sugar"), formatNum(cur.sugar));
  setTextIfChanged(document.getElementById("cur-rubles"), formatNum(cur.rubles));
  setTextIfChanged(document.getElementById("cur-paper"), formatNum(cur.paper));
  setTextIfChanged(document.getElementById("cur-soap"), formatNum(cur.soap));
  if (cur.stew !== undefined) {
    setTextIfChanged(document.getElementById("cur-stew"), formatNum(cur.stew));
  }
  if (data.parcels_progress && typeof renderParcelsProgress === "function") {
    renderParcelsProgress(data.parcels_progress);
  }
  renderResourceDeltas(data.resource_deltas, cur);

  setTextIfChanged(document.getElementById("inv-poison-count"), `${wep.poisonCount || 0} шт.`);
  setTextIfChanged(document.getElementById("inv-gunshot-count"), `${wep.gunshotCount || 0} шт.`);
  setTextIfChanged(document.getElementById("inv-knife-count"), `${wep.knifeCount || 0} шт.`);

  setTextIfChanged(document.getElementById("boss-poison-count"), `${wep.poisonCount || 0} шт.`);
  setTextIfChanged(document.getElementById("boss-gunshot-count"), `${wep.gunshotCount || 0} шт.`);
  setTextIfChanged(document.getElementById("boss-knife-count"), `${wep.knifeCount || 0} шт.`);

  renderBusinesses();

  if (data.toiletPaper || prof.toiletPaper) {
    updateToiletPaperState(data.toiletPaper || prof.toiletPaper);
  } else {
    updateToiletPaperState({ canClaim: Boolean(prof.canClaimToiletPaper), resetMode: "midnight_msk" });
  }
}

function formatResourceDelta(value) {
  if (value === null || value === undefined || value === "" || Number.isNaN(Number(value))) {
    return { text: "", cls: "is-empty" };
  }
  const n = Math.trunc(Number(value));
  if (n > 0) return { text: `+${formatNum(n)}`, cls: "is-positive" };
  if (n < 0) return { text: `-${formatNum(Math.abs(n))}`, cls: "is-negative" };
  return { text: "0", cls: "is-zero" };
}

function renderParcelsProgress(parcels) {
  if (!parcels || typeof parcels !== "object") return;
  if (parcels.stew_count !== undefined && parcels.stew_count !== null) {
    setTextIfChanged(document.getElementById("cur-stew"), formatNum(parcels.stew_count));
  }
  const aCur = Math.max(0, Number(parcels.achievements_current || 0));
  const aTgt = Math.max(1, Number(parcels.achievements_target || 50));
  const aPct = Math.min(100, Math.round((aCur / aTgt) * 100));
  setTextIfChanged(document.getElementById("home-achiev-progress-text"), `${aCur} / ${aTgt}`);
  setWidthIfChanged(document.getElementById("home-achiev-progress-fill"), `${aPct}%`);

  const pCur = Math.max(0, Number(parcels.guaranteed_item_current || 0));
  const pTgt = Math.max(1, Number(parcels.guaranteed_item_target || 20));
  const pPct = Math.min(100, Math.round((pCur / pTgt) * 100));
  setTextIfChanged(document.getElementById("home-parcel-pity-text"), `${pCur} / ${pTgt}`);
  setWidthIfChanged(document.getElementById("home-parcel-pity-fill"), `${pPct}%`);
}

function renderResourceDeltas(resourceDeltas, currentCurrencies = null) {
  const keys = [
    ["cigarettes", "cigarettes"],
    ["sugar", "sugar"],
    ["rubles", "rubles"],
    ["paper", "paper"],
    ["soap", "soap"],
    ["stew", "stew"],
    ["poker_chips", "pokerChips"],
    ["match_red", "redMatches"],
    ["match_blue", "blueMatches"],
    ["wheel_tickets", "wheelTickets"],
    ["weapon_poison", "weapon_poison"],
    ["weapon_gunshot", "weapon_gunshot"],
    ["weapon_knife", "weapon_knife"],
  ];
  const deltas = (resourceDeltas && resourceDeltas.deltas) || {};
  const baseline = (resourceDeltas && resourceDeltas.baseline) || {};
  const capturedAt = resourceDeltas && resourceDeltas.captured_at ? formatMoscowTime(resourceDeltas.captured_at) : "";
  const timePrefix = capturedAt ? `с ${capturedAt}` : "за сутки";

  for (const [key, aliasKey] of keys) {
    const el = document.getElementById(`res-${key}-delta`);
    if (!el) continue;
    const rawVal = Object.prototype.hasOwnProperty.call(deltas, key)
      ? deltas[key]
      : (Object.prototype.hasOwnProperty.call(deltas, aliasKey) ? deltas[aliasKey] : null);
    const formatted = formatResourceDelta(rawVal);
    el.className = `resource-delta ${formatted.cls}`;
    setTextIfChanged(el, formatted.text);
    if (formatted.cls !== "is-empty" && Object.prototype.hasOwnProperty.call(baseline, key)) {
      const baseVal = Number(baseline[key] || 0);
      const curVal = currentCurrencies && currentCurrencies[key] !== undefined
        ? Number(currentCurrencies[key])
        : baseVal + Number(rawVal || 0);
      el.title = `Суточная дельта (МСК, ${timePrefix}): было ${formatNum(baseVal)} -> стало ${formatNum(curVal)} (${formatted.text})`;
    } else {
      el.title = "";
    }
  }
}

async function loadProfile() {
  try {
    const data = await apiFetch("/live/profile");
    renderProfileData(data);
  } catch (err) {
    console.warn("loadProfile error:", err);
  }
}

let toiletPaperResetState = null;
let _tpRefreshTriggered = false;

function updateToiletPaperState(tpObj) {
  if (!tpObj) return;
  const targetMs = tpObj.nextResetAt
    ? Date.parse(tpObj.nextResetAt)
    : (tpObj.secondsUntilReset ? getSyncedNowMs() + Number(tpObj.secondsUntilReset) * 1000 : null);
  toiletPaperResetState = {
    canClaim: Boolean(tpObj.canClaim),
    resetMode: tpObj.resetMode || "midnight_msk",
    nextResetMs: Number.isFinite(targetMs) ? targetMs : null,
  };
  _tpRefreshTriggered = false;
  updateToiletPaperTimer();
}

function updateToiletPaperTimer() {
  const badge = document.getElementById("toilet-paper-timer-badge");
  const btn = document.querySelector('.btn-routine-action[data-target="toilet_paper"]');
  if (!badge) return;

  if (!toiletPaperResetState) {
    badge.className = "tp-timer-badge";
    badge.textContent = "Загрузка статуса...";
    return;
  }

  if (toiletPaperResetState.canClaim) {
    badge.className = "tp-timer-badge tp-timer-ready";
    badge.textContent = "Доступно сейчас";
    if (btn) btn.disabled = false;
    return;
  }

  const nowMs = getSyncedNowMs();
  let remSec = 0;
  if (toiletPaperResetState.nextResetMs) {
    remSec = Math.max(0, Math.floor((toiletPaperResetState.nextResetMs - nowMs) / 1000));
  } else {
    // Fallback compute next 00:00 MSK (UTC+3)
    const mskOffsetMs = 3 * 3600 * 1000;
    const nowMsk = new Date(nowMs + mskOffsetMs);
    const nextMidnightMsk = Date.UTC(nowMsk.getUTCFullYear(), nowMsk.getUTCMonth(), nowMsk.getUTCDate() + 1, 0, 0, 0) - mskOffsetMs;
    remSec = Math.max(0, Math.floor((nextMidnightMsk - nowMs) / 1000));
  }

  if (remSec <= 0) {
    badge.className = "tp-timer-badge tp-timer-ready";
    badge.textContent = "Сброс наступил — обновление...";
    if (!_tpRefreshTriggered) {
      _tpRefreshTriggered = true;
      loadProfile();
    }
    return;
  }

  badge.className = "tp-timer-badge tp-timer-wait";
  badge.textContent = `Сброс через ${formatCountdown(remSec)}`;
}

function updateEnergyTimer() {
  const timerEls = [
    document.getElementById("energy-restore-timer"),
    document.getElementById("prison-energy-restore-timer"),
  ].filter(Boolean);
  if (!playerProfile || !playerProfile.profile) return;
  const prof = playerProfile.profile;
  const rawEnergy = Number(prof.energy || 0);
  const maxEnergy = Number(prof.maxEnergy || 50);

  const lastTimeStr = prof.lastEnergyRestoreTime;
  const interval = Math.max(1, Number(prof.energyRestoreIntervalSeconds || 300));
  const nowSec = (typeof getSyncedNowMs === "function" ? getSyncedNowMs() : Date.now()) / 1000;

  let effectiveEnergy = rawEnergy;
  let remaining = interval;
  const absNextTs = Number(prof.next_energy_at_ts || 0);
  if (rawEnergy < maxEnergy && absNextTs > 0) {
    if (nowSec >= absNextTs) {
      const extraTicks = 1 + Math.floor((nowSec - absNextTs) / interval);
      effectiveEnergy = Math.min(maxEnergy, rawEnergy + extraTicks);
      remaining = Math.max(0, Math.floor(interval - ((nowSec - absNextTs) % interval)));
    } else {
      remaining = Math.max(0, Math.floor(absNextTs - nowSec));
    }
  } else if (lastTimeStr && rawEnergy < maxEnergy) {
    const lastSec = new Date(lastTimeStr).getTime() / 1000;
    if (!isNaN(lastSec) && lastSec > 0 && nowSec >= lastSec) {
      const diff = nowSec - lastSec;
      const regenTicks = Math.floor(diff / interval);
      if (regenTicks > 0) {
        effectiveEnergy = Math.min(maxEnergy, rawEnergy + regenTicks);
      }
      const elapsed = diff % interval;
      remaining = Math.max(0, Math.floor(interval - elapsed));
    }
  }

  // Плавная локальная интерполяция энергии на Главной и в Ходках синхронно
  for (const statEl of [document.getElementById("stat-energy"), document.getElementById("prison-stat-energy")]) {
    if (statEl) {
      setTextIfChanged(statEl, `${effectiveEnergy}/${maxEnergy}`);
    }
  }
  const pct = maxEnergy > 0 ? Math.min(100, Math.round((effectiveEnergy / maxEnergy) * 100)) : 0;
  for (const fillEl of [document.getElementById("energy-progress-fill"), document.getElementById("prison-energy-progress-fill")]) {
    if (fillEl && maxEnergy > 0) {
      setWidthIfChanged(fillEl, `${pct}%`);
    }
  }

  if (timerEls.length === 0) return;
  let timerText = "восстановление: --:--";
  if (effectiveEnergy >= maxEnergy) {
    timerText = "восстановление: Максимум";
  } else if (lastTimeStr && !isNaN(new Date(lastTimeStr).getTime())) {
    const m = Math.floor(remaining / 60);
    const s = Math.floor(remaining % 60);
    timerText = `восстановление: ${String(m).padStart(2, "0")}:${String(s).padStart(2, "0")}`;
  }
  for (const tEl of timerEls) {
    setTextIfChanged(tEl, timerText);
  }
}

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

    const curHp = session.currentHp || 0;
    const maxHp = session.maxHp || 1;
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
        energyEl.innerHTML = `${gameIcon("energy", "${typeof renderUiIcon === 'function' ? renderUiIcon('zap', 14) : ''}", "game-icon-sm")} <span>${dTxt} / ${nTxt}</span>`;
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

// --- 4.5 Live Catalogs ---
async function loadCatalogs() {
  try {
    const data = await apiFetch("/catalogs");
    if (!data.success) return;
    catalogsData = data;

    // Populate Daily Boss Queue Checklist
    renderBossQueueChecklist(data.bosses || []);
  } catch (err) {
    console.warn("loadCatalogs error:", err);
  }
}

function renderBossQueueChecklist(bosses) {
  const container = document.getElementById("boss-queue-checklist");
  if (!container) return;

  const normalizeTarget = item => {
    if (typeof item === "object" && item !== null) {
      return {
        bossId: Number(item.bossId ?? item.boss_id ?? item.id),
        name: item.name || item.bossName,
        mode: item.mode || "pacansky",
        limit: Number(item.limit || 7),
        enabled: item.enabled !== false,
      };
    }
    return { bossId: Number(item), mode: "pacansky", limit: 7, enabled: true };
  };

  const currentTargets = (Array.isArray(botConfig.boss_targets) ? botConfig.boss_targets : []).map(normalizeTarget);
  const patchRow = (row, b) => {
    const isChecked = currentTargets.some(t => t.bossId === Number(b.id) && t.enabled !== false);
    const chk = row.querySelector("input");
    const lbl = row.querySelector(".boss-q-label");
    setTextIfChanged(lbl, `${b.name} (${formatNum(b.hp)} HP)`);
    if (chk && chk.checked !== isChecked) chk.checked = isChecked;
  };

  reconcileKeyedList(
    container,
    bosses || [],
    b => b.id,
    b => `${b.id}|${b.name}|${b.hp}|${currentTargets.some(t => t.bossId === Number(b.id) && t.enabled !== false)}`,
    b => {
      const isChecked = currentTargets.some(t => t.bossId === Number(b.id) && t.enabled !== false);
      const row = document.createElement("label");
      row.setAttribute("data-boss-id", String(b.id));
      row.style.cssText = "display: flex; align-items: center; justify-content: space-between; background: var(--secondary); padding: 6px 10px; border-radius: 6px; cursor: pointer;";
      row.innerHTML = `
        <span class="boss-q-label" style="font-size: 12px; font-weight: 600;">${b.name} (${formatNum(b.hp)} HP)</span>
        <input type="checkbox" value="${b.id}" ${isChecked ? 'checked' : ''} style="width: 16px; height: 16px;">
      `;
      const chk = row.querySelector("input");
      chk.addEventListener("change", async () => {
        let targets = (Array.isArray(botConfig.boss_targets) ? botConfig.boss_targets : []).map(normalizeTarget);
        if (chk.checked) {
          const idx = targets.findIndex(t => t.bossId === Number(b.id));
          if (idx >= 0) {
            targets[idx].enabled = true;
          } else {
            targets.push({ bossId: Number(b.id), name: b.name, mode: "pacansky", limit: 7, enabled: true });
          }
        } else {
          targets = targets.filter(t => t.bossId !== Number(b.id));
        }
        botConfig.boss_targets = targets;
        updateBossQueueUI(targets);
        await apiFetch("/config", {
          method: "PATCH",
          body: JSON.stringify({ boss_targets: targets }),
        });
        showToast("Очередь боссов обновлена", "info");
      });
      return row;
    },
    (row, b) => patchRow(row, b),
    '<div style="color: var(--muted-foreground); font-size: 11px;">Каталог боссов пуст</div>'
  );
}

// --- 4.6 Routine & Businesses ---
let isBusinessesExpanded = false;

function renderBusinesses() {
  const container = document.getElementById("businesses-list");
  const pillsContainer = document.getElementById("biz-pending-pills");
  const bizList = playerProfile.businesses || [];

  // 1. Pending rewards pills in accordion header
  if (pillsContainer) {
    const pending = playerProfile.pendingResources || {};
    const orderedKeys = ["cigarettes", "rubles", "authority", "respect", "rating", "sugar"];
    const pills = [];
    for (const key of orderedKeys) {
      if (pending[key]) {
        pills.push(`<span class="biz-pending-pill">${renderResourceBadge({ currency: key, amount: pending[key] })}</span>`);
      }
    }
    for (const [key, val] of Object.entries(pending)) {
      if (val && !orderedKeys.includes(key)) {
        pills.push(`<span class="biz-pending-pill">${renderResourceBadge({ currency: key, amount: val })}</span>`);
      }
    }
    if (pills.length === 0) {
      pills.push('<span class="biz-pending-pill">0 ресурсов</span>');
    }
    pillsContainer.innerHTML = pills.join("");
  }

  const btnToggleText = document.getElementById("btn-toggle-biz-text");
  const btnToggleIcon = document.getElementById("btn-toggle-biz-icon");
  setTextIfChanged(btnToggleText, `(${bizList.length})`);
  setTextIfChanged(btnToggleIcon, isBusinessesExpanded ? "▴" : "▾");

  if (!container) return;
  const patchBiz = (item, b) => {
    const rewardAmount = b.rewardPerLevel ? b.rewardPerLevel * (b.level || 1) : (b.currentReward || 0);
    const rewardInfo = rewardAmount ? `+${formatNum(rewardAmount)} / 8ч` : "";
    const titleEl = item.querySelector(".biz-title");
    if (titleEl) {
      const zoneBadge = b.prisonName ? ` <span style="font-weight: 500; font-size: 10px; color: var(--muted-foreground);">· ${b.prisonName}</span>` : "";
      const titleHtml = `${b.title || b.name || `Бизнес #${b.businessId || ''}`}${zoneBadge}`;
      if (titleEl.innerHTML !== titleHtml) titleEl.innerHTML = titleHtml;
    }
    const subEl = item.querySelector(".biz-sub");
    if (subEl) {
      const html = `${renderResourceIcon(b.rewardType || 'cigarettes', 'res-icon')} <span>${rewardInfo || 'Доход'}</span>`;
      if (subEl.innerHTML !== html) subEl.innerHTML = html;
    }
    setTextIfChanged(item.querySelector(".biz-lvl"), `Ур. ${b.level || 0}/${b.maxLevel || 8}`);
  };

  reconcileKeyedList(
    container,
    bizList,
    b => `${b.businessId}-${b.prisonId || 1}`,
    b => `${b.businessId}|${b.prisonId}|${b.prisonName || ''}|${b.title}|${b.level}|${b.rewardPerLevel}`,
    b => {
      const item = document.createElement("div");
      item.setAttribute("data-biz-id", String(b.businessId));
      item.style.cssText = "display: flex; justify-content: space-between; align-items: center; background: var(--secondary); padding: 8px 10px; border-radius: 6px;";
      item.innerHTML = `
        <div>
          <div class="biz-title" style="font-weight: 700; color: #fff;"></div>
          <div class="biz-sub" style="font-size: 10px; color: var(--muted-foreground);"></div>
        </div>
        <div style="display: flex; align-items: center; gap: 8px;">
          <span class="biz-lvl" style="color: #34d399; font-weight: 700; font-size: 12px;"></span>
          <button class="btn btn-secondary btn-sm btn-upgrade-biz" data-biz-id="${b.businessId}" data-prison-id="${b.prisonId}" style="padding: 3px 8px; font-size: 11px;">
            Улучшить
          </button>
        </div>
      `;
      item.querySelector(".btn-upgrade-biz").addEventListener("click", async () => {
        try {
          const res = await apiFetch("/actions/business/upgrade", {
            method: "POST",
            body: JSON.stringify({ businessId: b.businessId, prisonId: b.prisonId }),
          });
          if (res.success) {
            showToast(`Бизнес ${b.title || ''} успешно улучшен!`, "success");
            loadProfile();
          }
        } catch (e) {
          showToast(`Ошибка улучшения: ${e.message}`, "error");
        }
      });
      patchBiz(item, b);
      return item;
    },
    (item, b) => patchBiz(item, b),
    '<div style="color: var(--muted-foreground); font-size: 11px; padding: 6px;">Нет приобретенных бизнесов</div>'
  );
}

let monthlyScheduleExpanded = false;
let _monthlyScrolledOnce = false;

function toggleMonthlyScheduleAccordion(forceState = null) {
  monthlyScheduleExpanded = forceState !== null ? Boolean(forceState) : !monthlyScheduleExpanded;
  const acc = document.getElementById("monthly-schedule-accordion");
  const body = document.getElementById("monthly-schedule-body");
  if (acc) acc.setAttribute("data-expanded", monthlyScheduleExpanded ? "true" : "false");
  if (body) body.style.display = monthlyScheduleExpanded ? "block" : "none";
  if (monthlyScheduleExpanded && !_monthlyScrolledOnce && body) {
    _monthlyScrolledOnce = true;
    const todayRow = body.querySelector(".monthly-schedule-row.is-today");
    todayRow?.scrollIntoView?.({ block: "center", behavior: "smooth" });
  }
}

document.getElementById("btn-toggle-monthly-schedule")?.addEventListener("click", () => {
  toggleMonthlyScheduleAccordion();
});

function renderMonthlyStateData(data) {
  const el = document.getElementById("monthly-progress-text");
  if (!el) return;
  if (data) liveSlices.data.monthly = data;
  if (data && data.success && (data.state || Array.isArray(data.schedule))) {
    const st = data.state || {};
    const completedCnt = Number(data.completed_count ?? st.summary?.completedCount ?? st.user?.completedCount ?? 0);
    const totalDays = Number(data.total_days ?? st.summary?.totalDays ?? 30);
    const completedDisp = st.summary?.completedDisplay || `${completedCnt}/${totalDays}`;
    const rewardsList = Array.isArray(data.rewards) ? data.rewards : [];
    const claimableCnt = rewardsList.length
      ? rewardsList.filter(r => r.claimable).length
      : (Array.isArray(st.user?.claimableTiers) ? st.user.claimableTiers.length : 0);

    let text = `Выполнено: <b>${escapeHtml(completedDisp)}</b> • Готово к сбору наград: <b>${claimableCnt}</b>`;
    const todayTask = data.today_task || st.today;
    if (todayTask && todayTask.title) {
      const cur = Number(todayTask.current ?? todayTask.progress ?? 0);
      const tgt = Number(todayTask.target ?? 0);
      const progSuffix = tgt > 0 ? ` (${cur}/${tgt})` : "";
      text += ` • Сегодня: <i>${escapeHtml(todayTask.title)}</i>${progSuffix}`;
    }
    if (el.innerHTML !== text) el.innerHTML = text;

    // 1. Рендер ленты этапных наград месяца
    const rewardsEl = document.getElementById("monthly-rewards-ribbon");
    if (rewardsEl) {
      if (rewardsList.length) {
        rewardsEl.innerHTML = rewardsList.map(rw => {
          const items = Array.isArray(rw.items) && rw.items.length
            ? rw.items
            : [{ title: rw.title, amount: rw.amount, icon: rw.icon }];
          const itemsHtml = items.map(it => {
            const iconRel = String(it.icon || "assets/icons/stash.webp").replace(/^\/+/, "");
            const iconSrc = typeof resolveAppAssetUrl === "function" ? resolveAppAssetUrl(`/static/${iconRel}`) : iconRel;
            return `<span style="display:inline-flex;align-items:center;gap:3px;font-weight:700;color:#fff;" title="${escapeHtml(it.title || "")}"><img src="${escapeHtml(iconSrc)}" class="game-icon-xs" alt="">x${formatNum(it.amount)}</span>`;
          }).join(" ");
          const reqCnt = Number(rw.required_count || rw.tier || 0);
          const curCnt = Number(rw.current_count ?? completedCnt);
          let statusHtml = `<span style="color:var(--muted-foreground);">Осталось ${Math.max(0, reqCnt - curCnt)}</span>`;
          let cls = "";
          if (rw.status === "claimed") {
            cls = "is-claimed";
            statusHtml = `<span style="color:#4ade80;font-weight:700;">${typeof renderUiIcon === 'function' ? renderUiIcon('check', 14) : ''} Получено</span>`;
          } else if (rw.claimable || rw.status === "claimable") {
            cls = "is-claimable";
            statusHtml = `<button type="button" class="btn btn-primary btn-sm btn-monthly-claim-tier" data-tier="${escapeHtml(String(rw.tier ?? rw.reward_id))}" style="padding:2px 8px;font-size:10px;">Забрать</button>`;
          }
          return `
            <div class="monthly-reward-card ${cls}">
              <div style="color:var(--muted-foreground);font-size:10px;">Выполни <b>${reqCnt}</b> делюг</div>
              <div class="monthly-reward-items">${itemsHtml}</div>
              <div>${statusHtml}</div>
            </div>
          `;
        }).join("");

        rewardsEl.querySelectorAll(".btn-monthly-claim-tier").forEach(btn => {
          btn.addEventListener("click", async () => {
            const tier = btn.getAttribute("data-tier");
            btn.disabled = true;
            try {
              const res = await apiFetch("/monthly/claim", {
                method: "POST",
                body: JSON.stringify({ tier: Number(tier) }),
              });
              showToast(`Награда за ${tier} делюг получена!`, "success");
              if (res) renderMonthlyStateData(res);
              refreshState();
            } catch (err) {
              showToast(`Ошибка сбора награды: ${err.message}`, "error");
              btn.disabled = false;
            }
          });
        });
      } else {
        rewardsEl.innerHTML = "";
      }
    }

    // 2. Рендер аккордеона календаря делюг
    const titleEl = document.getElementById("monthly-schedule-title");
    const badgeEl = document.getElementById("monthly-schedule-badge");
    const tbodyEl = document.getElementById("monthly-schedule-tbody");
    const accEl = document.getElementById("monthly-schedule-accordion");
    const bodyEl = document.getElementById("monthly-schedule-body");
    if (accEl) accEl.setAttribute("data-expanded", monthlyScheduleExpanded ? "true" : "false");
    if (bodyEl) bodyEl.style.display = monthlyScheduleExpanded ? "block" : "none";

    if (titleEl) {
      const mLabel = data.month_label || "Месяц";
      setTextIfChanged(titleEl, `Расписание на месяц (${mLabel})`);
    }
    if (badgeEl) {
      setTextIfChanged(badgeEl, completedDisp);
    }

    const sched = Array.isArray(data.schedule) ? data.schedule : [];
    if (tbodyEl) {
      tbodyEl.innerHTML = sched.length
        ? sched.map(row => {
          const stCode = row.status || "upcoming";
          const rowCls = `monthly-schedule-row is-${stCode}${row.is_today ? " is-today" : ""}`;
          const dateCell = `
            <div style="white-space:nowrap;font-weight:${row.is_today ? "700" : "600"};color:${row.is_today ? "#fde68a" : "#fff"};">
              ${escapeHtml(row.date_label || String(row.day_num))} <span style="font-size:10px;color:var(--muted-foreground);">${escapeHtml(row.weekday || "")}</span>
            </div>
            ${row.is_today ? `<span class="badge" style="background:rgba(251,191,36,0.22);color:#fbbf24;font-size:9px;padding:1px 5px;margin-top:2px;display:inline-block;">Сегодня</span>` : ""}
          `;
          const hasTitle = Boolean(row.title && String(row.title).trim());
          const tgt = Number(row.target || 0);
          const cur = Number(row.progress || 0);
          const progStr = hasTitle && tgt > 0 ? ` <span style="color:var(--muted-foreground);">(${formatNum(cur)}/${formatNum(tgt)})</span>` : "";
          const taskCell = hasTitle
            ? `<span style="color:#e5e7eb;">${escapeHtml(row.title)}</span>${progStr}`
            : `<span style="color:var(--muted-foreground);font-style:italic;">Откроется ${escapeHtml(row.date_label || "")}</span>`;

          let statusBadge = `<span style="color:var(--muted-foreground);">Ожидается</span>`;
          if (stCode === "completed") statusBadge = `<span style="color:#4ade80;font-weight:700;">${typeof renderUiIcon === 'function' ? renderUiIcon('check', 14) : ''} Выполнено</span>`;
          else if (stCode === "missed") statusBadge = `<span style="color:#f87171;">Пропущено</span>`;
          else if (stCode === "today") statusBadge = `<span style="color:#fbbf24;font-weight:700;">Активно</span>`;

          return `<tr class="${rowCls}"><td>${dateCell}</td><td>${taskCell}</td><td style="white-space:nowrap;">${statusBadge}</td></tr>`;
        }).join("")
        : `<tr><td colspan="3" style="color:var(--muted-foreground);text-align:center;">Нет данных календаря</td></tr>`;
    }
  } else {
    setTextIfChanged(el, "Ежемесячные задания и награды активны");
  }
}

async function loadMonthlyState() {
  const el = document.getElementById("monthly-progress-text");
  if (!el) return;
  try {
    const data = await apiFetch("/monthly/state");
    renderMonthlyStateData(data);
  } catch (e) {
    setTextIfChanged(el, "Месячные делюги активны");
  }
}

async function loadRoutine() {
  renderBusinesses();
  loadMonthlyState();
}

function updateBusinessCountdown() {
  const el = document.getElementById("biz-countdown");
  const card = document.getElementById("biz-collect-card");
  const collectBtn = document.getElementById("btn-collect-business");
  if (!el) return;

  let diff = 0;
  const nextAtStr = playerProfile.nextBusinessCollectAt;
  const lastCollectStr = playerProfile.lastBusinessCollectTime || playerProfile.lastCollectTime;

  if (nextAtStr && !isNaN(Date.parse(nextAtStr))) {
    diff = (Date.parse(nextAtStr) - getSyncedNowMs()) / 1000;
  } else if (lastCollectStr && !isNaN(Date.parse(lastCollectStr))) {
    const lastSec = Date.parse(lastCollectStr) / 1000;
    const nowSec = getSyncedNowMs() / 1000;
    const cdSec = Number(playerProfile.businessCooldownTotalSec || 8 * 3600);
    diff = (lastSec + cdSec) - nowSec;
  }

  if (!diff || diff <= 0) {
    el.textContent = "Готово!";
    el.style.color = "#34d399";
    if (card) card.classList.remove("business-cooldown-locked");
    if (collectBtn) {
      collectBtn.disabled = false;
      const collectHtml = `${gameIcon("rubles", "Рубли", "game-icon-sm")} Собрать прибыль сейчас`;
      if (collectBtn.innerHTML !== collectHtml) {
        collectBtn.innerHTML = collectHtml;
      }
    }
  } else {
    const cdStr = formatCountdown(diff);
    el.textContent = cdStr;
    el.style.color = "#fbbf24";
    if (card) card.classList.add("business-cooldown-locked");
    if (collectBtn) {
      collectBtn.disabled = true;
      setTextIfChanged(collectBtn, `Доступно через ${cdStr}`);
    }
  }
}

// --- 4.7 Notifications (Центр дропов) ---
async function loadNotifications(category = "all") {
  currentCatFilter = category;
  const container = document.getElementById("notifications-list");
  if (!container) return;

  try {
    const data = await apiFetch(`/notifications?category=${category}&limit=50`);
    if (!data.success) return;

    updateNotificationCounts(data.counts || {});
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
  const durationBadgeHtml = hasValidDuration
    ? `<div style="font-size: 10px; color: var(--muted-foreground); margin-top: 2px;">${typeof renderUiIcon === 'function' ? renderUiIcon('clock', 14) : ''} Бой продлился: ${meta.duration_formatted}</div>`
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
    updateNotificationCounts(payload.counts);
  } else {
    const bellBadge = document.getElementById("bell-badge");
    const cntUnread = document.getElementById("cnt-unread");
    const cntAll = document.getElementById("cnt-all");
    const nextUnread = payload.unread_count !== undefined && payload.unread_count !== null
      ? Number(payload.unread_count)
      : (Number(bellBadge?.textContent || cntUnread?.textContent || 0) + 1);
    if (bellBadge) {
      bellBadge.textContent = String(nextUnread);
      bellBadge.style.display = nextUnread > 0 ? "flex" : "none";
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
  await apiFetch("/notifications/read-all", { method: "POST" });
  document.querySelectorAll("#notifications-list .notif-card").forEach(el => el.classList.add("is-read"));
  showToast("Все уведомления прочитаны", "info");
  loadNotifications(currentCatFilter);
});

document.getElementById("btn-clear-notifs")?.addEventListener("click", async () => {
  await apiFetch("/notifications?read_only=true", { method: "DELETE" });
  showToast("Прочитанные уведомления очищены", "info");
  loadNotifications(currentCatFilter);
});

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
      s => `${s.source}|${s.sent}|${s.accepted}|${s.conversionRate}|${s.avgDamage}`,
      s => {
        const extraSrcLabels = {
          incoming: "Входящие заявки",
          brigades: "Бригады",
          weekly_top: "Топ недели",
          achievements: "Топ ачивок",
          tg_raids: "TG-каналы",
        };
        const srcName = s.source_label || extraSrcLabels[s.source] || SOURCE_LABELS[s.source] || s.source || "Неизвестно";
        const tr = document.createElement("tr");
        tr.innerHTML = `
          <td class="col-src" style="text-align: left; font-weight: 600;">${escapeHtml(srcName)}</td>
          <td class="col-sent" style="text-align: right;">${s.sent}</td>
          <td class="col-acc" style="text-align: right; color: #22c55e;">${s.accepted}</td>
          <td class="col-rate" style="text-align: right; font-weight: 700;">${s.conversionRate}%</td>
          <td class="col-dmg" style="text-align: right; color: #fbbf24;">${s.avgDamage > 0 ? formatNum(s.avgDamage) : '-'}</td>
        `;
        return tr;
      },
      (tr, s) => {
        setTextIfChanged(tr.querySelector(".col-sent"), s.sent);
        setTextIfChanged(tr.querySelector(".col-acc"), s.accepted);
        setTextIfChanged(tr.querySelector(".col-rate"), `${s.conversionRate}%`);
        setTextIfChanged(tr.querySelector(".col-dmg"), s.avgDamage > 0 ? formatNum(s.avgDamage) : '-');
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

function filterAndSortAuditFriends(friends, filterStatus, searchText, sortKey) {
  const list = Array.isArray(friends) ? friends.slice() : [];
  const q = String(searchText || "").trim().toLowerCase();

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
    filtered.sort((a, b) => (order[a.status] ?? 9) - (order[b.status] ?? 9) || (a.totalDamageToMyBosses || 0) - (b.totalDamageToMyBosses || 0));
  } else if (sortKey === "conversion_desc" || sortKey === "usefulness_desc") {
    filtered.sort((a, b) => (b.conversionPct || 0) - (a.conversionPct || 0) || (b.totalDamageToMyBosses || 0) - (a.totalDamageToMyBosses || 0) || (b.bossHitsCount || 0) - (a.bossHitsCount || 0));
  } else if (sortKey === "conversion_asc" || sortKey === "usefulness_asc") {
    filtered.sort((a, b) => (a.conversionPct || 0) - (b.conversionPct || 0) || (a.totalDamageToMyBosses || 0) - (b.totalDamageToMyBosses || 0) || (b.daysInactive || 0) - (a.daysInactive || 0));
  } else if (sortKey === "total_damage") {
    filtered.sort((a, b) => (b.totalDamageToMyBosses || 0) - (a.totalDamageToMyBosses || 0));
  } else if (sortKey === "avg_damage") {
    filtered.sort((a, b) => (b.avgDamage || 0) - (a.avgDamage || 0));
  } else if (sortKey === "hits") {
    filtered.sort((a, b) => (b.bossHitsCount || 0) - (a.bossHitsCount || 0));
  } else if (sortKey === "authority") {
    filtered.sort((a, b) => (b.authority || 0) - (a.authority || 0));
  } else if (sortKey === "inactive" || sortKey === "inactive_days") {
    filtered.sort((a, b) => (b.daysInactive || 0) - (a.daysInactive || 0));
  } else {
    filtered.sort((a, b) => (b.damage7d || 0) - (a.damage7d || 0) || (b.totalDamageToMyBosses || 0) - (a.totalDamageToMyBosses || 0));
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
  const friends = filterAndSortAuditFriends(auditAllFriends, currentAuditFilter, currentAuditSearch, currentAuditSort);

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
      const avatarHtml = f.photoUrl
        ? `<span class="fa-avatar-wrap"><img src="${escapeHtml(f.photoUrl)}" alt="" style="width: 28px; height: 28px; border-radius: 50%; object-fit: cover;" onerror="this.onerror=null;this.parentElement.textContent='${initial}'"></span>`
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

    // Render Ordinary Buffs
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

    // Render Brigade Buffs
    if (brigContainer) {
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

// --- 4.10 Talents ---
function isValidTalentsState(s) {
  if (!s || typeof s !== "object") return false;
  const req = Number(s.requiredDamage || s.next_point_damage || 0);
  const cur = Number(s.currentDamage || s.damage || 0);
  const spent = Number(s.spentPoints || 0);
  const unspent = Number(s.unspentPoints !== undefined ? s.unspentPoints : (s.free_points || 0));
  const total = Number(s.totalPoints !== undefined ? s.totalPoints : (s.points !== undefined ? s.points : (spent + unspent)));
  return req > 0 || total > 0 || unspent > 0 || cur > 0;
}

function mergeTalentsState(incoming, allowDamageZero = false) {
  const prev = isValidTalentsState(window._lastTalentsState) ? window._lastTalentsState : null;
  if (allowDamageZero && prev) {
    window._lastTalentsState = { ...prev, currentDamage: 0 };
    return window._lastTalentsState;
  }
  if (!isValidTalentsState(incoming)) {
    return prev || incoming || {};
  }
  const s = { ...incoming };
  if (prev) {
    if (Number(s.requiredDamage || 0) <= 0 && Number(prev.requiredDamage || 0) > 0) {
      s.requiredDamage = prev.requiredDamage;
    }
    const incTotal = s.totalPoints !== undefined ? Number(s.totalPoints) : (Number(s.spentPoints || 0) + Number(s.unspentPoints || 0));
    const prevTotal = prev.totalPoints !== undefined ? Number(prev.totalPoints) : (Number(prev.spentPoints || 0) + Number(prev.unspentPoints || 0));
    if (incTotal <= 0 && prevTotal > 0) {
      s.totalPoints = prev.totalPoints;
      s.spentPoints = prev.spentPoints;
      s.unspentPoints = prev.unspentPoints;
    }
  }
  window._lastTalentsState = s;
  return s;
}

function renderBossTalentsWidget(state) {
  const s = mergeTalentsState(state);
  const totalPts = s.totalPoints !== undefined ? Number(s.totalPoints) : (Number(s.spentPoints || 0) + Number(s.unspentPoints || 0));
  const unspentPts = Number(s.unspentPoints || 0);
  const curDmg = Number(s.currentDamage || 0);
  const reqDmg = Math.max(1, Number(s.requiredDamage || 1));
  const dmgPct = Math.min(100, Math.round((curDmg / reqDmg) * 100));

  const dmgFill = document.getElementById("boss-talents-dmg-fill");
  const dmgNum = document.getElementById("boss-talents-dmg-numbers");
  const totalEl = document.getElementById("boss-talents-total");
  const newEl = document.getElementById("boss-talents-new");
  const newBadge = document.getElementById("boss-talents-new-badge");

  if (dmgFill) dmgFill.style.width = `${dmgPct}%`;
  if (dmgNum) dmgNum.textContent = `${formatNum(curDmg)} / ${formatNum(reqDmg)}`;
  if (totalEl) totalEl.textContent = formatNum(totalPts);
  if (newEl) newEl.textContent = formatNum(unspentPts);
  if (newBadge) {
    newBadge.classList.toggle("has-new", unspentPts > 0);
  }

  // Idle card (when no active battle: damage progress reset to 0 / N)
  const idleDmgFill = document.getElementById("boss-talents-idle-dmg-fill");
  const idleDmgNum = document.getElementById("boss-talents-idle-dmg-numbers");
  const idleTotal = document.getElementById("boss-talents-idle-total");
  const idleNew = document.getElementById("boss-talents-idle-new");
  const idleNewBadge = document.getElementById("boss-talents-idle-new-badge");

  if (idleDmgFill) idleDmgFill.style.width = "0%";
  if (idleDmgNum) idleDmgNum.textContent = `0 / ${formatNum(reqDmg)}`;
  if (idleTotal) idleTotal.textContent = formatNum(totalPts);
  if (idleNew) idleNew.textContent = formatNum(unspentPts);
  if (idleNewBadge) {
    idleNewBadge.classList.toggle("has-new", unspentPts > 0);
  }
}

async function loadTalents() {
  const container = document.getElementById("talents-list");
  try {
    window._lastTalentsFetchTs = Date.now();
    const data = await apiFetch("/talents");
    const state = data.state || {};
    renderBossTalentsWidget(state);
    if (!container) return;
    const talentsList = data.talents || [];

    const totalPts = state.totalPoints !== undefined ? state.totalPoints : ((state.spentPoints || 0) + (state.unspentPoints || 0));
    const unspentPts = state.unspentPoints || 0;
    const curDmg = state.currentDamage || 0;
    const reqDmg = state.requiredDamage || 1;
    const dmgPct = Math.min(100, Math.round((curDmg / reqDmg) * 100));

    const totalEl = document.getElementById("talents-total-points");
    const availEl = document.getElementById("talents-available-points");
    const dmgNumEl = document.getElementById("talents-dmg-numbers");
    const dmgPctEl = document.getElementById("talents-dmg-percent");
    const dmgFillEl = document.getElementById("talents-dmg-fill");
    const chip = document.getElementById("talents-summary-chip");

    if (totalEl) totalEl.textContent = totalPts;
    if (availEl) availEl.textContent = unspentPts;
    if (dmgNumEl) dmgNumEl.textContent = `${formatNum(curDmg)} / ${formatNum(reqDmg)}`;
    if (dmgPctEl) dmgPctEl.textContent = `${dmgPct}%`;
    if (dmgFillEl) dmgFillEl.style.width = `${dmgPct}%`;
    if (chip) {
      chip.textContent = `Очков: ${totalPts} (свободно: ${unspentPts}) | До следующего: ${dmgPct}%`;
    }

    window.totalTalentsCached = totalPts;
    const statTalentsEl = document.getElementById("stat-talents");
    if (statTalentsEl) statTalentsEl.textContent = formatNum(totalPts);

    if (talentsList.length === 0) {
      container.innerHTML = '<div style="color: var(--muted-foreground); font-size: 11px;">Нет данных о талантах</div>';
      return;
    }

    container.innerHTML = "";
    talentsList.forEach(t => {
      const item = document.createElement("div");
      item.className = "hook-item";
      const isMax = t.currentLevel >= t.maxLevel;
      const canUpgrade = unspentPts >= (t.cost || 1) && !isMax;

      item.innerHTML = `
        <div>
          <div class="hook-item-title">${t.name || 'Талант #' + t.id}</div>
          <div class="hook-item-desc">${t.description || ''}</div>
          <div style="font-size: 11px; font-weight: 700; color: #60a5fa; margin-top: 4px;">
            Ур. ${t.currentLevel}/${t.maxLevel}
          </div>
        </div>
        <button class="btn btn-sm ${canUpgrade ? 'btn-primary' : 'btn-secondary'} btn-upgrade-talent" data-talent-id="${t.id}" ${!canUpgrade ? 'disabled' : ''} style="width: 100%; margin-top: 4px;">
          ${isMax ? 'Максимум' : `Прокачать (${t.cost || 1} очк.)`}
        </button>
      `;
      if (canUpgrade) {
        item.querySelector(".btn-upgrade-talent").addEventListener("click", async () => {
          try {
            const res = await apiFetch("/actions/talents/upgrade", {
              method: "POST",
              body: JSON.stringify({ talentId: t.id }),
            });
            if (res.success) {
              showToast(`Талант «${t.name}» прокачан!`, "success");
              loadTalents();
              loadProfile();
            }
          } catch (e) {
            showToast(`Ошибка: ${e.message}`, "error");
          }
        });
      }
      container.appendChild(item);
    });
  } catch (e) {
    console.warn("loadTalents error:", e);
  }
}

// --- 4.11 Collections (Нычки) ---
function renderCollectionsData(data) {
  const container = document.getElementById("collections-list");
  if (!container || !data) return;
  liveSlices.data.collections = data;

  const list = Array.isArray(data.collections) ? [...data.collections] : [];
  const stashes = Array.isArray(data.stashes) ? data.stashes : [];
  const totalOwnedItems = list.reduce(
    (acc, c) => acc + (c.items || []).reduce((s, it) => s + Number(it.count || 0), 0),
    0
  );
  const stashesCount = stashes.length > 0 ? stashes.length : totalOwnedItems;

  const stashesCountEl = document.getElementById("collections-stashes-count");
  if (stashesCountEl) stashesCountEl.textContent = formatNum(stashesCount);

  const readyToExchange = list.filter(c => c.canExchange).length;
  const chip = document.getElementById("collections-summary-chip");
  if (chip) {
    chip.textContent = `Нычек: ${stashesCount} | Готово к обмену: ${readyToExchange}`;
  }

  const stashesPillsEl = document.getElementById("collections-stashes-pills");
  if (stashesPillsEl) {
    if (stashes.length > 0) {
      stashesPillsEl.innerHTML = stashes.map(s => `
        <span class="reward-pill" style="background: rgba(251, 191, 36, 0.1); border-color: rgba(251, 191, 36, 0.25); color: #fbbf24;">
          ${gameIcon('stash', '', 'game-icon-sm')} ${s.name || 'Нычка #' + (s.id || '')}
        </span>
      `).join("");
    } else if (totalOwnedItems > 0) {
      stashesPillsEl.innerHTML = `<span style="font-size: 11px; color: var(--muted-foreground);">Всего предметов в коллекциях: <b style="color:#fbbf24;">${formatNum(totalOwnedItems)}</b></span>`;
    } else {
      stashesPillsEl.innerHTML = '<span style="font-size: 11px; color: var(--muted-foreground);">Нычек в инвентаре нет</span>';
    }
  }

  if (list.length === 0) {
    container.innerHTML = '<div style="color: var(--muted-foreground); font-size: 11px;">Нет данных о коллекциях</div>';
    return;
  }

  list.sort((a, b) => (b.canExchange ? 1 : 0) - (a.canExchange ? 1 : 0));

  container.innerHTML = "";
  list.forEach(c => {
    const isComplete = Boolean(c.canExchange);
    const card = document.createElement("div");
    card.className = `collection-card ${isComplete ? 'ready' : ''}`;

    const itemsHtml = (c.items || []).map((itm, idx) => {
      const owned = (itm.count || 0) > 0;
      const itmNum = itm.itemNumber || (idx + 1);
      const displayName = itm.name || `Предмет #${itmNum}`;
      const iconUrl = resolveAppAssetUrl(itm.icon || itm.imageUrl || itm.image || "");
      if (!iconUrl) {
        console.warn("Collection item missing icon:", c.collectionId, itm.id, itm);
      }
      return `
        <div class="col-item-thumb ${!owned ? 'unowned' : ''}" title="${displayName} (x${itm.count || 0})">
          ${iconUrl ? `<img src="${iconUrl}" alt="${displayName}" loading="lazy" decoding="async" referrerpolicy="no-referrer" onerror="console.warn('Collection icon load failed:', this.src)">` : `<span style="font-size:10px; font-weight:700;">#${itmNum}</span>`}
          <span class="col-item-count">x${itm.count || 0}</span>
        </div>
      `;
    }).join("");

    const prisonLabel = c.prisonName ? `<span class="badge" style="background: rgba(255,255,255,0.08); font-size: 10px; margin-right: 6px;">${c.prisonName}</span>` : "";
    const readyBadge = isComplete ? `<span class="badge-can-exchange">${typeof renderUiIcon === 'function' ? renderUiIcon('zap', 14) : ''} Готово к обмену</span>` : "";

    card.innerHTML = `
      <div style="display: flex; justify-content: space-between; align-items: center; margin-bottom: 4px;">
        <div>
          <div style="font-size: 12px; font-weight: 700; color: #fff; display: flex; align-items: center; flex-wrap: wrap; gap: 4px;">
            ${prisonLabel}
            <span>${c.name}</span>
            ${readyBadge}
          </div>
          <div style="font-size: 10px; color: var(--muted-foreground); margin-top: 2px;">Собрано предметов: <b style="color: ${isComplete ? '#34d399' : '#fff'};">${c.collected || 0}/${c.total || 7}</b></div>
        </div>
        <button class="btn btn-sm ${isComplete ? 'btn-primary' : 'btn-secondary'} btn-exchange-coll" ${!isComplete ? 'disabled' : ''}>
          ${isComplete ? 'Обменять (впарить)' : 'Не собрана'}
        </button>
      </div>
      <div class="collection-items-row">
        ${itemsHtml}
      </div>
    `;

    if (isComplete) {
      card.querySelector(".btn-exchange-coll").addEventListener("click", async () => {
        try {
          const res = await apiFetch("/actions/collections/exchange", {
            method: "POST",
            body: JSON.stringify({ collectionId: c.collectionId, prisonId: c.prisonId }),
          });
          if (res.success) {
            showToast(`Коллекция «${c.name}» успешно обменена!`, "success");
            loadCollections();
            loadProfile();
          }
        } catch (e) {
          showToast(`Ошибка сдачи коллекции: ${e.message}`, "error");
        }
      });
    }
    container.appendChild(card);
  });
}

async function loadCollections() {
  const container = document.getElementById("collections-list");
  if (!container) return;
  try {
    const data = await apiFetch("/collections");
    renderCollectionsData(data);
  } catch (e) {
    console.warn("loadCollections error:", e);
  }
}

// --- 4.12 Bauls ---
function renderBaulsData(data) {
  const card = document.getElementById("bauls-card");
  if (!card || !data) return;
  liveSlices.data.bauls = data;
  const stats = data.stats || {};

  const lvl = stats.level || 0;
  const maxLvl = stats.maxLevel || 30;
  const curExp = stats.currentExp || 0;
  const nextExp = stats.expToNext || 1;
  const pct = Math.min(100, Math.round((curExp / nextExp) * 100));

  setTextIfChanged(document.getElementById("baul-level-text"), `Ур. ${lvl}/${maxLvl}`);
  setTextIfChanged(document.getElementById("baul-exp-text"), `${formatNum(curExp)} / ${formatNum(nextExp)}`);
  setTextIfChanged(document.getElementById("baul-exp-percent"), `${pct}%`);
  setWidthIfChanged(document.getElementById("baul-exp-fill"), `${pct}%`);

  const pendingRewardsEl = document.getElementById("baul-pending-rewards");
  if (pendingRewardsEl) {
    const rewards = stats.pendingRewards || [];
    if (rewards.length === 0) {
      if (pendingRewardsEl.dataset.emptySig !== "empty") {
        pendingRewardsEl.innerHTML = '<span style="font-size: 11px; color: var(--muted-foreground);">Нет накопленных наград</span>';
        pendingRewardsEl.dataset.emptySig = "empty";
      }
    } else {
      const nextSig = JSON.stringify(rewards.map(r => [r.type, r.id, r.amount || r.count]));
      if (pendingRewardsEl.dataset.sig !== nextSig) {
        pendingRewardsEl.dataset.emptySig = "";
        pendingRewardsEl.dataset.sig = nextSig;
        pendingRewardsEl.innerHTML = rewards.map(r => {
          const iconSrc = resolveAppAssetUrl(r.imageUrl || (r.iconKey ? `/static/assets/icons/${r.iconKey}.webp` : "/static/assets/icons/rubles.webp"));
          const lbl = r.label || r.title || r.type || 'Награда';
          const amt = r.amount !== undefined ? r.amount : (r.count || 0);
          return `
            <span class="baul-reward-pill" title="${lbl}: +${formatNum(amt)}">
              <img src="${iconSrc}" class="game-icon-sm" alt="${lbl}" onerror="this.src='/static/assets/icons/rubles.webp'">
              <span class="baul-reward-amount">+${formatNum(amt)}</span>
              <span class="baul-reward-label">${lbl}</span>
            </span>
          `;
        }).join("");
      }
    }
  }
}

async function loadBauls() {
  const card = document.getElementById("bauls-card");
  if (!card) return;
  try {
    const data = await apiFetch("/bauls");
    renderBaulsData(data);
  } catch (e) {
    console.warn("loadBauls error:", e);
  }
}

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
    if (!confirm(`Вы действительно хотите использовать ${weapon}?`)) return;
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
    if (res.success) {
      showToast("Прибыль с бизнесов собрана!", "success");
      loadProfile();
      refreshState();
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
        if (inner.success === false) {
          msg = inner.message || "Ещё рано! Приходи завтра.";
          if (res.toiletPaper) updateToiletPaperState(res.toiletPaper);
          showToast(msg, "info");
          loadProfile();
          return;
        }
        if (res.toiletPaper) updateToiletPaperState(res.toiletPaper);
        msg = "Бесплатная туалетная бумага успешно получена!";
      } else if (target === "podogrev_send") {
        res = await apiFetch("/daily/podogrev-send", { method: "POST" });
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

      if (res && res.success !== false) {
        showToast(msg, "success");
        loadProfile();
        refreshState();
        if (target === "monthly") loadMonthlyState();
        if (target === "katala") loadKatalaStatus();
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
  try { localStorage.setItem("prisonbot_audit_sort", currentAuditSort); } catch (_) { }
  if (liveSlices.data.friends_stats) renderFriendsAuditData(liveSlices.data.friends_stats);
});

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
  showToast("Запущен полный цикл всех воркеров!", "success");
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
  const current = localStorage.getItem("prison_admin_token") || "";
  const newToken = prompt("Введите новый WEB_ADMIN_TOKEN:", current);
  if (newToken !== null) {
    localStorage.setItem("prison_admin_token", newToken.trim());
    location.reload();
  }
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

    card.innerHTML = `
      <div class="set-header">
        <div class="set-top-row">
          <div class="set-title-group">
            <div class="set-name">
              <span>${s.setName || 'Сет'}</span>
              ${s.isComplete ? '<span style="color: #34d399; font-size: 11px;"></span>' : ''}
            </div>
            ${s.sourceText ? `<span class="set-source-pill">${s.sourceText}</span>` : ''}
          </div>
          <span class="set-progress-badge ${s.isComplete ? 'complete' : ''}">
            ${s.progress || '0/0'}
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
  partsCont.innerHTML = `
    <div class="set-parts-grid">
      ${(s.parts || []).map(p => `
        <div class="set-part-card ${!p.owned ? 'dim' : ''}" data-part-id="${p.id}">
          <div class="part-thumb-wrap" title="Нажмите для примерки">
            ${p.cardPreviewUrl || p.imageUrl ? `<img src="${p.cardPreviewUrl || p.imageUrl}" class="part-thumb-img" alt="${p.name}" loading="lazy" decoding="async" referrerpolicy="no-referrer">` : ''}
            ${p.equipped ? '<span class="part-status-badge equipped"></span>' : (p.owned ? '<span class="part-status-badge owned"></span>' : '')}
          </div>
          <div class="part-name" title="${p.name}">${p.name}</div>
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
      if (!confirm(`Купить этот предмет?`)) return;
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
  cameras.forEach(cam => {
    const card = document.createElement("div");
    card.className = `camera-card ${cam.equipped ? 'equipped' : ''}`;
    card.innerHTML = `
      <div class="camera-thumb-wrap" title="Нажмите для примерки">
        ${cam.imageUrl ? `<img src="${cam.imageUrl}" class="camera-thumb-img" alt="${cam.name}" loading="lazy" decoding="async" referrerpolicy="no-referrer">` : ''}
        ${cam.equipped ? '<span class="part-status-badge equipped" style="top:4px;right:4px;">Выбрана</span>' : ''}
      </div>
      <div class="camera-details">
        <div class="camera-name">${cam.name}</div>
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
      if (!confirm(`Купить хату «${cam.name}»?`)) return;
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

// ============================================================================
// FITTING ROOM MODAL & ANIMATED CANVAS RENDERER (1-v-1 REFERENCE ENGINE)
// ============================================================================

let fittingRoomAnimFrameId = null;
let fittingRoomLayersReady = false;
let fittingRoomActiveLayers = [];
let fittingRoomRoomData = null;
let drawFittingRoomToken = 0;

const _atlasCache = new Map();
const _canvasImgCache = new Map();
const _sha256Memo = new Map();

function sha256Hex(ascii) {
  const s = String(ascii || "");
  if (_sha256Memo.has(s)) return _sha256Memo.get(s);
  const bytes = new TextEncoder().encode(s);
  const K = [
    0x428a2f98, 0x71374491, 0xb5c0fbcf, 0xe9b5dba5, 0x3956c25b, 0x59f111f1, 0x923f82a4, 0xab1c5ed5,
    0xd807aa98, 0x12835b01, 0x243185be, 0x550c7dc3, 0x72be5d74, 0x80deb1fe, 0x9bdc06a7, 0xc19bf174,
    0xe49b69c1, 0xefbe4786, 0x0fc19dc6, 0x240ca1cc, 0x2de92c6f, 0x4a7484aa, 0x5cb0a9dc, 0x76f988da,
    0x983e5152, 0xa831c66d, 0xb00327c8, 0xbf597fc7, 0xc6e00bf3, 0xd5a79147, 0x06ca6351, 0x14292967,
    0x27b70a85, 0x2e1b2138, 0x4d2c6dfc, 0x53380d13, 0x650a7354, 0x766a0abb, 0x81c2c92e, 0x92722c85,
    0xa2bfe8a1, 0xa81a664b, 0xc24b8b70, 0xc76c51a3, 0xd192e819, 0xd6990624, 0xf40e3585, 0x106aa070,
    0x19a4c116, 0x1e376c08, 0x2748774c, 0x34b0bcb5, 0x391c0cb3, 0x4ed8aa4a, 0x5b9cca4f, 0x682e6ff3,
    0x748f82ee, 0x78a5636f, 0x84c87814, 0x8cc70208, 0x90befffa, 0xa4506ceb, 0xbef9a3f7, 0xc67178f2,
  ];
  const H = [0x6a09e667, 0xbb67ae85, 0x3c6ef372, 0xa54ff53a, 0x510e527f, 0x9b05688c, 0x1f83d9ab, 0x5be0cd19];
  const l = bytes.length;
  const totalLen = ((l + 9 + 63) >> 6) << 6;
  const padded = new Uint8Array(totalLen);
  padded.set(bytes);
  padded[l] = 0x80;
  const bitLenHi = Math.floor((l * 8) / 0x100000000);
  const bitLenLo = (l * 8) >>> 0;
  const dv = new DataView(padded.buffer);
  dv.setUint32(totalLen - 8, bitLenHi, false);
  dv.setUint32(totalLen - 4, bitLenLo, false);
  const W = new Uint32Array(64);
  for (let off = 0; off < totalLen; off += 64) {
    for (let i = 0; i < 16; i++) W[i] = dv.getUint32(off + i * 4, false);
    for (let i = 16; i < 64; i++) {
      const s0 = ((W[i - 15] >>> 7) | (W[i - 15] << 25)) ^ ((W[i - 15] >>> 18) | (W[i - 15] << 14)) ^ (W[i - 15] >>> 3);
      const s1 = ((W[i - 2] >>> 17) | (W[i - 2] << 15)) ^ ((W[i - 2] >>> 19) | (W[i - 2] << 13)) ^ (W[i - 2] >>> 10);
      W[i] = (W[i - 16] + s0 + W[i - 7] + s1) >>> 0;
    }
    let [a, b, c, d, e, f, g, h] = H;
    for (let i = 0; i < 64; i++) {
      const S1 = ((e >>> 6) | (e << 26)) ^ ((e >>> 11) | (e << 21)) ^ ((e >>> 25) | (e << 7));
      const ch = (e & f) ^ (~e & g);
      const temp1 = (h + S1 + ch + K[i] + W[i]) >>> 0;
      const S0 = ((a >>> 2) | (a << 30)) ^ ((a >>> 13) | (a << 19)) ^ ((a >>> 22) | (a << 10));
      const maj = (a & b) ^ (a & c) ^ (b & c);
      const temp2 = (S0 + maj) >>> 0;
      h = g; g = f; f = e; e = (d + temp1) >>> 0; d = c; c = b; b = a; a = (temp1 + temp2) >>> 0;
    }
    H[0] = (H[0] + a) >>> 0; H[1] = (H[1] + b) >>> 0; H[2] = (H[2] + c) >>> 0; H[3] = (H[3] + d) >>> 0;
    H[4] = (H[4] + e) >>> 0; H[5] = (H[5] + f) >>> 0; H[6] = (H[6] + g) >>> 0; H[7] = (H[7] + h) >>> 0;
  }
  const hex = H.map(x => x.toString(16).padStart(8, "0")).join("");
  _sha256Memo.set(s, hex);
  return hex;
}

function normalizeAssetRelPath(url) {
  let clean = String(url || "").trim();
  if (!clean) return "";
  if (clean.includes("path=")) {
    try {
      clean = decodeURIComponent(clean.split("path=")[1].split("&")[0]);
    } catch { }
  } else {
    const cdnMarker = "/assets/";
    const idx = clean.indexOf(cdnMarker);
    if (idx !== -1) {
      clean = "assets/" + clean.substring(idx + cdnMarker.length);
    } else if (clean.startsWith("http://") || clean.startsWith("https://")) {
      try {
        clean = new URL(clean).pathname;
      } catch { }
    }
  }
  return clean.replace(/^\/+/, "").trim();
}

function _assetExtFromPath(relPath) {
  const base = relPath.split("/").pop() || "";
  const dot = base.lastIndexOf(".");
  if (dot <= 0) return ".png";
  return base.slice(dot).toLowerCase() || ".png";
}

function isWardrobePreviewableReward(item, fallbackKind = "") {
  if (!item || typeof item !== "object") return false;
  if (item.previewable === false) return false;
  const kind = String(item.kind || item.type || fallbackKind || "").toLowerCase().trim();
  if (
    kind === "stashed_gear" ||
    kind === "stash_gear" ||
    kind === "stashgear" ||
    kind === "stashgear_reward" ||
    kind === "hidden_item" ||
    kind === "zanykanny" ||
    kind === "stash" ||
    kind === "nycka" ||
    kind === "hides" ||
    kind === "currency" ||
    kind === "key" ||
    kind === "keys" ||
    kind === "resource" ||
    kind === "weapon" ||
    kind === "other"
  ) {
    return false;
  }
  const icon = String(item.icon || item.previewUrl || "").toLowerCase();
  const title = String(item.title || item.name || "").toLowerCase();
  if (icon.includes("stashed_gear.webp") || icon.includes("stash.webp") || title.includes("заныкан")) {
    return false;
  }
  return (
    kind === "tattoo" ||
    kind === "tattoos" ||
    kind === "tattoo_set" ||
    kind === "tattoo_pool" ||
    kind === "clothing" ||
    kind === "clothing_set" ||
    kind === "complect" ||
    kind === "camera" ||
    kind === "room"
  );
}

function proxyAssetUrl(url, opts = {}) {
  if (!url) return "";
  const clean = String(url).trim();
  if (clean.startsWith("/static") || clean.includes("/assets_cache/")) {
    return clean;
  }
  const relPath = normalizeAssetRelPath(clean);
  if (!relPath) return "";
  const basePrefix = (typeof API_BASE === "string" ? API_BASE : "/api/v1").replace(/\/api\/v1\/?$/, "");
  const ext = _assetExtFromPath(relPath);
  if (opts && opts.thumb) {
    if (ext === ".json" || ext === ".atlas" || ext === ".bundle" || ext === ".skel") {
      return `${basePrefix}/static/assets/icons/room_reward.webp?v=${ASSET_VERSION}`;
    }
    return `${basePrefix}/api/v1/assets/proxy?path=${encodeURIComponent(relPath)}&thumb=1`;
  }
  const hash = sha256Hex(relPath);
  return `${basePrefix}/assets_cache/${hash}${ext}?path=${encodeURIComponent(relPath)}`;
}

if (typeof window !== "undefined") {
  window.prisonSha256Hex = sha256Hex;
  window.normalizeAssetRelPath = normalizeAssetRelPath;
  window.proxyAssetUrl = proxyAssetUrl;
  window.isWardrobePreviewableReward = isWardrobePreviewableReward;
}

function extractRawAssetPath(url) {
  if (!url) return "";
  let clean = String(url).trim();
  if (clean.includes("path=")) {
    try {
      const parts = clean.split("path=");
      return decodeURIComponent(parts[1].split("&")[0]).replace(/^\/+/, "");
    } catch {
      // fallback
    }
  }
  const cdnMarker = "/assets/";
  const idx = clean.indexOf(cdnMarker);
  if (idx !== -1) {
    return "assets/" + clean.substring(idx + cdnMarker.length);
  }
  return clean.replace(/^\/+/, "");
}

let _assetCachePromise = null;
function getBrowserAssetCache() {
  if (!_assetCachePromise) {
    if (typeof window !== "undefined" && "caches" in window) {
      _assetCachePromise = caches.open("prison-assets-v1").catch(() => null);
    } else {
      _assetCachePromise = Promise.resolve(null);
    }
  }
  return _assetCachePromise;
}

async function batchLoadAssets(urls) {
  if (!Array.isArray(urls) || urls.length === 0) return;
  const uncached = [];
  for (const u of urls) {
    if (!u) continue;
    const cleanUrl = proxyAssetUrl(u);
    if (!_canvasImgCache.has(cleanUrl)) {
      const rawPath = extractRawAssetPath(u);
      if (rawPath && !rawPath.startsWith("/static")) {
        uncached.push(rawPath);
      }
    }
  }
  if (uncached.length >= 3) {
    try {
      const resp = await fetch(`${API_BASE}/assets/batch`, {
        method: "POST",
        headers: { ...getAuthHeaders(), "Content-Type": "application/json" },
        body: JSON.stringify({ paths: uncached.slice(0, 50) }),
      });
      if (resp.ok) {
        const data = await resp.json();
        const items = data.items || {};
        for (const [p, durl] of Object.entries(items)) {
          const proxiedUrl = proxyAssetUrl(p);
          if (!_canvasImgCache.has(proxiedUrl)) {
            const img = new Image();
            img.crossOrigin = "anonymous";
            const pLoad = new Promise((resolve) => {
              img.onload = () => resolve(img);
              img.onerror = () => resolve(null);
              img.src = durl;
            });
            _canvasImgCache.set(proxiedUrl, pLoad);
          }
        }
      }
    } catch (e) {
      console.debug("Batch asset load error:", e);
    }
  }
}

function getCanvasImage(url) {
  if (!url) return Promise.resolve(null);
  const cleanUrl = proxyAssetUrl(url);
  if (_canvasImgCache.has(cleanUrl)) {
    return _canvasImgCache.get(cleanUrl);
  }
  const promise = (async () => {
    try {
      const cache = await getBrowserAssetCache();
      if (cache) {
        const cachedResp = await cache.match(cleanUrl);
        if (cachedResp) {
          const blob = await cachedResp.blob();
          const objUrl = URL.createObjectURL(blob);
          const img = new Image();
          img.crossOrigin = "anonymous";
          return await new Promise((resolve) => {
            img.onload = () => {
              URL.revokeObjectURL(objUrl);
              resolve(img);
            };
            img.onerror = () => {
              URL.revokeObjectURL(objUrl);
              resolve(null);
            };
            img.src = objUrl;
          });
        }
      }
    } catch (e) {
      // fallback to direct load
    }

    return new Promise((resolve) => {
      const img = new Image();
      img.crossOrigin = "anonymous";
      img.onload = () => {
        try {
          if (cleanUrl.includes("/assets_cache/") || cleanUrl.startsWith("/api/v1/assets/proxy")) {
            getBrowserAssetCache().then(cache => {
              if (cache) {
                fetch(cleanUrl, { mode: "cors" }).then(res => {
                  if (res.ok) cache.put(cleanUrl, res.clone());
                }).catch(() => { });
              }
            });
          }
        } catch (e) { }
        resolve(img);
      };
      img.onerror = () => resolve(null);
      img.src = cleanUrl;
    });
  })();

  _canvasImgCache.set(cleanUrl, promise);
  return promise;
}

const FITTING_CONFIG = {
  U: { x: 485, y: 217, w: 755, h: 562, r: 20 },
  o: { x: 1055, y: 780, scale: 0.811 },
  e: { cx: 1000, cy: 800, dx: -138, dy: -302, scale: 1.302 },
  b: { x: -241, y: -382, scale: 1.183 },
  f: { x: -245, y: -342, scale: 1.192 },
  h: { x: -244, y: -378, scale: 1.2 },
  m: { x: -244, y: -380, scale: 1.183 },
  defaultKist: "assets/PrisonV3/Clotch/C_Zone6DefaultKist.png",
  playerSprite: "/static/assets/icons/PlayerSprite.png",
  playerSpriteBack: "/static/assets/icons/PlayerSpriteBack.png",
  rotateButton: "/static/assets/icons/back_poworot.webp",
  shiftRooms: new Set(["30", "31", "32", "33", "34", "35", "37"]),
  density: {
    body: { legacyWidth: 489, density: 2 },
    bodyBack: { legacyWidth: 410, density: 880 / 410 },
    eyes: { legacyWidth: 78, density: 2 },
    nose: { legacyWidth: 198, density: 2 },
    mouth: { legacyWidth: 230, density: 2 },
    beard: { legacyWidth: 410, density: 2.4 },
  },
  brushOffsets: {
    1: { x: -14, y: 83, scale: 1.183 },
    2: { x: -151, y: -24, scale: 1.183 },
    3: { x: -222, y: -256, scale: 1.283 },
    4: { x: -235, y: -265, scale: 1.2 },
    5: { x: -215, y: -285, scale: 1.3 },
    6: { x: -215, y: -250, scale: 1.2 },
    7: { x: -238, y: -255, scale: 1.2 },
    8: { x: -236, y: -159, scale: 1.2 },
    9: { x: -246, y: -305, scale: 1.5 },
    10: { x: -246, y: -305, scale: 1.5 },
    11: { x: -212, y: -275, scale: 1.5 },
    12: { x: -228, y: -300, scale: 1.5 },
    13: { x: -265, y: -205, scale: 1.5 },
    14: { x: -245, y: -310, scale: 1.1 },
    15: { x: -250, y: -250, scale: 1.3 },
    16: { x: -230, y: -190, scale: 1.5 },
    17: { x: -210, y: -225, scale: 1.5 },
    18: { x: -232, y: -302, scale: 1.5 },
    19: { x: -222, y: -250, scale: 1.3 },
    20: { x: -242, y: -250, scale: 1.3 },
    21: { x: -218, y: -212, scale: 1.5 },
    22: { x: -225, y: -228, scale: 1.6 },
    23: { x: -235, y: -280, scale: 1.5 },
    24: { x: -235, y: -225, scale: 1.7 },
    25: { x: -215, y: -245, scale: 1.3 },
    26: { x: -220, y: -222, scale: 1.3 },
    27: { x: -253, y: -276, scale: 1.63 },
    28: { x: -265, y: -191, scale: 1.25 },
    29: { x: -245, y: -343, scale: 1.2 },
    30: { x: -205, y: -259, scale: 1.2 },
    31: { x: -213, y: -268, scale: 1.2 },
    32: { x: -265, y: -292, scale: 1.2 },
    33: { x: -350, y: -390, scale: 1.2 },
    34: { x: -205, y: -162, scale: 1.2 },
    35: { x: -305, y: -250, scale: 1.6 },
    36: { x: -305, y: -280, scale: 1.45 },
    37: { x: -215, y: -252, scale: 1.45 },
    38: { x: -245, y: -283, scale: 1.15 },
    39: { x: -225, y: -240, scale: 1.15 },
    40: { x: -298, y: -254, scale: 1.16 },
    41: { x: -242, y: -288, scale: 1.15 },
    42: { x: -230, y: -180, scale: 1.2 },
    43: { x: -205, y: -246, scale: 1.6 },
    44: { x: -255, y: -262, scale: 1.5 },
    45: { x: -248, y: -130, scale: 1.65 },
    46: { x: -282, y: -298, scale: 1.5 },
    47: { x: -249, y: -255, scale: 1.52 },
    48: { x: -205, y: -197, scale: 1.52 },
    49: { x: -322, y: -288, scale: 1.73 },
    50: { x: -206, y: -406, scale: 1.559 },
    51: { x: -260, y: -246, scale: 1.38, angle: 25 },
    52: { x: -312.8, y: -387.3, scale: 1.42 },
    53: { x: -255.35, y: -249.57, scale: 0.53007 },
    89: { x: -263.3, y: -295.68, scale: 0.79511 },
  },
  staticClothingOffsets: {
    1: { x: -244, y: -382, scale: 1.183 },
    2: { x: -244, y: -380, scale: 1.183 },
    3: { x: -200, y: -650, scale: 0 },
    4: { x: -244, y: -382, scale: 1.183 },
    5: { x: -244, y: -380, scale: 1.183 },
    6: { x: 690, y: 460, scale: 1.183 },
    7: { x: -244, y: -380, scale: 1.183 },
    8: { x: -244, y: -380, scale: 1.183 },
  },
  eyesOffsets: {
    Eyes1: { x: -202, y: -602, scale: 1 },
    Eyes2: { x: -201, y: -598, scale: 0.95 },
    Eyes3: { x: -202, y: -602, scale: 1 },
    Eyes4: { x: -201, y: -602, scale: 1 },
    Eyes5: { x: -202, y: -602, scale: 1 },
    Eyes6: { x: -202, y: -600, scale: 1 },
    Eyes7: { x: -202, y: -599, scale: 1 },
    Eyes8: { x: -202, y: -599, scale: 1 },
    Eyes9: { x: -202, y: -591, scale: 1 },
  },
  faceOffsets: {
    nose: { x: -205, y: -582, scale: 1 },
    mouth: { x: -207, y: -543, scale: 1 },
  },
};

function getResolutionDensity(dim, resConfig) {
  if (!resConfig) return 1;
  const { legacyWidth, density } = resConfig;
  return dim > (legacyWidth * (1 + density)) / 2 ? density : 1;
}

function getSequenceFrame(atlas, timeMs) {
  if (!atlas.sequence || atlas.sequence.length === 0) {
    const firstKey = atlas.order[0];
    return firstKey ? atlas.frames.get(firstKey) : null;
  }
  const total = atlas.sequence.reduce((acc, step) => acc + step.delay, 0);
  if (total <= 0) return atlas.frames.get(atlas.sequence[0].frame);
  let rem = timeMs % total;
  for (const step of atlas.sequence) {
    if (rem < step.delay) {
      let f = atlas.frames.get(step.frame);
      if (!f) {
        const clean = String(step.frame).replace(/\.(png|webp)$/i, "");
        f = atlas.frames.get(clean) || atlas.frames.get(`${clean}.webp`) || atlas.frames.get(`${clean}.png`);
      }
      return f || atlas.frames.values().next().value;
    }
    rem -= step.delay;
  }
  const last = atlas.sequence[atlas.sequence.length - 1];
  return atlas.frames.get(last.frame) || atlas.frames.values().next().value;
}

async function loadAtlas(folder, name, type) {
  const cleanRawFolder = extractRawAssetPath(folder).replace(/\/[^/]+\.(?:png|webp|json)$/i, "").replace(/\/+$/, "") + "/";
  const cacheKey = `${cleanRawFolder}|${name}|${type}`;
  if (_atlasCache.has(cacheKey)) {
    return _atlasCache.get(cacheKey);
  }
  const promise = (async () => {
    try {
      const jsonPath = `${cleanRawFolder}${name}.json`;
      const configPath = `${cleanRawFolder}${name}_config.json`;

      const [atlasJson, configJson] = await Promise.all([
        apiFetch(`/assets/proxy?path=${encodeURIComponent(jsonPath)}`).catch(() => null),
        apiFetch(`/assets/proxy?path=${encodeURIComponent(configPath)}`).catch(() => null),
      ]);
      if (!atlasJson || !atlasJson.frames) return null;

      const metaImg = atlasJson.meta?.image;
      const candidates = type === "png" ? [`${name}.png`] : [metaImg, `${name}.webp`, `${name}.png`].filter(Boolean);
      let pageImg = null;
      for (const cand of new Set(candidates)) {
        pageImg = await getCanvasImage(`${cleanRawFolder}${cand}`);
        if (pageImg) break;
      }
      if (!pageImg) return null;

      const frames = new Map();
      const order = [];
      const rawFrames = atlasJson.frames;
      const parseFrame = (f) => {
        const r = f.frame || f;
        const sss = f.spriteSourceSize || { x: 0, y: 0 };
        const ss = f.sourceSize || { w: r.w, h: r.h };
        return {
          x: r.x,
          y: r.y,
          w: r.w,
          h: r.h,
          ox: sss.x || 0,
          oy: sss.y || 0,
          sw: ss.w,
          sh: ss.h,
        };
      };

      if (Array.isArray(rawFrames)) {
        for (const f of rawFrames) {
          const k = String(f.filename ?? order.length);
          frames.set(k, parseFrame(f));
          order.push(k);
        }
      } else if (rawFrames && typeof rawFrames === "object") {
        for (const [k, f] of Object.entries(rawFrames)) {
          frames.set(k, parseFrame(f));
          order.push(k);
        }
      }
      if (order.length === 0) return null;

      let sequence = null;
      if (Array.isArray(configJson?.sequence) && configJson.sequence.length) {
        sequence = configJson.sequence.map((s) => ({
          frame: String(s.frame),
          delay: Math.max(1, Number(s.delay) || 100),
        }));
      } else if (type === "clothing") {
        sequence = [...order]
          .sort((a, b) => a.localeCompare(b, "en", { numeric: true }))
          .map((f) => ({ frame: f, delay: 45 }));
      } else if (type === "png" || type === "eyes") {
        sequence = [...order]
          .sort((a, b) => a.localeCompare(b, "en", { numeric: true }))
          .map((f) => ({ frame: f, delay: 42 }));
      }

      return {
        page: pageImg,
        frames,
        order,
        sequence,
        zoom: Number(configJson?.zoom) || 1,
      };
    } catch (e) {
      console.warn("Failed to load atlas:", folder, name, e);
      return null;
    }
  })();
  _atlasCache.set(cacheKey, promise);
  return promise;
}

function drawLayer(ctx, layer, timeMs) {
  const [ox, oy] = layer.origin || [0.5, 0.5];
  if (layer.img) {
    const w = layer.trim?.w ?? layer.img.naturalWidth;
    const h = layer.trim?.h ?? layer.img.naturalHeight;
    const density = getResolutionDensity(w, layer.resolution);
    const c = layer.scale / density;
    const fw = layer.img.naturalWidth * c;
    const fh = layer.img.naturalHeight * c;
    if (!fw || !fh) return;
    const dx = layer.x + (((layer.trim?.x ?? 0) - ox * w) * c);
    const dy = layer.y + (((layer.trim?.y ?? 0) - oy * h) * c);
    ctx.drawImage(layer.img, dx, dy, fw, fh);
    return;
  }
  const atlas = layer.atlas;
  if (!atlas) return;
  const frame = getSequenceFrame(atlas, timeMs);
  if (!frame || !frame.w || !frame.h) return;
  const density = getResolutionDensity(frame.sw, layer.resolution);
  const d = layer.scale / density;
  const m = layer.x - ox * frame.sw * d;
  const g = layer.y - oy * frame.sh * d;
  ctx.drawImage(
    atlas.page,
    frame.x,
    frame.y,
    frame.w,
    frame.h,
    m + frame.ox * d,
    g + frame.oy * d,
    frame.w * d,
    frame.h * d
  );
}

let fittingRoomStaticCanvas = null;
let fittingRoomStaticCtx = null;
let fittingRoomTopStaticCanvas = null;
let fittingRoomTopStaticCtx = null;
let fittingRoomAnimLayers = [];

function canRotateFittingPreview(previewData) {
  if (!previewData) return true;
  if (previewData.type === "camera" || previewData.type === "room") return false;
  if (previewData.type === "item") {
    const k = String(previewData.kind || previewData.item?.kind || "").toLowerCase();
    if (k.includes("cloth") || k === "camera" || k === "room") return false;
    return true;
  }
  if (previewData.type === "set") {
    const k = String(previewData.kind || previewData.set?.kind || "").toLowerCase();
    if (k.includes("cloth")) return false;
    return true;
  }
  if (previewData.type === "loot") {
    const itm = previewData.item || {};
    const k = String(itm.kind || "").toLowerCase();
    if (k.includes("cloth") || k === "camera" || k === "room") return false;
    if (Array.isArray(itm.previewParts) && itm.previewParts.length > 0) {
      return itm.previewParts.some(p => String(p.kind || "").toLowerCase().includes("tattoo"));
    }
    return k.includes("tattoo");
  }
  return true;
}

function renderItemStatBadges(bonuses, compact = false) {
  if (!bonuses || typeof bonuses !== "object") return "";
  const statOrder = ["authority", "biceps", "energy", "knife", "poison", "gunshot", "respect", "bossAttackLimit", "comboSaveChance"];
  const statLabels = {
    authority: "Авторитет",
    biceps: "Бицуха",
    energy: "Энергия",
    knife: "Финка",
    poison: "Яд",
    gunshot: "Самопал",
    respect: "Уважение",
    bossAttackLimit: "Лимит атак",
    comboSaveChance: "Шанс комбо",
  };
  const entries = Object.entries(bonuses)
    .filter(([, v]) => Number(v) > 0)
    .sort((a, b) => {
      const ia = statOrder.indexOf(a[0]);
      const ib = statOrder.indexOf(b[0]);
      return (ia === -1 ? 99 : ia) - (ib === -1 ? 99 : ib);
    });
  if (entries.length === 0) return "";
  return entries
    .map(([k, v]) => {
      const label = statLabels[k] || k;
      const iconHtml = gameIcon(k, label, "game-icon-sm");
      const valStr = typeof formatNum === "function" ? formatNum(Number(v)) : String(v);
      if (compact) {
        return `<span class="part-stat-pill" title="${label}: +${valStr}">${iconHtml} +${valStr}</span>`;
      }
      return `<span class="set-bonus-badge gold" style="margin-right:4px;" title="${label}">${iconHtml} +${valStr}</span>`;
    })
    .join(" ");
}

function formatFittingBonusesHtml(bonuses) {
  return renderItemStatBadges(bonuses, false);
}

function extractRoomFolderId(cameraUrl, fallbackId = "1") {
  const s = String(cameraUrl || "");
  const m1 = s.match(/RoomCameraUrl\/([^/?#&]+)\//i);
  if (m1) return m1[1];
  const m2 = s.match(/room_(\d+)\.(?:webp|png)/i);
  if (m2) return m2[1];
  return String(fallbackId || "1");
}

function drawFittingRoomImage(ctx, img, roomFolderId) {
  if (!ctx || !img || img.naturalWidth <= 1 || img.naturalHeight <= 1) return;
  ctx.save();
  try {
    ctx.translate(-FITTING_CONFIG.U.x, -FITTING_CONFIG.U.y);
    if (img.naturalWidth === 755 && img.naturalHeight === 562) {
      ctx.drawImage(img, FITTING_CONFIG.U.x, FITTING_CONFIG.U.y, FITTING_CONFIG.U.w, FITTING_CONFIG.U.h);
    } else {
      const scale = 1.302 * (580 / (img.naturalWidth || 580));
      const nw = img.naturalWidth * scale;
      const nh = img.naturalHeight * scale;
      const isShift = FITTING_CONFIG.shiftRooms.has(String(roomFolderId));
      const dx = isShift ? FITTING_CONFIG.e.dx - 376 : FITTING_CONFIG.e.dx;
      const dy = isShift ? FITTING_CONFIG.e.dy - 279 : FITTING_CONFIG.e.dy;
      ctx.drawImage(
        img,
        FITTING_CONFIG.e.cx + dx - nw / 2,
        FITTING_CONFIG.e.cy + dy - nh / 2,
        nw,
        nh
      );
    }
  } finally {
    ctx.restore();
  }
}

function startFittingRoomLoop() {
  if (fittingRoomAnimFrameId) {
    cancelAnimationFrame(fittingRoomAnimFrameId);
    fittingRoomAnimFrameId = null;
  }

  const stage = document.getElementById("fitting-stage");
  if (!stage) return;
  const canvas = stage.querySelector("#fitting-main-canvas");
  if (!canvas) return;
  const ctx = canvas.getContext("2d");

  function renderFrame(timeMs) {
    const modal = document.getElementById("modal-fitting-room");
    if (!modal || modal.style.display === "none") {
      fittingRoomAnimFrameId = null;
      return;
    }

    if (document.hidden) {
      fittingRoomAnimFrameId = requestAnimationFrame(renderFrame);
      return;
    }

    const dpr = canvas.width / FITTING_CONFIG.U.w; // 2 (1510 / 755)
    let curRoomId = null;
    ctx.save();
    try {
      ctx.setTransform(dpr, 0, 0, dpr, 0, 0);
      ctx.clearRect(0, 0, FITTING_CONFIG.U.w, FITTING_CONFIG.U.h);

      // 1. Фон хаты: официальный Spine / room.bundle ("back") или статический оригинальный фон + эффекты effect_config
      curRoomId = fittingRoomRoomData
        ? (Number(extractRoomFolderId(fittingRoomRoomData.url || fittingRoomRoomData.img?.src, fittingRoomRoomData.id)) || fittingRoomRoomData.id)
        : null;
      const roomPlayer = window.SpineRoomPlayer;
      let fullBgDrawn = false;
      if (curRoomId && roomPlayer && roomPlayer.hasFullBackground(curRoomId)) {
        fullBgDrawn = roomPlayer.renderBack(ctx, FITTING_CONFIG.U.w, FITTING_CONFIG.U.h, timeMs, curRoomId);
      }
      if (!fullBgDrawn) {
        if (fittingRoomRoomData && fittingRoomRoomData.img && fittingRoomRoomData.img.naturalWidth > 1) {
          drawFittingRoomImage(ctx, fittingRoomRoomData.img, curRoomId);
        } else {
          ctx.fillStyle = "#1e2124";
          ctx.fillRect(0, 0, FITTING_CONFIG.U.w, FITTING_CONFIG.U.h);
        }
      }
      if (curRoomId && roomPlayer && roomPlayer.isReady(curRoomId)) {
        roomPlayer.renderEffects(ctx, FITTING_CONFIG.U.w, FITTING_CONFIG.U.h, timeMs, curRoomId);
      }

      // 2. Персонаж (тело + тату + шмот) строго поверх фона
      if (fittingRoomStaticCanvas) {
        ctx.drawImage(fittingRoomStaticCanvas, 0, 0, FITTING_CONFIG.U.w, FITTING_CONFIG.U.h);
      }

      // 3. Живые анимационные слои персонажа (EyesAnim, BrushAnim)
      if (fittingRoomAnimLayers && fittingRoomAnimLayers.length > 0) {
        ctx.save();
        ctx.translate(-FITTING_CONFIG.U.x, -FITTING_CONFIG.U.y);
        ctx.translate(FITTING_CONFIG.o.x, FITTING_CONFIG.o.y);
        ctx.scale(FITTING_CONFIG.o.scale, FITTING_CONFIG.o.scale);

        for (const layer of fittingRoomAnimLayers) {
          if (layer.angle) {
            ctx.save();
            ctx.translate(layer.x, layer.y);
            ctx.rotate((layer.angle * Math.PI) / 180);
            drawLayer(ctx, { ...layer, x: 0, y: 0 }, timeMs);
            ctx.restore();
          } else {
            drawLayer(ctx, layer, timeMs);
          }
        }
        ctx.restore();
      }

      // 4. Головные уборы и верхняя одежда (зоны 4, 8, 3) строго поверх EyesAnim
      if (fittingRoomTopStaticCanvas) {
        ctx.drawImage(fittingRoomTopStaticCanvas, 0, 0, FITTING_CONFIG.U.w, FITTING_CONFIG.U.h);
      }

      // 4. Передний слой room.bundle (для хаты 54 — gameBirthday_back_front со столом, тортом, свечами и котом строго поверх персонажа)
      if (curRoomId && roomPlayer && roomPlayer.hasBundleFront(curRoomId)) {
        roomPlayer.renderFront(ctx, FITTING_CONFIG.U.w, FITTING_CONFIG.U.h, timeMs, curRoomId);
      }
    } finally {
      ctx.restore();
    }

    const needAnimLoop =
      (fittingRoomAnimLayers && fittingRoomAnimLayers.length > 0) ||
      (curRoomId && window.SpineRoomPlayer && window.SpineRoomPlayer.isReady(curRoomId));

    if (needAnimLoop) {
      fittingRoomAnimFrameId = requestAnimationFrame(renderFrame);
    } else {
      fittingRoomAnimFrameId = null;
    }
  }

  renderFrame(performance.now());
}

function normalizeSetName(name) {
  if (!name) return "";
  let s = String(name).replace(/^(?:Комплект|Сет|Сборка)\s+/i, "");
  return s.replace(/["'«»]/g, "").trim().toLowerCase();
}

let fittingRenderToken = 0;
let fittingViewSide = "front"; // "front" | "back"

async function prepareFittingRoomLayers(currentToken = null) {
  let charLayers = (wardrobeData && wardrobeData.characterLayers && Object.keys(wardrobeData.characterLayers.clothingZones || {}).length > 0)
    ? wardrobeData.characterLayers
    : (window.characterLayers || (playerProfile && playerProfile.characterLayers) || {});

  if (!charLayers || !charLayers.clothingZones || Object.keys(charLayers.clothingZones).length === 0) {
    try {
      const res = await apiFetch("/wardrobe/overview");
      if (res && res.characterLayers) {
        window.wardrobeData = res;
        charLayers = res.characterLayers;
      } else {
        const prof = await apiFetch("/live/profile");
        if (prof && prof.characterLayers) {
          charLayers = prof.characterLayers;
          window.characterLayers = prof.characterLayers;
        }
      }
    } catch (e) {
      console.warn("Could not preload character layers:", e);
    }
  }

  // 1. Camera Room (Хата) — извлекаем реальный ID папки RoomCameraUrl (например 27 для Бугра, 30 для Гризли, 54 для Торта Люськи)
  let cameraUrl = charLayers.roomCameraUrl || "assets/PrisonV3/RoomCameraUrl/1/1.png";
  let roomFolderId = extractRoomFolderId(charLayers.roomCameraRaw || cameraUrl, "1");
  let cameraId = Number(roomFolderId) || 1;
  if (fittingRoomPreview) {
    if (fittingRoomPreview.type === "camera") {
      cameraUrl = fittingRoomPreview.camera.imageUrl || cameraUrl;
      cameraId = fittingRoomPreview.camera.id || cameraId;
      roomFolderId = String(
        extractRoomFolderId(
          fittingRoomPreview.camera.rawImageUrl || cameraUrl,
          fittingRoomPreview.camera.folderId || fittingRoomPreview.camera.id
        )
      );
    } else if (fittingRoomPreview.type === "loot" && fittingRoomPreview.item.kind === "camera") {
      cameraUrl = fittingRoomPreview.item.previewUrl || cameraUrl;
      cameraId = fittingRoomPreview.item.id || cameraId;
      roomFolderId = extractRoomFolderId(cameraUrl, fittingRoomPreview.item.id);
    }
  }

  const roomImg = await getCanvasImage(cameraUrl);
  if (currentToken && currentToken !== fittingRenderToken) return;

  let resolvedRoomImg = roomImg;
  if (!resolvedRoomImg || resolvedRoomImg.naturalWidth <= 1) {
    resolvedRoomImg = await getCanvasImage(charLayers.roomCameraUrl || "assets/PrisonV3/RoomCameraUrl/default/1.png");
    if (currentToken && currentToken !== fittingRenderToken) return;
  }

  fittingRoomRoomData = { id: roomFolderId, cameraId, img: resolvedRoomImg, url: cameraUrl };

  const layers = [];

  // Tattoos merge from preview
  const tattooZones = { ...(charLayers.tattooZones || {}) };
  if (fittingRoomPreview) {
    if (fittingRoomPreview.type === "item" && (fittingRoomPreview.kind === "tattoos" || fittingRoomPreview.item.kind === "tattoo")) {
      tattooZones[String(fittingRoomPreview.item.zone || 1)] = {
        imageUrl: fittingRoomPreview.item.imageUrl || fittingRoomPreview.item.previewUrl || fittingRoomPreview.item.cardPreviewUrl
      };
    } else if (fittingRoomPreview.type === "set" && (fittingRoomPreview.kind === "tattoos" || fittingRoomPreview.set.kind === "tattoo_set")) {
      (fittingRoomPreview.set.parts || []).forEach(p => {
        tattooZones[String(p.zone || 1)] = { imageUrl: p.imageUrl || p.previewUrl || p.cardPreviewUrl };
      });
    } else if (fittingRoomPreview.type === "loot") {
      const itm = fittingRoomPreview.item;
      if (itm.previewParts && Array.isArray(itm.previewParts) && itm.previewParts.length > 0) {
        itm.previewParts.forEach(p => {
          if (p.kind === "tattoo") {
            tattooZones[String(p.zone || 1)] = { imageUrl: p.imageUrl };
          }
        });
      } else if (itm.kind === "tattoo_set") {
        const norm = normalizeSetName(itm.name);
        if (wardrobeData && wardrobeData.sets) {
          const allTattooSets = [
            ...(wardrobeData.sets.regular?.tattoos || []),
            ...(wardrobeData.sets.blind_kolsik?.tattoos || []),
          ];
          const matchedSet = allTattooSets.find(s => normalizeSetName(s.setName) === norm);
          if (matchedSet && Array.isArray(matchedSet.parts)) {
            matchedSet.parts.forEach(p => {
              tattooZones[String(p.zone || 1)] = { imageUrl: p.imageUrl || p.cardPreviewUrl };
            });
          }
        }
      } else if (itm.kind === "tattoo") {
        tattooZones[String(itm.zone || 1)] = { imageUrl: itm.previewUrl };
      }
    }
  }

  // Parallel pre-warm of all static image layers for current side (zero sequential round-trips)
  try {
    const parallelUrls = new Set();
    if (fittingViewSide === "back") {
      parallelUrls.add(FITTING_CONFIG.playerSpriteBack);
      for (const [zStr, tObj] of Object.entries(tattooZones)) {
        const zNum = Number(zStr);
        if (zNum >= 23 && zNum <= 42) {
          const u = typeof tObj === "object" ? (tObj.imageUrl || tObj.url) : String(tObj);
          if (u) parallelUrls.add(u);
        }
      }
      for (const cVal of Object.values(charLayers.clothingBackZones || {})) {
        const u = typeof cVal === "object" ? (cVal.imageUrl || cVal.url) : String(cVal);
        if (u) parallelUrls.add(u);
      }
    } else {
      parallelUrls.add(FITTING_CONFIG.playerSprite);
      for (const [zStr, tObj] of Object.entries(tattooZones)) {
        const zNum = Number(zStr);
        if (zNum < 23) {
          const u = typeof tObj === "object" ? (tObj.imageUrl || tObj.url) : String(tObj);
          if (u) parallelUrls.add(u);
        }
      }
      const face = charLayers.face || {};
      parallelUrls.add(face.nose || face.noseUrl || "assets/PrisonV3/Face/Nose/Nose1.png");
      parallelUrls.add(face.mouth || face.mouthUrl || "assets/PrisonV3/Face/Mouth/Mouth1.png");
      for (const cVal of Object.values(charLayers.clothingZones || {})) {
        const u = typeof cVal === "object" ? (cVal.imageUrl || cVal.url) : String(cVal);
        if (u) parallelUrls.add(u);
      }
      if (fittingRoomPreview?.type === "set" && Array.isArray(fittingRoomPreview.set?.parts)) {
        for (const p of fittingRoomPreview.set.parts) {
          const u = p.imageUrl || p.previewUrl || p.cardPreviewUrl;
          if (u) parallelUrls.add(u);
        }
      } else if (fittingRoomPreview?.type === "item") {
        const u = fittingRoomPreview.item?.imageUrl || fittingRoomPreview.item?.previewUrl || fittingRoomPreview.item?.cardPreviewUrl;
        if (u) parallelUrls.add(u);
      }
    }
    if (parallelUrls.size > 0) {
      await Promise.allSettled([...parallelUrls].map(u => getCanvasImage(u)));
      if (currentToken && currentToken !== fittingRenderToken) return;
    }
  } catch (e) { }

  // Правила перекрытия зон одежды из bundle.js (капюшоны «Буйство», «Отшельник», «Шаман» скрывают головной убор и очки/маску)
  const CLOTHING_SUPPRESS_RULES = {
    83: ["1", "2"],
    274: ["1", "2"],
    323: ["1", "2"],
  };
  const CLOTHING_SUPPRESS_URLS = [
    { match: "clotch/dubil1/", hideZones: ["1", "2"] },
    { match: "clotch/newboss/2/", hideZones: ["1", "2"] },
    { match: "clotch/newclothmain/13/", hideZones: ["1", "2"] },
  ];
  function applyClothingSuppressionRules(zonesMap) {
    if (!zonesMap || typeof zonesMap !== "object") return zonesMap;
    const hidden = new Set();
    for (const val of Object.values(zonesMap)) {
      if (!val) continue;
      const cid = typeof val === "object" ? Number(val.clothingId || val.id || 0) : 0;
      const rawUrl = (typeof val === "object" ? (val.imageUrl || val.url || val.imageBackUrl || "") : String(val)).toLowerCase();
      if (cid && CLOTHING_SUPPRESS_RULES[cid]) {
        CLOTHING_SUPPRESS_RULES[cid].forEach(z => hidden.add(String(z)));
      }
      if (typeof val === "object" && Array.isArray(val.hideZones)) {
        val.hideZones.forEach(z => hidden.add(String(z)));
      }
      if (rawUrl) {
        for (const rule of CLOTHING_SUPPRESS_URLS) {
          if (rawUrl.includes(rule.match)) {
            rule.hideZones.forEach(z => hidden.add(String(z)));
          }
        }
      }
    }
    hidden.forEach(z => {
      delete zonesMap[z];
    });
    return zonesMap;
  }

  // ========================================================================
  // RENDER BACK VIEW (Вид со спины: PlayerSpriteBack + зоны 23..42 + back clothing)
  // ========================================================================
  if (fittingViewSide === "back") {
    // 2a. PlayerSpriteBack Base Body (410 x 574 normalized, density: 880 / 410)
    const backBodyImg = await getCanvasImage(FITTING_CONFIG.playerSpriteBack);
    if (currentToken && currentToken !== fittingRenderToken) return;
    if (backBodyImg) {
      layers.push({
        x: 0,
        y: 0,
        scale: 1.192,
        img: backBodyImg,
        origin: [1, 1],
        resolution: FITTING_CONFIG.density.bodyBack || { legacyWidth: 410, density: 880 / 410 },
      });
    }

    // 2b. Back Tattoos (strictly zones 23..42, identical 410x574 geometry)
    for (const [zStr, tObj] of Object.entries(tattooZones)) {
      const zNum = Number(zStr);
      if (zNum < 23 || zNum > 42) continue;
      const tUrl = typeof tObj === "object" ? tObj.imageUrl || tObj.url : String(tObj);
      if (!tUrl) continue;
      const tImg = await getCanvasImage(tUrl);
      if (currentToken && currentToken !== fittingRenderToken) return;
      if (tImg) {
        layers.push({
          x: 0,
          y: 0,
          scale: 1.192,
          origin: [1, 1],
          img: tImg,
          resolution: { legacyWidth: 410, density: 1 },
        });
      }
    }

    // 2c. Back Clothing (clothingBackZones - only clothing with confirmed back image)
    const clothingBackZones = { ...(charLayers.clothingBackZones || {}) };
    if (fittingRoomPreview) {
      if (fittingRoomPreview.type === "item" && (fittingRoomPreview.kind === "clothing" || fittingRoomPreview.item?.kind === "clothing")) {
        const itm = fittingRoomPreview.item;
        if (itm.imageBackUrl || itm.backImageUrl) {
          clothingBackZones[String(itm.zone || 1)] = itm.imageBackUrl || itm.backImageUrl;
        }
      } else if (fittingRoomPreview.type === "set" && (fittingRoomPreview.kind === "clothing" || fittingRoomPreview.set?.kind === "clothing_set")) {
        (fittingRoomPreview.set.parts || []).forEach(p => {
          if (p.imageBackUrl || p.backImageUrl) {
            clothingBackZones[String(p.zone || 1)] = p.imageBackUrl || p.backImageUrl;
          }
        });
      } else if (fittingRoomPreview.type === "loot") {
        const itm = fittingRoomPreview.item;
        if (itm.previewParts && Array.isArray(itm.previewParts)) {
          itm.previewParts.forEach(p => {
            if (p.kind === "clothing" && (p.imageBackUrl || p.backImageUrl)) {
              clothingBackZones[String(p.zone || 1)] = p.imageBackUrl || p.backImageUrl;
            }
          });
        }
      }
    }
    applyClothingSuppressionRules(clothingBackZones);
    for (const [z, cVal] of Object.entries(clothingBackZones)) {
      if (!cVal) continue;
      const cUrl = typeof cVal === "object" ? cVal.imageUrl || cVal.url : String(cVal);
      if (!cUrl) continue;
      const cImg = await getCanvasImage(cUrl);
      if (currentToken && currentToken !== fittingRenderToken) return;
      if (cImg) {
        layers.push({
          x: 0,
          y: 0,
          scale: 1.192,
          origin: [1, 1],
          img: cImg,
          resolution: { legacyWidth: 410, density: 1 },
        });
      }
    }

    // 2d. Beard if any
    const beardPhase = Number(charLayers.beardPhase) || 0;
    if (beardPhase > 0) {
      const beardUrl = `assets/PrisonV3/Beard/BardDayBack/${beardPhase}.png`;
      let beardImg = await getCanvasImage(beardUrl);
      if (!beardImg) {
        beardImg = await getCanvasImage(`assets/Beard/BardDayBack/${beardPhase}.png`);
      }
      if (currentToken && currentToken !== fittingRenderToken) return;
      if (beardImg) {
        layers.push({
          x: 0,
          y: 0,
          scale: 1.192,
          origin: [1, 1],
          img: beardImg,
          resolution: FITTING_CONFIG.density.beard,
        });
      }
    }

  } else {
    // ========================================================================
    // RENDER FRONT VIEW (Вид спереди: PlayerSprite + зоны 1..22 + лицо + одежда)
    // ========================================================================

    // 2a. Base Player Body Sprite
    const bodyImg = await getCanvasImage(FITTING_CONFIG.playerSprite);
    if (currentToken && currentToken !== fittingRenderToken) return;
    if (bodyImg) {
      layers.push({
        x: 0,
        y: 0,
        scale: 1,
        img: bodyImg,
        origin: [1, 1],
        resolution: FITTING_CONFIG.density.body,
      });
    }

    // 2b. Front Tattoos: zones 1..13, 15..22
    for (const [zStr, tObj] of Object.entries(tattooZones)) {
      const zNum = Number(zStr);
      if (zNum === 14) continue;
      if (zNum >= 23) continue; // CRITICAL: zones 23..42 are strictly for PlayerSpriteBack, not front view!
      const tUrl = typeof tObj === "object" ? tObj.imageUrl || tObj.url : String(tObj);
      if (!tUrl) continue;
      const tImg = await getCanvasImage(tUrl);
      if (currentToken && currentToken !== fittingRenderToken) return;
      if (tImg) {
        layers.push({ ...FITTING_CONFIG.f, img: tImg });
      }
    }

    // 2c. Face (Eyes atlas, Nose, Mouth) - Drawn strictly ABOVE tattoos so chest/neck tattoos never occlude face!
    const face = charLayers.face || {};
    const eyesUrl = face.eyes || face.eyesUrl || "assets/PrisonV3/Face/EyesAnim/Eyes3/Eyes3.png";
    const rawEyesFolder = extractRawAssetPath(eyesUrl).replace(/\/[^/]+\.(?:png|webp|json)$/i, "").replace(/\/+$/, "") + "/";
    const eyesName = rawEyesFolder.split("/").filter(Boolean).pop() || "Eyes3";
    if (eyesUrl.includes("/EyesAnim/")) {
      const atlas = await loadAtlas(rawEyesFolder, eyesName, "png");
      const offset = FITTING_CONFIG.eyesOffsets[eyesName] || { x: -202, y: -602, scale: 1 };
      if (atlas) {
        layers.push({ ...offset, atlas, resolution: FITTING_CONFIG.density.eyes });
      }
    } else {
      const eyesImg = await getCanvasImage(eyesUrl);
      if (eyesImg) {
        layers.push({ ...FITTING_CONFIG.eyesOffsets.Eyes3, img: eyesImg, resolution: FITTING_CONFIG.density.eyes });
      }
    }

    const noseUrl = face.nose || face.noseUrl || "assets/PrisonV3/Face/Nose/Nose1.png";
    const noseImg = await getCanvasImage(noseUrl);
    if (noseImg) {
      layers.push({ ...FITTING_CONFIG.faceOffsets.nose, img: noseImg, resolution: FITTING_CONFIG.density.nose });
    }

    const mouthUrl = face.mouth || face.mouthUrl || "assets/PrisonV3/Face/Mouth/Mouth1.png";
    const mouthImg = await getCanvasImage(mouthUrl);
    if (mouthImg) {
      layers.push({ ...FITTING_CONFIG.faceOffsets.mouth, img: mouthImg, resolution: FITTING_CONFIG.density.mouth });
    }

    // 2d. Clothing & Beard
    const clothingZones = { ...(charLayers.clothingZones || {}) };
    if (fittingRoomPreview) {
      if (fittingRoomPreview.type === "item" && (fittingRoomPreview.kind === "clothing" || fittingRoomPreview.item.kind === "clothing")) {
        clothingZones[String(fittingRoomPreview.item.zone || 1)] = fittingRoomPreview.item.imageUrl || fittingRoomPreview.item.previewUrl || fittingRoomPreview.item.cardPreviewUrl;
      } else if (fittingRoomPreview.type === "set" && (fittingRoomPreview.kind === "clothing" || fittingRoomPreview.set.kind === "clothing_set")) {
        (fittingRoomPreview.set.parts || []).forEach(p => {
          clothingZones[String(p.zone || 1)] = p.imageUrl || p.previewUrl || p.cardPreviewUrl;
        });
      } else if (fittingRoomPreview.type === "loot") {
        const itm = fittingRoomPreview.item;
        const resolveSpriteFromWardrobe = (partId, partKind) => {
          if (!wardrobeData || !wardrobeData.sets) return null;
          const pools = partKind === "tattoo"
            ? [...(wardrobeData.sets.regular?.tattoos || []), ...(wardrobeData.sets.blind_kolsik?.tattoos || [])]
            : [...(wardrobeData.sets.regular?.clothing || []), ...(wardrobeData.sets.blind_kolsik?.clothing || [])];
          for (const s of pools) {
            const found = (s.parts || []).find(sp => Number(sp.id || sp.clothingId || sp.tattooId) === Number(partId));
            if (found) return found;
          }
          return null;
        };
        let appliedParts = 0;
        if (itm.previewParts && Array.isArray(itm.previewParts) && itm.previewParts.length > 0) {
          itm.previewParts.forEach(p => {
            const pKind = p.kind || (itm.kind === "clothing_set" || itm.kind === "clothing" ? "clothing" : (itm.kind === "tattoo_set" || itm.kind === "tattoo" || itm.kind === "tattoo_pool" ? "tattoo" : ""));
            if (pKind === "clothing") {
              let z = p.zone;
              let imgU = p.imageUrl || p.previewUrl || "";
              if (!z || /\/P\/|prev_brash/i.test(imgU)) {
                const wb = resolveSpriteFromWardrobe(p.id || p.clothingId, "clothing");
                if (wb) {
                  z = z || wb.zone;
                  if (wb.imageUrl) imgU = wb.imageUrl;
                }
              }
              if (z && imgU) {
                clothingZones[String(z)] = imgU;
                appliedParts += 1;
              }
            }
          });
        }
        if (appliedParts === 0 && itm.kind === "clothing_set") {
          const norm = normalizeSetName(itm.name);
          if (wardrobeData && wardrobeData.sets) {
            const allClothingSets = [
              ...(wardrobeData.sets.regular?.clothing || []),
              ...(wardrobeData.sets.blind_kolsik?.clothing || []),
            ];
            const matchedSet = allClothingSets.find(s => normalizeSetName(s.setName) === norm);
            if (matchedSet && Array.isArray(matchedSet.parts)) {
              matchedSet.parts.forEach(p => {
                clothingZones[String(p.zone || 1)] = p.imageUrl || p.cardPreviewUrl;
              });
            }
          }
        } else if (itm.kind === "clothing") {
          clothingZones[String(itm.zone || 1)] = itm.imageUrl || itm.previewUrl;
        }
      }
    }

    if (!clothingZones["6"]) {
      clothingZones["6"] = FITTING_CONFIG.defaultKist;
    }

    // Применяем игровое правило перекрытия зон (капюшон скрывает головной убор и очки/маску)
    applyClothingSuppressionRules(clothingZones);

    // Footwear / lower clothing: Zone 7 (shoes/socks) first, then Zone 5 (pants) on top
    for (const z of ["7", "5"]) {
      if (clothingZones[z]) {
        const cVal = clothingZones[z];
        const cUrl = typeof cVal === "object" ? cVal.imageUrl || cVal.url : String(cVal);
        if (cUrl) {
          const cImg = await getCanvasImage(cUrl);
          if (cImg) {
            const offset = FITTING_CONFIG.staticClothingOffsets[Number(z)] || { x: 0, y: 0, scale: 1 };
            layers.push({ ...offset, img: cImg });
          }
        }
      }
    }

    // Beard
    const beardPhase = Number(charLayers.beardPhase) || 0;
    if (beardPhase > 0) {
      const beardUrl = `assets/PrisonV3/Beard/BeardDay/${beardPhase}.png`;
      const beardImg = await getCanvasImage(beardUrl);
      if (beardImg) {
        layers.push({ ...FITTING_CONFIG.h, img: beardImg, resolution: FITTING_CONFIG.density.beard });
      }
    }

    // Front clothing: Zone 4 (jacket/shirt), Zone 8 (raven), Zone 2 (mask/glasses), Zone 1 (hat/cap/hood)
    for (const z of ["4", "8", "2", "1"]) {
      if (clothingZones[z]) {
        const cVal = clothingZones[z];
        const cUrl = typeof cVal === "object" ? cVal.imageUrl || cVal.url : String(cVal);
        if (cUrl) {
          const cImg = await getCanvasImage(cUrl);
          if (cImg) {
            const offset = FITTING_CONFIG.staticClothingOffsets[Number(z)] || { x: 0, y: 0, scale: 1 };
            layers.push({ ...offset, img: cImg, overEyes: (z === "1" || z === "2") });
          }
        }
      }
    }

    // Zone 6: Brush hand / item
    if (clothingZones["6"]) {
      const cVal = clothingZones["6"];
      const cUrl = typeof cVal === "object" ? cVal.imageUrl || cVal.url : String(cVal);
      if (cUrl) {
        const isBrushAnim = cUrl.includes("BrushAnim");
        if (isBrushAnim) {
          const match = cUrl.match(/BrushAnim\/(\d+)\//i);
          const brushId = match ? Number(match[1]) : 12;
          const rawFolder = extractRawAssetPath(cUrl).replace(/\/[^/]+\.(?:png|webp|json)$/i, "").replace(/\/+$/, "") + "/";
          const atlas = await loadAtlas(rawFolder, `Brush${brushId}`, "clothing");
          const offset = FITTING_CONFIG.brushOffsets[brushId] || FITTING_CONFIG.b;
          if (atlas) {
            layers.push({ ...offset, atlas });
          }
        } else {
          const kistImg = await getCanvasImage(cUrl);
          if (kistImg) {
            layers.push({ ...FITTING_CONFIG.b, img: kistImg });
          }
        }
      }
    }

    // Zone 3: Face mask / accessory
    if (clothingZones["3"]) {
      const cVal = clothingZones["3"];
      const cUrl = typeof cVal === "object" ? cVal.imageUrl || cVal.url : String(cVal);
      if (cUrl) {
        const cImg = await getCanvasImage(cUrl);
        if (cImg) {
          const offset = FITTING_CONFIG.staticClothingOffsets[3] || { x: 0, y: 0, scale: 1 };
          layers.push({ ...offset, img: cImg, overEyes: true });
        }
      }
    }

    // Zone 14 tattoo (drawn over hand)
    if (tattooZones["14"]) {
      const t14Url = typeof tattooZones["14"] === "object" ? tattooZones["14"].imageUrl : String(tattooZones["14"]);
      if (t14Url) {
        const t14Img = await getCanvasImage(t14Url);
        if (t14Img) {
          layers.push({ ...FITTING_CONFIG.f, img: t14Img, overEyes: true });
        }
      }
    }
  }

  if (currentToken && currentToken !== fittingRenderToken) return;

  fittingRoomActiveLayers = layers;
  fittingRoomLayersReady = true;

  // Render static layers (room + body + tattoos + static clothing) to offscreen composite buffer ONCE
  if (!fittingRoomStaticCanvas) {
    fittingRoomStaticCanvas = document.createElement("canvas");
    fittingRoomStaticCanvas.width = 1510;
    fittingRoomStaticCanvas.height = 1124;
    fittingRoomStaticCtx = fittingRoomStaticCanvas.getContext("2d");
  }
  if (!fittingRoomTopStaticCanvas) {
    fittingRoomTopStaticCanvas = document.createElement("canvas");
    fittingRoomTopStaticCanvas.width = 1510;
    fittingRoomTopStaticCanvas.height = 1124;
    fittingRoomTopStaticCtx = fittingRoomTopStaticCanvas.getContext("2d");
  }

  const staticLayers = [];
  const topStaticLayers = [];
  const animLayers = [];
  for (const l of layers) {
    if (l.atlas) {
      animLayers.push(l);
    } else if (l.overEyes) {
      topStaticLayers.push(l);
    } else {
      staticLayers.push(l);
    }
  }
  fittingRoomAnimLayers = animLayers;

  const drawStaticBucket = (targetCtx, bucket) => {
    targetCtx.save();
    try {
      targetCtx.setTransform(2, 0, 0, 2, 0, 0);
      targetCtx.clearRect(0, 0, FITTING_CONFIG.U.w, FITTING_CONFIG.U.h);
      targetCtx.translate(-FITTING_CONFIG.U.x, -FITTING_CONFIG.U.y);
      targetCtx.save();
      targetCtx.translate(FITTING_CONFIG.o.x, FITTING_CONFIG.o.y);
      targetCtx.scale(FITTING_CONFIG.o.scale, FITTING_CONFIG.o.scale);

      for (const layer of bucket) {
        if (layer.angle) {
          targetCtx.save();
          targetCtx.translate(layer.x, layer.y);
          targetCtx.rotate((layer.angle * Math.PI) / 180);
          drawLayer(targetCtx, { ...layer, x: 0, y: 0 }, 0);
          targetCtx.restore();
        } else {
          drawLayer(targetCtx, layer, 0);
        }
      }
      targetCtx.restore();
    } finally {
      targetCtx.restore();
    }
  };

  drawStaticBucket(fittingRoomStaticCtx, staticLayers);
  drawStaticBucket(fittingRoomTopStaticCtx, topStaticLayers);
}

function openFittingRoom(previewData = null) {
  if (
    typeof isWardrobePreviewableReward === "function" &&
    previewData &&
    previewData.item &&
    !isWardrobePreviewableReward(previewData.item, previewData.kind || previewData.type || "")
  ) {
    return;
  }
  fittingRoomPreview = previewData;
  const currentToken = ++fittingRenderToken;

  // 1. Immediately cancel running animation loop
  if (fittingRoomAnimFrameId) {
    cancelAnimationFrame(fittingRoomAnimFrameId);
    fittingRoomAnimFrameId = null;
  }

  // 2. Clear out active layers immediately so previous preview item never lingers
  fittingRoomActiveLayers = [];
  fittingRoomLayersReady = false;
  if (fittingRoomStaticCtx) {
    fittingRoomStaticCtx.save();
    fittingRoomStaticCtx.setTransform(1, 0, 0, 1, 0, 0);
    fittingRoomStaticCtx.clearRect(0, 0, fittingRoomStaticCanvas.width, fittingRoomStaticCanvas.height);
    fittingRoomStaticCtx.restore();
  }
  if (fittingRoomTopStaticCtx) {
    fittingRoomTopStaticCtx.save();
    fittingRoomTopStaticCtx.setTransform(1, 0, 0, 1, 0, 0);
    fittingRoomTopStaticCtx.clearRect(0, 0, fittingRoomTopStaticCanvas.width, fittingRoomTopStaticCanvas.height);
    fittingRoomTopStaticCtx.restore();
  }

  // Smart side selection:
  // If preview item/set contains ONLY back zones (zone >= 23 or side === "back"), open in "back" view!
  // If front or mixed (front + back), start in "front" view with rotate button to toggle!
  let hasFront = false;
  let hasBack = false;

  if (previewData) {
    if (previewData.type === "item") {
      const itm = previewData.item || {};
      const z = Number(itm.zone || 1);
      if (z >= 23 || itm.side === "back" || itm.isBackZone) {
        hasBack = true;
      } else {
        hasFront = true;
      }
    } else if (previewData.type === "set") {
      const parts = previewData.set?.parts || [];
      parts.forEach(p => {
        const z = Number(p.zone || 1);
        if (z >= 23 || p.side === "back" || p.isBackZone) {
          hasBack = true;
        } else {
          hasFront = true;
        }
      });
    } else if (previewData.type === "loot") {
      const itm = previewData.item || {};
      if (itm.previewParts && Array.isArray(itm.previewParts) && itm.previewParts.length > 0) {
        itm.previewParts.forEach(p => {
          const z = Number(p.zone || 1);
          if (z >= 23 || p.side === "back" || p.isBackZone) {
            hasBack = true;
          } else {
            hasFront = true;
          }
        });
      } else {
        const z = Number(itm.zone || 1);
        if (z >= 23 || itm.side === "back" || itm.isBackZone) {
          hasBack = true;
        } else {
          hasFront = true;
        }
      }
    }
  }

  if (hasBack && !hasFront) {
    fittingViewSide = "back";
  } else if (!canRotateFittingPreview(previewData)) {
    fittingViewSide = "front";
  } else {
    fittingViewSide = "front";
  }

  const overlay = document.getElementById("fitting-loading-overlay");
  if (overlay) overlay.style.display = "flex";

  const modal = document.getElementById("modal-fitting-room");
  const badgeEl = document.getElementById("fitting-item-badge");
  const descEl = document.getElementById("fitting-item-desc");
  const applyBtn = document.getElementById("btn-apply-fitting");
  const toggleSetBtn = document.getElementById("btn-toggle-fitting-set");
  if (toggleSetBtn) {
    toggleSetBtn.style.display = "none";
  }

  if (previewData) {
    if (previewData.type === "item") {
      const itm = previewData.item || {};
      const isSingleDrop = previewData.mode === "single_drop";
      const parentSet = previewData.parentSet || null;
      const dropMeta = previewData.dropMeta || {};
      const bonusHtml = formatFittingBonusesHtml(itm.bonuses || (parentSet ? (parentSet.maxBonus || parentSet.bonuses) : null));
      if (isSingleDrop) {
        const isTattooKind = String(previewData.kind || "").includes("tattoo");
        const prefix = isTattooKind ? "Выпавшая наколка" : "Выпавшая вещь";
        const setLabel = parentSet?.setName || dropMeta.setName || "";
        const partLabel = dropMeta.zoneLabel || itm.name || `Зона ${itm.zone || 1}`;
        const cleanTitle = setLabel && (!itm.name || normalizeSetName(itm.name) === normalizeSetName(setLabel))
          ? `${setLabel} - ${partLabel}`
          : (setLabel && !String(itm.name || "").toLowerCase().includes(setLabel.toLowerCase()) ? `${setLabel} - ${itm.name}` : (itm.name || partLabel));
        badgeEl.textContent = `${prefix}: ${cleanTitle}`;
        if (parentSet) {
          const ownedCount = (parentSet.parts || []).filter(p => p.owned).length;
          const totalCount = parentSet.totalParts || (parentSet.parts || []).length;
          descEl.innerHTML = `Собрано: ${ownedCount}/${totalCount}${bonusHtml ? ` | ${bonusHtml}` : ''}`;
          if (toggleSetBtn) {
            toggleSetBtn.style.display = "block";
            toggleSetBtn.textContent = `Весь комплект (${ownedCount}/${totalCount})`;
          }
        } else {
          descEl.innerHTML = `Зона: ${partLabel}${bonusHtml ? ` | ${bonusHtml}` : ''}`;
        }
      } else {
        badgeEl.textContent = `Примерка: ${itm.name}`;
        descEl.innerHTML = `Зона: ${itm.zone} ${bonusHtml ? `| ${bonusHtml}` : `| ${itm.description || 'Часть сета'}`}`;
      }
      if (applyBtn) {
        applyBtn.disabled = false;
        if (itm.owned || isSingleDrop) {
          applyBtn.style.display = "block";
          applyBtn.textContent = isSingleDrop
            ? (String(previewData.kind || "").includes("tattoo") ? "Надеть наколку в игре" : "Надеть эту вещь в игре")
            : "Надеть в игре";
        } else if (itm.price && Number(itm.price) > 0) {
          applyBtn.style.display = "block";
          const curRu = formatShopCurrencyRu(itm.currency, itm.price);
          applyBtn.textContent = `Купить в игре (${formatNum(itm.price)}${curRu ? ' ' + curRu : ''})`;
        } else {
          applyBtn.style.display = "none";
        }
      }
    } else if (previewData.type === "set") {
      badgeEl.textContent = `Примерка сета: ${previewData.set.setName}`;
      const bonusHtml = formatFittingBonusesHtml(previewData.set.maxBonus || previewData.set.bonuses);
      const ownedCount = (previewData.set.parts || []).filter(p => p.owned).length;
      const totalCount = previewData.set.totalParts || (previewData.set.parts || []).length;
      descEl.innerHTML = `Всего частей: ${totalCount} | Собрано: ${ownedCount}${bonusHtml ? ` | ${bonusHtml}` : ''}`;
      if (toggleSetBtn && previewData.singleDropContext) {
        toggleSetBtn.style.display = "block";
        toggleSetBtn.textContent = "Только выпавшая вещь";
      }
      if (applyBtn) {
        applyBtn.style.display = "block";
        if (ownedCount === 0) {
          applyBtn.disabled = true;
          applyBtn.textContent = "Нет собранных частей";
        } else {
          applyBtn.disabled = false;
          applyBtn.textContent = ownedCount < totalCount
            ? `Надеть сет в игре (${ownedCount}/${totalCount})`
            : "Надеть сет в игре";
        }
      }
    } else if (previewData.type === "camera") {
      const isSingleDrop = previewData.mode === "single_drop";
      badgeEl.textContent = `${isSingleDrop ? 'Выпавшая хата' : 'Примерка хаты'}: ${previewData.camera.name}`;
      const bonusHtml = formatFittingBonusesHtml(previewData.camera.bonuses);
      const curCamRu = formatShopCurrencyRu(previewData.camera.currency, previewData.camera.price);
      const statusTxt = (previewData.camera.owned || isSingleDrop) ? "В наличии" : `Цена: ${formatNum(previewData.camera.price)}${curCamRu ? ' ' + curCamRu : ''}`;
      descEl.innerHTML = `${statusTxt}${bonusHtml ? ` | ${bonusHtml}` : ''}`;
      if (applyBtn) {
        applyBtn.disabled = false;
        applyBtn.style.display = "block";
        applyBtn.textContent = (previewData.camera.owned || isSingleDrop) ? "Выбрать хату" : "Купить хату";
      }
    } else if (previewData.type === "loot") {
      const itm = previewData.item;
      badgeEl.textContent = `Примерка лута: ${itm.name}`;
      descEl.textContent = `${itm.bonusText || 'Дроп'} | Награда за босса ${previewData.boss?.name || ''}`;
      if (applyBtn) {
        applyBtn.style.display = "none";
      }
    }
  } else {
    if (badgeEl) badgeEl.textContent = "Мой персонаж";
    if (descEl) descEl.textContent = "Текущий образ арестанта";
    if (applyBtn) applyBtn.style.display = "none";
  }

  if (badgeEl) badgeEl.title = badgeEl.textContent;
  if (modal) modal.style.display = "flex";
  drawFittingRoomStage(currentToken);
}

function closeFittingRoom() {
  const modal = document.getElementById("modal-fitting-room");
  if (modal) modal.style.display = "none";
  if (fittingRoomAnimFrameId) {
    cancelAnimationFrame(fittingRoomAnimFrameId);
    fittingRoomAnimFrameId = null;
  }
  const staleSpineCanvas = document.getElementById("spine-room-canvas");
  if (staleSpineCanvas) staleSpineCanvas.remove();
  if (window.SpineRoomPlayer) {
    window.SpineRoomPlayer.stop();
  }
  fittingRoomPreview = null;
}

/**
 * Единый метод открытия модального окна Примерочной с предпросмотром вещи/сета/хаты.
 * Используется и в разделе "Тату и Шмот", и при клике на дроп в Уведомлениях.
 */
function isDropItemPreviewable(item) {
  if (!item || typeof item !== "object") return false;
  if (item.previewable === false) return false;
  const kind = String(item.kind || item.type || "").toLowerCase().trim();
  const icon = String(item.icon || item.imageUrl || "").toLowerCase();
  const title = String(item.title || item.name || "").toLowerCase();
  if (
    [
      "stashed_gear", "stash_gear", "stashgear", "stashgear_reward",
      "stash", "nycka", "hides", "currency", "baul", "keys", "resource", "weapon", "other"
    ].includes(kind) ||
    icon.includes("stashed_gear.webp") ||
    icon.includes("stash.webp") ||
    title.includes("заныкан")
  ) {
    return false;
  }
  const allowedCosmetic = ["clothing", "clothing_set", "complect", "tattoo", "tattoos", "tattoo_set", "tattoo_pool", "room", "camera"].includes(kind);
  if (!allowedCosmetic) return false;
  return Boolean(item.itemId || item.id || item.clothingId || item.tattooId || item.cameraId || item.roomId || item.setId || item.setName || item.set_name);
}
window.isDropItemPreviewable = isDropItemPreviewable;

function openNotificationDropPreview(drop = {}) {
  if (typeof isDropItemPreviewable === "function") {
    if (!isDropItemPreviewable(drop)) return Promise.resolve();
  } else if (!drop || typeof drop !== "object" || drop.previewable === false || ["stashed_gear", "stash_gear", "stashgear", "stashgear_reward", "stash", "nycka"].includes(String(drop.kind || drop.type || "").toLowerCase())) {
    return Promise.resolve();
  }
  return openItemPreviewModal({
    mode: "single_drop",
    type: drop.type || drop.kind || "tattoo",
    kind: drop.kind || drop.type || "",
    itemId: drop.itemId ?? drop.id ?? drop.clothingId ?? drop.tattooId ?? drop.cameraId ?? null,
    clothingId: drop.clothingId ?? null,
    tattooId: drop.tattooId ?? null,
    cameraId: drop.cameraId ?? drop.roomId ?? null,
    setId: drop.setId || drop.setName || drop.set_name || null,
    setName: drop.setName || drop.set_name || "",
    name: drop.name || drop.title || "",
    imageUrl: drop.imageUrl || drop.previewUrl || "",
    imageBackUrl: drop.imageBackUrl || "",
    zone: drop.zone ?? null,
    zoneLabel: drop.zoneLabel || "",
    isBackZone: drop.isBackZone ?? null,
  });
}
window.openNotificationDropPreview = openNotificationDropPreview;

async function openItemPreviewModal(opts = {}) {
  const {
    mode = "auto",
    type = "tattoo",
    itemId = null,
    clothingId = null,
    tattooId = null,
    cameraId = null,
    setId = null,
    setName = "",
    name = "",
    imageUrl = "",
    imageBackUrl = "",
    kind = "",
    zone = 1,
    zoneLabel = "",
    isBackZone = null,
    set = null,
  } = opts || {};
  if (!wardrobeData) {
    try {
      const ov = await apiFetch("/wardrobe/overview");
      if (ov && ov.success) {
        wardrobeData = ov;
        window.wardrobeData = ov;
      }
    } catch (e) {
      console.debug("Could not preload wardrobe overview for preview modal:", e);
    }
  }

  const resolvedId = itemId ?? clothingId ?? tattooId ?? cameraId ?? null;
  const normType = String(type || kind || "").toLowerCase();
  const isSingleDrop = mode === "single_drop";

  if (normType === "room" || normType === "camera") {
    const cams = wardrobeData?.cameras || [];
    const matchedCam = cams.find(c => (resolvedId != null && String(c.id) === String(resolvedId)) || (name && c.name === name));
    openFittingRoom({
      type: "camera",
      mode: isSingleDrop ? "single_drop" : "auto",
      camera: matchedCam || {
        id: resolvedId || 1,
        name: name || "Камера",
        imageUrl: proxyAssetUrl(imageUrl),
        owned: isSingleDrop,
        price: 0,
        currency: "",
      },
    });
    return;
  }

  const subKind = normType.includes("cloth") ? "clothing" : "tattoos";
  const allSets = [
    ...(wardrobeData?.sets?.regular?.[subKind] || []),
    ...(wardrobeData?.sets?.blind_kolsik?.[subKind] || []),
    ...(wardrobeData?.sets?.regular?.tattoos || []),
    ...(wardrobeData?.sets?.regular?.clothing || []),
    ...(wardrobeData?.sets?.blind_kolsik?.tattoos || []),
    ...(wardrobeData?.sets?.blind_kolsik?.clothing || []),
  ];

  // Explicit full-set preview (only when NOT in single_drop mode and no specific itemId unless mode==="set")
  if (set && Array.isArray(set.parts) && !isSingleDrop) {
    openFittingRoom({ type: "set", set, kind: subKind });
    return;
  }
  if (!isSingleDrop && resolvedId == null && (setId || name)) {
    const normTarget = normalizeSetName(name || String(setId || ""));
    const matchedSet = allSets.find(s =>
      (setId != null && (String(s.id) === String(setId) || String(s.setName) === String(setId)))
      || (normTarget && normalizeSetName(s.setName) === normTarget)
    );
    if (matchedSet) {
      const resolvedKind = (wardrobeData?.sets?.regular?.clothing || []).includes(matchedSet) || (wardrobeData?.sets?.blind_kolsik?.clothing || []).includes(matchedSet)
        ? "clothing"
        : "tattoos";
      openFittingRoom({ type: "set", set: matchedSet, kind: resolvedKind });
      return;
    }
  }

  // Match individual part across sets (always prioritized when resolvedId is present or in single_drop mode)
  let matchedPart = null;
  let matchedParentSet = null;
  let matchedKind = subKind;
  for (const s of allSets) {
    const found = (s.parts || []).find(p =>
      (resolvedId != null && String(p.id) === String(resolvedId))
      || (resolvedId == null && name && String(p.name || "").toLowerCase() === String(name).toLowerCase())
    );
    if (found) {
      matchedPart = found;
      matchedParentSet = s;
      matchedKind = ((wardrobeData?.sets?.regular?.clothing || []).includes(s) || (wardrobeData?.sets?.blind_kolsik?.clothing || []).includes(s))
        ? "clothing"
        : "tattoos";
      break;
    }
  }

  if (matchedPart) {
    const partItem = isSingleDrop ? { ...matchedPart, owned: true } : { ...matchedPart };
    if (!partItem.kind && !partItem.type) {
      partItem.kind = matchedKind === "clothing" ? "clothing" : "tattoo";
    }
    openFittingRoom({
      type: "item",
      mode: isSingleDrop ? "single_drop" : "auto",
      item: partItem,
      kind: matchedKind,
      parentSet: matchedParentSet,
      dropMeta: { setName: setName || setId || matchedParentSet?.setName || "", zoneLabel },
    });
    return;
  }

  if (isSingleDrop) {
    const numZone = Number(zone) || 1;
    const isBack = isBackZone != null ? Boolean(isBackZone) : (subKind === "tattoos" && numZone >= 23);
    const fallbackSet = (setId || setName)
      ? allSets.find(s => normalizeSetName(s.setName) === normalizeSetName(setName || String(setId || ""))) || null
      : null;
    openFittingRoom({
      type: "item",
      mode: "single_drop",
      kind: subKind,
      parentSet: fallbackSet,
      dropMeta: { setName: setName || setId || "", zoneLabel },
      item: {
        id: resolvedId,
        kind: subKind === "clothing" ? "clothing" : "tattoo",
        name: name || zoneLabel || "Предмет",
        zone: numZone,
        side: isBack ? "back" : "front",
        isBackZone: isBack,
        imageUrl: proxyAssetUrl(imageUrl),
        rawImageUrl: imageUrl,
        imageBackUrl: proxyAssetUrl(imageBackUrl),
        owned: true,
      },
    });
    return;
  }

  // Fallback direct loot/item preview using provided metadata
  openFittingRoom({
    type: "loot",
    item: {
      id: resolvedId,
      name: name || "Предмет",
      kind: normType.includes("cloth") ? (normType.includes("set") ? "clothing_set" : "clothing") : (normType.includes("set") ? "tattoo_set" : "tattoo"),
      zone: Number(zone) || 1,
      previewUrl: proxyAssetUrl(imageUrl),
      bonusText: "Дроп / награда",
    },
    boss: { name: "" },
  });
}
window.openItemPreviewModal = openItemPreviewModal;

async function drawFittingRoomStage(currentToken = null) {
  const stage = document.getElementById("fitting-stage");
  if (!stage) return;

  const myToken = currentToken || ++fittingRenderToken;

  // Clean up any legacy separate spine canvas so querySelector("#fitting-main-canvas") is unambiguous
  const staleSpine = stage.querySelector("#spine-room-canvas");
  if (staleSpine) staleSpine.remove();

  let canvas = stage.querySelector("#fitting-main-canvas");
  if (!canvas) {
    canvas = document.createElement("canvas");
    canvas.id = "fitting-main-canvas";
    canvas.width = 1510;
    canvas.height = 1124;
    canvas.style.width = "100%";
    canvas.style.height = "100%";
    canvas.style.objectFit = "contain";
    canvas.style.display = "block";
    stage.prepend(canvas);
  }

  // Rotate character button (front <-> back toggle)
  let rotBtn = stage.querySelector("#btn-fitting-rotate");
  if (!rotBtn) {
    rotBtn = document.createElement("button");
    rotBtn.id = "btn-fitting-rotate";
    rotBtn.className = "btn-fitting-rotate";
    rotBtn.title = "Развернуть персонажа (перед / спина)";
    rotBtn.setAttribute("aria-label", "Развернуть персонажа");
    rotBtn.innerHTML = '<img src="/static/assets/icons/back_poworot.webp" alt="Развернуть" draggable="false" />';
    stage.appendChild(rotBtn);
  } else {
    const rotImg = rotBtn.querySelector("img");
    if (!rotImg || (rotImg.complete && rotImg.naturalWidth === 0)) {
      rotBtn.innerHTML = '<img src="/static/assets/icons/back_poworot.webp" alt="Развернуть" draggable="false" />';
    }
  }
  rotBtn.style.display = canRotateFittingPreview(fittingRoomPreview) ? "flex" : "none";
  rotBtn.onclick = (e) => {
    e.stopPropagation();
    fittingViewSide = (fittingViewSide === "front" ? "back" : "front");
    const overlay = document.getElementById("fitting-loading-overlay");
    if (overlay) overlay.style.display = "flex";
    const nextToken = ++fittingRenderToken;
    prepareFittingRoomLayers(nextToken).then(() => {
      if (nextToken !== fittingRenderToken) return;
      if (overlay) overlay.style.display = "none";
      startFittingRoomLoop();
    });
  };

  let overlay = stage.querySelector("#fitting-loading-overlay");
  if (!overlay) {
    overlay = document.createElement("div");
    overlay.id = "fitting-loading-overlay";
    overlay.className = "fitting-loading-overlay";
    overlay.style.display = "flex";
    overlay.innerHTML = '<div class="spinner-sm"></div><span style="font-size: 11px; color: #fff; margin-top: 6px;">Загрузка спрайтов...</span>';
    stage.appendChild(overlay);
  }

  await prepareFittingRoomLayers(myToken);
  if (myToken !== fittingRenderToken) return;

  const curRoomId = fittingRoomRoomData
    ? (Number(extractRoomFolderId(fittingRoomRoomData.url || fittingRoomRoomData.img?.src, fittingRoomRoomData.id)) || fittingRoomRoomData.id)
    : null;
  if (curRoomId && window.SpineRoomPlayer && window.SpineRoomPlayer.isAnimatedRoom(curRoomId)) {
    await window.SpineRoomPlayer.preload(curRoomId);
    if (myToken !== fittingRenderToken) return;
  } else if (window.SpineRoomPlayer) {
    window.SpineRoomPlayer.stop();
  }

  if (overlay) overlay.style.display = "none";

  // Start rendering only after BOTH character layers and room foreground (Spine/bundle) are ready
  startFittingRoomLoop();

  // Background preheat for opposite side
  setTimeout(() => {
    try {
      const charL = wardrobeData?.characterLayers || window.characterLayers || {};
      if (fittingViewSide === "front") {
        const backUrls = [
          FITTING_CONFIG.playerSpriteBack,
          ...Object.entries(charL.tattooZones || {}).filter(([z]) => Number(z) >= 23).map(([, t]) => (typeof t === "object" ? t.imageUrl : t)),
          ...Object.values(charL.clothingBackZones || {}).map(c => (typeof c === "object" ? c.imageUrl : c)),
        ].filter(Boolean);
        if (backUrls.length > 0) batchLoadAssets(backUrls);
      } else {
        const frontUrls = [
          FITTING_CONFIG.playerSprite,
          ...Object.entries(charL.tattooZones || {}).filter(([z]) => Number(z) < 23).map(([, t]) => (typeof t === "object" ? t.imageUrl : t)),
          ...Object.values(charL.clothingZones || {}).map(c => (typeof c === "object" ? c.imageUrl : c)),
        ].filter(Boolean);
        if (frontUrls.length > 0) batchLoadAssets(frontUrls);
      }
    } catch (e) { }
  }, 100);
}

// Wardrobe Tab switching
document.querySelectorAll(".wardrobe-nav-tab").forEach(tab => {
  tab.addEventListener("click", () => {
    document.querySelectorAll(".wardrobe-nav-tab").forEach(t => t.classList.remove("active"));
    tab.classList.add("active");
    wardrobeTab = tab.getAttribute("data-wtab");
    renderWardrobe();
  });
});

// Wardrobe Subtabs switching
document.querySelectorAll(".wardrobe-subtab").forEach(subtab => {
  subtab.addEventListener("click", () => {
    document.querySelectorAll(".wardrobe-subtab").forEach(s => s.classList.remove("active"));
    subtab.classList.add("active");
    wardrobeSubtab = subtab.getAttribute("data-wsub");
    renderWardrobe();
  });
});

// Show Character Button
document.getElementById("btn-show-character")?.addEventListener("click", () => {
  openFittingRoom(null);
});

// Wardrobe Search Input
document.getElementById("wardrobe-search")?.addEventListener("input", (e) => {
  wardrobeSearchQuery = e.target.value.trim();
  renderWardrobeSets();
});

// Wardrobe Status Pills
document.querySelectorAll("#wardrobe-status-pills .filter-pill").forEach(pill => {
  pill.addEventListener("click", () => {
    document.querySelectorAll("#wardrobe-status-pills .filter-pill").forEach(p => p.classList.remove("active"));
    pill.classList.add("active");
    wardrobeFilterStatus = pill.getAttribute("data-wstatus");
    renderWardrobeSets();
  });
});

// Can Buy Toggle
document.getElementById("filter-can-buy")?.addEventListener("change", (e) => {
  wardrobeFilterCanBuy = e.target.checked;
  renderWardrobeSets();
});

// Bonus Filter Buttons
document.querySelectorAll(".bonus-filter-btn").forEach(btn => {
  btn.addEventListener("click", () => {
    document.querySelectorAll(".bonus-filter-btn").forEach(b => b.classList.remove("active"));
    btn.classList.add("active");
    wardrobeFilterBonus = btn.getAttribute("data-wbonus");
    renderWardrobeSets();
  });
});

// Source Filter Pills
document.querySelectorAll("#wardrobe-source-pills .filter-pill").forEach(pill => {
  pill.addEventListener("click", () => {
    document.querySelectorAll("#wardrobe-source-pills .filter-pill").forEach(p => p.classList.remove("active"));
    pill.classList.add("active");
    wardrobeFilterSource = pill.getAttribute("data-wsource");
    renderWardrobeSets();
  });
});

// Summary Details Toggle
document.getElementById("btn-toggle-summary-details")?.addEventListener("click", () => {
  const det = document.getElementById("wardrobe-summary-details");
  const btn = document.getElementById("btn-toggle-summary-details");
  if (!det) return;
  const isHidden = det.style.display === "none";
  det.style.display = isHidden ? "block" : "none";
  if (btn) btn.textContent = isHidden ? "Подробности ▲" : "Подробности ▼";
});

// Filters Collapsible Toggle
document.getElementById("btn-toggle-filters")?.addEventListener("click", () => {
  const cont = document.getElementById("wardrobe-filters-content");
  const btn = document.getElementById("btn-toggle-filters");
  if (!cont) return;
  const isHidden = cont.style.display === "none";
  cont.style.display = isHidden ? "block" : "none";
  if (btn) btn.textContent = isHidden ? "Развернуть" : "Свернуть";
});

// Fitting Room Controls
document.getElementById("btn-close-fitting")?.addEventListener("click", closeFittingRoom);
document.getElementById("modal-fitting-room")?.addEventListener("click", (e) => {
  if (e.target.id === "modal-fitting-room") closeFittingRoom();
});
document.getElementById("btn-reset-fitting")?.addEventListener("click", () => {
  openFittingRoom(null);
});
document.getElementById("btn-toggle-fitting-set")?.addEventListener("click", () => {
  if (!fittingRoomPreview) return;
  if (fittingRoomPreview.type === "item" && fittingRoomPreview.parentSet) {
    openFittingRoom({
      type: "set",
      set: fittingRoomPreview.parentSet,
      kind: fittingRoomPreview.kind,
      singleDropContext: fittingRoomPreview,
    });
  } else if (fittingRoomPreview.type === "set" && fittingRoomPreview.singleDropContext) {
    openFittingRoom(fittingRoomPreview.singleDropContext);
  }
});
document.getElementById("btn-apply-fitting")?.addEventListener("click", async (ev) => {
  if (!fittingRoomPreview) return;
  const applyBtn = ev.currentTarget;
  if (applyBtn && applyBtn.disabled) return;
  const prevText = applyBtn ? applyBtn.textContent : "";
  if (applyBtn) {
    applyBtn.disabled = true;
    applyBtn.textContent = "Применяем...";
  }
  try {
    let opSuccess = true;
    if (fittingRoomPreview.type === "item") {
      const itm = fittingRoomPreview.item;
      const kind = fittingRoomPreview.kind === "tattoos" ? "tattoo" : "clothing";
      if (itm.owned) {
        const res = await apiFetch("/actions/wardrobe/equip", {
          method: "POST",
          body: JSON.stringify({
            kind,
            action: "equip",
            id: itm.id,
            zone: itm.zone,
            imageUrl: itm.rawImageUrl || itm.imageUrl,
          }),
        });
        opSuccess = Boolean(res && res.ok !== false && res.success !== false);
        showToast(res?.message || (opSuccess ? "Предмет успешно надет!" : "Не удалось надеть предмет"), opSuccess ? "success" : "error");
      } else {
        const res = await apiFetch("/actions/wardrobe/buy", {
          method: "POST",
          body: JSON.stringify({ kind, id: itm.id }),
        });
        opSuccess = Boolean(res && res.ok !== false && res.success !== false);
        showToast(opSuccess ? "Предмет успешно куплен!" : (res?.message || "Ошибка покупки"), opSuccess ? "success" : "error");
      }
    } else if (fittingRoomPreview.type === "set") {
      const s = fittingRoomPreview.set;
      const isTattoos = fittingRoomPreview.kind === "tattoos";
      const kind = isTattoos ? "tattoo_set" : "clothing_set";
      const idKey = isTattoos ? "tattooId" : "clothingId";
      const zonesMap = {};
      (s.parts || []).filter(p => p.owned).forEach(p => {
        zonesMap[String(p.zone)] = {
          [idKey]: p.id,
          imageUrl: p.rawImageUrl || p.imageUrl,
        };
      });
      if (Object.keys(zonesMap).length === 0) {
        showToast("В сете нет собранных частей для надевания", "error");
        return;
      }
      const res = await apiFetch("/actions/wardrobe/equip", {
        method: "POST",
        body: JSON.stringify({ kind, setName: s.setName, zonesMap }),
      });
      opSuccess = Boolean(res && res.ok !== false && res.success !== false);
      showToast(
        res?.message || (opSuccess ? `Сет «${s.setName}» надет!` : `Не удалось надеть сет «${s.setName}»`),
        opSuccess ? "success" : "error"
      );
    } else if (fittingRoomPreview.type === "camera") {
      const cam = fittingRoomPreview.camera;
      if (cam.owned) {
        const res = await apiFetch("/actions/wardrobe/equip", {
          method: "POST",
          body: JSON.stringify({ kind: "camera", id: cam.id }),
        });
        opSuccess = Boolean(res && res.ok !== false && res.success !== false);
        showToast(res?.message || (opSuccess ? `Хата «${cam.name}» выбрана!` : "Не удалось выбрать хату"), opSuccess ? "success" : "error");
      } else {
        const res = await apiFetch("/actions/wardrobe/buy", {
          method: "POST",
          body: JSON.stringify({ kind: "camera", id: cam.id }),
        });
        opSuccess = Boolean(res && res.ok !== false && res.success !== false);
        showToast(opSuccess ? `Хата «${cam.name}» куплена!` : (res?.message || "Ошибка покупки хаты"), opSuccess ? "success" : "error");
      }
    }
    await loadWardrobe();
    loadProfile();
    if (opSuccess) {
      closeFittingRoom();
    } else {
      drawFittingRoomStage(fittingRoomRenderToken);
    }
  } catch (e) {
    showToast(`Ошибка: ${e.message}`, "error");
  } finally {
    if (applyBtn) {
      applyBtn.disabled = false;
      applyBtn.textContent = prevText;
    }
  }
});

// Open Baul button
document.getElementById("btn-open-baul")?.addEventListener("click", async () => {
  try {
    const res = await apiFetch("/actions/bauls/buy", {
      method: "POST",
      body: JSON.stringify({ baulId: 1 }),
    });
    if (res.success) {
      showToast("Баул успешно открыт!", "success");
      loadBauls();
      loadProfile();
    }
  } catch (e) {
    showToast(`Ошибка открытия баула: ${e.message}`, "error");
  }
});

// Refresh buttons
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

// ============================================================================
// 6. LIVESTATEHUB SSE CLIENT & LOCAL TIMERS
// ============================================================================

const liveSyncClient = (() => {
  let evtSource = null;
  let deltaTimer = null;
  let reconnectTimer = null;
  let retryDelayMs = 2000;
  let started = false;
  const pendingUpdates = new Map();

  function applyLiveSlice(slice, data, version) {
    if (!slice || data === undefined) return;
    if (version && Number(liveSlices.versions[slice] || 0) >= Number(version)) {
      return;
    }
    if (version) {
      liveSlices.versions[slice] = Number(version);
    }
    liveSlices.data[slice] = data;

    if (slice === "profile") renderProfileData(data);
    else if (slice === "state") applyStateData(data);
    else if (slice === "config" && data) {
      botConfig = data;
      updateConfigUI(botConfig);
    } else if (slice === "boss") renderBossData(data);
    else if (slice === "talents" && data) {
      const st = data.state || data;
      if (isValidTalentsState(st)) renderBossTalentsWidget(st);
    }
    else if (slice === "presets" && data && Array.isArray(data.presets)) {
      bossPresets = data.presets;
      renderBossPresets();
    } else if (slice === "prisons") renderPrisonsData(data);
    else if (slice === "friends") renderFriendsSummaryData(data);
    else if (slice === "friend_requests") renderFriendRequestsData(data);
    else if (slice === "friends_stats") renderFriendsAuditData(data);
    else if (slice === "monthly") renderMonthlyStateData(data);
    else if (slice === "outreach" && typeof applyOutreachStatusData === "function") {
      applyOutreachStatusData(data);
      if (typeof loadUnifiedRaidsPlayers === "function" && document.getElementById("unified-raids-players-list")) {
        loadUnifiedRaidsPlayers();
      }
    } else if (slice === "active_players") {
      if (data && data.obshak_coverage && typeof updateObshakCoverageUI === "function") {
        updateObshakCoverageUI(data.obshak_coverage);
      }
      if (typeof loadUnifiedRaidsPlayers === "function" && document.getElementById("unified-raids-players-list")) {
        loadUnifiedRaidsPlayers();
      }
    }
    else if (slice === "collections") renderCollectionsData(data);
    else if (slice === "bauls") renderBaulsData(data);
    else if (slice === "radar" && typeof renderActivePlayersRadarFromData === "function") {
      renderActivePlayersRadarFromData(data);
    } else if (slice === "zaruby" && typeof renderZarubyState === "function") {
      renderZarubyState({ success: true, state: data });
    } else if (slice === "menyala" && typeof renderMenyalaState === "function") {
      renderMenyalaState(data);
    } else if (slice === "game_resources" && typeof renderHomeGameResources === "function") {
      renderHomeGameResources(data);
    } else if (slice === "routine" && data) {
      if (data.monthly) renderMonthlyStateData(data.monthly);
      if (data.bauls) renderBaulsData(data.bauls);
    }
  }

  const domainRevisions = {};
  let domainRefetchTimers = {};
  let lastHiddenAt = 0;

  function scheduleDomainRefetch(domain, fn) {
    if (domainRefetchTimers[domain]) clearTimeout(domainRefetchTimers[domain]);
    domainRefetchTimers[domain] = setTimeout(() => {
      delete domainRefetchTimers[domain];
      try { fn(); } catch (e) { console.debug("domain refetch error:", e); }
    }, 300);
  }

  function applySocialUpdatedEvent(payload) {
    if (!payload || typeof payload !== "object") return;
    if (payload.revision !== undefined) {
      const prev = domainRevisions.social || 0;
      if (Number(payload.revision) < prev) return;
      domainRevisions.social = Number(payload.revision);
    }
    const existing = liveSlices.data.friend_requests || { success: true, requests: [], total: 0 };
    let nextReqs = Array.isArray(payload.incoming_requests) ? payload.incoming_requests : (existing.requests || []);
    const processed = new Set([
      ...(Array.isArray(payload.accepted_ids) ? payload.accepted_ids : []),
      ...(Array.isArray(payload.rejected_ids) ? payload.rejected_ids : []),
    ].map(x => String(x)));
    if (!Array.isArray(payload.incoming_requests) && processed.size > 0) {
      nextReqs = nextReqs.filter(r => !processed.has(getFriendRequestKey(r)));
    }
    const updatedPayload = { ...existing, requests: nextReqs, total: nextReqs.length };
    renderFriendRequestsData(updatedPayload);
    if ((payload.accepted_ids || []).length > 0 && typeof loadFriendsSummary === "function") {
      scheduleDomainRefetch("friends_summary", () => loadFriendsSummary(true));
    }
  }

  function applyDomainSyncEvent(payload) {
    if (!payload || typeof payload !== "object") return;
    const revs = payload.revisions || {};
    const domains = Array.isArray(payload.domains) ? payload.domains : Object.keys(revs);
    const activeDomains = [];
    for (const d of domains) {
      const r = Number(revs[d] || 0);
      if (r > 0 && r <= (domainRevisions[d] || 0)) continue;
      if (r > 0) domainRevisions[d] = r;
      activeDomains.push(d);
    }
    if (activeDomains.length === 0) return;

    const patch = payload.patch || {};
    if (patch.maintenance) {
      renderMaintenanceOverlay(patch.maintenance);
    }
    if (patch.talents && isValidTalentsState(patch.talents)) {
      renderBossTalentsWidget(patch.talents);
    }
    if (patch.config && typeof patch.config === "object") {
      botConfig = { ...(botConfig || {}), ...patch.config };
      updateConfigUI(botConfig);
    }
    if (patch.social) {
      applySocialUpdatedEvent({ ...patch.social, revision: revs.social });
    }
    if (activeDomains.includes("notifications") && typeof loadNotifications === "function") {
      const secNotif = document.getElementById("sec-notifications");
      if (secNotif && secNotif.classList.contains("active")) {
        scheduleDomainRefetch("notifications", () => loadNotifications(currentCatFilter));
      }
    }
    if ((activeDomains.includes("player") || activeDomains.includes("resources")) && typeof refreshState === "function") {
      scheduleDomainRefetch("player", () => refreshState());
    }
    if (activeDomains.includes("prisons") && typeof loadPrisons === "function") {
      const secPrisons = document.getElementById("sec-prisons");
      if (secPrisons && secPrisons.classList.contains("active")) {
        scheduleDomainRefetch("prisons", () => loadPrisons());
      }
    }
    if (activeDomains.includes("zaruby") && typeof loadZarubyState === "function") {
      const secZaruby = document.getElementById("sec-zaruby");
      if (secZaruby && secZaruby.classList.contains("active")) {
        scheduleDomainRefetch("zaruby", () => loadZarubyState());
      }
    }
    if (activeDomains.includes("menyala") && typeof loadMenyalaState === "function") {
      scheduleDomainRefetch("menyala", () => loadMenyalaState());
    }
    if (activeDomains.includes("boss") && !patch.boss && typeof loadBoss === "function") {
      scheduleDomainRefetch("boss", () => loadBoss());
    }
    if (activeDomains.includes("routine") && !patch.routine && typeof loadRoutine === "function") {
      scheduleDomainRefetch("routine", () => loadRoutine());
    }
  }

  function resyncActiveSection() {
    if (typeof refreshState === "function") refreshState();
    const activeSec = document.querySelector(".section-pane.active");
    const secId = activeSec ? activeSec.id : "";
    if (secId === "sec-notifications" && typeof loadNotifications === "function") {
      loadNotifications(currentCatFilter);
    } else if (secId === "sec-zaruby" && typeof loadZarubyState === "function") {
      loadZarubyState();
    } else if (secId === "sec-bosses" && typeof loadBoss === "function") {
      loadBoss();
    } else if (secId === "sec-prisons" && typeof loadPrisons === "function") {
      loadPrisons();
    } else if (secId === "sec-friends" && typeof loadFriendsSummary === "function") {
      loadFriendsSummary(true);
      if (typeof loadFriendRequests === "function") loadFriendRequests();
    }
    if (typeof loadMenyalaState === "function") {
      loadMenyalaState();
    }
  }

  function handleRealtimeEvent(eventType, payload) {
    if (payload && typeof payload === "object" && payload.server_now_ts) {
      syncServerClock(payload.server_now_ts);
    }
    if (eventType === "notification") {
      prependRealtimeNotification(payload);
    } else if (eventType === "slice_update") {
      if (payload) handleIncomingSlice(payload.slice, payload.data, payload.version);
    } else if (eventType === "social_updated") {
      if (typeof applySocialUpdatedEvent === "function") applySocialUpdatedEvent(payload);
    } else if (eventType === "domain_sync") {
      if (payload?.asset_version && typeof checkUiAssetVersion === "function") {
        checkUiAssetVersion(payload.asset_version);
      }
      applyDomainSyncEvent(payload);
    } else if (eventType === "snapshot" && payload) {
      const vers = payload.versions || {};
      const slices = payload.slices || {};
      Object.entries(slices).forEach(([slice, data]) => {
        handleIncomingSlice(slice, data, vers[slice]);
      });
    }
  }

  document.addEventListener("visibilitychange", () => {
    if (document.hidden) {
      lastHiddenAt = Date.now();
    } else if (lastHiddenAt > 0 && Date.now() - lastHiddenAt > 5000) {
      lastHiddenAt = 0;
      if (typeof pollDeltaFallback === "function") pollDeltaFallback();
      resyncActiveSection();
    }
  });

  function flushPending() {
    if (pendingUpdates.size === 0) return;
    const entries = Array.from(pendingUpdates.entries());
    pendingUpdates.clear();
    requestAnimationFrame(() => {
      entries.forEach(([slice, payload]) => applyLiveSlice(slice, payload.data, payload.version));
    });
  }

  function handleIncomingSlice(slice, data, version) {
    if (document.hidden) {
      pendingUpdates.set(slice, { data, version });
      return;
    }
    applyLiveSlice(slice, data, version);
  }

  async function pollDeltaFallback() {
    if (document.hidden) return;
    try {
      const vParam = encodeURIComponent(JSON.stringify(liveSlices.versions || {}));
      const res = await apiFetch(`/live/delta?versions=${vParam}`);
      if (!res || !res.success) return;
      const changed = res.changed || {};
      const vers = res.versions || {};
      Object.entries(changed).forEach(([slice, data]) => {
        handleIncomingSlice(slice, data, vers[slice]);
      });
    } catch (e) {
      console.debug("Delta fallback error:", e);
    }
  }

  function startDeltaFallback() {
    if (deltaTimer) return;
    deltaTimer = setInterval(pollDeltaFallback, 10000);
  }

  function stopDeltaFallback() {
    if (deltaTimer) {
      clearInterval(deltaTimer);
      deltaTimer = null;
    }
  }

  async function buildStreamUrl() {
    try {
      const resp = await fetch(`${API_BASE}/live/ticket`, {
        method: "POST",
        headers: getAuthHeaders(),
      });
      if (resp.ok) {
        const data = await resp.json();
        if (data && data.ticket) {
          return `${API_BASE}/live/stream?ticket=${encodeURIComponent(data.ticket)}`;
        }
      }
    } catch (e) {
      console.debug("SSE ticket request failed:", e);
    }
    return null;
  }

  async function connect() {
    if (evtSource) {
      try { evtSource.close(); } catch (e) { }
      evtSource = null;
    }
    if (reconnectTimer) {
      clearTimeout(reconnectTimer);
      reconnectTimer = null;
    }

    try {
      const streamUrl = await buildStreamUrl();
      if (!streamUrl) {
        startDeltaFallback();
        return;
      }
      evtSource = new EventSource(streamUrl);

      evtSource.addEventListener("snapshot", e => {
        const wasReconnect = retryDelayMs > 2000;
        retryDelayMs = 2000;
        stopDeltaFallback();
        try {
          handleRealtimeEvent("snapshot", JSON.parse(e.data));
          if (wasReconnect) resyncActiveSection();
        } catch (err) {
          console.debug("SSE snapshot parse error:", err);
        }
      });

      evtSource.addEventListener("slice_update", e => {
        try {
          handleRealtimeEvent("slice_update", JSON.parse(e.data));
        } catch (err) {
          console.debug("SSE slice_update parse error:", err);
        }
      });

      evtSource.addEventListener("notification", e => {
        try {
          handleRealtimeEvent("notification", JSON.parse(e.data));
        } catch (err) {
          console.debug("SSE notification parse error:", err);
        }
      });

      evtSource.addEventListener("social_updated", e => {
        try {
          handleRealtimeEvent("social_updated", JSON.parse(e.data));
        } catch (err) {
          console.debug("SSE social_updated parse error:", err);
        }
      });

      evtSource.addEventListener("domain_sync", e => {
        try {
          handleRealtimeEvent("domain_sync", JSON.parse(e.data));
        } catch (err) {
          console.debug("SSE domain_sync parse error:", err);
        }
      });

      evtSource.onerror = () => {
        try { evtSource.close(); } catch (e) { }
        evtSource = null;
        startDeltaFallback();
        if (!document.hidden && !reconnectTimer) {
          reconnectTimer = setTimeout(() => {
            reconnectTimer = null;
            connect();
          }, retryDelayMs);
          retryDelayMs = Math.min(30000, Math.round(retryDelayMs * 1.7));
        }
      };
    } catch (err) {
      console.warn("EventSource init failed, falling back to delta polling:", err);
      startDeltaFallback();
    }
  }

  return {
    start() {
      if (started) return;
      started = true;
      connect();
    },
    handleRealtimeEvent,
    onVisibilityChange() {
      if (!document.hidden) {
        flushPending();
        if (!evtSource || evtSource.readyState === 2) {
          retryDelayMs = 2000;
          connect();
        }
        pollDeltaFallback();
      }
    },
    applyLiveSlice,
  };
})();

function tickAllTimers() {
  updateMeleeTimers();
  updateBusinessCountdown();
  updateEnergyTimer();
  updateToiletPaperTimer();
  if (typeof updateFartovyCountdownDom === "function") updateFartovyCountdownDom();
  if (typeof _updateZarubyTimerTick === "function") _updateZarubyTimerTick();
  if (typeof _updateMenyalaTimerDom === "function") _updateMenyalaTimerDom();
}

// 1-second unified local countdown & energy interpolation tick (0 network calls, leak-free)
if (typeof window !== "undefined" && !window.__prisonUnifiedTimerId) {
  window.__prisonUnifiedTimerId = setInterval(() => {
    if (document.hidden) return;
    tickAllTimers();
  }, 1000);
}

// 15-second sequential ping measurement (non-overlapping)
scheduleNextPing();

// Пауза / возобновление при сворачивании и возврате на вкладку браузера
document.addEventListener("visibilitychange", () => {
  if (!document.hidden) {
    measurePing();
    liveSyncClient.onVisibilityChange();
  }
});

// ============================================================================
// ACCORDIONS (Сворачивание длинных блоков: Таланты, Нычки, Усиления)
// ============================================================================
function initAccordions() {
  const cards = ["talents-card", "collections-card", "boss-buffs-card"];
  cards.forEach(cardId => {
    const card = document.getElementById(cardId);
    if (!card) return;
    const saved = localStorage.getItem("prison_accordion_" + cardId);
    // Collapsed by default: only expand if user explicitly chose "expanded" or "open"
    if (saved === "expanded" || saved === "open") {
      card.classList.remove("collapsed");
    } else {
      card.classList.add("collapsed");
    }
    const btn = card.querySelector(".accordion-toggle-btn");
    btn?.addEventListener("click", () => {
      card.classList.toggle("collapsed");
      const isNowCollapsed = card.classList.contains("collapsed");
      localStorage.setItem("prison_accordion_" + cardId, isNowCollapsed ? "collapsed" : "expanded");
      if (!isNowCollapsed && cardId === "collections-card") {
        const listEl = document.getElementById("collections-list");
        if (listEl && listEl.children.length === 0) {
          if (liveSlices.data.collections) renderCollectionsData(liveSlices.data.collections);
          else loadCollections();
        }
      }
    });
  });
}

// Init on load
window.addEventListener("DOMContentLoaded", async () => {
  // Preload token into input
  const storedToken = localStorage.getItem("prison_admin_token");
  if (storedToken && document.getElementById("input-admin-token")) {
    document.getElementById("input-admin-token").value = storedToken;
  }

  initAccordions();
  initBossPresetsUI();

  // Instant restoration of active section UI
  let savedSec = (window.location.hash || "").replace(/^#/, "").trim();
  if (savedSec === "home") savedSec = "main";
  if (!savedSec || !sectionTitles[savedSec]) {
    try {
      savedSec = localStorage.getItem("prison_active_section") || "main";
      if (savedSec === "home") savedSec = "main";
    } catch (e) {
      savedSec = "main";
    }
  }
  if (!sectionTitles[savedSec]) savedSec = "main";

  // Switch to restored section immediately so drawer and HUD title are updated at 0 ms
  switchSection(savedSec);

  // Start real-time LiveStateHub SSE sync
  liveSyncClient.start();

  // Quick health check
  measurePing();
  await refreshState();
  await loadProfile();
  loadKatalaStatus();
  if (typeof loadMenyalaState === "function") loadMenyalaState();
  if (typeof loadPokerState === "function") loadPokerState();
  if (typeof loadFartovyState === "function") loadFartovyState();
  if (typeof loadWheelState === "function") loadWheelState();
  if (typeof loadZarubyState === "function") loadZarubyState();

  // Prioritize loading active section data first
  if (savedSec === "wardrobe") {
    await loadWardrobe();
  } else if (savedSec === "bosses") {
    await Promise.all([loadBoss(), loadBossBuffs()]);
  } else if (savedSec === "prisons") {
    await loadPrisons();
  } else if (savedSec === "routine") {
    await Promise.all([loadRoutine(), loadBauls()]);
  } else if (savedSec === "poker" && typeof loadPokerState === "function") {
    await loadPokerState();
  } else if (savedSec === "fartovy" && typeof loadFartovyState === "function") {
    await loadFartovyState();
  } else if (savedSec === "wheel" && typeof loadWheelState === "function") {
    await loadWheelState();
  } else if (savedSec === "zaruby" && typeof loadZarubyState === "function") {
    await loadZarubyState();
  } else if (savedSec === "friends") {
    await Promise.all([loadFriendsSummary(), loadFriendRequests(), loadFriendsAudit()]);
  } else if (savedSec === "raids") {
    await loadRaidsSection();
  }

  // Ленивая фоновая подгрузка общих справочников без перегрузки сети
  setTimeout(() => {
    loadCatalogs();
  }, 2000);
});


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
  return Array.isArray(targets) ? targets.filter(t => t && t.enabled !== false) : [];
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
    parts.push(
      `<button type="button" class="boss-strategy-chip${isMoved ? " strategy-chip--moved" : ""}" data-boss-id="${t.bossId}" title="Перейти к боссу ${bName}">` +
      `<span class="boss-strategy-num">#${idx + 1}</span>` +
      `<span class="boss-strategy-name">${bName}</span>` +
      `<span class="boss-strategy-mode mode-${escapeHtml(modeKey)}">[${mLabel}]</span>` +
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
            updateBossQueueUI(bossTargetsWorkingCopy);
            setBossQueueSyncStatus("saved", "Сохранено ");
          }
        }
      } catch (err) {
        if (seq === bossQueueRequestSeq) {
          bossQueuePendingSave = false;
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

  try {
    const data = await apiFetch("/bosses/catalog");
    if (data.success) {
      bossCatalog = data.bosses || [];
      bossPlayerStats = data.playerStats || {};
      bossCatalogMap = new Map(bossCatalog.map(b => [String(b.id), b.name]));
      updateBossQueueUI(bossTargetsWorkingCopy);
    }
  } catch (err) {
    console.warn("Error fetching boss catalog:", err);
  }

  renderBossMenuList();
}

function closeBossMenu() {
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
  if (currentBossCategoryFilter !== "all") {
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
    const currentHp = modeData.hp || b.baseHp || b.hp || 500;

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
              <span>HP: <b class="boss-hp-val" style="color: #f87171;">${formatNum(currentHp)}</b></span>
              <span style="margin: 0 4px;">•</span>
              <span>Ключи: <b style="color: ${heldKeys >= keyReq || keyReq === 0 ? '#34d399' : '#fbbf24'};">${keyReq > 0 ? (heldKeys + '/' + keyReq + (keyBoss ? ' (от ' + keyBoss + ')' : '')) : 'Без ключей'}</b></span>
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
      renderBossMenuList();
      scheduleBossQueueSave({ immediate: true });
    });

    item.querySelectorAll(".boss-mode-pill").forEach(pBtn => {
      pBtn.addEventListener("click", () => {
        if (pBtn.classList.contains("disabled")) return;
        const newMode = pBtn.getAttribute("data-mode");
        item.querySelectorAll(".boss-mode-pill").forEach(m => m.classList.remove("active"));
        pBtn.classList.add("active");

        const newModeHp = (b.modes && b.modes[newMode] && b.modes[newMode].hp) || b.hp || 500;
        const hpEl = item.querySelector(".boss-hp-val");
        if (hpEl) hpEl.textContent = formatNum(newModeHp);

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
let singleBossSearchQuery = "";
let singleBossCategoryFilter = "all";

async function openSingleBossAttackModal() {
  const modal = document.getElementById("modal-single-boss-attack");
  if (!modal) return;
  modal.style.display = "flex";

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
    const currentHp = modeData.hp || b.baseHp || b.hp || 500;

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
          <div style="font-size: 13px; font-weight: 700; color: #f87171;"class="boss-hp-display"> ${formatNum(currentHp)}</div>
          <div style="font-size: 10px; color: var(--muted-foreground);" class="boss-keys-info">
            ${keyReq > 0 ? `Ключи: <b style="color: ${heldKeys >= keyReq ? '#34d399' : '#f87171'};">${heldKeys}/${keyReq}</b>` : '<span style="color: #34d399;">Без ключей</span>'}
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

document.getElementById("btn-execute-single-boss-attack")?.addEventListener("click", async () => {
  if (!selectedSingleBossId) return;
  try {
    const res = await apiFetch("/actions/boss/start", {
      method: "POST",
      body: JSON.stringify({ bossId: selectedSingleBossId, mode: selectedSingleBossMode }),
    });
    if (res.success) {
      showToast("Бой с боссом успешно запущен!", "success");
      closeSingleBossAttackModal();
      loadBoss(true);
      refreshState();
    }
  } catch (err) {
    showToast(`Ошибка запуска боя: ${err.message}`, "error");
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
  if (!confirm("Вы уверены, что хотите удалить этот пресет?")) return;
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


// ============================================================================
// SECTION: РЕЙДЫ И НОВОСТИ & РАДАР ДАМАГЕРОВ
// ============================================================================

let currentRaidsTab = "raids";
let radarPlayers = [];
let batchInProgress = false;
let stopBatchRequested = false;
let raidsInitialized = false;
let raidsSafetyStatus = null;
let configuredTgChannels = ["pro_prison", "pro_prison_chat"];
let guildScanCooldownTimer = null;
let tgScanCooldownTimer = null;

function initRaidsSection() {
  if (raidsInitialized) return;
  raidsInitialized = true;

  // Segment Tab switching
  document.querySelectorAll(".raids-segment-tab").forEach(btn => {
    btn.addEventListener("click", () => {
      const tab = btn.getAttribute("data-raids-tab");
      if (tab) switchRaidsTab(tab);
    });
  });

  // Action buttons
  document.getElementById("btn-refresh-raids")?.addEventListener("click", () => {
    loadRaids();
  });

  document.getElementById("btn-refresh-news")?.addEventListener("click", () => {
    loadNews();
  });

  document.getElementById("btn-refresh-radar")?.addEventListener("click", () => {
    loadActivePlayersRadar();
  });

  // Guild Scanner Button
  document.getElementById("btn-scan-guilds")?.addEventListener("click", async () => {
    const btn = document.getElementById("btn-scan-guilds");
    if (!btn || btn.disabled) return;
    btn.disabled = true;
    const oldText = btn.innerHTML;
    btn.innerHTML = '<div class="spinner-sm" style="display:inline-block; vertical-align:middle; margin-right:4px;"></div> Сканирование...';
    try {
      const tier = document.getElementById("radar-filter-tier")?.value || "accessible";
      const minAuth = Number(document.getElementById("radar-filter-min-auth")?.value || 0);
      const maxAuth = Number(document.getElementById("radar-filter-max-auth")?.value || 0);
      const res = await apiFetch("/raids/scan-guilds", {
        method: "POST",
        body: JSON.stringify({ tier, minAuthority: minAuth, maxAuthority: maxAuth }),
      });
      if (res.status === "cooldown") {
        showToast(res.message, "warning");
        if (res.cooldownSeconds) startGuildCooldownCountdown(res.cooldownSeconds);
      } else if (res.success) {
        showToast(res.message || "Сканирование бригад завершено!", "success");
        startGuildCooldownCountdown(300);
        await loadActivePlayersRadar();
      } else {
        showToast(res.message || "Ошибка сканирования", "error");
      }
    } catch (err) {
      showToast(`Ошибка: ${err.message}`, "error");
    } finally {
      if (!guildScanCooldownTimer) btn.disabled = false;
      btn.innerHTML = oldText;
      const badge = document.getElementById("badge-guild-cooldown");
      if (guildScanCooldownTimer && badge) badge.style.display = "inline";
    }
  });

  // TG Channels Scanner
  document.getElementById("btn-scan-channels")?.addEventListener("click", async () => {
    const btn = document.getElementById("btn-scan-channels");
    if (!btn || btn.disabled) return;
    btn.disabled = true;
    const oldText = btn.innerHTML;
    btn.innerHTML = '<div class="spinner-sm" style="display:inline-block; vertical-align:middle; margin-right:4px;"></div> Проверка...';
    try {
      const res = await apiFetch("/raids/scan-channels", {
        method: "POST",
        body: JSON.stringify({ channels: configuredTgChannels }),
      });
      if (res.status === "cooldown") {
        showToast(res.message, "warning");
        if (res.cooldownSeconds) startTgCooldownCountdown(res.cooldownSeconds);
      } else if (res.status === "flood_wait") {
        showToast(res.message, "warning");
        if (res.floodWaitSeconds) startTgCooldownCountdown(res.floodWaitSeconds);
      } else if (res.status === "tg_not_configured") {
        showToast(res.message, "warning");
      } else if (res.success) {
        showToast(res.message || `Найдено постов: ${res.foundPosts}`, "success");
        startTgCooldownCountdown(900);
        await loadRaids();
      } else {
        showToast(res.message || "Ошибка проверки каналов", "error");
      }
    } catch (err) {
      showToast(`Ошибка: ${err.message}`, "error");
    } finally {
      if (!tgScanCooldownTimer) btn.disabled = false;
      btn.innerHTML = oldText;
      const badge = document.getElementById("badge-tg-cooldown");
      if (tgScanCooldownTimer && badge) badge.style.display = "inline";
    }
  });

  // Add TG Channel Button
  document.getElementById("btn-add-tg-channel")?.addEventListener("click", async () => {
    const input = document.getElementById("input-new-tg-channel");
    if (!input) return;
    let val = (input.value || "").trim();
    val = val.replace(/^https?:\/\/t\.me\//i, "").replace(/^@/, "").split("/")[0].split("?")[0].trim();
    if (!val) {
      showToast("Укажите юзернейм канала", "warning");
      return;
    }
    if (configuredTgChannels.includes(val)) {
      showToast("Канал уже в списке", "info");
      return;
    }
    if (configuredTgChannels.length >= 10) {
      showToast("Максимум 10 каналов", "warning");
      return;
    }
    configuredTgChannels.push(val);
    input.value = "";
    renderTgChannelsChips();
    await saveTgChannelsConfig();
  });

  // Accordion for safe outreach
  document.getElementById("btn-toggle-outreach-accordion")?.addEventListener("click", () => {
    const body = document.getElementById("radar-outreach-accordion-body");
    const arrow = document.getElementById("icon-outreach-accordion-arrow");
    if (!body) return;
    const isHidden = body.style.display === "none" || !body.style.display;
    body.style.display = isHidden ? "block" : "none";
    if (arrow) arrow.textContent = isHidden ? "▲" : "▼";
  });

  document.getElementById("btn-save-outreach-cfg")?.addEventListener("click", async () => {
    await saveOutreachConfig();
  });

  // Radar Filter changes
  document.getElementById("radar-filter-source")?.addEventListener("change", () => {
    loadActivePlayersRadar();
  });

  document.getElementById("radar-filter-tier")?.addEventListener("change", async (e) => {
    const tier = e.target.value || "accessible";
    const minEl = document.getElementById("radar-filter-min-auth");
    const maxEl = document.getElementById("radar-filter-max-auth");
    const presets = {
      accessible: [0, 2000000],
      mid: [200000, 15000000],
      top: [15000000, 0],
    };
    if (presets[tier]) {
      if (minEl) minEl.value = presets[tier][0] > 0 ? String(presets[tier][0]) : "";
      if (maxEl) maxEl.value = presets[tier][1] > 0 ? String(presets[tier][1]) : "";
    }
    try {
      await apiFetch("/config", {
        method: "PATCH",
        body: JSON.stringify({
          friends_parser_tier: tier,
          friends_parser_min_authority: Number(minEl?.value || 0),
          friends_parser_max_authority: Number(maxEl?.value || 0),
        }),
      });
    } catch (err) { }
    loadActivePlayersRadar();
  });

  const onAuthFilterChange = async () => {
    const tierEl = document.getElementById("radar-filter-tier");
    if (tierEl) tierEl.value = "custom";
    const minA = Number(document.getElementById("radar-filter-min-auth")?.value || 0);
    const maxA = Number(document.getElementById("radar-filter-max-auth")?.value || 0);
    try {
      await apiFetch("/config", {
        method: "PATCH",
        body: JSON.stringify({
          friends_parser_tier: "custom",
          friends_parser_min_authority: minA,
          friends_parser_max_authority: maxA,
        }),
      });
    } catch (err) { }
    loadActivePlayersRadar();
  };
  document.getElementById("radar-filter-min-auth")?.addEventListener("change", onAuthFilterChange);
  document.getElementById("radar-filter-max-auth")?.addEventListener("change", onAuthFilterChange);

  document.getElementById("radar-filter-min-dmg")?.addEventListener("change", () => {
    loadActivePlayersRadar();
  });

  document.getElementById("radar-filter-max-dmg")?.addEventListener("change", () => {
    loadActivePlayersRadar();
  });

  document.getElementById("radar-filter-limit")?.addEventListener("change", () => {
    loadActivePlayersRadar();
  });

  document.getElementById("radar-filter-exclude-friends")?.addEventListener("change", () => {
    loadActivePlayersRadar();
  });

  // Batch actions
  document.getElementById("btn-radar-add-batch")?.addEventListener("click", () => {
    startRadarBatchAdd();
  });

  document.getElementById("btn-radar-stop-batch")?.addEventListener("click", () => {
    stopBatchRequested = true;
    showToast("Остановка отправки заявок...", "info");
  });

  // Parse raid text
  document.getElementById("btn-parse-raid-text")?.addEventListener("click", () => {
    parseRaidText();
  });
}

function switchRaidsTab(tabName, opts = {}) {
  initRaidsSection();
  currentRaidsTab = tabName;

  // Update tabs
  document.querySelectorAll(".raids-segment-tab").forEach(btn => {
    if (btn.getAttribute("data-raids-tab") === tabName) {
      btn.classList.add("active");
    } else {
      btn.classList.remove("active");
    }
  });

  // Update subviews
  document.querySelectorAll(".raids-subview").forEach(view => {
    view.classList.remove("active");
    view.style.display = "none";
  });

  const activeView = document.getElementById(`raids-view-${tabName}`);
  if (activeView) {
    activeView.classList.add("active");
    activeView.style.display = "block";
  }

  // Load data for active tab (strictly 2 tabs: raids & news)
  if (tabName === "news") {
    loadNews();
  } else {
    loadRaids();
    if (typeof loadUnifiedRaidsPlayers === "function") loadUnifiedRaidsPlayers();
  }
}

async function loadRaidsSection(opts = {}) {
  initRaidsSection();
  await loadSafetyStatus();
  switchRaidsTab(currentRaidsTab || "raids", opts);
}

// --- Safety Bar & Status ---
async function loadSafetyStatus() {
  try {
    const res = await apiFetch("/raids/safety-status");
    if (res && res.safety) {
      raidsSafetyStatus = res.safety;
      renderSafetyBar(res.safety);
    }
  } catch (err) {
    console.warn("Failed to load raids safety status:", err);
  }
}

function renderSafetyBar(safety) {
  if (!safety || typeof safety !== "object") return;
  // Update Guild Cooldown
  if (safety.guildScanCooldownSec && safety.guildScanCooldownSec > 0) {
    startGuildCooldownCountdown(safety.guildScanCooldownSec);
  }

  // Update TG Cooldown
  if (safety.tgScanCooldownSec && safety.tgScanCooldownSec > 0) {
    startTgCooldownCountdown(safety.tgScanCooldownSec);
  }
}

function startGuildCooldownCountdown(seconds) {
  if (guildScanCooldownTimer) clearInterval(guildScanCooldownTimer);
  let rem = seconds;
  const btn = document.getElementById("btn-scan-guilds");
  const badge = document.getElementById("badge-guild-cooldown");

  if (btn) btn.disabled = true;
  if (badge) {
    badge.style.display = "inline";
    badge.textContent = `(${rem}c)`;
  }

  guildScanCooldownTimer = setInterval(() => {
    rem--;
    if (rem <= 0) {
      clearInterval(guildScanCooldownTimer);
      guildScanCooldownTimer = null;
      if (btn) btn.disabled = false;
      if (badge) {
        badge.style.display = "none";
        badge.textContent = "";
      }
    } else if (badge) {
      badge.textContent = `(${rem}c)`;
    }
  }, 1000);
}

function startTgCooldownCountdown(seconds) {
  if (tgScanCooldownTimer) clearInterval(tgScanCooldownTimer);
  let rem = seconds;
  const btn = document.getElementById("btn-scan-channels");
  const badge = document.getElementById("badge-tg-cooldown");

  if (btn) btn.disabled = true;
  if (badge) {
    badge.style.display = "inline";
    badge.textContent = `(${rem}c)`;
  }

  tgScanCooldownTimer = setInterval(() => {
    rem--;
    if (rem <= 0) {
      clearInterval(tgScanCooldownTimer);
      tgScanCooldownTimer = null;
      if (btn) btn.disabled = false;
      if (badge) {
        badge.style.display = "none";
        badge.textContent = "";
      }
    } else if (badge) {
      badge.textContent = `(${rem}c)`;
    }
  }, 1000);
}

// --- TG Channels Manager ---
function renderTgChannelsChips() {
  const container = document.getElementById("tg-channels-chips");
  const countBadge = document.getElementById("badge-tg-count");
  if (!container) return;

  if (countBadge) countBadge.textContent = configuredTgChannels.length;

  if (configuredTgChannels.length === 0) {
    container.innerHTML = '<span style="font-size: 11px; color: var(--muted-foreground);">Каналы не настроены. Добавьте публичный канал.</span>';
    return;
  }

  container.innerHTML = "";
  configuredTgChannels.forEach((ch, idx) => {
    const chip = document.createElement("div");
    chip.className = "tg-channel-chip";
    chip.innerHTML = `
      <span>@${ch}</span>
      <span class="btn-remove-chip" data-idx="${idx}" title="Удалить">×</span>
    `;
    chip.querySelector(".btn-remove-chip")?.addEventListener("click", async (e) => {
      e.stopPropagation();
      configuredTgChannels.splice(idx, 1);
      renderTgChannelsChips();
      await saveTgChannelsConfig();
    });
    container.appendChild(chip);
  });
}

async function saveTgChannelsConfig() {
  try {
    await apiFetch("/config", {
      method: "PATCH",
      body: JSON.stringify({ raid_tg_channels: configuredTgChannels }),
    });
    showToast("Список Telegram-каналов обновлен", "info");
  } catch (err) {
    showToast(`Ошибка сохранения каналов: ${err.message}`, "error");
  }
}

// --- Outreach Accordion Config ---
async function loadOutreachConfig() {
  try {
    const cfg = window.currentBotConfig || (await apiFetch("/config")).config;
    if (cfg) {
      if (Array.isArray(cfg.raid_tg_channels) && cfg.raid_tg_channels.length > 0) {
        configuredTgChannels = [...cfg.raid_tg_channels];
        renderTgChannelsChips();
      }
      const autoEn = document.getElementById("cfg-auto-friend-outreach");
      const limitIn = document.getElementById("cfg-friend-outreach-daily-limit");
      const minDmgIn = document.getElementById("cfg-friend-outreach-min-damage");
      const maxDmgIn = document.getElementById("cfg-friend-outreach-max-damage");
      const onlyActIn = document.getElementById("cfg-friend-outreach-only-active");
      const badgeStatus = document.getElementById("badge-outreach-status");

      if (autoEn) autoEn.checked = Boolean(cfg.auto_friend_outreach);
      if (limitIn) limitIn.value = cfg.friend_outreach_daily_limit || 50;
      if (minDmgIn) minDmgIn.value = cfg.friend_outreach_min_damage || 0;
      if (maxDmgIn) maxDmgIn.value = cfg.friend_outreach_max_damage || 0;
      if (onlyActIn) onlyActIn.checked = cfg.friend_outreach_only_active !== undefined ? Boolean(cfg.friend_outreach_only_active) : true;

      if (badgeStatus) {
        if (cfg.auto_friend_outreach) {
          badgeStatus.textContent = "Вкл";
          badgeStatus.style.background = "rgba(52, 211, 153, 0.2)";
          badgeStatus.style.color = "#34d399";
        } else {
          badgeStatus.textContent = "Выкл";
          badgeStatus.style.background = "rgba(255, 255, 255, 0.1)";
          badgeStatus.style.color = "var(--muted-foreground)";
        }
      }
    }
  } catch (err) {
    console.warn("Failed to load outreach config:", err);
  }
}

async function saveOutreachConfig() {
  const autoEn = Boolean(document.getElementById("cfg-auto-friend-outreach")?.checked);
  const limitVal = parseInt(document.getElementById("cfg-friend-outreach-daily-limit")?.value || "50", 10);
  const minDmg = parseInt(document.getElementById("cfg-friend-outreach-min-damage")?.value || "0", 10);
  const maxDmg = parseInt(document.getElementById("cfg-friend-outreach-max-damage")?.value || "0", 10);
  const onlyAct = Boolean(document.getElementById("cfg-friend-outreach-only-active")?.checked);

  if (isNaN(limitVal) || limitVal < 1 || limitVal > 500) {
    showToast("Суточный лимит должен быть от 1 до 500 заявок", "warning");
    return;
  }

  try {
    const res = await apiFetch("/config", {
      method: "PATCH",
      body: JSON.stringify({
        auto_friend_outreach: autoEn,
        friend_outreach_daily_limit: limitVal,
        friend_outreach_min_damage: minDmg,
        friend_outreach_max_damage: maxDmg,
        friend_outreach_only_active: onlyAct,
      }),
    });
    if (res.success) {
      if (window.currentBotConfig) {
        window.currentBotConfig.friend_outreach_daily_limit = limitVal;
        window.currentBotConfig.auto_friend_outreach = autoEn;
        window.currentBotConfig.friend_outreach_min_damage = minDmg;
        window.currentBotConfig.friend_outreach_max_damage = maxDmg;
        window.currentBotConfig.friend_outreach_only_active = onlyAct;
      }
      if (raidsSafetyStatus) {
        const sent = raidsSafetyStatus.sentLast24h || 0;
        raidsSafetyStatus.dailyLimit = limitVal;
        raidsSafetyStatus.remaining24h = Math.max(0, limitVal - sent);
        renderSafetyBar(raidsSafetyStatus);
      }
      showToast("Настройки авто-набора сохранены!", "success");
      const badgeStatus = document.getElementById("badge-outreach-status");
      if (badgeStatus) {
        if (autoEn) {
          badgeStatus.textContent = "Вкл";
          badgeStatus.style.background = "rgba(52, 211, 153, 0.2)";
          badgeStatus.style.color = "#34d399";
        } else {
          badgeStatus.textContent = "Выкл";
          badgeStatus.style.background = "rgba(255, 255, 255, 0.1)";
          badgeStatus.style.color = "var(--muted-foreground)";
        }
      }
      await loadSafetyStatus();
    }
  } catch (err) {
    showToast(`Ошибка сохранения: ${err.message}`, "error");
  }
}

let _lastRaidsHash = "";
let _raidsFetchSeq = 0;

// --- Subview 1: Рейды ---
async function loadRaids() {
  const container = document.getElementById("raids-list-container");
  if (!container) return;

  const seq = ++_raidsFetchSeq;
  renderTgChannelsChips();

  const hasCards = Boolean(container.querySelector(".raid-card"));
  if (!hasCards && container.children.length === 0) {
    container.innerHTML = '<div style="color: var(--muted-foreground); text-align: center; padding: 24px; font-size: 12px;"><div class="spinner-sm" style="margin: 0 auto 8px auto;"></div>Загрузка рейдов...</div>';
  }

  try {
    const res = await apiFetch("/raids");
    if (seq !== _raidsFetchSeq) return;
    const raids = res.raids || [];
    const tgRaids = res.telegramRaids || [];

    const allRaidsToRender = [];
    tgRaids.forEach(tgr => {
      allRaidsToRender.push({
        id: `tg_${tgr.id}`,
        brigadeName: tgr.title || `Рейд из @${tgr.channelUsername}`,
        bossName: "Telegram Raid",
        isTelegram: true,
        channelUsername: tgr.channelUsername,
        postDate: tgr.postDate,
        rawPreview: tgr.rawPreview,
        participants: tgr.participants || [],
      });
    });

    raids.forEach(r => allRaidsToRender.push(r));

    if (allRaidsToRender.length === 0) {
      container.innerHTML = `
        <div style="text-align: center; padding: 20px 16px; color: var(--muted-foreground);">
          <div style="font-size: 28px; margin-bottom: 6px;"></div>
          <div style="font-weight: 700; color: #fff; font-size: 13px; margin-bottom: 4px;">Нет свежих рейдов из TG-каналов</div>
          <div style="font-size: 11px; max-width: 420px; margin: 0 auto; line-height: 1.4;">
            Нажмите «Проверить каналы» выше для сканирования Telegram-каналов или используйте блок «Активные игроки (единый поиск)» ниже.
          </div>
        </div>
      `;
      return;
    }

    renderRaidsList(allRaidsToRender, container);
  } catch (err) {
    container.innerHTML = `<div style="color: var(--destructive); text-align: center; padding: 20px; font-size: 12px;">Ошибка загрузки рейдов: ${err.message}</div>`;
  }
}

function renderRaidsList(raids, container) {
  const raidsHash = JSON.stringify(raids.map(r => [r.id, r.status, (r.participants || []).map(p => [p.userId, p.friendStatus])]));
  if (raidsHash === _lastRaidsHash && container.querySelectorAll(".raid-card").length === raids.length) {
    return;
  }
  _lastRaidsHash = raidsHash;

  const frag = document.createDocumentFragment();
  raids.forEach(r => {
    const card = document.createElement("div");
    card.className = "raid-card";

    const participants = r.participants || [];
    const minDmgStr = r.minDamage ? formatNum(r.minDamage) : "любой";

    let partHtml = "";
    participants.forEach(p => {
      let actionBtn = "";
      if (p.friendStatus === "friend") {
        actionBtn = '<button class="btn btn-sm btn-friend-added"disabled> В друзьях</button>';
      } else if (p.friendStatus === "sent") {
        actionBtn = '<button class="btn btn-sm btn-friend-sent"disabled> Заявка</button>';
      } else {
        actionBtn = `<button class="btn btn-primary btn-sm btn-add-friend" data-user-id="${p.userId}" data-nickname="${p.nickname || ''}">+ В друзья</button>`;
      }

      const dmgDisplay = p.damage ? formatNum(p.damage) : (p.claimedDamage ? formatNum(p.claimedDamage) : '');

      partHtml += `
        <div class="raid-participant-item">
          <div style="display: flex; align-items: center; gap: 8px; min-width: 0; flex: 1;">
            <div style="font-size: 12px; font-weight: 600; color: #fff;">${p.nickname || 'Игрок'}</div>
            <div style="font-size: 10px; color: var(--muted-foreground); font-family: monospace;">${p.userId}</div>
            <div style="font-size: 11px; color: #fbbf24; font-weight: 700;">${dmgDisplay ? ' ' + dmgDisplay : ''}</div>
          </div>
          <div>${actionBtn}</div>
        </div>
      `;
    });

    const isTg = r.isTelegram;
    const badgeHtml = isTg
      ? `<span class="badge" style="background: rgba(99, 102, 241, 0.2); color: #818cf8;">${typeof renderUiIcon === 'function' ? renderUiIcon('radar', 14) : ''} TG @${r.channelUsername || ''}</span>`
      : `<span class="badge" style="background: rgba(52, 211, 153, 0.2); color: #34d399;">${r.status || 'Активен'}</span>`;

    card.innerHTML = `
      <div class="raid-card-header">
        <div>
          <div class="raid-brigade-name">${r.brigadeName || "Бригадный рейд"}</div>
          <div class="raid-meta-row">
            <span>Босс: <strong style="color: #fff;">${r.bossName || r.bossId || 'Рейд'}</strong></span>
            <span>Мин. урон: <strong style="color: #fbbf24;">${minDmgStr}</strong></span>
            <span>Участников: <strong style="color: #fff;">${participants.length}</strong></span>
          </div>
        </div>
        <div>${badgeHtml}</div>
      </div>
      <div class="raid-participants-list">
        ${partHtml}
      </div>
    `;

    bindFriendshipButtons(card);
    frag.appendChild(card);
  });
  container.replaceChildren(frag);
}

let _lastNewsHash = "";
let _newsFetchSeq = 0;
let _newsRenderedIds = new Set();
let _newsRenderedHashes = new Set();

function computeNewsPostSignature(p) {
  const txt = String(p?.text || "").replace(/\s+/g, " ").trim().toLowerCase();
  const mediaKey = Array.isArray(p?.media) ? p.media.map(m => m?.id || m?.url || "").join(",") : "";
  return `${txt}|${mediaKey}`;
}

// --- Subview 2: Новости (@itheprison Telegram Dark + GIF/Video Optimization) ---
let _newsNextBefore = null;
let _newsVideoObserver = null;

function isSlowNetworkConnection() {
  try {
    const conn = navigator.connection || navigator.mozConnection || navigator.webkitConnection;
    if (!conn) return false;
    if (conn.saveData === true) return true;
    return ["slow-2g", "2g", "3g"].includes(String(conn.effectiveType || "").toLowerCase());
  } catch (e) {
    return false;
  }
}

function setupNewsVideoObserver(rootEl) {
  if (!rootEl || typeof IntersectionObserver === "undefined") return;
  if (_newsVideoObserver) _newsVideoObserver.disconnect();
  const slowNet = isSlowNetworkConnection();
  const videos = rootEl.querySelectorAll("video.news-gif-video");
  if (!videos.length) return;

  _newsVideoObserver = new IntersectionObserver((entries) => {
    entries.forEach(entry => {
      const vid = entry.target;
      if (entry.isIntersecting) {
        if (!slowNet) {
          if (!vid.getAttribute("src") && vid.dataset.src) {
            vid.src = vid.dataset.src;
          }
          vid.play?.().catch(() => { });
        }
      } else {
        vid.pause?.();
      }
    });
  }, { threshold: 0.25 });

  videos.forEach(v => _newsVideoObserver.observe(v));
}

function renderNewsPostCard(p) {
  const card = document.createElement("div");
  card.className = "news-post-card";
  if (p.post_id !== undefined && p.post_id !== null) {
    card.dataset.postId = String(p.post_id);
  }
  const mediaList = Array.isArray(p.media) ? p.media : [];
  const slowNet = isSlowNetworkConnection();

  let mediaHtml = "";
  if (mediaList.length > 0) {
    mediaHtml = mediaList.map(m => {
      const mUrl = resolveAppAssetUrl(m.url || "");
      const pUrl = m.poster_url ? resolveAppAssetUrl(m.poster_url) : "";
      if (m.type === "gif") {
        const bgHtml = pUrl ? `<img src="${escapeHtml(pUrl)}" class="news-media-backdrop" alt="" aria-hidden="true">` : "";
        return `
          <div class="news-media-wrap is-gif">
            ${bgHtml}
            <video class="news-gif-video" loop muted playsinline preload="none" ${pUrl ? `poster="${escapeHtml(pUrl)}"` : ""} data-src="${escapeHtml(mUrl)}"></video>
            <span class="news-gif-badge" style="z-index: 2;">GIF</span>
            ${slowNet ? `<button type="button" class="news-gif-play-btn" style="z-index: 2;" title="Воспроизвести GIF" aria-label="Воспроизвести GIF">${typeof renderUiSvgIcon === "function" ? renderUiSvgIcon("play", { size: 13, filled: true }) : ""} GIF</button>` : ""}
          </div>
        `;
      }
      return `
        <div class="news-media-wrap">
          <img src="${escapeHtml(mUrl)}" class="news-media-backdrop" alt="" aria-hidden="true">
          <img src="${escapeHtml(mUrl)}" class="news-post-img" loading="lazy" decoding="async" alt="Фото" onerror="this.closest('.news-media-wrap')?.remove()">
        </div>
      `;
    }).join("");
  }

  const dateStr = p.published_at ? (formatMoscowTime(p.published_at) || p.published_at) : "";
  const viewsHtml = p.views ? `<span>${typeof renderUiIcon === 'function' ? renderUiIcon('dot', 14) : ''} ${escapeHtml(p.views)}</span>` : "";
  const linkUrl = p.url ? escapeHtml(p.url) : "https://t.me/itheprison";

  card.innerHTML = `
    ${mediaHtml}
    <div class="news-post-body">${p.html ? (typeof sanitizeNewsHtml === "function" ? sanitizeNewsHtml(p.html) : p.html) : escapeHtml(p.text || "")}</div>
    <div class="news-post-footer">
      <div style="display: flex; gap: 10px; align-items: center;">
        <span>${escapeHtml(dateStr)}</span>
        ${viewsHtml}
      </div>
      <a href="${linkUrl}" target="_blank" rel="noopener noreferrer" style="color: #6ab2f2; text-decoration: none; font-weight: 600;">Открыть в Telegram ↗</a>
    </div>
  `;

  card.querySelectorAll(".news-gif-play-btn").forEach(btn => {
    btn.addEventListener("click", () => {
      const wrap = btn.closest(".news-media-wrap");
      const vid = wrap?.querySelector("video.news-gif-video");
      if (vid && vid.dataset.src) {
        vid.src = vid.dataset.src;
        vid.play?.().catch(() => { });
        btn.remove();
      }
    });
  });

  card.querySelectorAll("video.news-gif-video").forEach(vid => {
    vid.addEventListener("error", () => {
      const poster = vid.getAttribute("poster");
      const wrap = vid.closest(".news-media-wrap");
      if (!wrap) return;
      if (poster) {
        wrap.classList.remove("is-gif");
        wrap.innerHTML = `<img src="${escapeHtml(poster)}" class="news-post-img" loading="lazy" decoding="async" alt="Фото" onerror="this.closest('.news-media-wrap')?.remove()">`;
      } else {
        wrap.remove();
      }
    });
  });

  return card;
}

async function loadNews(opts = {}) {
  const container = document.getElementById("news-list-container");
  if (!container) return;

  const isMore = Boolean(opts.before);
  const seq = ++_newsFetchSeq;
  if (!isMore && !container.querySelector(".news-post-card")) {
    container.innerHTML = '<div style="color: var(--muted-foreground); text-align: center; padding: 24px; font-size: 12px;"><div class="spinner-sm" style="margin: 0 auto 8px auto;"></div>Загрузка новостей @itheprison...</div>';
  }

  try {
    const q = new URLSearchParams({ limit: "12" });
    if (opts.before) q.set("before", String(opts.before));
    if (opts.refresh) q.set("refresh", "1");
    const res = await apiFetch(`/news?${q.toString()}`);
    if (seq !== _newsFetchSeq) return;
    const posts = res.posts || res.news || res.items || [];

    if (!isMore && posts.length === 0) {
      container.innerHTML = '<div style="color: var(--muted-foreground); text-align: center; padding: 24px; font-size: 12px;">Новостей в @itheprison пока нет</div>';
      return;
    }

    if (!isMore) {
      container.innerHTML = "";
      _newsRenderedIds.clear();
      _newsRenderedHashes.clear();
    } else {
      container.querySelector("#btn-news-load-more")?.remove();
    }

    const frag = document.createDocumentFragment();
    let addedCount = 0;
    posts.forEach(p => {
      const pid = p?.post_id !== undefined && p?.post_id !== null ? String(p.post_id) : "";
      const sig = computeNewsPostSignature(p);
      if ((pid && _newsRenderedIds.has(pid)) || (sig && _newsRenderedHashes.has(sig))) {
        return;
      }
      if (pid) _newsRenderedIds.add(pid);
      if (sig) _newsRenderedHashes.add(sig);
      frag.appendChild(renderNewsPostCard(p));
      addedCount += 1;
    });

    if (res.has_more && posts.length > 0) {
      const minId = posts[posts.length - 1].post_id;
      _newsNextBefore = minId;
      const moreBtn = document.createElement("button");
      moreBtn.id = "btn-news-load-more";
      moreBtn.className = "btn btn-secondary btn-sm";
      moreBtn.style.cssText = "width: 100%; margin-top: 6px;";
      moreBtn.textContent = "Показать еще";
      moreBtn.addEventListener("click", () => loadNews({ before: _newsNextBefore }));
      frag.appendChild(moreBtn);
    }

    container.appendChild(frag);
    setupNewsVideoObserver(container);
  } catch (err) {
    if (!isMore) {
      container.innerHTML = `<div style="color: var(--destructive); text-align: center; padding: 20px; font-size: 12px;">Ошибка загрузки новостей: ${escapeHtml(err.message)}</div>`;
    }
  }
}

async function loadUnifiedRaidsPlayers() {
  const container = document.getElementById("unified-raids-players-list");
  if (!container) return;
  const sortEl = document.getElementById("raids-players-sort");
  const srcEl = document.getElementById("raids-players-source");
  const sortVal = sortEl ? sortEl.value : "fresh";
  const srcVal = srcEl ? srcEl.value : "all";

  try {
    const res = await apiFetch(`/raids/players?sort=${encodeURIComponent(sortVal)}&source=${encodeURIComponent(srcVal)}`);
    renderUnifiedRaidsPlayers(res);
  } catch (err) {
    container.innerHTML = `<div style="color: var(--destructive); font-size: 12px; padding: 8px;">Ошибка загрузки игроков: ${escapeHtml(err.message)}</div>`;
  }
}

const OUTREACH_ALL_SOURCES = ["weekly_top", "achievements", "tg_raids", "brigades"];
const OUTREACH_SOURCE_LABELS = {
  weekly_top: "Топ недели",
  achievements: "Топ ачивок",
  tg_raids: "TG-каналы",
  brigades: "Бригады",
};
const _OUTREACH_SOURCE_ALIASES = {
  weekly_top: "weekly_top",
  weekly: "weekly_top",
  achievements: "achievements",
  ach: "achievements",
  boss_top: "achievements",
  tg_raids: "tg_raids",
  tg_channel: "tg_raids",
  tg_channels: "tg_raids",
  telegram: "tg_raids",
  channel: "tg_raids",
  brigades: "brigades",
  brigade: "brigades",
  guild: "brigades",
  guild_scan: "brigades",
  clan: "brigades",
};

function normalizeOutreachSourceJs(raw) {
  const s = String(raw || "weekly_top").trim().toLowerCase();
  return _OUTREACH_SOURCE_ALIASES[s] || s;
}

let _outreachCriteriaExpanded = false;
let savedCriteria = {
  enabled: false,
  daily_limit: 50,
  min_damage: 0,
  max_damage: 0,
  min_authority: 0,
  max_authority: 0,
  sources: [...OUTREACH_ALL_SOURCES],
  sort_by: "fresh",
  obshak_filter: "any",
  exclude_keywords: "",
};
let draftCriteria = { ...savedCriteria, sources: [...savedCriteria.sources] };
let outreachCriteriaDirty = false;
let _outreachAllPlayersCache = [];
let _outreachSourceCounts = { weekly_top: 0, achievements: 0, tg_raids: 0, brigades: 0 };
let _outreachLastServerPayload = null;
let _outreachViewState = { search: "", statusFilter: "all", applyCriteria: true };
let _outreachReqSeq = 0;
let _outreachDebounceTimer = null;

function _criteriaEqual(a, b) {
  if (!a || !b) return false;
  const sa = [...(a.sources || [])].map(normalizeOutreachSourceJs).sort().join(",");
  const sb = [...(b.sources || [])].map(normalizeOutreachSourceJs).sort().join(",");
  return (
    Number(a.daily_limit || 50) === Number(b.daily_limit || 50) &&
    Number(a.min_damage || 0) === Number(b.min_damage || 0) &&
    Number(a.max_damage || 0) === Number(b.max_damage || 0) &&
    Number(a.min_authority || 0) === Number(b.min_authority || 0) &&
    Number(a.max_authority || 0) === Number(b.max_authority || 0) &&
    String(a.sort_by || "fresh") === String(b.sort_by || "fresh") &&
    String(a.obshak_filter || "any") === String(b.obshak_filter || "any") &&
    String(a.exclude_keywords || "").trim() === String(b.exclude_keywords || "").trim() &&
    sa === sb
  );
}

function updateOutreachDirtyUI() {
  outreachCriteriaDirty = !_criteriaEqual(draftCriteria, savedCriteria);
  const badge = document.getElementById("outreach-dirty-badge");
  const saveBtn = document.getElementById("btn-save-outreach-criteria");
  if (badge) badge.style.display = outreachCriteriaDirty ? "inline-block" : "none";
  if (saveBtn) saveBtn.classList.toggle("btn-save-dirty", outreachCriteriaDirty);
}

function toggleOutreachCriteriaAccordion(forceState) {
  const acc = document.getElementById("outreach-criteria-accordion");
  const body = document.getElementById("outreach-criteria-body");
  const arrow = document.getElementById("outreach-criteria-arrow");
  const next = typeof forceState === "boolean" ? forceState : !_outreachCriteriaExpanded;
  _outreachCriteriaExpanded = next;
  if (acc) acc.setAttribute("data-expanded", next ? "true" : "false");
  if (body) body.style.display = next ? "flex" : "none";
  if (arrow) arrow.textContent = next ? "▴" : "▾";
}

function _evaluatePlayerLocally(p, crit) {
  const ost = String(p.outreach_status || p.status || "none").toLowerCase();
  if (ost === "already_friend" || ost === "friend") {
    return { outreach_status: "already_friend", filter_reason: p.filter_reason || "Уже в друзьях", matches_criteria: false };
  }
  if (ost === "sent" || ost === "already_pending" || ost === "privacy_blocked" || ost === "ignored") {
    return {
      outreach_status: ost,
      filter_reason: p.filter_reason || (ost === "ignored" ? "Заявка проигнорирована (ранее отправлялась)" : (ost === "privacy_blocked" ? "Закрыты заявки" : "Заявка отправлена")),
      matches_criteria: false,
    };
  }
  const allowedSet = new Set((crit.sources || []).map(normalizeOutreachSourceJs));
  const pSources = (Array.isArray(p.sources) && p.sources.length ? p.sources : [p.source]).map(normalizeOutreachSourceJs);
  if (!pSources.some(s => allowedSet.has(s))) {
    return { outreach_status: "filtered_out", filter_reason: "Источник отключен", matches_criteria: false };
  }
  const dmg = Number(p.damage || 0);
  if (dmg < Number(crit.min_damage || 0)) {
    return { outreach_status: "filtered_out", filter_reason: "Урон ниже порога", matches_criteria: false };
  }
  if (Number(crit.max_damage || 0) > 0 && dmg > Number(crit.max_damage)) {
    return { outreach_status: "filtered_out", filter_reason: "Урон выше порога", matches_criteria: false };
  }
  const auth = Number(p.authority || 0);
  if (auth < Number(crit.min_authority || 0) || (Number(crit.max_authority || 0) > 0 && auth > Number(crit.max_authority))) {
    return { outreach_status: "filtered_out", filter_reason: "Авторитет вне диапазона", matches_criteria: false };
  }
  const kws = String(crit.exclude_keywords || "").split(",").map(x => x.trim().toLowerCase()).filter(Boolean);
  if (kws.length > 0) {
    const lowNick = String(p.nickname || "").toLowerCase();
    const hit = kws.find(k => lowNick.includes(k));
    if (hit) {
      return { outreach_status: "filtered_out", filter_reason: `Исключен по слову «${hit}»`, matches_criteria: false };
    }
  }
  const obFlt = String(crit.obshak_filter || "any").toLowerCase();
  const pOb = String(p.obshak_type || "unknown").toLowerCase();
  const pHasOb = Boolean(p.has_obshak) || ["pacan", "blat", "avtoritet", "vor"].includes(pOb);
  if (obFlt === "has_obshak" && !pHasOb) {
    return { outreach_status: "filtered_out", filter_reason: "Нет общака (или не проверен)", matches_criteria: false };
  }
  if (obFlt === "no_obshak" && pOb !== "none") {
    return { outreach_status: "filtered_out", filter_reason: "Фильтр: без общака", matches_criteria: false };
  }
  if (["pacan", "blat", "avtoritet", "vor"].includes(obFlt) && pOb !== obFlt) {
    return { outreach_status: "filtered_out", filter_reason: `Требуется общак: ${obFlt}`, matches_criteria: false };
  }
  return { outreach_status: "matched", filter_reason: "", matches_criteria: true };
}

function updateOutreachSourceChipsCounts() {
  document.querySelectorAll("#outreach-sources-chips .chip-count").forEach(span => {
    const key = span.getAttribute("data-count-for");
    if (key && _outreachSourceCounts[key] !== undefined) {
      span.textContent = `(${_outreachSourceCounts[key]})`;
    }
  });
}

function syncToolbarWithDraftCriteria() {
  const sortSel = document.getElementById("raids-players-sort");
  if (sortSel && draftCriteria.sort_by) {
    sortSel.value = draftCriteria.sort_by;
  }
  const obSel = document.getElementById("raids-players-obshak");
  if (obSel && draftCriteria.obshak_filter) {
    obSel.value = draftCriteria.obshak_filter;
  }
  const srcSel = document.getElementById("raids-players-source");
  if (srcSel) {
    const srcs = (draftCriteria.sources || []).map(normalizeOutreachSourceJs);
    if (srcs.length === 1 && OUTREACH_ALL_SOURCES.includes(srcs[0])) {
      srcSel.value = srcs[0];
    } else {
      srcSel.value = "all";
    }
  }
  const srcSet = new Set((draftCriteria.sources || []).map(normalizeOutreachSourceJs));
  document.querySelectorAll("#outreach-sources-chips .outreach-chip").forEach(chip => {
    const s = chip.getAttribute("data-source");
    if (s) chip.classList.toggle("active", srcSet.has(s));
  });
}

function updateOutreachSummaryAndTelemetry(matchedCountOverride) {
  const res = _outreachLastServerPayload || {};
  const sent24 = Number(res.sent_24h ?? res.auto_invite?.sentLast24h ?? 0);
  const dailyLim = Number(draftCriteria.daily_limit ?? res.daily_limit ?? 50);
  const enabled = Boolean(savedCriteria.enabled);
  const matchedCnt = matchedCountOverride !== undefined ? matchedCountOverride : Number(res.matched_count ?? 0);

  const statusEl = document.getElementById("raids-auto-invite-status");
  if (statusEl) {
    const stWord = enabled ? "Вкл" : "Выкл";
    statusEl.textContent = `Авто-рассылка: ${stWord} (${sent24}/${dailyLim} за 24ч) • Подходит: ${matchedCnt}`;
  }

  const summaryEl = document.getElementById("outreach-criteria-summary");
  if (summaryEl) {
    const minD = Number(draftCriteria.min_damage || 0);
    const dmgLabel = minD > 0 ? `${formatNum(minD)}+` : "любой";
    const srcCount = Array.isArray(draftCriteria.sources) ? draftCriteria.sources.length : 0;
    summaryEl.textContent = `Лимит: ${dailyLim}/24ч • Урон: ${dmgLabel} • Источников: ${srcCount}`;
  }

  const telEl = document.getElementById("outreach-telemetry-line");
  if (telEl) {
    const wStatus = res.worker_status || res.outreach_status?.worker_status || (enabled ? "Активен" : "Выключен");
    const lastTs = Number(res.last_run_ts || res.outreach_status?.last_run_ts || 0);
    const timeStr = lastTs > 0 ? new Date(lastTs * 1000).toLocaleTimeString("ru-RU") : "--:--:--";
    const errPart = (res.last_error || res.outreach_status?.last_error) ? ` • ${res.last_error || res.outreach_status?.last_error}` : "";
    telEl.textContent = `Отправлено за 24ч: ${sent24}/${dailyLim} • Подходит сейчас: ${matchedCnt} • Цикл: ${timeStr} • ${wStatus}${errPart}`;
  }
}

function updateObshakCoverageUI(cov, inProgressFlag) {
  if (!cov || typeof cov !== "object") return;
  const total = Number(cov.total || 0);
  const checked = Number(cov.checked || 0);
  const unknown = Number(cov.unknown || 0);
  const running = Boolean(cov.in_progress || inProgressFlag);

  const pill = document.getElementById("obshak-coverage-pill");
  if (pill) {
    pill.classList.remove("is-done", "is-running");
    if (total === 0) {
      pill.textContent = "Общак проверен: 0/0";
    } else if (unknown === 0) {
      pill.textContent = `Общак: все ${total} проверены`;
      pill.classList.add("is-done");
    } else if (running) {
      pill.textContent = `Авто-проверка общака: ${checked}/${total}...`;
      pill.classList.add("is-running");
    } else {
      pill.textContent = `Общак проверен: ${checked}/${total}`;
    }
  }

  const bt = cov.by_type || {};
  const hasAnyCnt = Number(bt.pacan || 0) + Number(bt.blat || 0) + Number(bt.avtoritet || 0) + Number(bt.vor || 0);
  const updateSelectLabels = (selId, isToolbar) => {
    const sel = document.getElementById(selId);
    if (!sel) return;
    const mapLabels = {
      has_obshak: `${isToolbar ? "Есть общак" : "Есть общак (любой)"} (${hasAnyCnt})`,
      vor: `${isToolbar ? "Воровской" : "Только Воровской"} (${Number(bt.vor || 0)})`,
      avtoritet: `${isToolbar ? "Авторитетный" : "Только Авторитетный"} (${Number(bt.avtoritet || 0)})`,
      blat: `${isToolbar ? "Блатной" : "Только Блатной"} (${Number(bt.blat || 0)})`,
      pacan: `${isToolbar ? "Пацанский" : "Только Пацанский"} (${Number(bt.pacan || 0)})`,
      no_obshak: `Без общака (${Number(bt.none || 0)})`,
    };
    Array.from(sel.options || []).forEach(opt => {
      if (mapLabels[opt.value]) opt.textContent = mapLabels[opt.value];
    });
  };
  updateSelectLabels("raids-players-obshak", true);
  updateSelectLabels("outreach-obshak-filter", false);
}

function applyOutreachStatusData(res) {
  if (!res || typeof res !== "object") return;
  _outreachLastServerPayload = res;
  if (res.obshak_coverage) {
    updateObshakCoverageUI(res.obshak_coverage, res.enrichment_in_progress);
  }
  if (res.source_counts && typeof res.source_counts === "object") {
    _outreachSourceCounts = { ..._outreachSourceCounts, ...res.source_counts };
    updateOutreachSourceChipsCounts();
  }
  const crit = res.criteria || {};
  const normalizedCrit = {
    enabled: crit.enabled !== undefined ? Boolean(crit.enabled) : Boolean(res.auto_invite?.enabled),
    daily_limit: Number(crit.daily_limit ?? res.daily_limit ?? res.auto_invite?.dailyLimit ?? 50),
    min_damage: Number(crit.min_damage ?? 0),
    max_damage: Number(crit.max_damage ?? 0),
    min_authority: Number(crit.min_authority ?? 0),
    max_authority: Number(crit.max_authority ?? 0),
    sources: Array.isArray(crit.sources) ? crit.sources.map(normalizeOutreachSourceJs) : [...OUTREACH_ALL_SOURCES],
    sort_by: String(crit.sort_by || "fresh"),
    obshak_filter: String(crit.obshak_filter || "any"),
    exclude_keywords: String(crit.exclude_keywords || ""),
  };
  savedCriteria = { ...normalizedCrit, sources: [...normalizedCrit.sources] };

  const toggleEl = document.getElementById("raids-auto-invite-toggle");
  if (toggleEl) toggleEl.checked = savedCriteria.enabled;

  // При SSE не затираем несохраненные правки пользователя
  if (!outreachCriteriaDirty) {
    draftCriteria = { ...normalizedCrit, sources: [...normalizedCrit.sources] };
    const setVal = (id, v) => {
      const el = document.getElementById(id);
      if (el && document.activeElement !== el && v !== undefined) el.value = String(v);
    };
    setVal("outreach-min-damage", draftCriteria.min_damage);
    setVal("outreach-max-damage", draftCriteria.max_damage);
    setVal("outreach-min-authority", draftCriteria.min_authority);
    setVal("outreach-max-authority", draftCriteria.max_authority);
    setVal("outreach-daily-limit", draftCriteria.daily_limit);
    setVal("outreach-sort-by", draftCriteria.sort_by);
    setVal("outreach-obshak-filter", draftCriteria.obshak_filter);
    setVal("outreach-exclude-keywords", draftCriteria.exclude_keywords);
    syncToolbarWithDraftCriteria();
  }

  updateOutreachDirtyUI();
  updateOutreachSummaryAndTelemetry(res.matched_count);
  toggleOutreachCriteriaAccordion(_outreachCriteriaExpanded);
}

function renderOutreachPlayersTableFromCache() {
  const container = document.getElementById("unified-raids-players-list");
  const evaluated = (_outreachAllPlayersCache || []).map(p => {
    const ev = _evaluatePlayerLocally(p, draftCriteria);
    return { ...p, ...ev };
  });

  const matchedCount = (!outreachCriteriaDirty && _outreachLastServerPayload && _outreachLastServerPayload.matched_count !== undefined)
    ? Number(_outreachLastServerPayload.matched_count)
    : evaluated.filter(p => p.matches_criteria).length;
  updateOutreachSummaryAndTelemetry(matchedCount);
  if (!container) return;

  const allowedSet = new Set((draftCriteria.sources || []).map(normalizeOutreachSourceJs));
  const kwList = String(draftCriteria.exclude_keywords || "").split(",").map(x => x.trim().toLowerCase()).filter(Boolean);
  const searchQ = String(_outreachViewState.search || "").trim().toLowerCase();
  const stFilter = String(_outreachViewState.statusFilter || "all");
  const applyCrit = Boolean(_outreachViewState.applyCriteria);

  let list = evaluated.filter(p => {
    const pSources = (Array.isArray(p.sources) && p.sources.length ? p.sources : [p.source]).map(normalizeOutreachSourceJs);
    if (!pSources.some(s => allowedSet.has(s))) return false;

    if (applyCrit) {
      if (Number(p.damage || 0) < Number(draftCriteria.min_damage || 0)) return false;
      if (Number(draftCriteria.max_damage || 0) > 0 && Number(p.damage || 0) > Number(draftCriteria.max_damage)) return false;
      if (Number(p.authority || 0) < Number(draftCriteria.min_authority || 0)) return false;
      if (Number(draftCriteria.max_authority || 0) > 0 && Number(p.authority || 0) > Number(draftCriteria.max_authority)) return false;
      if (kwList.length > 0 && kwList.some(k => String(p.nickname || "").toLowerCase().includes(k))) return false;
      const obFlt = String(draftCriteria.obshak_filter || "any").toLowerCase();
      const pOb = String(p.obshak_type || "unknown").toLowerCase();
      const pHasOb = Boolean(p.has_obshak) || ["pacan", "blat", "avtoritet", "vor"].includes(pOb);
      if (obFlt === "has_obshak" && !pHasOb) return false;
      if (obFlt === "no_obshak" && pOb !== "none") return false;
      if (["pacan", "blat", "avtoritet", "vor"].includes(obFlt) && pOb !== obFlt) return false;
    }

    if (searchQ) {
      if (!String(p.nickname || "").toLowerCase().includes(searchQ) && !String(p.userId).includes(searchQ)) return false;
    }

    const ost = p.outreach_status;
    if (stFilter === "matched" && ost !== "matched") return false;
    if (stFilter === "sent" && !["sent", "already_pending", "ignored"].includes(ost)) return false;
    if (stFilter === "already_friend" && ost !== "already_friend") return false;
    if (stFilter === "excluded" && !["filtered_out", "privacy_blocked", "ignored"].includes(ost)) return false;
    return true;
  });

  const sortBy = String(draftCriteria.sort_by || "fresh");
  list.sort((a, b) => {
    if (sortBy === "damage") return (b.damage - a.damage) || (b.authority - a.authority);
    if (sortBy === "authority") return (b.authority - a.authority) || (b.damage - a.damage);
    return String(b.last_seen_at || "").localeCompare(String(a.last_seen_at || "")) || (b.damage - a.damage);
  });

  if (list.length === 0) {
    const onlyTg = allowedSet.size === 1 && allowedSet.has("tg_raids");
    if (onlyTg && Number(_outreachSourceCounts.tg_raids || 0) === 0) {
      container.innerHTML = `
        <div style="text-align: center; padding: 16px; color: var(--muted-foreground); font-size: 12px;">
          <div style="margin-bottom: 8px;">В источнике «TG-каналы» пока нет игроков</div>
          <button type="button"id="btn-empty-scan-tg"class="btn btn-primary btn-sm"> Проверить TG-каналы сейчас</button>
        </div>
      `;
      document.getElementById("btn-empty-scan-tg")?.addEventListener("click", async () => {
        const b = document.getElementById("btn-empty-scan-tg");
        if (b) { b.disabled = true; b.textContent = "Сканирование..."; }
        try {
          await apiFetch("/raids/scan-channels", { method: "POST", body: JSON.stringify({ force: true }) });
          await loadUnifiedRaidsPlayers();
        } catch (err) {
          showToast(`Ошибка сканирования TG: ${err.message}`, "error");
        }
      });
      return;
    }
    container.innerHTML = '<div style="color: var(--muted-foreground); font-size: 12px; text-align: center; padding: 12px;">По текущим фильтрам игроки не найдены</div>';
    return;
  }

  container.innerHTML = list.map(p => {
    const ost = p.outreach_status;
    let stLabel = "Подходит";
    let stColor = "#93c5fd";
    if (ost === "already_friend") {
      stLabel = "В друзьях";
      stColor = "#34d399";
    } else if (ost === "sent" || ost === "already_pending") {
      stLabel = "Заявка отправлена";
      stColor = "#fbbf24";
    } else if (ost === "ignored") {
      stLabel = "Проигнорирована";
      stColor = "var(--muted-foreground)";
    } else if (ost === "privacy_blocked") {
      stLabel = "Закрыты заявки";
      stColor = "var(--muted-foreground)";
    } else if (ost === "filtered_out") {
      stLabel = p.filter_reason || "Не подходит";
      stColor = "#f87171";
    }

    const canonSrc = normalizeOutreachSourceJs(p.source);
    const srcLabel = p.source_label || OUTREACH_SOURCE_LABELS[canonSrc] || canonSrc;
    const obType = String(p.obshak_type || "unknown").toLowerCase();
    const obLabel = p.obshak_label || (obType === "none" ? "Без общака" : "Не проверен");
    const obIconHtml = p.obshak_icon ? `<img src="/prison/static/${escapeHtml(p.obshak_icon)}" alt="">` : "";
    const obBadgeHtml = `<span class="obshak-badge obshak-badge--${escapeHtml(obType)}" title="Статус общака">${obIconHtml}${escapeHtml(obLabel)}</span>`;
    const brigadeBadgeHtml = p.brigade_name ? `<span class="brigade-badge" title="Бригада">${escapeHtml(p.brigade_name)}</span>` : "";
    const canInvite = ost === "matched" || ost === "filtered_out";
    const rowOpacity = ost === "filtered_out" ? "opacity: 0.72;" : "";
    return `
      <div class="friend-card" data-user-id="${p.userId}" style="padding: 8px 10px; ${rowOpacity}">
        <div style="display: flex; justify-content: space-between; align-items: center; gap: 8px;">
          <div style="min-width: 0;">
            <div style="display: flex; align-items: center; gap: 6px; flex-wrap: wrap;">
              <span style="font-weight: 700; font-size: 12px; color: #fff;">${escapeHtml(p.nickname || `Игрок #${p.userId}`)}</span>
              <span class="source-badge">${escapeHtml(srcLabel)}</span>
              ${brigadeBadgeHtml}
              ${obBadgeHtml}
            </div>
            <div style="font-size: 10px; color: var(--muted-foreground);">Урон: ${formatNum(p.damage || 0)} · Авторитет: ${formatNum(p.authority || 0)}</div>
          </div>
          <div style="display: flex; align-items: center; gap: 6px; flex-shrink: 0;">
            <span style="font-size: 10px; font-weight: 700; color: ${stColor};" title="${escapeHtml(p.filter_reason || '')}">${escapeHtml(stLabel)}</span>
            ${canInvite ? `<button type="button" class="btn btn-primary btn-sm btn-unified-invite" data-user-id="${p.userId}">+ В друзья</button>` : ""}
          </div>
        </div>
      </div>
    `;
  }).join("");

  container.querySelectorAll(".btn-unified-invite").forEach(btn => {
    btn.addEventListener("click", async () => {
      const uid = Number(btn.getAttribute("data-user-id"));
      if (!uid) return;
      btn.disabled = true;
      btn.textContent = "...";
      try {
        await apiFetch("/raids/invite", { method: "POST", body: JSON.stringify({ userId: uid }) });
        btn.textContent = "Отправлено";
      } catch (e) {
        btn.disabled = false;
        btn.textContent = "+ В друзья";
      }
    });
  });
}

async function loadUnifiedRaidsPlayers() {
  const container = document.getElementById("unified-raids-players-list");
  if (!container) return;
  const seq = ++_outreachReqSeq;
  const params = new URLSearchParams({
    sources: (draftCriteria.sources || []).join(","),
    min_damage: String(draftCriteria.min_damage || 0),
    max_damage: String(draftCriteria.max_damage || 0),
    min_authority: String(draftCriteria.min_authority || 0),
    max_authority: String(draftCriteria.max_authority || 0),
    exclude_keywords: String(draftCriteria.exclude_keywords || ""),
    obshak_filter: String(draftCriteria.obshak_filter || "any"),
    sort_by: String(draftCriteria.sort_by || "fresh"),
    search: String(_outreachViewState.search || ""),
    status_filter: String(_outreachViewState.statusFilter || "all"),
    apply_criteria: _outreachViewState.applyCriteria ? "true" : "false",
    limit: "200",
  });

  try {
    const res = await apiFetch(`/raids/players?${params.toString()}`);
    if (seq !== _outreachReqSeq) return;
    renderUnifiedRaidsPlayers(res);
  } catch (err) {
    container.innerHTML = `<div style="color: var(--destructive); font-size: 12px; padding: 8px;">Ошибка загрузки игроков: ${escapeHtml(err.message)}</div>`;
  }
}

function renderUnifiedRaidsPlayers(res) {
  if (!res || typeof res !== "object") return;
  _outreachAllPlayersCache = Array.isArray(res.players) ? res.players : [];
  applyOutreachStatusData(res);
  renderOutreachPlayersTableFromCache();
}

function onDraftCriteriaChanged(opts = { fetchServer: true, debounce: false }) {
  draftCriteria = {
    ...draftCriteria,
    daily_limit: Math.max(1, Math.min(100, parseInt(document.getElementById("outreach-daily-limit")?.value || "50", 10) || 50)),
    min_damage: Math.max(0, parseInt(document.getElementById("outreach-min-damage")?.value || "0", 10) || 0),
    max_damage: Math.max(0, parseInt(document.getElementById("outreach-max-damage")?.value || "0", 10) || 0),
    min_authority: Math.max(0, parseInt(document.getElementById("outreach-min-authority")?.value || "0", 10) || 0),
    max_authority: Math.max(0, parseInt(document.getElementById("outreach-max-authority")?.value || "0", 10) || 0),
    sort_by: document.getElementById("outreach-sort-by")?.value || draftCriteria.sort_by || "fresh",
    obshak_filter: document.getElementById("outreach-obshak-filter")?.value || draftCriteria.obshak_filter || "any",
    exclude_keywords: document.getElementById("outreach-exclude-keywords")?.value || "",
  };
  syncToolbarWithDraftCriteria();
  updateOutreachDirtyUI();
  renderOutreachPlayersTableFromCache();

  if (opts.fetchServer) {
    if (_outreachDebounceTimer) clearTimeout(_outreachDebounceTimer);
    if (opts.debounce) {
      _outreachDebounceTimer = setTimeout(() => loadUnifiedRaidsPlayers(), 150);
    } else {
      loadUnifiedRaidsPlayers();
    }
  }
}

async function saveOutreachCriteria() {
  onDraftCriteriaChanged({ fetchServer: false });
  try {
    const res = await apiFetch("/outreach/criteria", {
      method: "PATCH",
      body: JSON.stringify({
        daily_limit: draftCriteria.daily_limit,
        min_damage: draftCriteria.min_damage,
        max_damage: draftCriteria.max_damage,
        min_authority: draftCriteria.min_authority,
        max_authority: draftCriteria.max_authority,
        sort_by: draftCriteria.sort_by,
        obshak_filter: draftCriteria.obshak_filter,
        sources: draftCriteria.sources,
        exclude_keywords: draftCriteria.exclude_keywords,
      }),
    });
    outreachCriteriaDirty = false;
    applyOutreachStatusData(res);
    showToast(`Критерии сохранены (подходит сейчас: ${res.matched_count || 0})`, "success");
    loadUnifiedRaidsPlayers();
  } catch (err) {
    showToast(`Ошибка сохранения критериев: ${err.message}`, "error");
  }
}

async function runOutreachNow() {
  const btn = document.getElementById("btn-run-outreach-now");
  if (btn) btn.disabled = true;
  try {
    const res = await apiFetch("/outreach/run-now", { method: "POST" });
    applyOutreachStatusData(res);
    showToast(`Цикл рассылки завершён: отправлено ${res.sent_count || 0}`, "success");
    loadUnifiedRaidsPlayers();
  } catch (err) {
    showToast(`Ошибка запуска рассылки: ${err.message}`, "error");
  } finally {
    if (btn) btn.disabled = false;
  }
}

document.getElementById("outreach-criteria-toggle")?.addEventListener("click", () => toggleOutreachCriteriaAccordion());
document.querySelectorAll(".outreach-dmg-preset").forEach(btn => {
  btn.addEventListener("click", () => {
    const val = btn.getAttribute("data-dmg");
    const inp = document.getElementById("outreach-min-damage");
    if (inp && val !== null) {
      inp.value = val;
      onDraftCriteriaChanged({ fetchServer: true, debounce: false });
    }
  });
});
document.querySelectorAll("#outreach-sources-chips .outreach-chip").forEach(chip => {
  chip.addEventListener("click", () => {
    chip.classList.toggle("active");
    const nextSources = [];
    document.querySelectorAll("#outreach-sources-chips .outreach-chip.active").forEach(ch => {
      const s = ch.getAttribute("data-source");
      if (s) nextSources.push(normalizeOutreachSourceJs(s));
    });
    draftCriteria.sources = nextSources;
    syncToolbarWithDraftCriteria();
    updateOutreachDirtyUI();
    renderOutreachPlayersTableFromCache();
    loadUnifiedRaidsPlayers();
  });
});
["outreach-min-damage", "outreach-max-damage", "outreach-min-authority", "outreach-max-authority", "outreach-daily-limit", "outreach-exclude-keywords"].forEach(id => {
  document.getElementById(id)?.addEventListener("input", () => onDraftCriteriaChanged({ fetchServer: true, debounce: true }));
});
document.getElementById("outreach-sort-by")?.addEventListener("change", () => onDraftCriteriaChanged({ fetchServer: true, debounce: false }));
document.getElementById("outreach-obshak-filter")?.addEventListener("change", () => onDraftCriteriaChanged({ fetchServer: true, debounce: false }));
document.getElementById("btn-save-outreach-criteria")?.addEventListener("click", saveOutreachCriteria);
document.getElementById("btn-run-outreach-now")?.addEventListener("click", runOutreachNow);

document.getElementById("raids-players-sort")?.addEventListener("change", (e) => {
  draftCriteria.sort_by = String(e.target.value || "fresh");
  const topSort = document.getElementById("outreach-sort-by");
  if (topSort) topSort.value = draftCriteria.sort_by;
  updateOutreachDirtyUI();
  renderOutreachPlayersTableFromCache();
  loadUnifiedRaidsPlayers();
});
document.getElementById("raids-players-obshak")?.addEventListener("change", (e) => {
  draftCriteria.obshak_filter = String(e.target.value || "any");
  const topOb = document.getElementById("outreach-obshak-filter");
  if (topOb) topOb.value = draftCriteria.obshak_filter;
  updateOutreachDirtyUI();
  renderOutreachPlayersTableFromCache();
  loadUnifiedRaidsPlayers();
});
document.getElementById("btn-scan-brigades-top")?.addEventListener("click", async () => {
  const btn = document.getElementById("btn-scan-brigades-top");
  if (btn) { btn.disabled = true; btn.textContent = "Сбор..."; }
  try {
    const res = await apiFetch("/raids/brigades/scan", { method: "POST", body: JSON.stringify({ top_brigades_limit: 15 }) });
    showToast(`Бригады: обработано ${res.guilds_scanned || 0}, добавлено/обновлено ${res.players_saved || 0}`, "success");
    await loadUnifiedRaidsPlayers();
  } catch (err) {
    showToast(`Ошибка сбора из бригад: ${err.message}`, "error");
  } finally {
    if (btn) { btn.disabled = false; btn.textContent = "Из топа бригад"; }
  }
});
document.getElementById("btn-check-obshak")?.addEventListener("click", async () => {
  const btn = document.getElementById("btn-check-obshak");
  if (btn) { btn.disabled = true; btn.textContent = "Проверка..."; }
  try {
    const uids = (_outreachAllPlayersCache || []).slice(0, 15).map(p => Number(p.userId)).filter(Boolean);
    const res = await apiFetch("/raids/players/check-obshak", { method: "POST", body: JSON.stringify({ user_ids: uids, max_profiles: 15 }) });
    showToast(`Проверено профилей: ${res.checked || 0} (с общаком: ${res.with_obshak || 0})`, "success");
    await loadUnifiedRaidsPlayers();
  } catch (err) {
    showToast(`Ошибка проверки общака: ${err.message}`, "error");
  } finally {
    if (btn) { btn.disabled = false; btn.textContent = "Проверить общак"; }
  }
});
document.getElementById("raids-players-source")?.addEventListener("change", (e) => {
  const val = String(e.target.value || "all");
  draftCriteria.sources = val === "all" ? [...OUTREACH_ALL_SOURCES] : [normalizeOutreachSourceJs(val)];
  syncToolbarWithDraftCriteria();
  updateOutreachDirtyUI();
  renderOutreachPlayersTableFromCache();
  loadUnifiedRaidsPlayers();
});
document.getElementById("raids-players-search")?.addEventListener("input", (e) => {
  _outreachViewState.search = String(e.target.value || "");
  renderOutreachPlayersTableFromCache();
});
document.getElementById("raids-apply-criteria")?.addEventListener("change", (e) => {
  _outreachViewState.applyCriteria = Boolean(e.target.checked);
  renderOutreachPlayersTableFromCache();
  loadUnifiedRaidsPlayers();
});
document.querySelectorAll("#raids-status-tabs .raids-status-tab").forEach(tab => {
  tab.addEventListener("click", () => {
    document.querySelectorAll("#raids-status-tabs .raids-status-tab").forEach(t => t.classList.remove("active"));
    tab.classList.add("active");
    _outreachViewState.statusFilter = String(tab.getAttribute("data-status-filter") || "all");
    renderOutreachPlayersTableFromCache();
  });
});
document.getElementById("btn-refresh-unified-players")?.addEventListener("click", loadUnifiedRaidsPlayers);
document.getElementById("raids-auto-invite-toggle")?.addEventListener("change", async (e) => {
  const checked = Boolean(e.target.checked);
  try {
    await apiFetch("/config", { method: "PATCH", body: JSON.stringify({ auto_friend_outreach: checked }) });
    if (botConfig) botConfig.auto_friend_outreach = checked;
    showToast(checked ? "Авто-рассылка заявок включена" : "Авто-рассылка заявок выключена", "info");
    loadUnifiedRaidsPlayers();
  } catch (err) {
    e.target.checked = !checked;
    showToast(`Ошибка: ${err.message}`, "error");
  }
});

// --- Subview 3: Радар активных дамагеров ---
let _radarFetchSeq = 0;
let _isLoadingRadar = false;
let _lastRadarFingerprint = "";

function renderActivePlayersRadarFromData(res) {
  const container = document.getElementById("radar-players-container");
  const statsText = document.getElementById("radar-stats-text");
  const dbStatsEl = document.getElementById("radar-db-stats");
  if (!container || !res) return;

  liveSlices.data.radar = res;
  radarPlayers = res.players || [];

  setTextIfChanged(statsText, `Найдено активных игроков: ${radarPlayers.length}`);

  const activeCount = radarPlayers.filter(p => p.isActiveRecently || (p.authorityDelta && p.authorityDelta > 0)).length;
  setTextIfChanged(dbStatsEl, `Отобрано: ${radarPlayers.length} игроков (${activeCount} активных за 24ч)`);

  if (res.safety) {
    raidsSafetyStatus = res.safety;
    renderSafetyBar(res.safety);
  }

  if (radarPlayers.length === 0) {
    _lastRadarFingerprint = "empty";
    container.innerHTML = '<div style="color: var(--muted-foreground); text-align: center; padding: 24px; font-size: 12px;">Игроков с заданными параметрами не найдено. Нажмите «Сканировать бригады» для наполнения базы!</div>';
    return;
  }

  const fingerprint = JSON.stringify(
    radarPlayers.map((p, i) => [
      p.userId, p.rank || (i + 1), p.nickname, p.level, p.authority, p.authorityDelta,
      p.damage, p.damageDelta, p.score, p.poisonDamage, p.gunshotDamage, p.knifeDamage,
      p.talents, p.friendStatus, p.source, p.guildName,
    ])
  );

  if (fingerprint === _lastRadarFingerprint && container.querySelectorAll(".radar-player-row[data-user-id]").length === radarPlayers.length) {
    return;
  }
  _lastRadarFingerprint = fingerprint;
  renderRadarPlayers(radarPlayers, container);
}

async function loadActivePlayersRadar(opts = {}) {
  const container = document.getElementById("radar-players-container");
  const statsText = document.getElementById("radar-stats-text");
  if (!container) return;

  if (_isLoadingRadar && opts.silent) return;
  _isLoadingRadar = true;
  const seq = ++_radarFetchSeq;

  const hasRows = Boolean(container.querySelector(".radar-player-row[data-user-id]"));
  if (!hasRows && !liveSlices.data.radar) {
    container.innerHTML = '<div style="color: var(--muted-foreground); text-align: center; padding: 24px; font-size: 12px;"><div class="spinner-sm" style="margin: 0 auto 8px auto;"></div>Сканирование кандидатов и активных игроков...</div>';
    if (statsText) statsText.textContent = "Загрузка игроков...";
  } else if (hasRows && !opts.silent && statsText) {
    statsText.innerHTML = `Найдено активных игроков: ${radarPlayers.length} <span class="radar-sync-pill">${typeof renderUiIcon === 'function' ? renderUiIcon('dot', 14) : ''} Синхронизация...</span>`;
  }

  const source = document.getElementById("radar-filter-source")?.value || "all";
  const tier = document.getElementById("radar-filter-tier")?.value || "";
  const minDmg = document.getElementById("radar-filter-min-dmg")?.value || "0";
  const maxDmg = document.getElementById("radar-filter-max-dmg")?.value || "0";
  const minAuth = document.getElementById("radar-filter-min-auth")?.value || "0";
  const maxAuth = document.getElementById("radar-filter-max-auth")?.value || "0";
  const limit = document.getElementById("radar-filter-limit")?.value || "30";
  const excludeFriends = Boolean(document.getElementById("radar-filter-exclude-friends")?.checked);

  try {
    await loadOutreachConfig();
    const qs = new URLSearchParams({
      source,
      minDamage: minDmg || "0",
      maxDamage: maxDmg || "0",
      minAuthority: minAuth || "0",
      maxAuthority: maxAuth || "0",
      limit,
      excludeFriends: String(excludeFriends),
    });
    if (tier) qs.set("tier", tier);
    const res = await apiFetch(`/raids/active-players?${qs.toString()}`);
    if (seq !== _radarFetchSeq) return;
    renderActivePlayersRadarFromData(res);
  } catch (err) {
    if (!hasRows) {
      container.innerHTML = `<div style="color: var(--destructive); text-align: center; padding: 20px; font-size: 12px;">Ошибка сканирования игроков: ${err.message}</div>`;
    }
    if (statsText) statsText.textContent = hasRows ? `Найдено активных игроков: ${radarPlayers.length}` : "Ошибка загрузки";
  } finally {
    if (seq === _radarFetchSeq) {
      _isLoadingRadar = false;
    }
  }
}

const loadRadarPlayers = loadActivePlayersRadar;

function _buildRadarRowData(p, idx) {
  const rank = p.rank || (idx + 1);
  let rankCls = "";
  if (rank === 1) rankCls = "rank-top1";
  else if (rank === 2) rankCls = "rank-top2";
  else if (rank === 3) rankCls = "rank-top3";

  const authVal = p.authority || 0;
  let lvlVal = p.level || 0;
  if ((!lvlVal || lvlVal <= 1) && authVal > 0) {
    lvlVal = Math.max(1, Math.floor((-40 + Math.sqrt(1600 + 80 * authVal)) / 40));
  }
  const levelDisplay = lvlVal > 0 ? `Ур. ${lvlVal}` : "Ур. 1";

  const dmgVal = p.damage || p.weeklyDamage || 0;
  const dmgStr = dmgVal > 0 ? formatNum(dmgVal) : "-";

  const isAct = p.isActiveRecently || (p.authorityDelta && p.authorityDelta > 0);
  const deltaStr = p.authorityDelta && p.authorityDelta > 0 ? ` (+${formatNum(p.authorityDelta)})` : "";
  const activeBadge = isAct ? `<span class="radar-badge-active">${typeof renderUiIcon === 'function' ? renderUiIcon('flame', 14) : ''} Активен${deltaStr}</span>` : "";

  const dmgDeltaBadge = (p.damageDelta && p.damageDelta > 0)
    ? `<span class="radar-badge-delta" style="color: #22c55e; font-weight: 700; font-size: 11px; background: rgba(34, 197, 94, 0.15); padding: 1px 5px; border-radius: 4px;">+Δ ${formatNum(p.damageDelta)}</span>`
    : "";

  const srcLabel = SOURCE_LABELS[p.source] || (p.source ? String(p.source) : "");
  const srcBadge = srcLabel ? `<span class="radar-badge-source" style="background: rgba(59, 130, 246, 0.2); color: #93c5fd; padding: 1px 5px; border-radius: 4px; font-size: 10px;">${srcLabel}</span>` : "";

  const scoreBadge = (p.score !== undefined && p.score !== null)
    ? `<span class="radar-badge-score" style="background: rgba(168, 85, 247, 0.2); color: #c084fc; font-weight: 700; padding: 1px 6px; border-radius: 4px; font-size: 11px;">${typeof renderUiIcon === 'function' ? renderUiIcon('zap', 14) : ''} Score ${p.score}</span>`
    : "";

  const talentsBadge = (p.talents && p.talents > 0)
    ? `<span class="radar-stat-badge radar-stat-talents">${typeof renderUiIcon === 'function' ? renderUiIcon('dot', 14) : ''} ${p.talents} тал.</span>`
    : "";

  const guildBadge = p.guildName
    ? `<span class="radar-badge-guild" title="Бригада">${typeof renderUiIcon === 'function' ? renderUiIcon('castle', 14) : ''} ${p.guildName}</span>`
    : "";

  const poisonVal = p.poisonDamage > 0 ? formatNum(p.poisonDamage) : "—";
  const gunshotVal = p.gunshotDamage > 0 ? formatNum(p.gunshotDamage) : "—";
  const knifeVal = p.knifeDamage > 0 ? formatNum(p.knifeDamage) : "—";

  let actionBtn = "";
  if (p.friendStatus === "friend") {
    actionBtn = '<button class="btn btn-sm btn-friend-added"disabled> В друзьях</button>';
  } else if (p.friendStatus === "sent") {
    actionBtn = '<button class="btn btn-sm btn-friend-sent"disabled> Заявка</button>';
  } else {
    actionBtn = `<button class="btn btn-primary btn-sm btn-add-friend" data-user-id="${p.userId}" data-nickname="${p.nickname || ''}">+ В друзья</button>`;
  }

  return {
    rank, rankCls, levelDisplay, dmgStr, authStr: formatNum(authVal),
    poisonVal, gunshotVal, knifeVal,
    scoreBadge, srcBadge, dmgDeltaBadge, activeBadge, guildBadge, talentsBadge,
    actionBtn, friendStatus: p.friendStatus || "none",
  };
}

function renderRadarPlayers(players, container) {
  const existingRows = Array.from(container.querySelectorAll(".radar-player-row[data-user-id]"));
  const sameOrder =
    existingRows.length === players.length &&
    players.every((p, i) => existingRows[i].getAttribute("data-user-id") === String(p.userId));

  // Keyed in-place DOM patching (zero flicker, preserves avatars & weapon icon elements)
  if (sameOrder) {
    players.forEach((p, idx) => {
      const row = existingRows[idx];
      const d = _buildRadarRowData(p, idx);

      const rankEl = row.querySelector(".radar-player-rank");
      if (rankEl) {
        const nextRankText = `#${d.rank}`;
        const nextRankClass = `radar-player-rank ${d.rankCls}`.trim();
        if (rankEl.textContent !== nextRankText) rankEl.textContent = nextRankText;
        if (rankEl.className !== nextRankClass) rankEl.className = nextRankClass;
      }

      const badgesRow = row.querySelector(".radar-player-name-row");
      if (badgesRow) {
        const nextBadges = `
          <span style="font-weight: 700; color: #fff;">${escapeHtml(p.nickname || 'Арестант')}</span>
          <span style="font-size: 10px; background: rgba(255,255,255,0.08); padding: 1px 5px; border-radius: 4px;">${d.levelDisplay}</span>
          ${d.scoreBadge}${d.srcBadge}${d.dmgDeltaBadge}${d.activeBadge}${d.guildBadge}
        `;
        if (badgesRow.dataset.sig !== nextBadges) {
          badgesRow.innerHTML = nextBadges;
          badgesRow.dataset.sig = nextBadges;
        }
      }

      const dmgEl = row.querySelector(".radar-val-damage");
      if (dmgEl && dmgEl.textContent !== d.dmgStr) dmgEl.textContent = d.dmgStr;
      const authEl = row.querySelector(".radar-val-auth");
      if (authEl && authEl.textContent !== d.authStr) authEl.textContent = d.authStr;
      const pEl = row.querySelector(".radar-val-poison");
      if (pEl && pEl.textContent !== d.poisonVal) pEl.textContent = d.poisonVal;
      const gEl = row.querySelector(".radar-val-gunshot");
      if (gEl && gEl.textContent !== d.gunshotVal) gEl.textContent = d.gunshotVal;
      const kEl = row.querySelector(".radar-val-knife");
      if (kEl && kEl.textContent !== d.knifeVal) kEl.textContent = d.knifeVal;

      const statsWrap = row.querySelector(".radar-player-stats");
      if (statsWrap) {
        const existingTal = statsWrap.querySelector(".radar-stat-talents");
        if (d.talentsBadge) {
          if (existingTal) {
            const nextTxt = ` ${p.talents} тал.`;
            if (existingTal.textContent !== nextTxt) existingTal.textContent = nextTxt;
          } else {
            statsWrap.insertAdjacentHTML("beforeend", d.talentsBadge);
          }
        } else if (existingTal) {
          existingTal.remove();
        }
      }

      const actWrap = row.querySelector(".radar-player-action");
      if (actWrap && actWrap.dataset.status !== d.friendStatus) {
        actWrap.innerHTML = d.actionBtn;
        actWrap.dataset.status = d.friendStatus;
        bindFriendshipButtons(actWrap);
      }
    });
    return;
  }

  // Atomic fragment swap when order or membership changed
  const frag = document.createDocumentFragment();
  players.forEach((p, idx) => {
    const row = document.createElement("div");
    row.className = "radar-player-row";
    row.id = `radar-player-${p.userId}`;
    row.setAttribute("data-user-id", String(p.userId));

    const d = _buildRadarRowData(p, idx);
    const initial = (p.nickname || "А")[0].toUpperCase();
    const rawAvatar = p.photoUrl || p.avatarUrl || "";
    const avatarHtml = rawAvatar
      ? `<img src="${escapeHtml(rawAvatar)}" alt="Аватар" loading="lazy" decoding="async" onerror="this.style.display='none';if(this.nextElementSibling)this.nextElementSibling.style.display='inline';"><span style="display:none;">${escapeHtml(initial)}</span>`
      : escapeHtml(initial);

    row.innerHTML = `
      <div class="radar-player-left">
        <div class="radar-player-rank ${d.rankCls}">#${d.rank}</div>
        <div class="radar-player-avatar">${avatarHtml}</div>
        <div class="radar-player-info">
          <div class="radar-player-name-row" style="display: flex; align-items: center; gap: 6px; flex-wrap: wrap;">
            <span style="font-weight: 700; color: #fff;">${escapeHtml(p.nickname || 'Арестант')}</span>
            <span style="font-size: 10px; background: rgba(255,255,255,0.08); padding: 1px 5px; border-radius: 4px;">${d.levelDisplay}</span>
            ${d.scoreBadge}${d.srcBadge}${d.dmgDeltaBadge}${d.activeBadge}${d.guildBadge}
          </div>
          <div class="radar-player-id">ID: ${p.userId}</div>
          <div class="radar-player-stats">
            <span class="radar-stat-badge radar-stat-damage"title="Боевой урон"> <span class="radar-val-damage">${d.dmgStr}</span></span>
            <span class="radar-stat-badge radar-stat-auth" title="Авторитет"><img src="/static/assets/icons/authority.webp" class="radar-stat-icon" alt="Авторитет"> <span class="radar-val-auth">${d.authStr}</span></span>
            <span class="radar-stat-badge radar-stat-weapon" title="Урон ядом"><img src="/static/assets/icons/poison.webp" class="radar-weapon-icon" alt="Яд"> <span class="radar-val-poison">${d.poisonVal}</span></span>
            <span class="radar-stat-badge radar-stat-weapon" title="Урон самопалом"><img src="/static/assets/icons/gunshot.webp" class="radar-weapon-icon" alt="Самопал"> <span class="radar-val-gunshot">${d.gunshotVal}</span></span>
            <span class="radar-stat-badge radar-stat-weapon" title="Урон финкой"><img src="/static/assets/icons/knife.webp" class="radar-weapon-icon" alt="Финка"> <span class="radar-val-knife">${d.knifeVal}</span></span>
            ${d.talentsBadge}
          </div>
        </div>
      </div>
      <div class="radar-player-action" data-status="${d.friendStatus}">
        ${d.actionBtn}
      </div>
    `;

    bindFriendshipButtons(row);
    frag.appendChild(row);
  });
  container.replaceChildren(frag);
}

function bindFriendshipButtons(parentEl) {
  parentEl.querySelectorAll(".btn-add-friend").forEach(btn => {
    btn.addEventListener("click", async (e) => {
      e.stopPropagation();
      const userId = btn.getAttribute("data-user-id");
      const nickname = btn.getAttribute("data-nickname");
      if (!userId) return;
      await sendFriendRequestSingle(userId, nickname, btn);
    });
  });
}

async function sendFriendRequestSingle(userId, nickname, btnEl) {
  btnEl.disabled = true;
  btnEl.textContent = "Отправка...";

  try {
    const res = await apiFetch("/actions/friendship/send", {
      method: "POST",
      body: JSON.stringify({ toUserId: Number(userId), nickname: nickname, source: "radar" }),
    });

    if (res.success) {
      btnEl.className = "btn btn-sm btn-friend-sent";
      btnEl.textContent = "Отправлено";
      showToast(`Заявка отправлена игроку ${nickname || userId}!`, "success");
      await loadSafetyStatus();
    } else {
      btnEl.disabled = false;
      btnEl.textContent = "+ В друзья";
      showToast(res.message || "Не удалось отправить заявку", "warning");
      await loadSafetyStatus();
    }
  } catch (err) {
    btnEl.disabled = false;
    btnEl.textContent = "+ В друзья";
    showToast(`Ошибка: ${err.message}`, "error");
    await loadSafetyStatus();
  }
}

// --- Batch Friend Request ---
async function startRadarBatchAdd() {
  if (batchInProgress) return;

  const candidates = radarPlayers.filter(p => p.friendStatus !== "friend" && p.friendStatus !== "sent");
  if (candidates.length === 0) {
    showToast("Все найденные игроки уже в друзьях или заявка отправлена", "info");
    return;
  }

  const batchBtn = document.getElementById("btn-radar-add-batch");
  const stopBtn = document.getElementById("btn-radar-stop-batch");
  const progressBox = document.getElementById("radar-batch-progress-box");
  const progressFill = document.getElementById("radar-batch-progress-fill");
  const progressLabel = document.getElementById("radar-batch-progress-label");

  const toSend = candidates.slice(0, 15);
  batchInProgress = true;
  stopBatchRequested = false;

  if (batchBtn) batchBtn.style.display = "none";
  if (stopBtn) stopBtn.style.display = "inline-flex";
  if (progressBox) progressBox.style.display = "block";
  if (progressFill) progressFill.style.width = "0%";
  if (progressLabel) progressLabel.textContent = `Отправка 0/${toSend.length}...`;

  let sentCount = 0;
  let failedCount = 0;

  for (let i = 0; i < toSend.length; i++) {
    if (stopBatchRequested) {
      showToast("Пакетная отправка остановлена пользователем", "info");
      break;
    }

    const p = toSend[i];
    const pct = Math.round((i / toSend.length) * 100);
    if (progressFill) progressFill.style.width = `${pct}%`;
    if (progressLabel) progressLabel.textContent = `Отправка ${i + 1}/${toSend.length} (${p.nickname || p.userId})...`;

    const playerRow = document.getElementById(`radar-player-${p.userId}`);
    const btn = playerRow?.querySelector(".btn-add-friend");
    if (btn) {
      btn.disabled = true;
      btn.textContent = "Отправка...";
    }

    try {
      const res = await apiFetch("/actions/friendship/send", {
        method: "POST",
        body: JSON.stringify({ toUserId: Number(p.userId), nickname: p.nickname, source: "radar_batch" }),
      });

      if (res.success) {
        sentCount++;
        p.friendStatus = "sent";
        if (btn) {
          btn.className = "btn btn-sm btn-friend-sent";
          btn.textContent = "Отправлено";
        }
      } else {
        failedCount++;
        if (btn) {
          btn.disabled = false;
          btn.textContent = "+ В друзья";
        }
        if (res.message && (res.message.includes("лимит") || res.message.includes("limit"))) {
          showToast("Достигнут игровой лимит друзей!", "warning");
          break;
        }
      }
    } catch (err) {
      failedCount++;
      if (btn) {
        btn.disabled = false;
        btn.textContent = "+ В друзья";
      }
      if (err.message && err.message.includes("429")) {
        showToast("Rate limit игрового сервера. Остановка.", "warning");
        break;
      }
    }

    if (i < toSend.length - 1 && !stopBatchRequested) {
      const delay = 1500 + Math.random() * 1000;
      await new Promise(r => setTimeout(r, delay));
    }
  }

  if (progressFill) progressFill.style.width = "100%";
  if (progressLabel) progressLabel.textContent = `Готово! Отправлено: ${sentCount}, Ошибок: ${failedCount}`;

  showToast(`Пакетная отправка завершена: отправлено ${sentCount} заявок`, sentCount > 0 ? "success" : "info");

  batchInProgress = false;
  if (batchBtn) batchBtn.style.display = "inline-flex";
  if (stopBtn) stopBtn.style.display = "none";
  setTimeout(() => {
    if (!batchInProgress && progressBox) progressBox.style.display = "none";
  }, 4000);

  await loadSafetyStatus();
}

// --- Subview 4: Импорт текста рейда ---
async function parseRaidText() {
  const input = document.getElementById("import-raid-text");
  const container = document.getElementById("import-results-container");
  const btn = document.getElementById("btn-parse-raid-text");
  if (!input || !container) return;

  const text = (input.value || "").trim();
  if (!text) {
    showToast("Вставьте текст поста с рейдом", "warning");
    return;
  }

  btn.disabled = true;
  btn.textContent = "Распознавание...";

  try {
    const res = await apiFetch("/raids/parse-text", {
      method: "POST",
      body: JSON.stringify({ text: text }),
    });

    const parsed = res.result || {};
    const participants = parsed.participants || [];

    if (participants.length === 0) {
      container.style.display = "block";
      container.innerHTML = '<div class="card" style="padding: 16px; text-align: center; color: var(--muted-foreground); font-size: 12px;">Не удалось распознать участников или ID игроков из текста</div>';
      return;
    }

    container.style.display = "block";
    let partHtml = "";
    participants.forEach(p => {
      let actionBtn = "";
      if (p.friendStatus === "friend") {
        actionBtn = '<button class="btn btn-sm btn-friend-added"disabled> В друзьях</button>';
      } else if (p.friendStatus === "sent") {
        actionBtn = '<button class="btn btn-sm btn-friend-sent"disabled> Заявка</button>';
      } else {
        actionBtn = `<button class="btn btn-primary btn-sm btn-add-friend" data-user-id="${escapeHtml(p.userId)}" data-nickname="${escapeHtml(p.nickname || '')}">+ В друзья</button>`;
      }

      const dmgStr = p.declaredDamageText || (p.claimedDamage ? formatNum(p.claimedDamage) : (p.declaredDamage ? formatNum(p.declaredDamage) : "-"));

      partHtml += `
        <div class="raid-participant-item">
          <div style="display: flex; align-items: center; gap: 8px; min-width: 0; flex: 1;">
            <div style="font-size: 12px; font-weight: 600; color: #fff;">${escapeHtml(p.nickname || 'Участник')}</div>
            <div style="font-size: 10px; color: var(--muted-foreground); font-family: monospace;">${p.userId}</div>
            <div style="font-size: 11px; color: #fbbf24; font-weight: 700;"> ${dmgStr}</div>
          </div>
          <div>${actionBtn}</div>
        </div>
      `;
    });

    container.innerHTML = `
      <div class="card" style="padding: 12px;">
        <div class="card-header-row" style="margin-bottom: 8px;">
          <div>
            <div class="card-title">${parsed.title || "Распознанный рейд"}</div>
            <div class="card-subtitle">Распознано участников: ${participants.length}</div>
          </div>
          <button id="btn-import-add-all"class="btn btn-primary btn-sm"> Добавить всех подходящих</button>
        </div>
        <div class="raid-participants-list">
          ${partHtml}
        </div>
      </div>
    `;

    bindFriendshipButtons(container);

    // Bind batch add for import
    document.getElementById("btn-import-add-all")?.addEventListener("click", async () => {
      const candidates = participants.filter(p => p.friendStatus !== "friend" && p.friendStatus !== "sent");
      if (candidates.length === 0) {
        showToast("Все участники уже добавлены или в друзьях", "info");
        return;
      }
      const uids = candidates.map(c => Number(c.userId));
      showToast(`Отправка заявок (${uids.length} чел)...`, "info");
      try {
        const batchRes = await apiFetch("/actions/friendship/send-batch", {
          method: "POST",
          body: JSON.stringify({ userIds: uids, maxCount: 15, source: "import" }),
        });
        showToast(`Отправлено: ${batchRes.sentCount}, пропущено: ${batchRes.skippedCount}`, "success");
        candidates.forEach(c => {
          c.friendStatus = "sent";
        });
        container.querySelectorAll(".btn-add-friend").forEach(b => {
          b.className = "btn btn-sm btn-friend-sent";
          b.textContent = "Заявка";
        });
        await loadSafetyStatus();
      } catch (err) {
        showToast(`Ошибка пакетной отправки: ${err.message}`, "error");
      }
    });

  } catch (err) {
    showToast(`Ошибка парсинга: ${err.message}`, "error");
  } finally {
    btn.disabled = false;
    btn.textContent = "Распознавать участников";
  }
}

// --- Subview 4: Импорт текста рейда ---
async function parseRaidText() {
  const input = document.getElementById("import-raid-text");
  const container = document.getElementById("import-results-container");
  const btn = document.getElementById("btn-parse-raid-text");
  if (!input || !container) return;

  const text = (input.value || "").trim();
  if (!text) {
    showToast("Вставьте текст поста с рейдом", "warning");
    return;
  }

  btn.disabled = true;
  btn.textContent = "Распознавание...";

  try {
    const res = await apiFetch("/raids/parse-text", {
      method: "POST",
      body: JSON.stringify({ text: text }),
    });

    const parsed = res.result || {};
    const participants = parsed.participants || [];

    if (participants.length === 0) {
      container.style.display = "block";
      container.innerHTML = '<div class="card" style="padding: 16px; text-align: center; color: var(--muted-foreground); font-size: 12px;">Не удалось распознать участников или ID игроков из текста</div>';
      return;
    }

    container.style.display = "block";
    let partHtml = "";
    participants.forEach(p => {
      let actionBtn = "";
      if (p.friendStatus === "friend") {
        actionBtn = '<button class="btn btn-sm btn-friend-added"disabled> В друзьях</button>';
      } else if (p.friendStatus === "sent") {
        actionBtn = '<button class="btn btn-sm btn-friend-sent"disabled> Заявка</button>';
      } else {
        actionBtn = `<button class="btn btn-primary btn-sm btn-add-friend" data-user-id="${escapeHtml(p.userId)}" data-nickname="${escapeHtml(p.nickname || '')}">+ В друзья</button>`;
      }
    });

  } catch (err) {
    showToast(`Ошибка парсинга: ${err.message}`, "error");
  } finally {
    btn.disabled = false;
    btn.textContent = "Распознавать участников";
  }
}

// --- Subview 4: Импорт текста рейда ---
async function parseRaidText() {
  const input = document.getElementById("import-raid-text");
  const container = document.getElementById("import-results-container");
  const btn = document.getElementById("btn-parse-raid-text");
  if (!input || !container) return;

  const text = (input.value || "").trim();
  if (!text) {
    showToast("Вставьте текст поста с рейдом", "warning");
    return;
  }

  btn.disabled = true;
  btn.textContent = "Распознавание...";

  try {
    const res = await apiFetch("/raids/parse-text", {
      method: "POST",
      body: JSON.stringify({ text: text }),
    });

    const parsed = res.result || {};
    const participants = parsed.participants || [];

    if (participants.length === 0) {
      container.style.display = "block";
      container.innerHTML = '<div class="card" style="padding: 16px; text-align: center; color: var(--muted-foreground); font-size: 12px;">Не удалось распознать участников или ID игроков из текста</div>';
      return;
    }

    container.style.display = "block";
    let partHtml = "";
    participants.forEach(p => {
      let actionBtn = "";
      if (p.friendStatus === "friend") {
        actionBtn = '<button class="btn btn-sm btn-friend-added"disabled> В друзьях</button>';
      } else if (p.friendStatus === "sent") {
        actionBtn = '<button class="btn btn-sm btn-friend-sent"disabled> Заявка</button>';
      } else {
        actionBtn = `<button class="btn btn-primary btn-sm btn-add-friend" data-user-id="${escapeHtml(p.userId)}" data-nickname="${escapeHtml(p.nickname || '')}">+ В друзья</button>`;
      }

      const dmgStr = p.declaredDamageText || (p.claimedDamage ? formatNum(p.claimedDamage) : (p.declaredDamage ? formatNum(p.declaredDamage) : "-"));

      partHtml += `
        <div class="raid-participant-item">
          <div style="display: flex; align-items: center; gap: 8px; min-width: 0; flex: 1;">
            <div style="font-size: 12px; font-weight: 600; color: #fff;">${escapeHtml(p.nickname || 'Участник')}</div>
            <div style="font-size: 10px; color: var(--muted-foreground); font-family: monospace;">${p.userId}</div>
            <div style="font-size: 11px; color: #fbbf24; font-weight: 700;"> ${dmgStr}</div>
          </div>
          <div>${actionBtn}</div>
        </div>
      `;
    });

    container.innerHTML = `
      <div class="card" style="padding: 12px;">
        <div class="card-header-row" style="margin-bottom: 8px;">
          <div>
            <div class="card-title">${parsed.title || "Распознанный рейд"}</div>
            <div class="card-subtitle">Распознано участников: ${participants.length}</div>
          </div>
          <button id="btn-import-add-all"class="btn btn-primary btn-sm"> Добавить всех подходящих</button>
        </div>
        <div class="raid-participants-list">
          ${partHtml}
        </div>
      </div>
    `;

    bindFriendshipButtons(container);

    // Bind batch add for import
    document.getElementById("btn-import-add-all")?.addEventListener("click", async () => {
      const candidates = participants.filter(p => p.friendStatus !== "friend" && p.friendStatus !== "sent");
      if (candidates.length === 0) {
        showToast("Все участники уже добавлены или в друзьях", "info");
        return;
      }
      const uids = candidates.map(c => Number(c.userId));
      showToast(`Отправка заявок (${uids.length} чел)...`, "info");
      try {
        const batchRes = await apiFetch("/actions/friendship/send-batch", {
          method: "POST",
          body: JSON.stringify({ userIds: uids, maxCount: 15, source: "import" }),
        });
        showToast(`Отправлено: ${batchRes.sentCount}, пропущено: ${batchRes.skippedCount}`, "success");
        // Update statuses
        candidates.forEach(c => {
          c.friendStatus = "sent";
        });
        container.querySelectorAll(".btn-add-friend").forEach(b => {
          b.className = "btn btn-sm btn-friend-sent";
          b.textContent = "Заявка";
        });
      } catch (err) {
        showToast(`Ошибка пакетной отправки: ${err.message}`, "error");
      }
    });

  } catch (err) {
    showToast(`Ошибка парсинга: ${err.message}`, "error");
  } finally {
    btn.disabled = false;
    btn.textContent = "Распознать участников";
  }
}

if (typeof navigator !== "undefined" && "serviceWorker" in navigator) {
  window.addEventListener("load", () => {
    try {
      navigator.serviceWorker.register("sw.js").catch(() => { });
    } catch (e) { }
  });
}

// ============================================================================
// POKER, FARTOVY, WHEEL OF FORTUNE & ZARUBY
// ============================================================================

const FARTOVY_REGEN_INTERVAL_SEC = 5760;
let _fartovyNextMatchAtMs = null;
let _fartovyCurrentGreen = 0;
let _fartovyCapGreen = 15;
let _fartovyCountdownTimer = null;
let _fartovyZeroSyncAtMs = 0;

function formatGreenMatchTimer(secondsLeft) {
  const s = Math.max(0, Math.floor(Number(secondsLeft) || 0));
  const h = Math.floor(s / 3600);
  const m = Math.floor((s % 3600) / 60);
  const sec = s % 60;
  return `(+1 через ${String(h).padStart(2, "0")}:${String(m).padStart(2, "0")}:${String(sec).padStart(2, "0")})`;
}

function updateFartovyCountdownDom() {
  const homeTimerEl = document.getElementById("home-fartovy-green-timer");
  const secTimerEl = document.getElementById("fartovy-regen-timer");
  if (_fartovyCurrentGreen >= _fartovyCapGreen) {
    setTextIfChanged(homeTimerEl, "Максимум");
    setTextIfChanged(secTimerEl, "Максимум (15/15)");
    return;
  }
  if (!_fartovyNextMatchAtMs) {
    setTextIfChanged(homeTimerEl, "Зелёные спички");
    setTextIfChanged(secTimerEl, "Ожидание...");
    return;
  }
  const nowMs = typeof getSyncedNowMs === "function" ? getSyncedNowMs() : Date.now();
  let leftSec = Math.floor((_fartovyNextMatchAtMs - nowMs) / 1000);
  if (leftSec <= 0) {
    _fartovyCurrentGreen = Math.min(_fartovyCapGreen, _fartovyCurrentGreen + 1);
    setTextIfChanged(document.getElementById("home-fartovy-green"), `${_fartovyCurrentGreen}/${_fartovyCapGreen}`);
    if (_fartovyCurrentGreen < _fartovyCapGreen) {
      _fartovyNextMatchAtMs = nowMs + FARTOVY_REGEN_INTERVAL_SEC * 1000;
      leftSec = FARTOVY_REGEN_INTERVAL_SEC;
    } else {
      _fartovyNextMatchAtMs = null;
      setTextIfChanged(homeTimerEl, "Максимум");
      setTextIfChanged(secTimerEl, "Максимум (15/15)");
    }
    if (Date.now() - _fartovyZeroSyncAtMs > 2500) {
      _fartovyZeroSyncAtMs = Date.now();
      if (typeof loadProfile === "function") {
        Promise.resolve(loadProfile({ force: true })).catch(() => { });
      }
    }
    if (_fartovyCurrentGreen >= _fartovyCapGreen) return;
  }
  const formatted = formatGreenMatchTimer(leftSec);
  setTextIfChanged(homeTimerEl, formatted);
  setTextIfChanged(secTimerEl, formatted);
}

function startFartovyCountdownTimer() {
  // Обслуживается единым глобальным 1-секундным тикером tickAllTimers()
  updateFartovyCountdownDom();
}

function renderHomeGameResources(res) {
  if (!res || typeof res !== "object") return;
  if (res.poker_chips !== undefined) {
    setTextIfChanged(document.getElementById("home-poker-chips"), Number(res.poker_chips || 0));
  }
  if (res.fartovy_green !== undefined || res.fartovy_cap !== undefined) {
    _fartovyCurrentGreen = Number(res.fartovy_green ?? _fartovyCurrentGreen);
    _fartovyCapGreen = Number(res.fartovy_cap ?? _fartovyCapGreen ?? 15) || 15;
    setTextIfChanged(document.getElementById("home-fartovy-green"), `${_fartovyCurrentGreen}/${_fartovyCapGreen}`);
  }
  if (res.next_green_match_at) {
    const parsed = Date.parse(res.next_green_match_at);
    if (!Number.isNaN(parsed)) _fartovyNextMatchAtMs = parsed;
  } else if (res.energy_ts_utc && _fartovyCurrentGreen < _fartovyCapGreen) {
    const baseMs = Date.parse(res.energy_ts_utc);
    if (!Number.isNaN(baseMs)) _fartovyNextMatchAtMs = baseMs + FARTOVY_REGEN_INTERVAL_SEC * 1000;
  }
  if (res.fartovy_red !== undefined) {
    setTextIfChanged(document.getElementById("home-fartovy-red"), Number(res.fartovy_red || 0));
  }
  if (res.wheel_tickets !== undefined) {
    setTextIfChanged(document.getElementById("home-wheel-tickets"), Number(res.wheel_tickets || 0));
  }
  updateFartovyCountdownDom();
  startFartovyCountdownTimer();
}

function renderRoutineGameBadges(res) {
  if (!res || typeof res !== "object") return;
  if (res.poker_chips !== undefined) {
    setTextIfChanged(document.getElementById("routine-poker-status"), `Фишки: ${Number(res.poker_chips || 0)} | Ур. ${Number(res.poker_level || 0)}`);
  }
  if (res.fartovy_green !== undefined) {
    setTextIfChanged(document.getElementById("routine-fartovy-status"), `Спички: ${Number(res.fartovy_green || 0)}/${Number(res.fartovy_cap || 15)} | Фриспины: ${Number(res.fartovy_free_spins || 0)}`);
  }
  if (res.zaruby_completed !== undefined || res.zaruby_total !== undefined) {
    const comp = Number(res.zaruby_completed || 0);
    const total = Number(res.zaruby_total || 8) || 8;
    const pct = Math.round((comp / total) * 100);
    setTextIfChanged(document.getElementById("routine-zaruby-progress"), `Задания: ${comp}/${total} (${pct}%)`);
  }
}

function formatPokerCardLabel(card) {
  if (!card) return "?";
  if (typeof card === "string") return card;
  const ranks = { 11: "J", 12: "Q", 13: "K", 14: "A", 1: "A" };
  const suits = { spades: "", hearts: "", diamonds: "", clubs: "", S: "", H: "", D: "", C: "" };
  const r = ranks[card.rank] || card.rank || card.value || "?";
  const s = suits[card.suit] || card.suit || "";
  return `${r}${s}`;
}

function renderPokerState(data) {
  if (!data) return;
  const st = data.state || data;
  setTextIfChanged(document.getElementById("poker-level"), Number(st.level || 0));
  setTextIfChanged(document.getElementById("poker-total-hands"), Number(st.totalHands || 0));
  setTextIfChanged(document.getElementById("poker-chips"), Number(st.chips || 0));
  setTextIfChanged(document.getElementById("poker-pink-matches"), Number(st.pinkMatches || 0));
  const limit = Number(st.entry?.soapDailyLimit || 25);
  setTextIfChanged(document.getElementById("poker-soap-used"), `${Number(st.soapPlaysUsedToday || 0)}/${limit}`);

  const guardEl = document.getElementById("poker-guard-banner");
  if (guardEl) {
    if (data.guard_tripped) {
      guardEl.style.display = "block";
      setTextIfChanged(guardEl, `Защита Покера активирована: ${data.guard_reason || "предотвращена платная трата"}`);
    } else {
      guardEl.style.display = "none";
    }
  }

  const cardsRow = document.getElementById("poker-cards-row");
  const handStatus = document.getElementById("poker-hand-status");
  const solverHint = document.getElementById("poker-solver-hint");
  const cards = st.hand?.cards || st.cards || [];
  if (cardsRow) {
    if (cards.length) {
      cardsRow.innerHTML = cards.map(c => `<div class="poker-card-chip">${escapeHtml(formatPokerCardLabel(c))}</div>`).join("");
      setTextIfChanged(handStatus, st.handActive ? "Активная раздача" : "Последняя рука");
    } else {
      cardsRow.innerHTML = `<span style="font-size:12px;color:var(--muted-foreground);">Нажмите «Сыграть за фишку», чтобы начать бесплатную партию</span>`;
      setTextIfChanged(handStatus, st.handActive ? "Активная раздача" : "Нет активной раздачи");
    }
  }
  if (solverHint) {
    setTextIfChanged(solverHint, Number(st.level || 0) >= 20 ? "Умный решатель обмена карт активен (уровень >= 20)" : "Обмен карт откроется на 20 уровне покера");
  }

  const freeBtn = document.getElementById("btn-poker-play-free");
  if (freeBtn) freeBtn.disabled = Number(st.chips || 0) < 1;

  renderHomeGameResources({ poker_chips: Number(st.chips || 0), poker_level: Number(st.level || 0) });
  renderRoutineGameBadges({ poker_chips: Number(st.chips || 0), poker_level: Number(st.level || 0) });
}

async function loadPokerState() {
  try {
    const data = await apiFetch("/poker/state");
    if (data && data.success) renderPokerState(data);
  } catch (e) {
    console.warn("loadPokerState error:", e);
  }
}

function renderFartovyState(data) {
  if (!data) return;
  const st = data.parsed || data.state?.data?.state || data.state?.state || data.state || {};
  const green = Number(st.green_matches ?? st.slotsGrass ?? 0);
  const cap = Number(st.green_cap ?? st.energyRegenCap ?? 15) || 15;
  const red = Number(st.red_matches ?? st.slotsRed ?? 0);
  const freeSpins = Number(st.free_spins ?? st.freeSpins ?? 0);

  setTextIfChanged(document.getElementById("fartovy-level"), Number(st.level || 1));
  setTextIfChanged(document.getElementById("fartovy-bet"), Number(st.bet || 1));
  setTextIfChanged(document.getElementById("fartovy-green-matches"), `${green}/${cap}`);
  setTextIfChanged(document.getElementById("fartovy-red-matches"), red);
  setTextIfChanged(document.getElementById("fartovy-free-spins"), freeSpins);

  const guardEl = document.getElementById("fartovy-guard-banner");
  if (guardEl) {
    if (data.guard_tripped) {
      guardEl.style.display = "block";
      setTextIfChanged(guardEl, `Защита Фартового активирована: ${data.guard_reason || "предотвращена трата рублей"}`);
    } else {
      guardEl.style.display = "none";
    }
  }

  const bonusEl = document.getElementById("fartovy-bonus-banner");
  if (bonusEl) {
    if (st.bonus_active || st.bonusActive) {
      bonusEl.style.display = "block";
      setTextIfChanged(bonusEl, `Активен бонус Козёл! Осталось сундуков: ${Number(st.bonus_boxes_remaining ?? st.bonusBoxesRemaining ?? 0)}`);
    } else {
      bonusEl.style.display = "none";
    }
  }

  const spinBtn = document.getElementById("btn-fartovy-spin");
  if (spinBtn) spinBtn.disabled = green <= 0 && freeSpins <= 0;

  renderHomeGameResources({
    fartovy_green: green,
    fartovy_cap: cap,
    fartovy_red: red,
    fartovy_free_spins: freeSpins,
    next_green_match_at: st.next_green_match_at || null,
    energy_ts_utc: st.energyTsUtc || st.energy_ts_utc || null,
  });
  renderRoutineGameBadges({
    fartovy_green: green,
    fartovy_cap: cap,
    fartovy_free_spins: freeSpins,
  });
}

async function loadFartovyState() {
  try {
    const data = await apiFetch("/fartovy/state");
    if (data && data.success) renderFartovyState(data);
  } catch (e) {
    console.warn("loadFartovyState error:", e);
  }
}

function renderWheelState(data) {
  if (!data) return;
  const st = data.parsed || data.state || {};
  const tickets = Number(st.tickets || 0);
  const blue = Number(st.blue_matches ?? st.blueMatches ?? 0);
  setTextIfChanged(document.getElementById("wheel-level"), Number(st.wheel_level ?? st.wheelLevel ?? 1));
  setTextIfChanged(document.getElementById("wheel-xp"), `${Number(st.wheel_xp ?? st.wheelXp ?? 0)}/${Number(st.wheel_xp_to_next ?? st.wheelXpToNext ?? 100)}`);
  setTextIfChanged(document.getElementById("wheel-jackpot"), Number(st.jackpot_bank ?? st.jackpotBank ?? 0));
  setTextIfChanged(document.getElementById("wheel-tickets"), tickets);
  setTextIfChanged(document.getElementById("wheel-blue-matches"), blue);

  const winner = st.last_jackpot_winner || st.lastJackpotWinner;
  const winnerEl = document.getElementById("wheel-winner-info");
  if (winnerEl) {
    setTextIfChanged(winnerEl, winner && winner.name ? `Последний джекпот: ${winner.name} (${winner.amount || 0})` : "Джекпот ждёт победителя");
  }

  const tattooSet = st.tattoo_set || st.tattooSet;
  const tattooEl = document.getElementById("wheel-tattoo-set");
  if (tattooEl) {
    setTextIfChanged(tattooEl, tattooSet ? `Набор наколок: ${tattooSet.name || tattooSet.id || "доступен"}` : "");
  }

  const slotsEl = document.getElementById("wheel-slots-list");
  const slots = st.slots || [];
  if (slotsEl) {
    slotsEl.innerHTML = slots.map(s => `<div class="wheel-slot-pill">${escapeHtml(s.title || s.name || s.kind || "Сектор")} ${s.amount ? `(${s.amount})` : ""}</div>`).join("");
  }

  const spinBtn = document.getElementById("btn-wheel-spin");
  if (spinBtn) spinBtn.disabled = tickets < 1;

  renderHomeGameResources({ wheel_tickets: tickets });
}

async function loadWheelState() {
  try {
    const data = await apiFetch("/wheel/state");
    if (data && data.success) renderWheelState(data);
  } catch (e) {
    console.warn("loadWheelState error:", e);
  }
}

let _zarubySelectedTaskId = null;
let _zarubyLastState = null;
let _zarubyZeroRefetchAtMs = 0;

function _formatZarubyHMS(sec) {
  if (typeof formatCountdown === "function") return formatCountdown(sec);
  const s = Math.max(0, Math.floor(Number(sec) || 0));
  const h = Math.floor(s / 3600);
  const m = Math.floor((s % 3600) / 60);
  const rem = s % 60;
  return `${String(h).padStart(2, "0")}:${String(m).padStart(2, "0")}:${String(rem).padStart(2, "0")}`;
}

function _updateZarubyTimerTick() {
  const timerEl = document.getElementById("zaruby-timer");
  if (!timerEl || !_zarubyLastState || !_zarubyLastState.active || !_zarubyLastState.end_unix) {
    if (timerEl) timerEl.style.display = "none";
    return;
  }
  const nowSec = typeof getSyncedNowSec === "function" ? getSyncedNowSec() : Math.floor(Date.now() / 1000);
  const left = Math.max(0, Number(_zarubyLastState.end_unix) - nowSec);
  timerEl.style.display = "inline-flex";
  const zarubyText = _formatZarubyHMS(left);
  if (typeof updateSplitFlapTimer === "function") {
    updateSplitFlapTimer(timerEl, "До конца", left, zarubyText);
  } else {
    setTextIfChanged(timerEl, zarubyText);
  }
  if (left <= 0 && (Date.now() - _zarubyZeroRefetchAtMs) > 15000 && typeof loadZarubyState === "function") {
    _zarubyZeroRefetchAtMs = Date.now();
    loadZarubyState();
  }
}

function _renderZarubySelectedDetail(task) {
  const detailEl = document.getElementById("zaruby-selected-detail");
  if (!detailEl) return;
  if (!task) {
    detailEl.innerHTML = `<div style="font-size:12px;color:var(--muted-foreground);">Выберите задание ниже для просмотра деталей</div>`;
    return;
  }
  const cur = Number(task.current ?? 0);
  const need = Math.max(1, Number(task.target ?? 1));
  const done = Boolean(task.completed || cur >= need);
  const pct = Math.min(100, Math.round((cur / need) * 100));
  const cls = task.classification || "unknown";
  const tag = cls === "safe_auto" ? "Авто" : cls === "skip_damage" ? "Урон (пропуск)" : cls === "skip_paid" ? "Платное (пропуск)" : cls === "skip_energy_conflict" ? "Энергия (пауза)" : "Ручное";
  const iconFile = task.icon || "zaruba_i_avtoritet.webp";
  const soapHint = (!done && Number(task.skip_soap_cost || 0) > 0) ? ` • Пропуск: ${task.skip_soap_cost} мыла` : "";

  detailEl.innerHTML = `
    <div style="display:flex;align-items:center;gap:10px;">
      <img src="${resolveAppAssetUrl(`/static/assets/icons/${iconFile}`)}" class="zaruby-task-tile-icon" alt="">
      <div style="flex:1;min-width:0;">
        <div style="font-size:13px;font-weight:700;color:#fff;line-height:1.3;">${escapeHtml(task.title || `Задание #${task.type || ""}`)}</div>
        <div style="font-size:11px;color:${done ? "#4ade80" : "#93c5fd"};margin-top:2px;">${done ? "Выполнено" : tag}${escapeHtml(soapHint)}</div>
      </div>
      <div style="font-size:12px;font-weight:700;color:#fbbf24;white-space:nowrap;">${formatNum(cur)} / ${formatNum(need)}</div>
    </div>
    <div class="zaruby-mini-bar" style="margin-top:8px;height:7px;">
      <div class="zaruby-mini-bar-fill" style="width:${pct}%;${done ? "background:#4ade80;" : ""}"></div>
    </div>
  `;
}

function renderZarubyState(data) {
  if (!data) return;
  // Поддержка нормализованного data.state (актуальный бэкенд) и legacy data.parsed
  const st = (data.state && typeof data.state.level !== "undefined") ? data.state : (data.parsed || data.state || {});
  _zarubyLastState = st;

  setTextIfChanged(document.getElementById("zaruby-level"), Number(st.level ?? st.progress?.level ?? 0));
  setTextIfChanged(document.getElementById("zaruby-signets"), Number(st.signets ?? st.balances?.signet ?? 0));
  setTextIfChanged(document.getElementById("zaruby-ore"), Number(st.ore_signet ?? st.balances?.ore_signet ?? 0));
  setTextIfChanged(document.getElementById("zaruby-reward-signets"), Number(st.reward_signet ?? 10));

  const isActive = Boolean(st.active);
  const banner = document.getElementById("zaruby-active-banner");
  const claimBtn = document.getElementById("btn-zaruby-claim");
  const startBtn = document.getElementById("btn-zaruby-start");
  const tasksList = document.getElementById("zaruby-tasks-list");
  const lbList = document.getElementById("zaruby-leaderboard-list");

  const tasks = Array.isArray(st.tasks) ? st.tasks : (Array.isArray(st.active?.tasks) ? st.active.tasks : []);
  const completed = Number(st.completed_count ?? tasks.filter(t => t.completed).length);
  const total = Number(st.total_count ?? (tasks.length || 8));
  const pct = Number.isFinite(Number(st.overall_pct)) ? Number(st.overall_pct) : Math.round((completed / Math.max(1, total)) * 100);
  setTextIfChanged(document.getElementById("zaruby-tasks-progress"), `${completed}/${total} (${pct}%)`);
  renderRoutineGameBadges({ zaruby_completed: completed, zaruby_total: total });

  if (banner) {
    if (isActive) {
      const modeTitle = st.tier_title || `режим ${st.mode || "?"}`;
      setTextIfChanged(banner, `Активная заруба: ${modeTitle} • Выполнено: ${completed}/${total} (${pct}%)`);
    } else {
      setTextIfChanged(banner, "Нет активной зарубы — выберите сложность и запустите");
    }
  }
  if (startBtn) startBtn.disabled = isActive;
  if (claimBtn) claimBtn.style.display = st.can_claim ? "inline-flex" : "none";

  _updateZarubyTimerTick();

  if (tasksList) {
    if (tasks.length) {
      if (!_zarubySelectedTaskId || !tasks.some(t => String(t.taskId) === String(_zarubySelectedTaskId))) {
        const firstPending = tasks.find(t => !t.completed && Number(t.current || 0) < Number(t.target || 1));
        _zarubySelectedTaskId = (firstPending || tasks[0]).taskId;
      }
      const selectedTask = tasks.find(t => String(t.taskId) === String(_zarubySelectedTaskId)) || tasks[0];
      _renderZarubySelectedDetail(selectedTask);

      tasksList.innerHTML = tasks.map((t, idx) => {
        const cur = Number(t.current ?? t.progress ?? 0);
        const need = Math.max(1, Number(t.target ?? t.need ?? 1));
        const done = Boolean(t.completed || cur >= need);
        const tPct = Math.min(100, Math.round((cur / need) * 100));
        const isSel = String(t.taskId) === String(selectedTask.taskId);
        const iconFile = t.icon || "zaruba_i_avtoritet.webp";
        return `
          <div class="zaruby-task-tile ${done ? "is-done" : ""} ${isSel ? "is-selected" : ""}" data-task-id="${escapeHtml(String(t.taskId ?? idx))}" title="${escapeHtml(t.title || "")}">
            ${done ? `<img src="${resolveAppAssetUrl("/static/assets/icons/zaruba_winIcon.webp")}" class="zaruby-task-done-badge" alt="${typeof renderUiIcon === 'function' ? renderUiIcon('check', 14) : ''}">` : ""}
            <img src="${resolveAppAssetUrl(`/static/assets/icons/${iconFile}`)}" class="zaruby-task-tile-icon" alt="">
            <div style="font-size:10px;color:${done ? "#4ade80" : "#e5e7eb"};font-weight:700;">${formatNum(cur)}/${formatNum(need)}</div>
            <div class="zaruby-mini-bar"><div class="zaruby-mini-bar-fill" style="width:${tPct}%;"></div></div>
          </div>
        `;
      }).join("");

      tasksList.querySelectorAll(".zaruby-task-tile").forEach(tile => {
        tile.addEventListener("click", () => {
          const tid = tile.getAttribute("data-task-id");
          _zarubySelectedTaskId = tid;
          const found = tasks.find(t => String(t.taskId) === String(tid));
          tasksList.querySelectorAll(".zaruby-task-tile").forEach(el => el.classList.remove("is-selected"));
          tile.classList.add("is-selected");
          _renderZarubySelectedDetail(found);
        });
      });
    } else {
      _renderZarubySelectedDetail(null);
      tasksList.innerHTML = `<div style="grid-column:1/-1;font-size:12px;color:var(--muted-foreground);">Задания появятся после старта зарубы</div>`;
    }
  }

  const participants = Array.isArray(st.leaderboard) ? st.leaderboard : (Array.isArray(st.active?.participants) ? st.active.participants : []);
  if (lbList) {
    lbList.innerHTML = participants.length
      ? participants.slice(0, 5).map((p, idx) => {
        const rank = Number(p.rank || idx + 1);
        const pPct = Number(p.progress_pct ?? p.progress ?? p.score ?? 0);
        const pctStr = `${pPct.toFixed(2)}%`;
        const barW = Math.max(2, Math.min(100, pPct));
        const selfCls = p.is_self ? "is-self" : "";
        return `
          <div class="zaruby-leader-row ${selfCls}">
            <div style="display:flex;justify-content:space-between;align-items:center;gap:8px;">
              <span style="font-size:12px;font-weight:${p.is_self ? "700" : "600"};color:${p.is_self ? "#fde68a" : "#fff"};">#${rank} ${escapeHtml(p.nickname || p.name || `Игрок ${p.userId || ""}`)}</span>
              <b style="font-size:12px;color:#fbbf24;">${pctStr}</b>
            </div>
            <div class="zaruby-mini-bar"><div class="zaruby-mini-bar-fill" style="width:${barW}%;"></div></div>
          </div>
        `;
      }).join("")
      : `<div style="font-size:12px;color:var(--muted-foreground);">Нет данных лидерборда</div>`;
  }
}

async function loadZarubyState() {
  try {
    const data = await apiFetch("/zaruby/state");
    if (data && data.success) renderZarubyState(data);
  } catch (e) {
    console.warn("loadZarubyState error:", e);
  }
}

document.getElementById("cfg-auto_zaruby_tier")?.addEventListener("change", async (ev) => {
  const tier = ev.target.value;
  try {
    await apiFetch("/config", { method: "PATCH", body: JSON.stringify({ auto_zaruby_tier: tier }) });
    showToast("Сложность Заруб сохранена", "info");
    refreshState();
  } catch (e) {
    showToast(`Ошибка сохранения: ${e.message}`, "error");
  }
});

document.getElementById("btn-refresh-poker")?.addEventListener("click", loadPokerState);
document.getElementById("btn-refresh-fartovy")?.addEventListener("click", loadFartovyState);
document.getElementById("btn-refresh-wheel")?.addEventListener("click", loadWheelState);
document.getElementById("btn-refresh-zaruby")?.addEventListener("click", loadZarubyState);

document.getElementById("btn-poker-play-free")?.addEventListener("click", async () => {
  try {
    const res = await apiFetch("/poker/play", { method: "POST", body: JSON.stringify({ mode: "chips", confirm_paid: false }) });
    showToast(res.message || "Партия в покер завершена", res.success ? "success" : "error");
    await loadPokerState();
  } catch (e) {
    showToast(`Ошибка покера: ${e.message}`, "error");
  }
});

document.getElementById("btn-poker-play-soap")?.addEventListener("click", () => {
  const modal = document.getElementById("poker-soap-modal");
  if (modal) modal.style.display = "flex";
});
document.getElementById("btn-poker-soap-cancel")?.addEventListener("click", () => {
  const modal = document.getElementById("poker-soap-modal");
  if (modal) modal.style.display = "none";
});
document.getElementById("btn-poker-soap-confirm")?.addEventListener("click", async () => {
  const modal = document.getElementById("poker-soap-modal");
  if (modal) modal.style.display = "none";
  try {
    const res = await apiFetch("/poker/play", { method: "POST", body: JSON.stringify({ mode: "soap", confirm_paid: true }) });
    showToast(res.message || "Партия за мыло завершена", res.success ? "success" : "error");
    await loadPokerState();
  } catch (e) {
    showToast(`Ошибка покера: ${e.message}`, "error");
  }
});

document.getElementById("btn-fartovy-spin")?.addEventListener("click", async () => {
  try {
    const res = await apiFetch("/fartovy/spin", { method: "POST", body: JSON.stringify({}) });
    showToast(res.message || "Спин выполнен", res.success ? "success" : "error");
    const reelsEl = document.getElementById("fartovy-reels");
    if (reelsEl && Array.isArray(res.reels)) {
      reelsEl.innerHTML = res.reels.map(r => `<div class="slot-reel-cell">${escapeHtml(String(r))}</div>`).join("");
    }
    await loadFartovyState();
  } catch (e) {
    showToast(`Ошибка Фартового: ${e.message}`, "error");
  }
});

document.getElementById("btn-wheel-spin")?.addEventListener("click", async () => {
  try {
    const res = await apiFetch("/wheel/spin", { method: "POST", body: JSON.stringify({}) });
    showToast(res.message || "Колесо прокручено", res.success ? "success" : "error");
    setTextIfChanged(document.getElementById("wheel-last-result"), res.message || "");
    await loadWheelState();
  } catch (e) {
    showToast(`Ошибка колеса: ${e.message}`, "error");
  }
});

document.getElementById("btn-zaruby-start")?.addEventListener("click", async () => {
  const tier = document.getElementById("zaruby-start-tier")?.value || "pacan";
  try {
    const res = await apiFetch("/zaruby/start", { method: "POST", body: JSON.stringify({ tier }) });
    showToast(res.message || "Заруба запущена", res.success ? "success" : "error");
    await loadZarubyState();
  } catch (e) {
    showToast(`Ошибка Заруб: ${e.message}`, "error");
  }
});

document.getElementById("btn-zaruby-claim")?.addEventListener("click", async () => {
  try {
    const res = await apiFetch("/zaruby/claim", { method: "POST", body: JSON.stringify({}) });
    showToast(res.message || "Награда получена", res.success ? "success" : "error");
    await loadZarubyState();
  } catch (e) {
    showToast(`Ошибка получения награды: ${e.message}`, "error");
  }
});

let _menyalaLastState = null;
let _menyalaZeroRefetchAtMs = 0;

function _formatMenyalaCountdown(targetTsSec) {
  const target = Number(targetTsSec || 0);
  if (!target) return "—";
  const nowSec = typeof getSyncedNowSec === "function" ? getSyncedNowSec() : Math.floor(Date.now() / 1000);
  const diff = Math.max(0, target - nowSec);
  if (typeof formatCountdown === "function") return formatCountdown(diff);
  const d = Math.floor(diff / 86400);
  const rem = diff % 86400;
  const h = Math.floor(rem / 3600);
  const m = Math.floor((rem % 3600) / 60);
  const s = rem % 60;
  const hms = `${String(h).padStart(2, "0")}:${String(m).padStart(2, "0")}:${String(s).padStart(2, "0")}`;
  return d > 0 ? `${d}д ${hms}` : hms;
}

function _formatMskDateTooltip(tsSec) {
  const ts = Number(tsSec || 0);
  if (!ts) return "";
  try {
    const dt = new Date(ts * 1000 + 3 * 3600 * 1000);
    const dd = String(dt.getUTCDate()).padStart(2, "0");
    const mm = String(dt.getUTCMonth() + 1).padStart(2, "0");
    const hh = String(dt.getUTCHours()).padStart(2, "0");
    const min = String(dt.getUTCMinutes()).padStart(2, "0");
    return `${dd}.${mm} ${hh}:${min} МСК`;
  } catch (e) {
    return "";
  }
}

function _updateMenyalaTimerDom() {
  const timerEl = document.getElementById("menyala-timer");
  if (!timerEl || !_menyalaLastState) return;
  const nowSec = typeof getSyncedNowSec === "function" ? getSyncedNowSec() : Math.floor(Date.now() / 1000);
  const fmt = (sec) => {
    if (typeof formatCountdown === "function") return formatCountdown(sec);
    const s = Math.max(0, Math.floor(Number(sec) || 0));
    const d = Math.floor(s / 86400);
    const r = s % 86400;
    const hms = `${String(Math.floor(r / 3600)).padStart(2, "0")}:${String(Math.floor((r % 3600) / 60)).padStart(2, "0")}:${String(r % 60).padStart(2, "0")}`;
    return d > 0 ? `${d}д ${hms}` : hms;
  };
  if (_menyalaLastState.is_active && _menyalaLastState.departure_ts) {
    const left = Math.max(0, Number(_menyalaLastState.departure_ts) - nowSec);
    const mText = `До отъезда: ${fmt(left)}`;
    if (typeof updateSplitFlapTimer === "function") {
      updateSplitFlapTimer(timerEl, "До отъезда", left, mText);
    } else {
      setTextIfChanged(timerEl, mText);
    }
    const mskLabel = _menyalaLastState.departure_msk || _formatMskDateTooltip(_menyalaLastState.departure_ts);
    if (mskLabel) timerEl.title = `Отъезд: ${mskLabel} (в игре на иконке дни округляются вниз)`;
    if (left <= 0 && (Date.now() - _menyalaZeroRefetchAtMs) > 15000 && typeof loadMenyalaState === "function") {
      _menyalaZeroRefetchAtMs = Date.now();
      loadMenyalaState();
    }
  } else if (!_menyalaLastState.is_active && _menyalaLastState.next_arrival_ts) {
    const left = Math.max(0, Number(_menyalaLastState.next_arrival_ts) - nowSec);
    const mText = `Через: ${fmt(left)}`;
    if (typeof updateSplitFlapTimer === "function") {
      updateSplitFlapTimer(timerEl, "Через", left, mText);
    } else {
      setTextIfChanged(timerEl, mText);
    }
    const mskLabel = _menyalaLastState.next_arrival_msk || _formatMskDateTooltip(_menyalaLastState.next_arrival_ts);
    if (mskLabel) timerEl.title = `Приезд: ${mskLabel}`;
    if (left <= 0 && (Date.now() - _menyalaZeroRefetchAtMs) > 15000 && typeof loadMenyalaState === "function") {
      _menyalaZeroRefetchAtMs = Date.now();
      loadMenyalaState();
    }
  } else {
    if (typeof updateSplitFlapTimer === "function") {
      updateSplitFlapTimer(timerEl, "", null, "—");
    } else {
      setTextIfChanged(timerEl, "—");
    }
    timerEl.title = "";
  }
}

function renderMenyalaState(data) {
  if (!data || typeof data !== "object") return;
  if (data.server_now_ts) syncServerClock(data.server_now_ts);
  const st = data.state && typeof data.state.is_active !== "undefined" ? data.state : data;
  _menyalaLastState = st;

  const waitBox = document.getElementById("menyala-waiting-box");
  const activeBox = document.getElementById("menyala-active-box");
  const subEl = document.getElementById("menyala-subtitle");
  const promosGrid = document.getElementById("menyala-promos-grid");
  const exBox = document.getElementById("menyala-exchange-box");

  _updateMenyalaTimerDom();

  if (!st.is_active) {
    if (subEl) setTextIfChanged(subEl, "Ожидание приезда (каждую пятницу)");
    if (waitBox) {
      waitBox.style.display = "none";
      waitBox.innerHTML = "";
    }
    if (activeBox) activeBox.style.display = "none";
    return;
  }

  if (subEl) setTextIfChanged(subEl, `Меняла в зоне (${st.variant === "Cigarettes" ? "папиросы" : "сахар"})`);
  if (waitBox) waitBox.style.display = "none";
  if (activeBox) activeBox.style.display = "block";

  const promos = Array.isArray(st.promos) ? st.promos : [];
  if (promosGrid) {
    promosGrid.innerHTML = promos.map(p => {
      const claimed = Boolean(p.claimed);
      const isFree = Boolean(p.is_free || Number(p.price_rubles || 0) <= 0);
      const priceHtml = isFree
        ? `<span style="color:#4ade80;font-weight:700;">Бесплатно</span>`
        : `<span style="display:inline-flex;align-items:center;gap:4px;font-weight:700;color:#fde68a;">${formatNum(p.price_rubles)} <img src="${resolveAppAssetUrl("/static/assets/icons/rubles.webp")}" class="game-icon-xs" alt="руб."></span>`;
      const itemsHtml = (Array.isArray(p.items) ? p.items : []).map(it => {
        const iconPath = String(it.icon || "assets/icons/stash.webp").replace(/^\/+/, "");
        const iconUrl = resolveAppAssetUrl(`/static/${iconPath}`);
        return `<span class="menyala-loot-chip" title="${escapeHtml(it.label || it.key || "")}"><img src="${iconUrl}" class="game-icon-xs" alt="">+${formatNum(it.amount)}</span>`;
      }).join("");
      const btnLabel = claimed ? "Получено" : (isFree ? "Забрать" : "Купить");
      const btnCls = claimed ? "btn-secondary" : (isFree ? "btn-primary" : "btn-secondary");
      return `
        <div class="menyala-promo-card ${claimed ? "is-claimed" : ""}">
          <div>
            <div style="display:flex;justify-content:space-between;align-items:center;gap:6px;margin-bottom:6px;">
              <b style="font-size:12px;color:#fff;">${escapeHtml(p.title || p.id)}</b>
              <span style="font-size:11px;">${priceHtml}</span>
            </div>
            <div class="menyala-promo-items">${itemsHtml}</div>
          </div>
          <button type="button" class="btn ${btnCls} btn-sm btn-menyala-promo" data-promo-id="${escapeHtml(p.id)}" data-price="${Number(p.price_rubles || 0)}" data-title="${escapeHtml(p.title || p.id)}" ${claimed ? "disabled" : ""}>${btnLabel}</button>
        </div>
      `;
    }).join("");

    promosGrid.querySelectorAll(".btn-menyala-promo").forEach(btn => {
      btn.addEventListener("click", async () => {
        const promoId = btn.getAttribute("data-promo-id");
        const price = Number(btn.getAttribute("data-price") || 0);
        const title = btn.getAttribute("data-title") || promoId;
        if (price > 0 && typeof confirm === "function") {
          if (!confirm(`Купить набор «${title}» за ${price} руб.?`)) return;
        }
        btn.disabled = true;
        try {
          const res = await apiFetch("/menyala/promo/claim", {
            method: "POST",
            body: JSON.stringify({ promo_id: promoId }),
          });
          showToast(`Набор «${title}» получен!`, "success");
          if (res && res.state) renderMenyalaState(res.state);
          else await loadMenyalaState();
          refreshState();
        } catch (err) {
          showToast(`Ошибка Менялы: ${err.message}`, "error");
          btn.disabled = false;
        }
      });
    });
  }

  const exchanges = Array.isArray(st.exchanges) ? st.exchanges : [];
  if (exBox) {
    if (!exchanges.length) {
      exBox.innerHTML = "";
    } else {
      const fromLabels = { sugar: "сахара", cigarettes: "папирос" };
      const toLabels = { rubles: "Рубли", paper: "Бумага" };
      const toIcons = { rubles: "rubles.webp", paper: "paper.webp" };
      exBox.innerHTML = `
        <div style="font-size:12px;font-weight:700;color:#fff;margin-bottom:8px;">Обмен (Меняла)</div>
        <div style="display:flex;flex-wrap:wrap;gap:8px;align-items:center;">
          <select id="menyala-exchange-select" class="btn btn-secondary btn-sm" style="padding:5px 8px;">
            ${exchanges.map(ex => `<option value="${escapeHtml(ex.id)}" data-rate="${Number(ex.rate_from || 1)}" data-from="${escapeHtml(ex.from_resource)}">${escapeHtml(toLabels[ex.to_resource] || ex.to_resource)} (1 = ${formatNum(ex.rate_from)} ${escapeHtml(fromLabels[ex.from_resource] || ex.from_resource)})</option>`).join("")}
          </select>
          <input id="menyala-exchange-amount" type="number" min="1" value="1" class="btn btn-secondary btn-sm" style="width:76px;text-align:center;" />
          <span id="menyala-exchange-cost" style="font-size:11px;color:var(--muted-foreground);"></span>
          <button id="btn-menyala-exchange" type="button" class="btn btn-primary btn-sm">Обменять</button>
        </div>
      `;
      const selEl = document.getElementById("menyala-exchange-select");
      const amtEl = document.getElementById("menyala-exchange-amount");
      const costEl = document.getElementById("menyala-exchange-cost");
      const updateCost = () => {
        const opt = selEl?.selectedOptions?.[0];
        const rate = Number(opt?.getAttribute("data-rate") || 1);
        const fromKey = opt?.getAttribute("data-from") || "sugar";
        const amt = Math.max(1, parseInt(amtEl?.value || "1", 10) || 1);
        if (costEl) costEl.textContent = `Цена: ${formatNum(amt * rate)} ${fromLabels[fromKey] || fromKey}`;
      };
      selEl?.addEventListener("change", updateCost);
      amtEl?.addEventListener("input", updateCost);
      updateCost();

      document.getElementById("btn-menyala-exchange")?.addEventListener("click", async () => {
        const exId = selEl?.value;
        const amt = Math.max(1, parseInt(amtEl?.value || "1", 10) || 1);
        try {
          const res = await apiFetch("/menyala/exchange", {
            method: "POST",
            body: JSON.stringify({ exchange_id: exId, amount: amt }),
          });
          showToast("Обмен выполнен!", "success");
          if (res && res.state) renderMenyalaState(res.state);
          else await loadMenyalaState();
          refreshState();
        } catch (err) {
          showToast(`Ошибка обмена: ${err.message}`, "error");
        }
      });
    }
  }
}

async function loadMenyalaState() {
  try {
    const data = await apiFetch("/menyala/state");
    if (data && data.success) renderMenyalaState(data);
  } catch (e) {
    console.warn("loadMenyalaState error:", e);
  }
}

document.getElementById("btn-refresh-menyala")?.addEventListener("click", loadMenyalaState);

if (typeof module !== "undefined" && module.exports) {
  module.exports = {
    formatGreenMatchTimer,
    renderHomeGameResources,
    renderPokerState,
    renderFartovyState,
    renderWheelState,
    renderZarubyState,
    renderMenyalaState,
    syncServerClock: typeof syncServerClock !== "undefined" ? syncServerClock : undefined,
    getSyncedNowMs: typeof getSyncedNowMs !== "undefined" ? getSyncedNowMs : undefined,
    getSyncedNowSec: typeof getSyncedNowSec !== "undefined" ? getSyncedNowSec : undefined,
    formatCountdown: typeof formatCountdown !== "undefined" ? formatCountdown : undefined,
    renderResourceDeltas: typeof renderResourceDeltas !== "undefined" ? renderResourceDeltas : undefined,
    renderNewsPostCard: typeof renderNewsPostCard !== "undefined" ? renderNewsPostCard : undefined,
    prependRealtimeNotification: typeof prependRealtimeNotification !== "undefined" ? prependRealtimeNotification : undefined,
    liveSyncClient: typeof liveSyncClient !== "undefined" ? liveSyncClient : undefined,
    renderRoutineGameBadges,
    handleDomainRevisionsSync,
  };
}

let _lastDomainRevisions = {};

function handleDomainRevisionsSync(nextRevs) {
  if (!nextRevs || typeof nextRevs !== "object") return { refreshed: [] };
  const refreshed = [];
  const changed = (dom) => {
    const nxt = Number(nextRevs[dom] || 0);
    const prev = Number(_lastDomainRevisions[dom] || 0);
    return nxt > 0 && prev > 0 && nxt > prev;
  };

  if (changed("prisons") || changed("boss")) {
    refreshed.push("boss", "prisons");
    if (typeof loadBoss === "function") loadBoss();
    if (typeof loadPrisons === "function") loadPrisons();
    if (typeof loadCatalogs === "function") {
      const bossModal = document.getElementById("modal-boss-menu");
      if (activeSection === "bosses" || (bossModal && bossModal.style.display === "flex")) {
        loadCatalogs();
      }
    }
  }
  if (changed("poker") && activeSection === "poker" && typeof loadPokerState === "function") {
    refreshed.push("poker");
    loadPokerState();
  }
  if (changed("fartovy") && activeSection === "fartovy" && typeof loadFartovyState === "function") {
    refreshed.push("fartovy");
    loadFartovyState();
  }
  if (changed("wheel") && activeSection === "wheel" && typeof loadWheelState === "function") {
    refreshed.push("wheel");
    loadWheelState();
  }
  if (changed("zaruby") && (activeSection === "zaruby" || activeSection === "routine") && typeof loadZarubyState === "function") {
    refreshed.push("zaruby");
    loadZarubyState();
  }
  if (changed("menyala") && typeof loadMenyalaState === "function") {
    refreshed.push("menyala");
    loadMenyalaState();
  }
  if (changed("social")) {
    refreshed.push("social");
    if (typeof loadFriendsSummary === "function") loadFriendsSummary({ force: true });
    if (activeSection === "friends") {
      if (typeof loadFriendRequests === "function") loadFriendRequests();
      if (typeof loadFriendsAudit === "function") loadFriendsAudit();
    }
  }

  _lastDomainRevisions = { ..._lastDomainRevisions, ...nextRevs };
  return { refreshed };
}


// ============================================================================
// UI THEME & HUD INTERACTIONS (Единый стиль "Бетон и Медь")
// ============================================================================
function initConcreteCopperUi() {
  if (typeof document !== "undefined" && document.documentElement?.setAttribute) {
    document.documentElement.setAttribute("data-theme", "concrete-copper");
  }
  const hudStatusBadge = typeof document !== "undefined" ? document.getElementById("hud-status-badge") : null;
  if (hudStatusBadge && !hudStatusBadge.dataset?.sleepBound && typeof openSleepSettings === "function") {
    if (!hudStatusBadge.dataset) hudStatusBadge.dataset = {};
    hudStatusBadge.dataset.sleepBound = "1";
    hudStatusBadge.addEventListener("click", openSleepSettings);
    hudStatusBadge.addEventListener("keydown", (e) => {
      if (e.key === "Enter" || e.key === " ") {
        e.preventDefault();
        openSleepSettings();
      }
    });
  }
  const updateBtn = typeof document !== "undefined" ? document.getElementById("btn-ui-update-apply") : null;
  if (updateBtn && !updateBtn.dataset?.updBound && typeof applyUiUpdateNow === "function") {
    if (!updateBtn.dataset) updateBtn.dataset = {};
    updateBtn.dataset.updBound = "1";
    updateBtn.addEventListener("click", applyUiUpdateNow);
  }
  const dismissBtn = typeof document !== "undefined" ? document.getElementById("btn-ui-update-dismiss") : null;
  if (dismissBtn && !dismissBtn.dataset?.updBound) {
    if (!dismissBtn.dataset) dismissBtn.dataset = {};
    dismissBtn.dataset.updBound = "1";
    dismissBtn.addEventListener("click", () => {
      const banner = document.getElementById("ui-update-banner");
      if (banner) {
        _dismissedAssetVersion = banner.dataset?.serverAssetVersion || null;
        banner.style.display = "none";
      }
    });
  }
}

if (typeof window !== "undefined") {
  if (typeof openSleepSettings === "function") window.openSleepSettings = openSleepSettings;
  if (typeof checkUiAssetVersion === "function") window.checkUiAssetVersion = checkUiAssetVersion;
  if (typeof applyUiUpdateNow === "function") window.applyUiUpdateNow = applyUiUpdateNow;
}

if (typeof document !== "undefined") {
  if (document.readyState === "loading" && typeof document.addEventListener === "function") {
    document.addEventListener("DOMContentLoaded", initConcreteCopperUi);
  } else {
    initConcreteCopperUi();
  }
}
