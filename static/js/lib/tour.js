// Guided tour. For each step it (1) makes sure the target is on screen (opens the phone menu drawer or the profile menu when needed),
// (2) waits until the target has stopped moving, (3) scrolls it into view and only then measures it, so the highlight wraps the exact
// element and the arrow points at it. Completion is saved per user on the server (users.onboarding_done_at).
import { h } from "./ui.js";

const WELCOME = "Welcome to SMS, your School Management System! Let's take a quick tour so you know where everything is. You can skip it at any time and replay it from your profile menu.";
const has = (u, ...p) => u.role === "super_admin" || p.some((x) => u.permissions.includes(x));

function steps(u) {
  const nav = (k) => `.nav a[href="#/${k}"]`, menu = (href) => `.menu a[href="${href}"]`;
  return [
    { title: "Welcome", body: WELCOME },
    { sel: nav("dashboard"), title: "Command Centre", body: "Live totals for students, attendance, results and fees across the school. Click any card to see the detail behind it." },
    { sel: nav("students"), title: "Manage Students", body: "Register students, search and filter, promote classes and open a student's profile (photo, parents and guardians, results)." },
    { sel: nav("attendance"), title: "Attendance", body: "Mark the weekly register for a class. It saves as you go, and corrections are recorded." },
    { sel: nav("exams"), title: "Examination", body: "Create an exam, enter marks for each subject, then publish the results. Published results are locked." },
    { sel: nav("reports"), title: "Reports", body: "Student, class and school reports and report cards. Download them as PDF, Excel or CSV." },
    { sel: nav("fees"), title: "Fees & Dues Management", body: "Set fees, assign them to a class, record payments, print receipts and see each student's outstanding balance." },
    { sel: nav("messaging"), title: "Parent Messaging (SMS)", body: "After publishing results, send them to parents by SMS, check each message's status in Message history, and set up your SMS provider under Settings." },
    { sel: nav("timetable"), title: "Timetable & Calendar", body: "Build each class's weekly timetable (a teacher can't be in two places at once) and keep the school's important dates." },
    { sel: nav("announcements"), title: "Announcements", body: "Post notices for all staff or for teachers only. Everyone sees the ones meant for them." },
    { menu: true, sel: menu("#/admin/users"), need: () => has(u, "users.manage", "roles.manage"), title: "Users and Permissions", body: "Create staff accounts and choose what each role may do." },
    { menu: true, sel: menu("#/admin/assignments"), need: () => has(u, "assignments.manage"), title: "Teaching Assignments", body: "Assign teachers to a class and subject, and choose each class teacher." },
    { menu: true, sel: menu("#/admin/setup"), need: () => has(u, "setup.manage"), title: "School Setup", body: "Set up the school name, classes, subjects, academic years and terms." },
    { menu: true, sel: menu("#/admin/grading"), need: () => has(u, "grading.manage"), title: "Grading Scales", body: "Choose how marks turn into grades and remarks, and the pass mark." },
    { menu: true, sel: menu("#/admin/settings"), need: () => has(u, "settings.manage"), title: "Settings and Branding", body: "Set the school logo, name and contact details shown on reports and receipts." },
    { menu: true, sel: menu("#/admin/audit"), need: () => has(u, "audit.view"), title: "Audit Log", body: "A protected record of who did what and when." },
    { menu: true, sel: menu("#/admin/backups"), need: () => has(u, "backups.manage"), title: "Backups", body: "Create a full-system backup, verify it, and restore it on a new server." },
    { menu: true, sel: menu("#/help"), title: "Help & Support", body: "Guides for every page. You can replay this tour any time from this menu. That's the tour. Enjoy!" },
  ].filter((s) => !s.need || s.need());
}

const frame = () => new Promise((r) => requestAnimationFrame(() => r()));
async function settle(el, max = 900) {          // wait until the element's position stops changing
  let last = "", same = 0, t0 = performance.now();
  while (performance.now() - t0 < max && same < 3) {
    const r = el.getBoundingClientRect(), k = [r.left, r.top, r.width, r.height].map(Math.round).join();
    same = k === last ? same + 1 : 0; last = k; await frame();
  }
}

