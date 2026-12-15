// Timetable system: class and teacher timetables, exam timetable, generator, analytics, setup, school calendar.
import { del, download, get, patch, post, put } from "../lib/api.js";
import { badge, button, card, confirmDialog, empty, errorToast, field, fmtDate, h, icon, input, load, modal, mount, notice, pageHead, select, stat, tabs, textarea, toast } from "../lib/ui.js";

const KIND = { event: "Event", holiday: "Holiday", exam: "Exam", meeting: "Meeting", deadline: "Deadline" };
const TONE = { event: "info", holiday: "good", exam: "warn", meeting: "", deadline: "bad" };
const VERDICT = { green: ["No conflicts", "good", "check"], orange: ["Warnings", "warn", "alert"], red: ["Conflicts", "bad", "alert"] };
const verdictBadge = (v) => { const [t, tone, i] = VERDICT[v] || ["", "", ""]; return v ? badge(t, tone, i) : null; };
const STATUS = { draft: ["Draft", ""], published: ["Published", "good"], archived: ["Archived", "warn"] };
const statusBadge = (s) => badge(...STATUS[s.status].slice(0, 1), STATUS[s.status][1]);
const lessonColour = (id) => `hsl(${(Number(id) * 47) % 360} 70% var(--lesson-l, 90%))`;
const DAY = { 1: "Monday", 2: "Tuesday", 3: "Wednesday", 4: "Thursday", 5: "Friday" };

export async function render(ctx, view, params) {
  const manage = ctx.can("timetable.manage"), exams = ctx.can("timetable.exams"), staff = manage || ctx.can("timetable.publish");
  const items = [{ id: "class", label: "Class timetable", icon: "clock" }, { id: "teacher", label: "Teacher timetable", icon: "users" }, { id: "exams", label: "Exam timetable", icon: "exam" }];
  if (manage) items.push({ id: "generate", label: "Auto-generate", icon: "refresh" });
  if (staff || exams) items.push({ id: "analytics", label: "Analytics", icon: "chart" });
  if (manage || exams) items.push({ id: "setup", label: "Setup", icon: "settings" });
  items.push({ id: "calendar", label: "School calendar", icon: "calendar" });
  const legacy = { timetable: "class" };
  const active = items.some((t) => t.id === (legacy[params[0]] || params[0])) ? (legacy[params[0]] || params[0]) : "class";
  const body = h("div", { class: "stack tt" });
  mount(view, pageHead("Timetable & Calendar", "Class and teacher timetables, examination schedules and the school's important dates."),
    tabs(items, active, (t) => { location.hash = "#/timetable/" + t; }), body);
  const env = { ctx, manage, exams, staff };
  return ({ class: classTab, teacher: teacherTab, exams: examTab, generate: generateTab, analytics: analyticsTab, setup: setupTab, calendar: calendarTab })[active](env, body);
}

// ------------------------------------------------------------ shared
async function getSets(env) { return (await get("/api/timetable/sets")).sets; }
function setPicker(sets, current, onChange) {
  const s = select(sets.map((x) => [x.id, `${x.name} (${x.status}${x.version ? " v" + x.version : ""})`]), current);
  s.addEventListener("change", () => onChange(Number(s.value)));
  return s;
}
async function getTeachers() { try { return (await get("/api/teachers")).teachers; } catch { return []; } }
async function dl(url, params, name) { try { await download(url, params, name); toast("Downloaded.", "success"); } catch (e) { errorToast(e); } }

function setBar(env, sets, set, reload) {
  if (!set) return null;
  const acts = [];
  const run = (fn) => async () => { try { await fn(); reload(); } catch (e) { errorToast(e, e.code === "has_conflicts" ? "Fix the conflicts shown below, then publish again." : undefined); reload(); } };
  if (env.ctx.can("timetable.publish")) {
    if (set.status !== "published") acts.push(button("Publish", { kind: "primary", ico: "check", onClick: run(async () => { await post(`/api/timetable/sets/${set.id}/publish`); toast("Published.", "success"); }) }));
    else {
      if (set.pending_changes) acts.push(button("Publish update", { kind: "primary", ico: "refresh", onClick: run(async () => { await post(`/api/timetable/sets/${set.id}/publish`); toast("Update published.", "success"); }) }));
      acts.push(button("Unpublish", { onClick: run(async () => { if (await confirmDialog({ title: "Unpublish?", message: "Staff will no longer see this timetable until it is published again.", confirmText: "Unpublish" })) await post(`/api/timetable/sets/${set.id}/unpublish`); }) }));
    }
    if (set.status !== "archived") acts.push(button("Archive", { onClick: run(async () => { if (await confirmDialog({ title: "Archive timetable?", message: "It becomes read-only. You can duplicate it later.", confirmText: "Archive" })) await post(`/api/timetable/sets/${set.id}/archive`); }) }));
  }
  if (env.manage) {
    acts.push(button("Duplicate", { ico: "plus", onClick: () => newSetDialog(env, sets, set, reload) }));
    if (set.status !== "published") acts.push(button("Delete", { kind: "danger", onClick: run(async () => { if (await confirmDialog({ title: "Delete this timetable?", message: "All its lessons are removed.", confirmText: "Delete", danger: true })) await del(`/api/timetable/sets/${set.id}`); }) }));
  }
  return acts;
}

