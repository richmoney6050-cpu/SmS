// First-time guided tour: spotlight + tooltip, Next / Previous / Skip / Finish, role-specific wording.
// Completion is saved on the server per user (users.onboarding_done_at), so it appears once and survives redeploys.
import { h } from "./ui.js";

const WELCOME = "Welcome to SMS — School Management System! We’re excited to help you manage your school. Let’s take a quick tour and show you how everything works.";

const COPY = {
  admin: {
    dashboard: "Your Command Centre: live totals for students, attendance, results and fees across the whole school.",
    students: "Register students, search and filter them, promote classes and open each student’s profile.",
    classes: "Classes, subjects and class teachers are set up under Administration > School setup. Assign teachers under Teaching assignments.",
    teachers: "Create staff accounts and choose what each person may do under Administration > Users and permissions.",
    attendance: "Weekly registers for every class, with summaries and printable sheets.",
    exams: "Set up exams, let teachers enter marks, then publish results and positions.",
    reports: "Student, class and school reports. Download them as PDF, Excel or CSV.",
    settings: "School name, logo, grading, terms and Backups live here. Make a full backup regularly.",
  },
  headmaster: {
    dashboard: "Your Command Centre: attendance, performance and alerts for the whole school at a glance.",
    students: "Look up any student and see their records.",
    classes: "Compare classes and see who teaches what.",
    teachers: "See teacher activity and which attendance and marks are still missing.",
    attendance: "Monitor attendance by class and by day.",
    exams: "Follow marks entry and review results and positions.",
    reports: "Print school, class and student reports.",
    settings: "Your profile, appearance and password.",
  },
  teacher: {
    dashboard: "Your day: your classes, registers still to mark and marks still to enter.",
    students: "The students in the classes assigned to you.",
    classes: "Your assigned classes and subjects.",
    teachers: "Your own profile and workload.",
    attendance: "Mark the weekly register for your class. It saves as you go.",
    exams: "Enter marks for your subjects and see class results.",
    reports: "Print report cards and class lists for your classes.",
    settings: "Change your password and appearance here. You can replay this tour from this menu.",
  },
};

export function roleKind(user) {
  if (user.role === "super_admin" || user.permissions.includes("roles.manage")) return "admin";
  if (user.role === "headteacher") return "headmaster";
  return "teacher";
}

function steps(user) {
  const c = COPY[roleKind(user)];
  const nav = (key) => `.nav a[href="#/${key}"]`;
  const all = [
    { title: "Welcome", body: WELCOME },
    { sel: nav("dashboard"), title: "Dashboard", body: c.dashboard },
    { sel: nav("students"), title: "Student Management", body: c.students },
    { sel: nav("students"), title: "Class Management", body: c.classes },
    { sel: ".user-btn", title: "Teacher Management", body: c.teachers },
    { sel: nav("attendance"), title: "Attendance", body: c.attendance },
    { sel: nav("exams"), title: "Examination", body: c.exams },
    { sel: nav("reports"), title: "Reports", body: c.reports },
    { sel: ".user-btn", title: "Settings and Help", body: c.settings },
  ];
  // Skip steps whose menu item this person cannot see; keep the welcome step.
  return all.filter((s) => !s.sel || document.querySelector(s.sel));
}

export function startTour(user, onDone) {
  document.getElementById("tour-root")?.remove();
  const list = steps(user);
  let i = 0;
  const spot = h("div", { class: "tour-spot" });
  const tip = h("div", { class: "tour-tip", role: "dialog", "aria-modal": "true", "aria-label": "Guided tour" });
  const root = h("div", { id: "tour-root" }, h("div", { class: "tour-block" }), spot, tip);
  document.body.append(root);
  const app = document.querySelector(".app");

  const finish = (completed) => { root.remove(); window.removeEventListener("resize", draw); onDone?.(completed); };
  function draw() {
    const s = list[i];
    const el = s.sel ? document.querySelector(s.sel) : null;
    if (el && app && el.closest(".nav") && el.getBoundingClientRect().right <= 4 && !app.classList.contains("nav-open")) { app.classList.add("nav-open"); setTimeout(draw, 350); }
    if (el) el.scrollIntoView({ block: "nearest" });
    const r = el ? el.getBoundingClientRect() : null;
    if (r && r.width) {
      Object.assign(spot.style, { display: "block", top: r.top - 6 + "px", left: r.left - 6 + "px", width: r.width + 12 + "px", height: r.height + 12 + "px" });
    } else spot.style.display = "none";
    const last = i === list.length - 1;
    tip.replaceChildren(
      h("div", { class: "tour-step small muted" }, `Step ${i + 1} of ${list.length}`),
      h("h3", null, s.title), h("p", null, s.body),
      h("div", { class: "tour-actions" },
        h("button", { class: "btn ghost sm", type: "button", onclick: () => finish(false) }, "Skip"),
        h("span", { class: "grow" }),
        i > 0 ? h("button", { class: "btn sm", type: "button", onclick: () => { i--; draw(); } }, "Previous") : null,
        h("button", { class: "btn primary sm", type: "button", onclick: () => (last ? finish(true) : (i++, draw())) }, last ? "Finish" : "Next")));
    // Place the tooltip beside the highlighted item (below it on narrow screens), or centred for the welcome step.
    const w = Math.min(360, window.innerWidth - 24);
    tip.style.width = w + "px";
    let top, left;
    if (!r || !r.width) { top = Math.max(16, window.innerHeight / 2 - 120); left = (window.innerWidth - w) / 2; tip.dataset.arrow = ""; }
    else if (window.innerWidth > 760 && r.right + w + 24 < window.innerWidth && r.left < 300) { top = Math.min(r.top, window.innerHeight - 260); left = r.right + 18; tip.dataset.arrow = "left"; }
    else { top = Math.min(r.bottom + 18, window.innerHeight - 260); left = Math.max(12, Math.min(r.left, window.innerWidth - w - 12)); tip.dataset.arrow = "up"; }
    Object.assign(tip.style, { top: Math.max(8, top) + "px", left: left + "px" });
    tip.querySelector(".btn.primary").focus();
  }
  window.addEventListener("resize", draw);
  root.addEventListener("keydown", (e) => { if (e.key === "Escape") finish(false); });
  draw();
}
