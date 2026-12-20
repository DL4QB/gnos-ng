// Alternative Kompakt-/Laptop-Oberflaeche (/compact).
// Greift nur auf DOM und eigene localStorage-Schluessel zu; die bestehende
// Oberflaeche (app.js, dock.js, theme.js) bleibt unveraendert.
// Regel: Daten von aussen nur als Text einsetzen (textContent), nie als HTML.

import { state, t } from "./core.js";

const KEY_NAV = "gnos-compact-nav";
const KEY_DOCK = "gnos-compact-dock";
const RAIL_BREAKPOINT = 960;
const DRAWER_BREAKPOINT = 760;

function readStore(key) {
  try { return window.localStorage.getItem(key) || ""; } catch (e) { return ""; }
}

function writeStore(key, value) {
  try { window.localStorage.setItem(key, value); } catch (e) { /* privat */ }
}

function tr(key, fallback) {
  const dict = state && state.t;
  if (dict && Object.prototype.hasOwnProperty.call(dict, key)) return t(key);
  return fallback;
}

function initialNavPref() {
  const v = readStore(KEY_NAV);
  return v === "full" || v === "rail" ? v : "auto";
}

function initialDockMode() {
  return readStore(KEY_DOCK) === "shown" ? "shown" : "hidden";
}

function initCompact() {
  const root = document.documentElement;
  const nav = document.getElementById("nav");
  const navItems = document.getElementById("nav-items");
  const navFoot = nav ? nav.querySelector(".nav-foot") : null;
  const navCollapse = document.getElementById("nav-collapse");
  const menuToggle = document.getElementById("menu-toggle");
  const backdrop = document.getElementById("compact-backdrop");
  const dock = document.getElementById("dock");
  const dockToggle = document.getElementById("compact-dock-toggle");
  const dockDot = document.getElementById("compact-dock-dot");
  const pageTitle = document.getElementById("page-title");
  const pageSub = document.getElementById("page-sub");

  let navPref = initialNavPref();
  let dockMode = initialDockMode();
  let dockReady = false;
  let lastListCount = 0;

  function applyNav(mode) {
    const resolved = mode === "auto"
      ? (window.innerWidth <= RAIL_BREAKPOINT ? "rail" : "full")
      : mode;
    root.dataset.compactNav = resolved;
    if (navCollapse) {
      const expanded = resolved === "full";
      navCollapse.setAttribute("aria-expanded", String(expanded));
      const label = tr("compact.nav.toggle", "Toggle sidebar width");
      navCollapse.title = label;
      navCollapse.setAttribute("aria-label", label);
    }
    syncNavTooltips();
  }

  function syncNavTooltips() {
    if (nav) {
      for (const link of nav.querySelectorAll(".nav-link")) {
        const lbl = link.querySelector(".label");
        const txt = lbl ? lbl.textContent.trim() : link.textContent.trim();
        if (txt) link.title = txt;
      }
      const who = document.getElementById("whoami");
      if (who && who.textContent.trim()) who.title = who.textContent.trim();
    }
    if (pageSub && pageSub.textContent.trim()) pageSub.title = pageSub.textContent.trim();
  }

  function syncDockButton() {
    if (!dockToggle) return;
    const shown = dockMode === "shown";
    dockToggle.setAttribute("aria-pressed", String(shown));
    const label = shown
      ? tr("compact.dock.hide", "Hide monitor")
      : tr("compact.dock.show", "Show monitor");
    dockToggle.title = label;
    dockToggle.setAttribute("aria-label", label);
  }

  function applyDock(mode, expandIfCollapsed) {
    dockMode = mode === "shown" ? "shown" : "hidden";
    root.dataset.compactDock = dockMode;
    syncDockButton();
    if (dockMode === "hidden") {
      root.style.setProperty("--dock-h", "0px");
    } else {
      if (dockDot) dockDot.hidden = true;
      if (expandIfCollapsed && dock && dock.dataset.mode === "collapsed") {
        const expandBtn = dock.querySelector('.dock-bar:not(.dock-away) button');
        if (expandBtn) expandBtn.click();
      }
    }
    window.dispatchEvent(new Event("resize"));
  }

  function closeDrawer() {
    if (!nav) return;
    nav.classList.remove("open");
    if (menuToggle) menuToggle.setAttribute("aria-expanded", "false");
    if (backdrop) backdrop.hidden = true;
  }

  function syncBackdrop() {
    if (!backdrop || !nav) return;
    const drawerMode = window.innerWidth <= DRAWER_BREAKPOINT;
    backdrop.hidden = !(drawerMode && nav.classList.contains("open"));
  }

  // Anfangszustand sofort setzen (kein Springen beim ersten Zeichnen)
  applyNav(navPref);
  applyDock(dockMode, false);

  if (navCollapse) {
    navCollapse.addEventListener("click", () => {
      const next = root.dataset.compactNav === "rail" ? "full" : "rail";
      navPref = next;
      writeStore(KEY_NAV, next);
      applyNav(navPref);
      window.dispatchEvent(new Event("resize"));
    });
  }

  if (dockToggle) {
    dockToggle.addEventListener("click", () => {
      const next = dockMode === "shown" ? "hidden" : "shown";
      writeStore(KEY_DOCK, next);
      applyDock(next, true);
    });
  }

  if (backdrop) {
    backdrop.addEventListener("click", closeDrawer);
  }

  document.addEventListener("keydown", (ev) => {
    if (ev.key === "Escape" && nav && nav.classList.contains("open")) {
      closeDrawer();
    }
  });

  window.addEventListener("resize", () => {
    if (navPref === "auto") applyNav("auto");
    syncBackdrop();
    if (dockMode === "hidden") {
      root.style.setProperty("--dock-h", "0px");
    }
  });

  if ("MutationObserver" in window) {
    if (nav) {
      new MutationObserver(syncBackdrop).observe(nav, {
        attributes: true,
        attributeFilter: ["class"],
      });
    }
    if (navItems) {
      new MutationObserver(syncNavTooltips).observe(navItems, {
        childList: true,
        subtree: true,
      });
    }
    if (navFoot) {
      new MutationObserver(syncNavTooltips).observe(navFoot, {
        childList: true,
        subtree: true,
        characterData: true,
      });
    }
    if (pageTitle) {
      new MutationObserver(() => {
        syncDockButton();
        applyNav(navPref);
      }).observe(pageTitle, { childList: true, characterData: true, subtree: true });
    }
    if (pageSub) {
      new MutationObserver(syncNavTooltips).observe(pageSub, {
        childList: true,
        characterData: true,
        subtree: true,
      });
    }
    if (dock) {
      new MutationObserver(() => {
        const list = dock.querySelector(".mon-list");
        const count = list ? list.childElementCount : 0;
        if (!dockReady) {
          lastListCount = count;
          return;
        }
        if (dockMode === "hidden" && count > lastListCount && dockDot) {
          dockDot.hidden = false;
        }
        lastListCount = count;
      }).observe(dock, { childList: true, subtree: true });
    }
  }

  // Kurze Startphase abwarten, damit das initiale Laden keinen Punkt ausloest
  setTimeout(() => {
    if (dock) {
      const list = dock.querySelector(".mon-list");
      lastListCount = list ? list.childElementCount : 0;
    }
    dockReady = true;
    syncDockButton();
    syncNavTooltips();
  }, 1500);
}

if (document.readyState === "loading") {
  document.addEventListener("DOMContentLoaded", initCompact, { once: true });
} else {
  initCompact();
}