async function newSetDialog(env, sets, from, done) {
  const name = input({ value: from ? `${from.name} copy` : "New timetable", maxlength: 80 });
  const terms = [["", "No term"]];
  try { (await get("/api/years")).years.forEach((y) => y.terms.forEach((t) => terms.push([t.id, `${y.name} - ${t.name}`]))); } catch { /* terms optional */ }
  const term = select(terms, from?.term_id || "");
  const m = modal({ title: from ? "Duplicate timetable" : "New timetable", size: "sm", body: h("div", { class: "stack" }, field("Name", name, { required: true }), field("Term", term, { hint: "Use this to copy a timetable to another term." })),
    actions: [button("Cancel", { onClick: () => m.close() }), button(from ? "Duplicate" : "Create", { kind: "primary", onClick: async () => { try { const r = await post("/api/timetable/sets", { name: name.value, term_id: term.value ? Number(term.value) : null, copy_from: from?.id }); m.close(); toast(from ? `Copied ${r.copied} lessons.` : "Draft created.", "success"); done(r.id); } catch (e) { errorToast(e); } } })] });
}

function issuesCard(v) {
  if (!v) return null;
  const [t, tone] = VERDICT[v.status];
  return card(`Validation: ${t}`, v.issues.length ? h("ul", { class: "plain stack-sm" }, v.issues.map((i) => h("li", { class: "row", style: { gap: "8px" } }, badge(i.level === "error" ? "Conflict" : "Warning", i.level === "error" ? "bad" : "warn"), h("span", null, i.message)))) : h("p", { class: "muted" }, "Everything checks out. This timetable can be published."), { actions: verdictBadge(v.status) });
}

// ------------------------------------------------------------ class timetable
async function classTab(env, root) {
  const { ctx, manage } = env;
  const classes = ctx.meta.classes.filter((c) => c.is_active);
  let sets = await getSets(env), sid = (sets.find((s) => s.status === "published") || sets[0])?.id;
  const teachers = manage ? await getTeachers() : [];
  const rooms = manage ? (await get("/api/rooms")).rooms : [];
  const cls = select(classes.map((c) => [c.id, c.name]), classes[0]?.id, { "aria-label": "Class" });
  const dayView = select([["week", "Weekly"], ["1", "Mon"], ["2", "Tue"], ["3", "Wed"], ["4", "Thu"], ["5", "Fri"]], "week", { "aria-label": "View" });
  const holder = h("div", { class: "stack" });
  async function reload(newId) {
    if (newId) sid = newId;
    sets = await getSets(env);
    if (!sets.some((s) => s.id === sid)) sid = sets[0]?.id;
    draw();
  }
  async function draw() {
    const set = sets.find((s) => s.id === sid);
    const bar = h("div", { class: "toolbar" }, sets.length ? field("Timetable", setPicker(sets, sid, (v) => { sid = v; draw(); })) : null, field("Class", cls), field("View", dayView),
      manage ? button("New timetable", { ico: "plus", onClick: () => newSetDialog(env, sets, null, reload) }) : null);
    const head = set ? h("div", { class: "row between wrap", style: { gap: "8px" } }, h("div", { class: "row", style: { gap: "8px", flexWrap: "wrap" } }, statusBadge(set), set.version ? badge(`Version ${set.version}`, "info") : null, set.pending_changes ? badge("Unpublished changes", "warn") : null, set.validation ? verdictBadge(set.validation) : null, h("span", { class: "small muted" }, set.term_label)),
      h("div", { class: "row", style: { gap: "6px", flexWrap: "wrap" } }, setBar(env, sets, set, reload))) : null;
    mount(holder, bar, head, h("div", { id: "tt-grid" }), h("div", { id: "tt-issues" }));
    if (!set) return mount(holder.querySelector("#tt-grid"), empty("No timetable yet", manage ? "Create a timetable, then add lessons or use Auto-generate." : "The school office has not published a timetable yet.", "clock"));
    const grid = holder.querySelector("#tt-grid");
    load(grid, async () => {
      const r = await get("/api/timetable", { set_id: sid, class_id: cls.value });
      if (!r.periods.length) return empty("No periods set up", manage ? "Open the Setup tab to add the school day's periods, breaks and lunch." : "The school office has not set up the timetable yet.", "clock");
      const days = dayView.value === "week" ? [1, 2, 3, 4, 5] : [Number(dayView.value)];
      const cell = (d, p) => {
        if (p.kind !== "lesson") return h("td", { class: "tt-break" }, p.kind[0].toUpperCase() + p.kind.slice(1));
        const s = r.slots.find((x) => x.weekday === d && x.period_id === p.id);
        const inner = s ? h("div", { class: "lesson", style: { background: lessonColour(s.subject_id) } }, h("b", null, s.subject_name), h("div", { class: "tiny" }, s.teacher_name || "No teacher", (s.room_name || s.room) ? ` | ${s.room_name || s.room}` : "")) : h("span", { class: "muted" }, manage && set.status !== "archived" ? "+" : "");
        const td = h("td", null, inner);
        if (manage && set.status !== "archived") { td.tabIndex = 0; td.setAttribute("role", "button"); td.style.cursor = "pointer"; const open = () => slotDialog({ set, classId: Number(cls.value), weekday: d, period: p, slot: s, teachers, rooms, ctx, classes, done: () => reload() }); td.onclick = open; td.onkeydown = (e) => { if (e.key === "Enter") open(); }; }
        return td;
      };
      const tbl = h("div", { class: "table-wrap" }, h("table", { class: "table tt-table" }, h("thead", null, h("tr", null, h("th", null, "Time"), days.map((d) => h("th", null, DAY[d])))),
        h("tbody", null, r.periods.map((p) => h("tr", null, h("th", { scope: "row" }, h("div", null, p.label), h("div", { class: "tiny muted" }, `${p.start_time} - ${p.end_time}`)), days.map((d) => cell(d, p)))))));
      return card(classes.find((c) => String(c.id) === cls.value)?.name, tbl, { flush: true, actions: h("div", { class: "row", style: { gap: "6px" } },
        button("PDF", { sm: true, ico: "download", onClick: () => dl(`/api/timetable/sets/${sid}/export`, { class_id: cls.value, format: "pdf" }, "timetable.pdf") }),
        button("CSV", { sm: true, onClick: () => dl(`/api/timetable/sets/${sid}/export`, { class_id: cls.value, format: "csv" }, "timetable.csv") }),
        button("Print", { sm: true, ico: "printer", onClick: () => window.print() })) });
    });
    if (manage) { const v = await get(`/api/timetable/sets/${sid}/validate`).catch(() => null); mount(holder.querySelector("#tt-issues"), issuesCard(v)); }
  }
  [cls, dayView].forEach((e) => e.addEventListener("change", draw));
  mount(root, holder); draw();
}

