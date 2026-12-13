/* Apply the saved light/dark choice before first paint (no flash). Plain script so it runs under the strict Content-Security-Policy. */
(function () {
  var m = "system";
  try { var p = JSON.parse(localStorage.getItem("sms-appearance") || "null"); if (p && (p.mode === "light" || p.mode === "dark")) m = p.mode; } catch (e) {}
  var dark = m === "dark" || (m === "system" && window.matchMedia && matchMedia("(prefers-color-scheme: dark)").matches);
  document.documentElement.setAttribute("data-theme", dark ? "dark" : "light");
})();
