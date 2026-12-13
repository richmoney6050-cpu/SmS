// Class timetable (grid of days by periods) and the school calendar.
import { del, get, post, put } from "../lib/api.js";
import { badge, button, card, confirmDialog, empty, errorToast, field, fmtDate, h, input, load, modal, mount, pageHead, select, tabs, textarea, toast } from "../lib/ui.js";

const KIND = { event: "Event", holiday: "Holiday", exam: "Exam", meeting: "Meeting", deadline: "Deadline" };
const TONE = { event: "info", holiday: "good", exam: "warn", meeting: "", deadline: "bad" };

export async function render(ctx, view, params) {
  const active = params[0] === "calendar" ? "calendar" : "timetable";
  const body = h("div", { class: "stack" });
  mount(view, pageHead("Timetable & Calendar", "Weekly lessons for every class and teacher, and the school's important dates."),
    tabs([{ id: "timetable", label: "Timetable", icon: "clock" }, { id: "calendar", label: "School calendar", icon: "calendar" }], active, (t) => { location.hash = "#/timetable/" + t; }), body);
  return active === "calendar" ? calendarTab(ctx, body) : timetableTab(ctx, body);
}

async function timetableTab(ctx, root) {
  const manage = ctx.can("timetable.manage");
  const classes = ctx.meta.classes.filter((c) => c.is_active);
  const mine = ctx.user.teacher_id;
  const mode = select([["class", "By class"], ["teacher", "By teacher"]], mine && !manage ? "teacher" : "class", { "aria-label": "View" });
  const cls = select(classes.map((c) => [c.id, c.name]), classes[0]?.id, { "aria-label": "Class" });
  const tch = select([], "", { "aria-label": "Teacher" });
  const out = h("div");
  let teachers = [];
  try { teachers = (await get("/api/teachers")).teachers; } catch { /* teachers list is optional for read-only roles */ }
  tch.append(...teachers.map((t) => h("option", { value: t.id, selected: t.id === mine }, t.full_name)));
  const bar = h("div", { class: "toolbar" }, field("View", mode), field("Class", cls), field("Teacher", tch), manage ? button("Set up periods", { ico: "settings", onClick: () => periodsDialog(draw) }) : null);
  const sync = () => { cls.parentElement.style.display = mode.value === "class" ? "" : "none"; tch.parentElement.style.display = mode.value === "teacher" ? "" : "none"; };
  [mode, cls, tch].forEach((e) => e.addEventListener("change", () => { sync(); draw(); }));
  mount(root, bar, out); sync();

  function draw() {
    const q = mode.value === "class" ? { class_id: cls.value } : { teacher_id: tch.value };
    if (!q.class_id && !q.teacher_id) return mount(out, empty("Nothing to show", "Choose a class or a teacher.", "clock"));
    load(out, async () => {
      const r = await get("/api/timetable", q);
      if (!r.periods.length) return empty("No periods set up", manage ? "Use \"Set up periods\" to add the school day's periods and breaks." : "The school office has not set up the timetable yet.", "clock");
      const days = Object.entries(r.days).filter(([d]) => Number(d) <= 5 || r.slots.some((s) => s.weekday === Number(d)));
      const cell = (d, p) => {
        if (p.is_break) return h("td", { class: "muted small", style: { textAlign: "center" } }, "Break");
        const s = r.slots.find((x) => x.weekday === Number(d) && x.period_id === p.id);
        const inner = s ? h("div", null, h("b", null, s.subject_name), h("div", { class: "tiny muted" }, mode.value === "class" ? (s.teacher_name || "No teacher") : s.class_name, s.room ? ` | ${s.room}` : "")) : h("span", { class: "muted" }, manage && mode.value === "class" ? "+" : "");
        const td = h("td", { style: manage && mode.value === "class" ? { cursor: "pointer" } : null }, inner);
        if (manage && mode.value === "class") { td.tabIndex = 0; td.setAttribute("role", "button"); const open = () => slotDialog(Number(cls.value), Number(d), p, s, teachers, ctx, draw); td.onclick = open; td.onkeydown = (e) => { if (e.key === "Enter") open(); }; }
        return td;
      };
      return card(mode.value === "class" ? classes.find((c) => String(c.id) === cls.value)?.name : tch.selectedOptions[0]?.textContent,
        h("div", { class: "table-wrap" }, h("table", { class: "table" }, h("thead", null, h("tr", null, h("th", null, "Time"), days.map(([, n]) => h("th", null, n)))),
          h("tbody", null, r.periods.map((p) => h("tr", null, h("th", { scope: "row" }, h("div", null, p.label), h("div", { class: "tiny muted" }, `${p.start_time} - ${p.end_time}`)), days.map(([d]) => cell(d, p))))))), { flush: true });
    });
  }
  draw();
}

function slotDialog(classId, weekday, period, slot, teachers, ctx, done) {
  const subj = select([["", "Choose subject"], ...ctx.meta.subjects.map((s) => [s.id, s.name])], slot?.subject_id || "");
  const tch = select([["", "No teacher yet"], ...teachers.map((t) => [t.id, t.full_name])], slot?.teacher_id || "");
  const room = input({ value: slot?.room || "", placeholder: "Optional" });
  const save = button("Save", { kind: "primary", onClick: async () => {
    if (!subj.value) return toast("Choose a subject.", "warn");
    try { await put("/api/timetable/slot", { class_id: classId, weekday, period_id: period.id, subject_id: Number(subj.value), teacher_id: tch.value ? Number(tch.value) : null, room: room.value }); m.close(); done(); } catch (e) { errorToast(e); }
  } });
  const clear = slot ? button("Clear", { kind: "danger", onClick: async () => { try { await del(`/api/timetable/slot/${slot.id}`); m.close(); done(); } catch (e) { errorToast(e); } } }) : null;
  const m = modal({ title: `${period.label} (${period.start_time} - ${period.end_time})`, size: "sm", body: h("div", { class: "stack" }, field("Subject", subj), field("Teacher", tch, { hint: "A teacher cannot be placed in two classes at the same time." }), field("Room", room)), actions: [button("Cancel", { onClick: () => m.close() }), clear, save] });
}

async function periodsDialog(done) {
  const box = h("div", { class: "stack" });
  const m = modal({ title: "School day periods", body: box, actions: [button("Close", { onClick: () => { m.close(); done(); } })] });
  const draw = async () => {
    const r = await get("/api/timetable/periods");
    const label = input({ placeholder: "Period 1" }), st = input({ type: "time" }), en = input({ type: "time" }), br = h("input", { type: "checkbox" });
    mount(box, r.periods.length ? h("ul", { class: "plain" }, r.periods.map((p) => h("li", { class: "row between" }, h("span", null, `${p.label} | ${p.start_time} - ${p.end_time}`, p.is_break ? " (break)" : ""),
      button("Remove", { sm: true, kind: "danger", onClick: async () => { if (await confirmDialog({ title: "Remove period?", message: "Lessons placed in this period are removed too.", confirmText: "Remove", danger: true })) { try { await del(`/api/timetable/periods/${p.id}`); draw(); } catch (e) { errorToast(e); } } } })))) : h("p", { class: "muted" }, "No periods yet."),
      h("div", { class: "grid g2" }, field("Name", label), field("Starts", st), field("Ends", en), h("label", { class: "row", style: { gap: "6px" } }, br, "This is a break")),
      button("Add period", { kind: "primary", ico: "plus", onClick: async () => { try { await post("/api/timetable/periods", { label: label.value, start_time: st.value, end_time: en.value, is_break: br.checked }); draw(); } catch (e) { errorToast(e); } } }));
  };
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