function slotDialog({ set, classId, weekday, period, slot, teachers, rooms, ctx, done }) {
  const subj = select([["", "Choose subject"], ...ctx.meta.subjects.map((s) => [s.id, s.name])], slot?.subject_id || "");
  const tch = select([["", "No teacher yet"], ...teachers.map((t) => [t.id, t.full_name])], slot?.teacher_id || "");
  const room = select([["", "No room"], ...rooms.map((r) => [r.id, r.name])], slot?.room_id || "");
  const sug = h("div");
  const payload = () => ({ set_id: set.id, class_id: classId, weekday, period_id: period.id, subject_id: Number(subj.value), teacher_id: tch.value ? Number(tch.value) : null, room_id: room.value ? Number(room.value) : null });
  const save = button("Save", { kind: "primary", onClick: async () => {
    if (!subj.value) return toast("Choose a subject.", "warn");
    try { await put("/api/timetable/slot", payload()); m.close(); done(); } catch (e) {
      errorToast(e);
      if (e.suggestions?.length) mount(sug, notice("Free times for this class and teacher: " + e.suggestions.map((s) => `${s.day} ${s.period} (${s.start_time})`).join(", "), "warn", "clock"));
    }
  } });
  const clear = slot ? button("Clear", { kind: "danger", onClick: async () => { try { await del(`/api/timetable/slot/${slot.id}`); m.close(); done(); } catch (e) { errorToast(e); } } }) : null;
  const dup = slot ? button("Copy to...", { onClick: () => copyDialog({ set, slot, done: () => { m.close(); done(); } }) }) : null;
  const m = modal({ title: `${DAY[weekday]} | ${period.label} (${period.start_time} - ${period.end_time})`, size: "sm",
    body: h("div", { class: "stack" }, field("Subject", subj), field("Teacher", tch, { hint: "A teacher cannot be in two classes at once, or placed when marked unavailable." }), field("Room", room), sug),
    actions: [button("Cancel", { onClick: () => m.close() }), dup, clear, save] });
}

async function copyDialog({ set, slot, done }) {
  const periods = (await get("/api/timetable/periods")).periods.filter((p) => p.kind === "lesson");
  const day = select(Object.entries(DAY), slot.weekday), per = select(periods.map((p) => [p.id, `${p.label} (${p.start_time})`]), slot.period_id);
  const m = modal({ title: "Copy this lesson", size: "sm", body: h("div", { class: "stack" }, field("Day", day), field("Period", per)), actions: [button("Cancel", { onClick: () => m.close() }), button("Copy", { kind: "primary", onClick: async () => {
    try { await put("/api/timetable/slot", { set_id: set.id, class_id: slot.class_id, weekday: Number(day.value), period_id: Number(per.value), subject_id: slot.subject_id, teacher_id: slot.teacher_id, room_id: slot.room_id }); m.close(); done(); } catch (e) { errorToast(e); } } })] });
}

// ------------------------------------------------------------ teacher timetable
async function teacherTab(env, root) {
  const { ctx } = env;
  const sets = await getSets(env);
  let sid = (sets.find((s) => s.status === "published") || sets[0])?.id;
  const teachers = await getTeachers();
  const mine = ctx.user.teacher_id;
  const tch = select(teachers.map((t) => [t.id, t.full_name]), mine || teachers[0]?.id);
  const out = h("div", { class: "stack" });
  const draw = () => load(out, async () => {
    if (!sid) return empty("No timetable yet", "Nothing has been published.", "clock");
    const tid = tch.value;
    const r = await get("/api/timetable", { set_id: sid, teacher_id: tid });
    const wl = env.staff ? (await get(`/api/timetable/sets/${sid}/workload`)).workload.find((w) => String(w.teacher_id) === String(tid)) : null;
    const tbl = h("div", { class: "table-wrap" }, h("table", { class: "table tt-table" }, h("thead", null, h("tr", null, h("th", null, "Time"), [1, 2, 3, 4, 5].map((d) => h("th", null, DAY[d])))),
      h("tbody", null, r.periods.map((p) => h("tr", null, h("th", { scope: "row" }, h("div", null, p.label), h("div", { class: "tiny muted" }, `${p.start_time} - ${p.end_time}`)),
        [1, 2, 3, 4, 5].map((d) => { if (p.kind !== "lesson") return h("td", { class: "tt-break" }, p.kind[0].toUpperCase() + p.kind.slice(1)); const s = r.slots.find((x) => x.weekday === d && x.period_id === p.id);
          return h("td", null, s ? h("div", { class: "lesson", style: { background: lessonColour(s.subject_id) } }, h("b", null, s.subject_name), h("div", { class: "tiny" }, s.class_name, s.room_name ? ` | ${s.room_name}` : "")) : h("span", { class: "tiny muted" }, "Free")); }))))));
    return h("div", { class: "stack" }, wl ? h("div", { class: "grid g-stats" }, stat({ label: "Lessons a week", value: wl.lessons, tone: wl.overloaded ? "bad" : "" }), stat({ label: "Free periods", value: wl.free_periods }), stat({ label: "Classes taught", value: wl.classes }), stat({ label: "Marked unavailable", value: wl.unavailable_periods })) : null,
      card(tch.selectedOptions[0]?.textContent, tbl, { flush: true, actions: h("div", { class: "row", style: { gap: "6px" } }, button("PDF", { sm: true, ico: "download", onClick: () => dl(`/api/timetable/sets/${sid}/export`, { teacher_id: tid, format: "pdf" }, "teacher-timetable.pdf") }), button("Print", { sm: true, ico: "printer", onClick: () => window.print() })) }));
  });
  tch.addEventListener("change", draw);
  mount(root, h("div", { class: "toolbar" }, sets.length ? field("Timetable", setPicker(sets, sid, (v) => { sid = v; draw(); })) : null, field("Teacher", tch)), out);
  draw();
}

