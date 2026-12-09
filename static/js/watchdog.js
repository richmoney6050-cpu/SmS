// If the app has not started within 15 seconds (blocked script, stale cache, hung server), say so instead of
// leaving "Loading..." on screen forever.
setTimeout(function () {
  var app = document.getElementById("app");
  if (!app || !app.querySelector(".loading")) return;
  app.innerHTML = '<div style="max-width:420px;margin:18vh auto;padding:0 20px;font-family:system-ui,sans-serif;text-align:center">' +
    '<h2>The page is taking too long to load</h2><p style="color:#666">Your connection may be slow, or this device may be holding an old copy of the site. ' +
    'Tap Reload. If it keeps happening, clear this site\'s data in your browser settings or try again in a minute.</p>' +
    '<button id="wd" style="padding:12px 22px;font-size:1rem;border-radius:10px;border:0;background:#1d4ed8;color:#fff">Reload</button></div>';
  document.getElementById("wd").onclick = function () { location.reload(); };
}, 15000);
