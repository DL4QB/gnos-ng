// Farbschema vor dem ersten Zeichnen setzen (kein Aufblitzen).
// Eigene Wahl des Browsers (localStorage) vor der Vorgabe aus [web] theme,
// die app.js nach dem Laden in "gnos-theme-default" merkt.
(function () {
  "use strict";
  var KEY = "gnos-theme", KEY_DEFAULT = "gnos-theme-default", KEY_UI = "gnos-ui";
  var KEY_COMPACT = "gnos-compact";
  function read(key) {
    try { return window.localStorage.getItem(key); } catch (e) { return null; }
  }
  function valid(v) { return v === "light" || v === "dark" || v === "auto"; }
  var media = window.matchMedia ? window.matchMedia("(prefers-color-scheme: dark)") : null;

  function choice() {
    var own = read(KEY);
    if (valid(own)) return own;
    var def = read(KEY_DEFAULT);
    return valid(def) ? def : "auto";
  }
  // Oberflaeche je Browser: "classic" (Stationszentrale) oder "hud" (Lagezentrum);
  // ohne eigene Wahl das Lagezentrum (Betreiber 05.12.2026, keine Abfrage mehr)
  function ui() {
    var v = read(KEY_UI);
    return v === "hud" || v === "classic" ? v : "hud";
  }
  // Kleine Schaltflaechen und Eingabefelder je Browser (kleine Aufloesung,
  // starke Vergroesserung); die Farben und das sonstige Aussehen bleiben.
  function compact() {
    return read(KEY_COMPACT) === "1";
  }
  function apply(value) {
    var v = valid(value) ? value : choice();
    var hud = ui() === "hud";
    document.documentElement.setAttribute("data-ui", hud ? "hud" : "classic");
    var dark = hud || v === "dark" || (v === "auto" && media && media.matches);
    document.documentElement.setAttribute("data-theme", dark ? "dark" : "light");
    document.documentElement.setAttribute("data-theme-choice", v);
    if (compact()) document.documentElement.setAttribute("data-compact", "1");
    else document.documentElement.removeAttribute("data-compact");
  }
  apply();
  if (media) {
    var live = function () { if (choice() === "auto") apply("auto"); };
    if (media.addEventListener) media.addEventListener("change", live);
    else if (media.addListener) media.addListener(live);
  }
  // Wahl in einem anderen Fenster (z. B. /monitor) gleich uebernehmen
  window.addEventListener("storage", function (ev) {
    if (ev.key === KEY || ev.key === KEY_DEFAULT || ev.key === KEY_UI || ev.key === KEY_COMPACT) apply();
  });
  function setUi(v) {
    try { window.localStorage.setItem(KEY_UI, v === "hud" ? "hud" : "classic"); } catch (e) { /* privat */ }
    apply();
  }
  function setCompact(on) {
    try { window.localStorage.setItem(KEY_COMPACT, on ? "1" : "0"); } catch (e) { /* privat */ }
    apply();
  }
  window.gnosTheme = { apply: apply, choice: choice, ui: ui, setUi: setUi,
                       compact: compact, setCompact: setCompact,
                       KEY: KEY, KEY_DEFAULT: KEY_DEFAULT, KEY_UI: KEY_UI,
                       KEY_COMPACT: KEY_COMPACT };
})();