// ------------------------------------------------------------ exam timetable
async function examTab(env, root) {
  const { ctx, exams } = env;
  const classes = ctx.meta.classes.filter((c) => c.is_active);
  let list = await get("/api/exam-schedules");
  let sid = (list.schedules.find((s) => s.status === "published") || list.schedules[0])?.id;
  const teachers = await getTeachers();
  const rooms = (await get("/api/rooms")).rooms;
  const view = select([["all", "School-wide"], ["class", "By class"], ["subject", "By subject"], ["invigilator", "By invigilator"], ["venue", "By venue"], ["calendar", "Calendar"]], "all");
  const flt = h("span");
  const out = h("div", { class: "stack" });
  let fv = h("select");
  const buildFilter = () => {
    const opts = { class: classes.map((c) => [c.id, c.name]), subject: ctx.meta.subjects.map((s) => [s.id, s.name]), invigilator: teachers.map((t) => [t.id, t.full_name]), venue: rooms.map((r) => [r.id, r.name]) }[view.value];
    fv = opts ? select([["", "All"], ...opts], "") : h("span"); fv.addEventListener?.("change", draw);
    mount(flt, opts ? field("Filter", fv) : null);
  };
  const reload = async (newId) => { list = await get("/api/exam-schedules"); if (newId) sid = newId; if (!list.schedules.some((s) => s.id === sid)) sid = list.schedules[0]?.id; top(); draw(); };
  const holder = h("div", { class: "stack" }), topbar = h("div");
  function top() {
    const s = list.schedules.find((x) => x.id === sid);
    const run = (fn) => async () => { try { await fn(); await reload(); } catch (e) { errorToast(e); await reload(); } };
    const acts = [];
    if (s && ctx.can("timetable.publish")) {
      if (s.status !== "published" || s.pending_changes) acts.push(button(s.status === "published" ? "Publish update" : "Publish", { kind: "primary", ico: "check", onClick: run(async () => { await post(`/api/exam-schedules/${s.id}/publish`); toast("Published.", "success"); }) }));
      if (s.status === "published") acts.push(button("Unpublish", { onClick: run(async () => { await post(`/api/exam-schedules/${s.id}/unpublish`); }) }));
      if (s.status !== "archived") acts.push(button("Archive", { onClick: run(async () => { await post(`/api/exam-schedules/${s.id}/archive`); }) }));
    }
    if (s && exams) { acts.push(button("Duplicate", { onClick: () => newExamDialog(env, s, reload) })); if (s.status !== "published") acts.push(button("Delete", { kind: "danger", onClick: run(async () => { if (await confirmDialog({ title: "Delete exam timetable?", message: "All its papers are removed.", confirmText: "Delete", danger: true })) await del(`/api/exam-schedules/${s.id}`); }) })); }
    mount(topbar, h("div", { class: "toolbar" }, list.schedules.length ? field("Exam timetable", select(list.schedules.map((x) => [x.id, `${x.name} (${x.type_label}, ${x.status}${x.version ? " v" + x.version : ""})`]), sid)) : null, field("View", view), flt, exams ? button("New exam timetable", { ico: "plus", onClick: () => newExamDialog(env, null, reload) }) : null),
      s ? h("div", { class: "row between wrap", style: { gap: "8px" } }, h("div", { class: "row", style: { gap: "8px", flexWrap: "wrap" } }, statusBadge(s), badge(s.type_label, "info"), s.version ? badge(`Version ${s.version}`, "info") : null, s.pending_changes ? badge("Unpublished changes", "warn") : null, s.validation ? verdictBadge(s.validation) : null, h("span", { class: "small muted" }, s.term_label)), h("div", { class: "row", style: { gap: "6px", flexWrap: "wrap" } }, acts)) : null);
    const sel = topbar.querySelector("select"); if (sel && list.schedules.length) sel.addEventListener("change", () => { sid = Number(sel.value); top(); draw(); });
  }
  async function draw() {
    const s = list.schedules.find((x) => x.id === sid);
    if (!s) return mount(out, empty("No exam timetable yet", exams ? "Create one to schedule papers by class, subject, date and venue." : "No exam timetable has been published.", "exam"));
    load(out, async () => {
      const q = {};
      if (view.value === "class" && fv.value) q.class_id = fv.value;
      if (view.value === "subject" && fv.value) q.subject_id = fv.value;
      if (view.value === "invigilator" && fv.value) q.invigilator_id = fv.value;
      if (view.value === "venue" && fv.value) q.room_id = fv.value;
      const r = await get(`/api/exam-schedules/${sid}`, q);
      const actions = h("div", { class: "row", style: { gap: "6px" } }, exams && s.status !== "archived" ? button("Add paper", { sm: true, ico: "plus", onClick: () => paperDialog({ sid, classes, teachers, rooms, ctx, done: reload }) }) : null,
        button("PDF", { sm: true, ico: "download", onClick: () => dl(`/api/exam-schedules/${sid}/export`, { ...q, format: "pdf" }, "exam-timetable.pdf") }), button("CSV", { sm: true, onClick: () => dl(`/api/exam-schedules/${sid}/export`, { ...q, format: "csv" }, "exam-timetable.csv") }), button("Print", { sm: true, ico: "printer", onClick: () => window.print() }));
      const content = view.value === "calendar" ? examCalendar(r.papers) : examTable(r.papers, exams && s.status !== "archived" ? (p) => paperDialog({ sid, paper: p, classes, teachers, rooms, ctx, done: reload }) : null);
      return h("div", { class: "stack" }, card(s.name, content, { actions, flush: true }), exams ? issuesCard(r.validation) : null);
    });
  }
  view.addEventListener("change", () => { buildFilter(); top(); draw(); });
  mount(root, topbar, out); buildFilter(); top(); draw();
}