export function startTour(user, onDone) {
  document.getElementById("tour-root")?.remove();
  const list = steps(user).filter((s) => s.menu || !s.sel || document.querySelector(s.sel));
  let i = 0, token = 0;
  const spot = h("div", { class: "tour-spot" });
  const tip = h("div", { class: "tour-tip", role: "dialog", "aria-modal": "true", "aria-label": "Guided tour" });
  const root = h("div", { id: "tour-root" }, h("div", { class: "tour-block" }), spot, tip);
  document.body.append(root);
  const app = () => document.querySelector(".app");
  const menuApi = () => window.__smsMenu;

  const finish = (completed) => { token++; root.remove(); window.removeEventListener("resize", onResize); menuApi()?.close(); app()?.classList.remove("nav-open"); onDone?.(completed); };
  const onResize = () => show();

  async function reveal(s) {
    const a = app();
    if (s.menu) { a?.classList.remove("nav-open"); menuApi()?.open(); }
    else {
      menuApi()?.close();
      if (s.sel && a && window.matchMedia("(max-width: 900px)").matches) a.classList.add("nav-open");
      else a?.classList.remove("nav-open");
    }
    if (!s.sel) return null;
    let el = null;
    for (let n = 0; n < 40 && !el; n++) { el = document.querySelector(s.sel); if (!el) await frame(); }
    if (!el) return null;
    await settle(el);
    el.scrollIntoView({ block: "center", inline: "nearest" });
    await settle(el);
    return el;
  }

  async function show() {
    const my = ++token, s = list[i];
    const el = await reveal(s);
    if (my !== token) return;
    const r = el ? el.getBoundingClientRect() : null;
    const ok = r && r.width > 0 && r.height > 0;
    if (ok) Object.assign(spot.style, { display: "block", top: r.top - 6 + "px", left: r.left - 6 + "px", width: r.width + 12 + "px", height: r.height + 12 + "px" });
    else spot.style.display = "none";
    const last = i === list.length - 1;
    tip.replaceChildren(
      h("div", { class: "tour-scroll" }, h("div", { class: "tour-step small muted" }, `Step ${i + 1} of ${list.length}`), h("h3", null, s.title), h("p", null, s.body)),
      h("div", { class: "tour-actions" },
        h("button", { class: "btn ghost sm", type: "button", onclick: () => finish(false) }, "Skip"),
        h("span", { class: "grow" }),
        i > 0 ? h("button", { class: "btn sm", type: "button", onclick: () => { i--; show(); } }, "Previous") : null,
        h("button", { class: "btn primary sm", type: "button", onclick: () => (last ? finish(true) : (i++, show())) }, last ? "Finish" : "Next")));
    place(ok ? r : null);
    tip.querySelector(".btn.primary")?.focus({ preventScroll: true });
  }

  // Put the tooltip on the side of the target with the most room, then aim the arrow at the target's centre.
  function place(r) {
    const vw = window.innerWidth, vh = window.visualViewport?.height || window.innerHeight, pad = 12, gap = 16;
    const w = Math.min(380, vw - pad * 2);
    tip.style.width = w + "px"; tip.style.maxHeight = vh - pad * 2 + "px";
    const th = Math.min(tip.offsetHeight, vh - pad * 2);
    const clamp = (v, a, b) => Math.max(a, Math.min(v, b));
    if (!r) { Object.assign(tip.style, { left: (vw - w) / 2 + "px", top: Math.max(pad, (vh - th) / 2) + "px" }); tip.dataset.arrow = ""; return; }
    const room = { right: vw - r.right - 6, left: r.left - 6, bottom: vh - r.bottom - 6, top: r.top - 6 };
    const fits = { right: room.right >= w + gap, left: room.left >= w + gap, bottom: room.bottom >= th + gap, top: room.top >= th + gap };
    const order = vw > 760 ? ["right", "left", "bottom", "top"] : ["bottom", "top", "right", "left"];
    const side = order.find((k) => fits[k]) || (room.bottom >= room.top ? "bottom" : "top");
    let left, top;
    if (side === "right") { left = r.right + 6 + gap; top = clamp(r.top + r.height / 2 - th / 2, pad, vh - th - pad); }
    else if (side === "left") { left = r.left - 6 - gap - w; top = clamp(r.top + r.height / 2 - th / 2, pad, vh - th - pad); }
    else { left = clamp(r.left + r.width / 2 - w / 2, pad, vw - w - pad); top = side === "bottom" ? r.bottom + 6 + gap : r.top - 6 - gap - th; top = clamp(top, pad, vh - th - pad); }
    Object.assign(tip.style, { left: left + "px", top: top + "px" });
    // The arrow sits on the edge facing the target and points at it. `arrow` names the edge it is on.
    const edge = { right: "left", left: "right", bottom: "top", top: "bottom" }[side];
    tip.dataset.arrow = edge;
    const along = edge === "left" || edge === "right" ? clamp(r.top + r.height / 2 - top, 22, th - 22) : clamp(r.left + r.width / 2 - left, 22, w - 22);
    tip.style.setProperty("--arrow-at", along + "px");
  }

  window.addEventListener("resize", onResize);
  root.addEventListener("keydown", (e) => { if (e.key === "Escape") finish(false); });
  show();
}