function examTable(papers, onRow) {
  if (!papers.length) return empty("No papers", "Nothing scheduled yet.", "exam");
  return h("div", { class: "table-wrap" }, h("table", { class: "table" }, h("thead", null, h("tr", null, ["Date", "Time", "Class", "Subject", "Duration", "Venue", "Invigilator"].map((x) => h("th", null, x)))),
    h("tbody", null, papers.map((p) => { const tr = h("tr", { style: onRow ? { cursor: "pointer" } : null }, h("td", null, fmtDate(p.exam_date)), h("td", null, `${p.start_time} - ${p.end_time}`), h("td", null, p.class_name), h("td", null, h("span", { class: "chip", style: { background: lessonColour(p.subject_id) } }, p.subject_name)), h("td", null, `${p.duration_min} min`), h("td", null, p.venue || h("span", { class: "muted" }, "Not set")), h("td", null, p.invigilator || h("span", { class: "muted" }, "Not set"))); if (onRow) tr.onclick = () => onRow(p); return tr; }))));
}

function examCalendar(papers) {
  if (!papers.length) return empty("No papers", "Nothing scheduled yet.", "exam");
  const months = [...new Set(papers.map((p) => p.exam_date.slice(0, 7)))].sort();
  return h("div", { class: "stack", style: { padding: "12px" } }, months.map((m) => {
    const [y, mo] = m.split("-").map(Number), first = new Date(y, mo - 1, 1), n = new Date(y, mo, 0).getDate(), lead = (first.getDay() + 6) % 7;
    const cells = [...Array(lead).fill(null), ...Array.from({ length: n }, (_, i) => i + 1)];
    return h("div", null, h("h3", null, first.toLocaleDateString(undefined, { month: "long", year: "numeric" })),
      h("div", { class: "xcal" }, ["Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun"].map((d) => h("div", { class: "xcal-h" }, d)), cells.map((d) => { const key = d ? `${m}-${String(d).padStart(2, "0")}` : null; const ps = key ? papers.filter((p) => p.exam_date === key) : [];
        return h("div", { class: "xcal-c" + (d ? "" : " off") }, d ? h("div", { class: "xcal-d" }, d) : null, ps.map((p) => h("div", { class: "xcal-e", style: { background: lessonColour(p.subject_id) }, title: `${p.class_name} ${p.subject_name} ${p.start_time}-${p.end_time}` }, `${p.start_time} ${p.subject_name} (${p.class_name})`))); })));
  }));
}

async function newExamDialog(env, from, done) {
  const types = (await get("/api/exam-schedules")).types;
  const terms = [["", "No term"]];
  try { (await get("/api/years")).years.forEach((y) => y.terms.forEach((t) => terms.push([t.id, `${y.name} - ${t.name}`]))); } catch { /* optional */ }
  const name = input({ value: from ? `${from.name} copy` : "", maxlength: 100 }), type = select(Object.entries(types), from?.exam_type || "end_of_term"), term = select(terms, from?.term_id || "");
  const m = modal({ title: from ? "Duplicate exam timetable" : "New exam timetable", size: "sm", body: h("div", { class: "stack" }, field("Name", name, { required: true }), field("Exam type", type), field("Term", term)),
    actions: [button("Cancel", { onClick: () => m.close() }), button("Create", { kind: "primary", onClick: async () => { try { const r = await post("/api/exam-schedules", { name: name.value, exam_type: type.value, term_id: term.value ? Number(term.value) : null, copy_from: from?.id }); m.close(); done(r.id); } catch (e) { errorToast(e); } } })] });
}

function paperDialog({ sid, paper, classes, teachers, rooms, ctx, done }) {
  const cls = select(classes.map((c) => [c.id, c.name]), paper?.class_id), sub = select(ctx.meta.subjects.map((s) => [s.id, s.name]), paper?.subject_id);
  const date = input({ type: "date", value: paper?.exam_date || "" }), st = input({ type: "time", value: paper?.start_time || "" }), dur = input({ type: "number", min: 15, max: 360, value: paper?.duration_min || 120 });
  const room = select([["", "Not set"], ...rooms.map((r) => [r.id, r.name])], paper?.room_id || ""), inv = select([["", "Not set"], ...teachers.map((t) => [t.id, t.full_name])], paper?.invigilator_id || "");
  const ins = textarea({ rows: 3, maxlength: 1000, value: paper?.instructions || "" }); ins.value = paper?.instructions || "";
  const sug = h("div");
  const data = () => ({ class_id: Number(cls.value), subject_id: Number(sub.value), exam_date: date.value, start_time: st.value, duration_min: Number(dur.value), room_id: room.value ? Number(room.value) : null, invigilator_id: inv.value ? Number(inv.value) : null, instructions: ins.value });
  const save = button("Save", { kind: "primary", onClick: async () => {
    try { paper ? await put(`/api/exam-papers/${paper.id}`, data()) : await post(`/api/exam-schedules/${sid}/papers`, data()); m.close(); done(); } catch (e) {
      errorToast(e);
      if (e.suggestions?.length) mount(sug, notice("Free times: ", "warn", "clock"), h("div", { class: "row", style: { gap: "6px", flexWrap: "wrap" } }, e.suggestions.map((s) => button(`${fmtDate(s.exam_date)} ${s.start_time}`, { sm: true, onClick: () => { date.value = s.exam_date; st.value = s.start_time; } }))));
    }
  } });
  const rm = paper ? button("Remove", { kind: "danger", onClick: async () => { try { await del(`/api/exam-papers/${paper.id}`); m.close(); done(); } catch (e) { errorToast(e); } } }) : null;
  const m = modal({ title: paper ? "Edit paper" : "Add paper", body: h("div", { class: "stack" }, h("div", { class: "grid g2" }, field("Class", cls), field("Subject", sub), field("Date", date, { required: true }), field("Starts", st, { required: true }), field("Duration (minutes)", dur), field("Venue", room), field("Invigilator", inv)), field("Instructions", ins), sug), actions: [button("Cancel", { onClick: () => m.close() }), rm, save] });
}

// ------------------------------------------------------------ generator
async function generateTab(env, root) {
  const { ctx } = env;
  const classes = ctx.meta.classes.filter((c) => c.is_active);
  const sets = (await getSets(env)).filter((s) => s.status === "draft");
  const target = select(sets.map((s) => [s.id, s.name]), sets[0]?.id);
  const dflt = input({ type: "number", min: 0, max: 10, value: 0 });
  const boxes = classes.map((c) => ({ c, el: h("input", { type: "checkbox", checked: true }) }));
  const out = h("div", { class: "stack" });
  const go = button("Generate preview", { kind: "primary", ico: "refresh", onClick: async () => {
    go.disabled = true;
    try {
      const r = await post("/api/timetable/generate", { class_ids: boxes.filter((b) => b.el.checked).map((b) => b.c.id), default_lessons: Number(dflt.value) || 0, set_id: target.value ? Number(target.value) : null });
      const per = (await get("/api/timetable/periods")).periods;
      const probs = r.problems.length ? card("What the generator found", h("ul", { class: "plain stack-sm" }, r.problems.map((p) => h("li", null, badge(p.level === "error" ? "Cannot continue" : "Note", p.level === "error" ? "bad" : "warn"), " ", p.message, p.fix ? h("div", { class: "small muted" }, "Suggested fix: " + p.fix) : null)))) : null;
      let prev = null;
      if (r.slots.length) {
        const byClass = {}; r.slots.forEach((s) => { (byClass[s.class_id] ||= []).push(s); });
        prev = card(`Preview: ${r.summary.lessons_placed} of ${r.summary.lessons_requested} lessons placed`, h("div", { class: "stack" }, Object.entries(byClass).map(([cid, sl]) => h("div", null, h("h3", null, sl[0].class_name),
          h("div", { class: "table-wrap" }, h("table", { class: "table tt-table" }, h("thead", null, h("tr", null, h("th", null, "Time"), [1, 2, 3, 4, 5].map((d) => h("th", null, DAY[d])))),
            h("tbody", null, per.filter((p) => p.kind === "lesson").map((p) => h("tr", null, h("th", { scope: "row" }, p.label), [1, 2, 3, 4, 5].map((d) => { const s = sl.find((x) => x.weekday === d && x.period_id === p.id); return h("td", null, s ? h("div", { class: "lesson", style: { background: lessonColour(s.subject_id) } }, h("b", null, s.subject_name), h("div", { class: "tiny" }, s.teacher_name || "No teacher")) : ""); }))))))))),
          { actions: r.feasible && target.value ? button("Approve and save to draft", { kind: "primary", ico: "check", onClick: async () => { try { const a = await post(`/api/timetable/sets/${target.value}/apply`, { slots: r.slots }); toast(`Saved ${a.saved} lessons. Review it under Class timetable, then publish.`, "success"); location.hash = "#/timetable/class"; } catch (e) { errorToast(e); } } }) : null });
      }
      mount(out, r.feasible ? notice("A valid timetable was found with no clashes. Review it, then approve to save it as a draft.", "good", "check") : notice("The timetable could not be generated as requested. See why below.", "bad", "alert"), probs, prev);
    } catch (e) { errorToast(e); } finally { go.disabled = false; }
  } });
  mount(root, card("Auto-generate a timetable", h("div", { class: "stack" },
    h("p", { class: "muted" }, "The generator follows your real rules: lessons per week for each subject, assigned teachers, teacher availability, lesson periods and school days. It never places a teacher or class in two places and explains anything it cannot fit. Nothing is saved until you approve the preview."),
    sets.length ? field("Save into draft", target, { hint: "Existing lessons of the selected classes in that draft are replaced when you approve." }) : notice("Create a draft timetable first (Class timetable tab, New timetable).", "warn", "info"),
    field("Default lessons per week", dflt, { hint: "Used only for subjects with no rule set (Setup tab). Leave 0 to schedule only subjects with rules." }),
    h("div", null, h("b", { class: "small" }, "Classes"), h("div", { class: "row", style: { gap: "12px", flexWrap: "wrap" } }, boxes.map((b) => h("label", { class: "row", style: { gap: "4px" } }, b.el, b.c.name)))), h("div", null, go))), out);
}

// ------------------------------------------------------------ analytics
async function analyticsTab(env, root) {
  load(root, async () => {
    const a = await get("/api/timetable/analytics");
    const bar = (rows, key, val, tone = "") => rows.length ? h("div", { class: "stack-sm" }, rows.map((r) => { const max = Math.max(...rows.map((x) => x[val]), 1); return h("div", { class: "hbar" }, h("span", { class: "hbar-l" }, r[key]), h("span", { class: "hbar-t" }, h("span", { class: "hbar-f " + tone, style: { width: `${(r[val] / max) * 100}%` } })), h("b", null, r[val])); })) : h("p", { class: "muted" }, "No data yet.");
    const wl = a.workload || [];
    return h("div", { class: "stack" }, a.set ? notice(`Showing: ${a.set.name} (${a.set.status})`, "info", "clock") : notice("No class timetable exists yet.", "warn", "info"),
      h("div", { class: "grid g-stats" }, stat({ label: "Lessons scheduled", value: a.lessons ?? 0 }), stat({ label: "Classes scheduled", value: a.classes_total ? `${a.classes_scheduled}/${a.classes_total}` : 0 }), stat({ label: "Teachers teaching", value: a.teachers_total ? `${a.teachers_scheduled}/${a.teachers_total}` : 0 }),
        stat({ label: "Conflicts", value: a.conflicts ?? 0, tone: a.conflicts ? "bad" : "good" }), stat({ label: "Warnings", value: a.warnings ?? 0, tone: a.warnings ? "warn" : "" }), stat({ label: "Free teacher periods", value: a.free_periods_total ?? 0 }),
        stat({ label: "Exam papers", value: a.exams.papers }), stat({ label: "Exam clashes", value: a.exams.conflicts, tone: a.exams.conflicts ? "bad" : "good" })),
      h("div", { class: "grid g2" }, card("Lessons per day", bar(Object.entries(a.per_day || {}).map(([d, n]) => ({ d, n })), "d", "n")), card("Most scheduled subjects", bar(a.subjects || [], "name", "n")),
        card("Teacher workload (lessons a week)", bar(wl.map((w) => ({ name: w.name, n: w.lessons })), "name", "n")), card("Room usage", bar(a.room_usage || [], "name", "n")),
        card("Exam timetables by type", bar(a.exams.by_type, "type", "n"))), a.overloaded?.length ? notice("Overloaded teachers: " + a.overloaded.join(", "), "warn", "alert") : null);
  });
}

// ------------------------------------------------------------ setup (periods, rooms, availability, rules)
async function setupTab(env, root) {
  const { ctx, manage } = env;
  const box = h("div", { class: "stack" });
  mount(root, box);
  const draw = async () => {
    const [per, rm] = await Promise.all([get("/api/timetable/periods"), get("/api/rooms")]);
    const teachers = manage ? await getTeachers() : [];
    const label = input({ placeholder: "Period 1" }), st = input({ type: "time" }), en = input({ type: "time" }), kind = select(per.kinds.map((k) => [k, k[0].toUpperCase() + k.slice(1)]), "lesson");
    const rname = input({ placeholder: "Room 1" }), rkind = select([["classroom", "Classroom"], ["lab", "Laboratory"], ["hall", "Hall"], ["field", "Field"], ["other", "Other"]], "classroom"), rcap = input({ type: "number", min: 1, placeholder: "Capacity" });
    const periods = manage ? card("School day: periods, breaks, lunch, assembly", h("div", { class: "stack" },
      per.periods.length ? h("ul", { class: "plain stack-sm" }, per.periods.map((p) => h("li", { class: "row between" }, h("span", null, `${p.label} | ${p.start_time} - ${p.end_time} `, badge(p.kind, p.kind === "lesson" ? "info" : "warn")), button("Remove", { sm: true, kind: "danger", onClick: async () => { if (await confirmDialog({ title: "Remove period?", message: "Lessons placed in this period are removed from every timetable.", confirmText: "Remove", danger: true })) { try { await del(`/api/timetable/periods/${p.id}`); draw(); } catch (e) { errorToast(e); } } } })))) : h("p", { class: "muted" }, "No periods yet."),
      h("div", { class: "grid g2" }, field("Name", label), field("Type", kind), field("Starts", st), field("Ends", en)),
      h("div", null, button("Add period", { kind: "primary", ico: "plus", onClick: async () => { try { await post("/api/timetable/periods", { label: label.value, start_time: st.value, end_time: en.value, kind: kind.value }); draw(); } catch (e) { errorToast(e); } } })))) : null;
    const rooms = card("Rooms and venues", h("div", { class: "stack" }, rm.rooms.length ? h("ul", { class: "plain stack-sm" }, rm.rooms.map((r) => h("li", { class: "row between" }, h("span", null, `${r.name} `, badge(r.kind, "info"), r.capacity ? ` seats ${r.capacity}` : ""), button("Remove", { sm: true, kind: "danger", onClick: async () => { try { await del(`/api/rooms/${r.id}`); draw(); } catch (e) { errorToast(e); } } })))) : h("p", { class: "muted" }, "No rooms yet."),
      h("div", { class: "grid g2" }, field("Name", rname), field("Type", rkind), field("Capacity", rcap)), h("div", null, button("Add room", { kind: "primary", ico: "plus", onClick: async () => { try { await post("/api/rooms", { name: rname.value, kind: rkind.value, capacity: rcap.value ? Number(rcap.value) : null }); draw(); } catch (e) { errorToast(e); } } }))));
    const avail = manage ? card("Teacher availability", h("div", null, h("p", { class: "muted" }, "Mark periods when a teacher cannot teach. Timetables and the generator will respect them."), button("Set availability", { ico: "settings", onClick: () => availabilityDialog(teachers, per.periods.filter((p) => p.kind === "lesson")) }))) : null;
    const rules = manage ? card("Lessons per week", h("div", null, h("p", { class: "muted" }, "Set how many lessons each subject needs per week for each class. The generator and validation use this."), button("Set lessons per week", { ico: "settings", onClick: () => rulesDialog(ctx) }))) : null;
    mount(box, periods, h("div", { class: "grid g2" }, rooms, h("div", { class: "stack" }, avail, rules)));
  };
  draw();
}

async function availabilityDialog(teachers, periods) {
  const tch = select(teachers.map((t) => [t.id, t.full_name]), teachers[0]?.id);
  const grid = h("div");
  let on = new Set();
  const draw = async () => {
    const r = await get("/api/timetable/availability", { teacher_id: tch.value });
    on = new Set(r.unavailable.map((u) => `${u.weekday}-${u.period_id}`));
    mount(grid, h("div", { class: "table-wrap" }, h("table", { class: "table" }, h("thead", null, h("tr", null, h("th", null, ""), [1, 2, 3, 4, 5].map((d) => h("th", null, DAY[d].slice(0, 3))))),
      h("tbody", null, periods.map((p) => h("tr", null, h("th", { scope: "row" }, p.label), [1, 2, 3, 4, 5].map((d) => { const k = `${d}-${p.id}`; const cb = h("input", { type: "checkbox", checked: on.has(k), "aria-label": `${DAY[d]} ${p.label} unavailable` }); cb.onchange = () => (cb.checked ? on.add(k) : on.delete(k)); return h("td", null, cb); })))))));
  };
  tch.addEventListener("change", draw);
  const m = modal({ title: "Teacher availability", body: h("div", { class: "stack" }, field("Teacher", tch), h("p", { class: "small muted" }, "Tick the periods the teacher is NOT available."), grid),
    actions: [button("Cancel", { onClick: () => m.close() }), button("Save", { kind: "primary", onClick: async () => { try { await put("/api/timetable/availability", { teacher_id: Number(tch.value), unavailable: [...on].map((k) => { const [w, p] = k.split("-"); return { weekday: Number(w), period_id: Number(p) }; }) }); m.close(); toast("Availability saved.", "success"); } catch (e) { errorToast(e); } } })] });
  draw();
}

async function rulesDialog(ctx) {
  const classes = ctx.meta.classes.filter((c) => c.is_active);
  const cls = select(classes.map((c) => [c.id, c.name]), classes[0]?.id);
  const list = h("div");
  let inputs = [];
  const draw = async () => {
    const r = await get("/api/timetable/rules", { class_id: cls.value });
    inputs = r.rules.map((x) => ({ x, el: input({ type: "number", min: 0, max: 20, value: x.lessons_per_week }) }));
    mount(list, inputs.length ? h("ul", { class: "plain stack-sm" }, inputs.map(({ x, el }) => h("li", { class: "row between" }, h("span", null, h("b", null, x.subject_name), h("span", { class: "small muted" }, ` ${x.teacher_name || "no teacher assigned"}`)), el))) : h("p", { class: "muted" }, "This class has no subjects yet."));
  };
  cls.addEventListener("change", draw);
  const m = modal({ title: "Lessons per week", body: h("div", { class: "stack" }, field("Class", cls), list), actions: [button("Cancel", { onClick: () => m.close() }), button("Save", { kind: "primary", onClick: async () => { try { await put("/api/timetable/rules", { class_id: Number(cls.value), rules: inputs.map(({ x, el }) => ({ subject_id: x.subject_id, lessons_per_week: Number(el.value) || 0 })) }); m.close(); toast("Saved.", "success"); } catch (e) { errorToast(e); } } })] });
  draw();
}

async function calendarTab(ctx, root) {
  const manage = ctx.can("calendar.manage");
  const draw = () => load(root, async () => {
    const today = new Date().toISOString().slice(0, 10);
    const r = await get("/api/calendar", { from: today });
    const t = input({ maxlength: 120 }), k = select(Object.entries(KIND), "event"), s = input({ type: "date" }), e = input({ type: "date" }), d = textarea({ rows: 2, maxlength: 500 });
    const form = manage ? card("Add a date", h("div", { class: "stack" }, field("Title", t, { required: true }), h("div", { class: "grid g2" }, field("Type", k), field("Starts", s, { required: true }), field("Ends (optional)", e)), field("Details", d),
      h("div", null, button("Add to calendar", { kind: "primary", ico: "plus", onClick: async () => { try { await post("/api/calendar", { title: t.value, kind: k.value, start_date: s.value, end_date: e.value || null, description: d.value }); toast("Added.", "success"); draw(); } catch (x) { errorToast(x); } } })))) : null;
    const list = r.events.length ? card("Upcoming", h("ul", { class: "plain stack-sm" }, r.events.map((v) => h("li", { class: "row between" },
      h("div", null, h("b", null, v.title), " ", badge(KIND[v.kind], TONE[v.kind]), h("div", { class: "small muted" }, v.start_date === v.end_date ? fmtDate(v.start_date) : `${fmtDate(v.start_date)} to ${fmtDate(v.end_date)}`), v.description ? h("div", { class: "small" }, v.description) : null),
      manage ? button("Delete", { sm: true, kind: "danger", onClick: async () => { try { await del(`/api/calendar/${v.id}`); draw(); } catch (x) { errorToast(x); } } }) : null)))) : empty("No upcoming dates", "Holidays, exams and meetings added by the school office appear here.", "calendar");
    return h("div", { class: "stack" }, form, list);
  });
  draw();
}
