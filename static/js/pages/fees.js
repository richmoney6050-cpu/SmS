// Fees & Dues Management: dashboard, record payment, payments & receipts, outstanding, set fees, dues, reports, student accounts.
// Every figure comes from /api/fees/*; the server decides who may read or change anything.
import { ApiError, download, get, post, put } from "../lib/api.js";
import { barChart, hbarChart, lineChart } from "../lib/charts.js";
import { applyErrors, badge, button, card, confirmDialog, dataTable, debounce, empty, errorToast, field, fmtDate, h, icon, input, loading, modal, mount, named, notice, pageHead, select, setFieldError, stat, tabs, textarea, toast } from "../lib/ui.js";
import { classOptions, yearOptions } from "./common.js";
import { renderDoc } from "./reports.js";

const TABS = [["dashboard", "Dashboard", "chart"], ["record", "Record Payment", "wallet"], ["payments", "Payments", "file"], ["outstanding", "Outstanding", "alert"],
  ["fees", "Set Fees", "settings"], ["dues", "Dues", "clock"], ["reports", "Reports", "download"]];
const TONE = { fully_paid: "good", partial: "warn", unpaid: "bad", overpaid: "info", none: "" };
const fm = (n) => `GH₵ ${Number(n || 0).toLocaleString(undefined, { minimumFractionDigits: 2, maximumFractionDigits: 2 })}`;
const pct = (v) => (v === null || v === undefined ? "-" : `${v}%`);
const today = () => new Date().toLocaleDateString("en-CA");
const money = (n) => h("span", { class: "money" }, fm(n));
const sBadge = (status, label) => badge(label || status, TONE[status] || "");
const MONTHS = ["Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec"];
const monthLabel = (ym) => { const [y, m] = ym.split("-"); return `${MONTHS[+m - 1]} ${y.slice(2)}`; };

function termChoices(S, yearId, all = "All terms") {
  return [["", all], ...S.meta.terms.filter((t) => !yearId || String(t.year_id) === String(yearId)).map((t) => {
    const y = S.meta.years.find((x) => x.id === t.year_id);
    return [t.id, `${t.name} ${y ? y.name : ""}${t.is_current ? " (current)" : ""}`];
  })];
}
function scopePicker(S, onChange, { year = "", term = "", withAll = true } = {}) {
  const y = select(yearOptions(S.meta, withAll ? "All years" : "Choose year").filter((o) => withAll || o[0] !== ""), year, { "aria-label": "Academic year" });
  const t = select(termChoices(S, year), term, { "aria-label": "Academic term" });
  y.addEventListener("change", () => { mount(t, ...termChoices(S, y.value).map(([v, l]) => h("option", { value: v }, l))); t.value = ""; onChange(); });
  t.addEventListener("change", onChange);
  return { y, t, node: [field("Academic year", y), field("Academic term", t)] };
}

export async function render(ctx, view, params) {
  const fmeta = await get("/api/fees/meta");
  const S = { ctx, meta: ctx.meta, fm: fmeta, manage: !!fmeta.can_manage };
  const [tab = "dashboard", arg] = params;
  if (tab === "student") {
    const body = h("div", { class: "view" });
    mount(view, pageHead("Student Fee Account", "Fees, payments, receipts and waivers for one student."), body);
    return studentAccount(S, body, Number(arg));
  }
  const active = TABS.some((t) => t[0] === tab) ? tab : "dashboard";
  const body = h("div", { class: "view" });
  mount(view, pageHead("Fees & Dues Management", "Set fees, record payments, issue receipts and follow up outstanding balances. Visible to authorised administrators only."),
    tabs(TABS.map(([id, label, ico]) => ({ id, label, icon: ico })), active, (t) => { location.hash = "#/fees/" + (t === "dashboard" ? "" : t); }), body);
  const fn = { dashboard, record, payments, outstanding, fees: feesTab, dues, reports }[active];
  return fn(S, body, arg);
}

// ================================================================== dashboard
async function dashboard(S, root) {
  const sc = S.fm.default_scope;
  const bar = h("div", { class: "toolbar no-print" }), out = h("div", { class: "stack" });
  const pick = scopePicker(S, () => draw(), { year: sc.year_id || "", term: sc.term_id || "" });
  mount(bar, ...pick.node, button("Refresh", { ico: "refresh", sm: true, onClick: () => draw() }));
  mount(root, bar, out);
  async function draw() {
    mount(out, loading());
    try {
      const d = await get("/api/fees/dashboard", { year_id: pick.y.value || "0", term_id: pick.t.value || "" });
      const t = d.totals;
      const tone = t.percent === null ? "" : t.percent >= 80 ? "good" : t.percent >= 50 ? "warn" : "bad";
      const stats = h("div", { class: "grid g-stats" },
        stat({ label: "Total expected fees", value: fm(t.expected), sub: `${t.students} students charged`, ico: "wallet" }),
        stat({ label: "Total fees collected", value: fm(t.collected), sub: t.percent === null ? "Nothing charged yet" : `${t.percent}% of expected`, ico: "check", tone: "good" }),
        stat({ label: "Outstanding balances", value: fm(t.outstanding), ico: "alert", tone: t.outstanding ? "bad" : "good" }),
        stat({ label: "Collection rate", value: pct(t.percent), ico: "chart", tone }),
        stat({ label: "Fully paid students", value: t.fully_paid, ico: "check", tone: "good" }),
        stat({ label: "Partially paid students", value: t.partial, ico: "clock", tone: t.partial ? "warn" : "" }),
        stat({ label: "Unpaid students", value: t.unpaid, ico: "x", tone: t.unpaid ? "bad" : "good" }),
        stat({ label: "Overpaid students", value: t.overpaid, sub: t.credit_held ? `${fm(t.credit_held)} held as credit` : "No credit held", ico: "up", tone: t.overpaid ? "info" : "" }),
        stat({ label: "Waivers & discounts", value: fm(t.waived), ico: "shield" }));
      if (!t.students && !d.recent.length) { mount(out, stats, card(null, empty("No fees yet", S.manage ? "Start by setting school fees for a class, then record payments as money arrives." : "No fees have been set up yet.", "wallet",
        S.manage ? h("a", { class: "btn primary", href: "#/fees/fees" }, "Set school fees") : null))); return; }
      const split = card("Fees collected vs outstanding", hbarChart({ title: "Collected versus outstanding", labels: [d.scope.label], series: [{ name: "Collected", values: [d.totals.collected], color: "var(--s2)" }, { name: "Outstanding", values: [d.totals.outstanding], color: "var(--s5)" }], stacked: true, rowHeight: 56, format: (v) => `GH₵ ${Math.round(v).toLocaleString()}`, emptyText: "No fees charged yet." }));
      const cls = card("Payment performance by class", d.by_class.length ? hbarChart({ title: "Collected and outstanding by class", labels: d.by_class.map((c) => `${c.class_name} (${pct(c.percent)})`), series: [{ name: "Collected", values: d.by_class.map((c) => c.collected), color: "var(--s2)" }, { name: "Outstanding", values: d.by_class.map((c) => c.outstanding), color: "var(--s5)" }], stacked: true, format: (v) => `GH₵ ${Math.round(v).toLocaleString()}` }) : empty("No class data", "Assign fees to classes to see performance.", "school"));
      const monthly = card("Monthly collection trend", lineChart({ title: "Money received per month", labels: d.monthly.map((m) => monthLabel(m.month)), series: [{ name: "Collected (GH₵)", values: d.monthly.map((m) => m.total), color: "var(--s1)" }], format: (v) => `GH₵ ${Math.round(v).toLocaleString()}`, emptyText: "No payments recorded yet." }));
      const meth = card("Payment methods", d.methods.length ? hbarChart({ title: "Money received by payment method", labels: d.methods.map((m) => m.label), series: [{ name: "Received", values: d.methods.map((m) => m.total), color: "var(--s3)" }], format: (v) => `GH₵ ${Math.round(v).toLocaleString()}` }) : empty("No payments yet", "Methods appear once payments are recorded.", "wallet"));
      const recent = card("Recent payment activity", d.recent.length ? h("ul", { class: "list" }, d.recent.map((p) => h("li", { class: p.status === "reversed" ? "muted" : "", style: { justifyContent: "space-between" } },
        h("div", null, h("b", null, h("a", { href: `#/fees/student/${p.student_id}` }, p.full_name)), h("div", { class: "small muted" }, `${p.receipt_no} | ${p.method_label} | ${fmtDate(p.paid_on)} | by ${p.recorded_by}`)),
        h("div", { style: { textAlign: "right" } }, money(p.amount), p.status === "reversed" ? h("div", null, badge("Reversed", "bad")) : null)))) : empty("No payments yet", "Recorded payments will appear here.", "wallet"), { flush: true, actions: h("a", { class: "btn sm", href: "#/fees/payments" }, "All payments") });
      mount(out, stats, h("div", { class: "grid g-halves" }, split, cls), h("div", { class: "grid g-halves" }, monthly, meth), recent);
    } catch (e) { mount(out, notice(e.message, "bad", "alert")); }
  }
  draw();
}

// ================================================================== record payment
function studentPicker({ onPick, placeholder = "Search by student name or student ID" }) {
  const box = input({ type: "search", placeholder, "aria-label": "Search students", autocomplete: "off" });
  const list = h("ul", { class: "pick-list", "aria-live": "polite" });
  const search = debounce(async () => {
    const q = box.value.trim();
    if (!q) return mount(list);
    try {
      const r = await get("/api/fees/students/search", { q });
      mount(list, ...(r.students.length ? r.students.map((s) => h("li", null, h("button", { type: "button", onclick: () => onPick(s) },
        h("span", null, h("b", null, s.full_name), h("span", { class: "small muted" }, `  ${s.admission_no} | ${s.class_name || "No class"}`)),
        h("span", { class: "row", style: { gap: "8px" } }, s.balance ? h("span", { class: "money" }, fm(s.balance)) : null, sBadge(s.status, s.status_label))))) : [h("li", { class: "muted small", style: { padding: "8px" } }, "No student found.")]));
    } catch (e) { mount(list, h("li", { class: "small", style: { color: "var(--crit-ink)" } }, e.message)); }
  }, 250);
  box.addEventListener("input", search);
  return { node: h("div", { class: "stack-sm" }, box, list), box, clear: () => { box.value = ""; mount(list); } };
}

async function record(S, root, presetId) {
  if (!S.manage) return mount(root, card(null, empty("View-only access", "Your account can view financial records but cannot record payments.", "shield")));
  const left = h("div", { class: "stack" }), right = h("div", { class: "stack" });
  mount(root, h("div", { class: "pay-grid" }, left, right));
  const picker = studentPicker({ onPick: (s) => open(s.id) });
  mount(left, card("1. Find the student", picker.node));
  mount(right, card("2. Payment details", empty("Choose a student first", "Search for the student to see their balance and fee breakdown.", "users")));

  async function open(sid) {
    mount(right, card("Loading student account", loading()));
    let a;
    try { a = await get(`/api/fees/students/${sid}/account`); } catch (e) { return mount(right, notice(e.message, "bad", "alert")); }
    picker.clear();
    const t = a.overall;
    const summary = card(null, h("div", { class: "stack-sm" },
      h("div", { class: "row between" }, h("div", null, h("h3", { style: { margin: 0 } }, a.student.full_name), h("div", { class: "small muted" }, `${a.student.admission_no} | ${a.student.class_name || "No class"}`)),
        h("div", { class: "row" }, sBadge(t.status, t.status_label), h("a", { class: "btn sm", href: `#/fees/student/${sid}` }, "Full account"))),
      h("div", { class: "grid g-stats" },
        h("div", null, h("div", { class: "small muted" }, "Total due"), h("div", { class: "bigfig" }, fm(t.expected))),
        h("div", null, h("div", { class: "small muted" }, "Total paid"), h("div", { class: "bigfig" }, fm(t.paid))),
        h("div", null, h("div", { class: "small muted" }, "Remaining balance"), h("div", { class: "bigfig", style: { color: t.balance ? "var(--crit-ink)" : "var(--good-ink)" } }, fm(t.balance)))),
      h("div", null, h("div", { class: "small muted" }, `Payment progress: ${pct(t.percent)}${t.credit ? ` | Credit held: ${fm(t.credit)}` : ""}`), h("div", { class: "progress", role: "img", "aria-label": `${t.percent || 0}% paid` }, h("i", { style: { width: Math.min(100, t.percent || 0) + "%" } })))));
    const owing = a.charges.filter((c) => c.balance > 0 || c.net > c.paid);
    const breakdown = card("Fee breakdown", a.charges.length ? dataTable({ columns: [
      { key: "description", label: "Fee", render: (c) => h("span", null, c.description, c.kind === "due" ? h("span", { class: "small muted" }, " (due)") : null) },
      { key: "term_name", label: "Term", render: (c) => `${c.term_name} ${c.year_name}` },
      { key: "net", label: "Amount", align: "right", render: (c) => money(c.net) }, { key: "paid", label: "Paid", align: "right", render: (c) => money(c.paid) },
      { key: "balance", label: "Balance", align: "right", render: (c) => h("b", { class: "money", style: { color: c.balance ? "var(--crit-ink)" : "var(--good-ink)" } }, fm(c.balance)) }], rows: a.charges, sortKey: null })
      : empty("No fees assigned", "This student has no fees yet. Assign a fee or due first.", "info", h("a", { class: "btn", href: "#/fees/fees" }, "Set school fees")), { flush: true });
    const prev = a.previous_outstanding > 0 ? notice(`This student also owes ${fm(a.previous_outstanding)} from previous terms. Payments settle the oldest fees first.`, "warn", "alert") : null;

    // ---- the form
    const key = () => (crypto.randomUUID ? crypto.randomUUID() : String(Date.now()) + Math.random().toString(16).slice(2));
    let submitKey = key();
    const amount = input({ type: "text", inputmode: "decimal", placeholder: "0.00", autocomplete: "off" });
    const method = select(S.fm.methods.map((m) => [m.id, m.label]), "cash");
    const ref = input({ type: "text", maxlength: 60, autocomplete: "off" });
    const date = input({ type: "date", value: today(), max: today() });
    const note = textarea({ rows: 2, maxlength: 300, placeholder: "Optional note, e.g. first instalment" });
    const form = h("form", { class: "stack-sm", novalidate: true });
    const refField = named("reference", field("Transaction reference", ref, { hint: "Required for mobile money and bank transfers" }));
    const sync = () => { const need = method.value !== "cash"; refField.querySelector("label").firstChild.textContent = need ? "Transaction reference" : "Transaction reference (not needed for cash)"; };
    method.addEventListener("change", sync);
    const full = button("Pay full balance", { sm: true, onClick: () => { amount.value = t.balance ? t.balance.toFixed(2) : ""; amount.focus(); } });
    form.append(named("amount", field("Amount received (GH₵)", amount, { required: true, hint: t.balance ? `Outstanding balance: ${fm(t.balance)}` : "No balance owing. Any amount would be kept as credit." })), h("div", null, full),
      named("method", field("Payment method", method, { required: true })), refField, named("paid_on", field("Payment date", date, { required: true })), named("note", field("Description / note", note)),
      h("div", { class: "row", style: { justifyContent: "flex-end" } }, button("Save payment", { kind: "primary", ico: "check", type: "submit" })));
    sync();
    form.addEventListener("submit", async (e) => {
      e.preventDefault();
      const btn = form.querySelector("button[type=submit]");
      if (btn.getAttribute("aria-busy") === "true") return;
      form.querySelectorAll(".field").forEach((f) => setFieldError(f, ""));
      const amt = amount.value.trim().replace(/,/g, "");
      if (!/^\d+(\.\d{1,2})?$/.test(amt) || Number(amt) <= 0) return setFieldError(form.querySelector('[data-name="amount"]'), "Enter an amount greater than zero, with at most two decimals.");
      if (method.value !== "cash" && !ref.value.trim()) return setFieldError(refField, "Transaction reference is required.");
      const label = S.fm.methods.find((m) => m.id === method.value).label;
      const ok = await confirmDialog({ title: "Save this payment?", message: `Record ${fm(Number(amt))} from ${a.student.full_name} (${a.student.admission_no}) by ${label}${ref.value.trim() ? `, reference ${ref.value.trim()}` : ""}, dated ${fmtDate(date.value)}? Payments cannot be edited afterwards; mistakes are corrected by reversing.`, confirmText: "Save payment" });
      if (!ok) return;
      btn.setAttribute("aria-busy", "true"); btn.disabled = true;
      const base = { student_id: sid, amount: amt, method: method.value, reference: ref.value.trim() || null, paid_on: date.value, note: note.value.trim() || null, idempotency_key: submitKey };
      try {
        let r;
        for (let extra = {}; ;) {
          try { r = await post("/api/fees/payments", { ...base, ...extra }); break; } catch (err) {
            if (err instanceof ApiError && err.code === "overpayment") {
              if (!(await confirmDialog({ title: "Amount is more than the balance", message: err.message, confirmText: "Record as credit" }))) throw Object.assign(new Error("cancelled"), { cancelled: true });
              extra = { ...extra, allow_overpayment: true };
            } else if (err instanceof ApiError && err.code === "possible_duplicate") {
              if (!(await confirmDialog({ title: "Possible duplicate", message: err.message, confirmText: "Record it again", danger: true }))) throw Object.assign(new Error("cancelled"), { cancelled: true });
              extra = { ...extra, confirm_duplicate: true };
            } else throw err;
          }
        }
        toast(r.replayed ? "This payment had already been saved." : "Payment saved.", "success");
        submitKey = key();
        receiptModal(S, r.payment.id);
        open(sid);
      } catch (err) {
        if (err.cancelled) return;
        applyErrors(form, err); if (!(err instanceof ApiError)) errorToast(err);
      } finally { btn.removeAttribute("aria-busy"); btn.disabled = false; }
    });
    mount(right, summary, prev, breakdown, card("2. Payment details", form));
  }
  if (presetId) open(Number(presetId));
}

// ================================================================== receipts
export async function receiptModal(S, pid, { after } = {}) {
  const holder = h("div", null, loading("Preparing receipt..."));
  let doc = null;
  const m = modal({ title: "Payment receipt", size: "lg", body: holder, onClose: after, actions: [
    button("Print", { ico: "printer", onClick: () => { document.body.classList.add("print-receipt"); const done = () => { document.body.classList.remove("print-receipt"); window.removeEventListener("afterprint", done); }; window.addEventListener("afterprint", done); window.print(); setTimeout(done, 2000); } }),
    button("Download PDF", { kind: "primary", ico: "download", onClick: async () => { try { await download(`/api/fees/payments/${pid}/receipt`, { format: "pdf" }, "receipt.pdf"); toast("Receipt downloaded.", "success"); } catch (e) { errorToast(e); } } }),
    button("Close", { onClick: () => m.close() })] });
  try { doc = (await get(`/api/fees/payments/${pid}/receipt`)).report; mount(holder, renderDoc(doc)); } catch (e) { mount(holder, notice(e.message, "bad", "alert")); }
}

async function reverseDialog(S, p, done) {
  const reason = textarea({ rows: 3, maxlength: 200, placeholder: "Why is this payment being reversed? (at least 5 characters)" });
  const f = named("reason", field("Reason for reversal", reason, { required: true }));
  const m = modal({ title: `Reverse receipt ${p.receipt_no}`, size: "sm", body: h("div", { class: "stack-sm" }, notice(`${fm(p.amount)} from ${p.full_name} will be removed from their balance. The receipt stays on record, marked as reversed. To correct a mistake, reverse it, then record the right payment.`, "warn", "alert"), f),
    actions: [button("Cancel", { onClick: () => m.close() }), button("Reverse payment", { kind: "danger", onClick: async (e, b) => {
      setFieldError(f, "");
      if (reason.value.trim().length < 5) return setFieldError(f, "Please give a reason (at least 5 characters).");
      try { await post(`/api/fees/payments/${p.id}/reverse`, { reason: reason.value.trim() }); toast("Payment reversed.", "success"); m.close(); done(); } catch (err) { errorToast(err); }
    } })] });
}

// ================================================================== payments & receipts
async function payments(S, root) {
  const q = input({ type: "search", placeholder: "Search name, student ID, receipt or reference", "aria-label": "Search payments" });
  const cls = select(classOptions(S.meta), "", { "aria-label": "Class" });
  const method = select([["", "All methods"], ...S.fm.methods.map((m) => [m.id, m.label])], "");
  const status = select([["", "All payments"], ["valid", "Valid"], ["reversed", "Reversed"]], "");
  const from = input({ type: "date" }), to = input({ type: "date" });
  const holder = h("div"), pager = h("div", { class: "row between no-print" });
  let page = 1;
  const params = () => ({ q: q.value.trim(), class_id: cls.value, method: method.value, status: status.value, date_from: from.value, date_to: to.value });
  const draw = debounce(async () => {
    mount(holder, loading());
    try {
      const r = await get("/api/fees/payments", { ...params(), page, limit: 25 });
      mount(holder, r.payments.length ? dataTable({ columns: [
        { key: "receipt_no", label: "Receipt", render: (p) => h("b", null, p.receipt_no) }, { key: "paid_on", label: "Date", render: (p) => fmtDate(p.paid_on) },
        { key: "full_name", label: "Student", render: (p) => h("a", { href: `#/fees/student/${p.student_id}` }, p.full_name) }, { key: "class_name", label: "Class" },
        { key: "amount", label: "Amount", align: "right", render: (p) => money(p.amount) }, { key: "method_label", label: "Method" }, { key: "reference", label: "Reference" },
        { key: "status", label: "Status", render: (p) => (p.status === "reversed" ? badge("Reversed", "bad") : badge("Valid", "good")) }, { key: "recorded_by", label: "Recorded by" },
        { key: "id", label: "", sortable: false, render: (p) => h("div", { class: "row", style: { gap: "6px" } }, button("Receipt", { sm: true, ico: "file", onClick: () => receiptModal(S, p.id) }),
          S.manage && p.status === "valid" ? button("Reverse", { sm: true, onClick: () => reverseDialog(S, p, draw) }) : null) }], rows: r.payments, sortKey: null })
        : empty("No payments found", "Recorded payments appear here with their receipts.", "wallet"));
      mount(pager, h("span", { class: "small muted" }, `${r.total} payment${r.total === 1 ? "" : "s"} | total received (valid): ${fm(r.sum)}`),
        h("div", { class: "row" }, button("Previous", { sm: true, disabled: page <= 1, onClick: () => { page--; draw(); } }), h("span", { class: "small" }, `Page ${r.page} of ${r.pages}`), button("Next", { sm: true, disabled: page >= r.pages, onClick: () => { page++; draw(); } })));
    } catch (e) { mount(holder, notice(e.message, "bad", "alert")); }
  }, 200);
  const reset = () => { page = 1; draw(); };
  [q, cls, method, status, from, to].forEach((c) => c.addEventListener(c === q ? "input" : "change", reset));
  const exp = (format) => async (e, b) => { try { await download("/api/fees/payments/export", { ...params(), format }, `payments.${format}`); toast("Download started.", "success"); } catch (err) { errorToast(err); } };
  mount(root, h("div", { class: "toolbar no-print" }, h("div", { class: "search" }, icon("search"), q), field("Class", cls), field("Method", method), field("Status", status), field("From", from), field("To", to),
    button("Excel", { ico: "download", onClick: exp("xlsx") }), button("PDF", { ico: "download", onClick: exp("pdf") })), holder, pager);
  draw();
}

// ================================================================== outstanding
async function outstanding(S, root) {
  const sc = S.fm.default_scope;
  const q = input({ type: "search", placeholder: "Search name or student ID", "aria-label": "Search students" });
  const cls = select(classOptions(S.meta), "");
  const flt = select([["all", "Everyone who owes"], ["none", "No payment made"], ["partial", "Part-paid"]], "all");
  const sort = select([["balance", "Highest balance first"], ["name", "Name (A-Z)"], ["class", "Class"], ["percent", "Least paid first"]], "balance");
  const pick = scopePicker(S, () => draw(), { year: sc.year_id || "", term: sc.term_id || "" });
  const holder = h("div"), summary = h("div", { class: "row no-print" });
  const params = () => ({ q: q.value.trim(), class_id: cls.value, filter: flt.value, year_id: pick.y.value || "0", term_id: pick.t.value || "", sort: sort.value, dir: sort.value === "balance" ? "desc" : sort.value === "percent" ? "asc" : "asc" });
  const draw = debounce(async () => {
    mount(holder, loading());
    try {
      const r = await get("/api/fees/outstanding", params());
      mount(summary, stat({ label: "Students owing", value: r.count, ico: "users", tone: r.count ? "warn" : "good" }), stat({ label: "Total outstanding", value: fm(r.total_outstanding), ico: "wallet", tone: r.total_outstanding ? "bad" : "good" }));
      mount(holder, r.students.length ? dataTable({ columns: [
        { key: "admission_no", label: "Student ID" }, { key: "full_name", label: "Name", render: (s) => h("a", { href: `#/fees/student/${s.student_id}` }, s.full_name) }, { key: "class_name", label: "Class" },
        { key: "expected", label: "Expected", align: "right", render: (s) => money(s.expected) }, { key: "paid", label: "Paid", align: "right", render: (s) => money(s.paid) },
        { key: "balance", label: "Balance", align: "right", render: (s) => h("b", { class: "money", style: { color: "var(--crit-ink)" } }, fm(s.balance)) }, { key: "percent", label: "Paid %", align: "right", render: (s) => pct(s.percent) },
        { key: "status", label: "Status", render: (s) => sBadge(s.status, s.paid === 0 ? "No payment" : s.status_label) },
        { key: "student_id", label: "", sortable: false, render: (s) => h("div", { class: "row", style: { gap: "6px" } }, S.manage ? h("a", { class: "btn sm primary", href: `#/fees/record/${s.student_id}` }, "Record payment") : null, h("a", { class: "btn sm", href: `#/fees/student/${s.student_id}` }, "Account")) }], rows: r.students, sortKey: null })
        : empty("No outstanding balances", "Nobody matches these filters, or every fee in this selection has been paid.", "check"));
    } catch (e) { mount(holder, notice(e.message, "bad", "alert")); }
  }, 200);
  [q].forEach((c) => c.addEventListener("input", draw)); [cls, flt, sort].forEach((c) => c.addEventListener("change", draw));
  const exp = (format) => async () => { try { await download("/api/fees/outstanding", { ...params(), format }, `outstanding.${format}`); toast("Download started.", "success"); } catch (err) { errorToast(err); } };
  mount(root, h("div", { class: "toolbar no-print" }, h("div", { class: "search" }, icon("search"), q), field("Class", cls), ...pick.node, field("Show", flt), field("Sort by", sort),
    button("Excel", { ico: "download", onClick: exp("xlsx") }), button("PDF", { ico: "download", onClick: exp("pdf") }), button("CSV", { ico: "download", onClick: exp("csv") })), summary, holder);
  draw();
}

// ================================================================== set school fees
async function feesTab(S, root) {
  const cats = h("div"), listHost = h("div");
  const sc = S.fm.default_scope;
  const pick = scopePicker(S, () => drawList(), { year: sc.year_id || "", term: sc.term_id || "" });
  const cls = select(classOptions(S.meta, { all: "All classes" }), "");
  cls.addEventListener("change", () => drawList());
  async function drawCats() {
    const m = await get("/api/fees/meta"); S.fm.categories = m.categories;
    mount(cats, card("Fee categories", h("div", { class: "stack-sm" }, h("div", { class: "chips" }, m.categories.map((c) => h("span", { class: "chip" }, c.name, c.is_active ? null : h("span", { class: "small" }, " (off)"),
      S.manage ? h("button", { type: "button", "aria-label": `${c.is_active ? "Switch off" : "Switch on"} ${c.name}`, title: c.is_active ? "Switch off" : "Switch on", onclick: async () => { try { await put(`/api/fees/categories/${c.id}`, { is_active: !c.is_active }); drawCats(); } catch (e) { errorToast(e); } } }, icon(c.is_active ? "x" : "check")) : null))),
      S.manage ? h("div", null, button("Add category", { sm: true, ico: "plus", onClick: addCategory })) : null)));
  }
  function addCategory() {
    const name = input({ maxlength: 60 }), desc = input({ maxlength: 200 });
    const f = h("form", { class: "stack-sm" }, named("name", field("Category name", name, { required: true })), named("description", field("Description", desc)));
    const m = modal({ title: "Add fee category", size: "sm", body: f, actions: [button("Cancel", { onClick: () => m.close() }), button("Add", { kind: "primary", onClick: async () => { try { await post("/api/fees/categories", { name: name.value, description: desc.value }); m.close(); toast("Category added.", "success"); drawCats(); } catch (e) { applyErrors(f, e); } } })] });
  }
  async function drawList() {
    mount(listHost, loading());
    try {
      const r = await get("/api/fees/structures", { year_id: pick.y.value, term_id: pick.t.value, class_id: cls.value });
      mount(listHost, r.structures.length ? dataTable({ columns: [
        { key: "category_name", label: "Fee" }, { key: "class_name", label: "Class", render: (s) => s.class_name || "All classes" }, { key: "term_name", label: "Term", render: (s) => `${s.term_name} ${s.year_name}` },
        { key: "amount", label: "Amount", align: "right", render: (s) => money(s.amount) }, { key: "due_date", label: "Deadline", render: (s) => (s.due_date ? fmtDate(s.due_date) : "-") },
        { key: "students", label: "Students charged", align: "right" }, { key: "collected", label: "Collected", align: "right", render: (s) => money(s.collected) },
        { key: "is_active", label: "Status", render: (s) => (s.is_active ? badge("Active", "good") : badge("Inactive", "")) },
        { key: "id", label: "", sortable: false, render: (s) => (S.manage ? h("div", { class: "row", style: { gap: "6px" } }, button("Edit", { sm: true, ico: "edit", onClick: () => editFee(s) }), s.is_active ? button("Assign", { sm: true, onClick: () => assignFee(s) }) : null) : null) }], rows: r.structures, sortKey: null })
        : empty("No fees set for this selection", S.manage ? "Add a fee to charge every student in a class for a term." : "No fees have been set up yet.", "wallet"));
    } catch (e) { mount(listHost, notice(e.message, "bad", "alert")); }
  }
  function addFee() {
    const cat = select([["", "Choose category"], ...S.fm.categories.filter((c) => c.is_active).map((c) => [c.id, c.name])], "");
    const term = select([["", "Choose term"], ...termChoices(S, "", "").slice(1)], S.fm.default_scope.term_id || "");
    const klass = select([["", "All classes"], ...classOptions(S.meta, { all: null })], "");
    const amount = input({ type: "text", inputmode: "decimal", placeholder: "0.00" }), due = input({ type: "date" });
    const assign = h("input", { type: "checkbox", checked: true });
    const f = h("form", { class: "stack-sm", novalidate: true }, named("category_id", field("Fee category", cat, { required: true })), named("term_id", field("Academic term", term, { required: true })),
      named("class_id", field("Class", klass, { hint: "Different classes can have different amounts: add one fee per class." })), named("amount", field("Amount per student (GH₵)", amount, { required: true })),
      named("due_date", field("Payment deadline (optional)", due)), h("label", { class: "switch" }, assign, h("span", { class: "track" }), h("span", null, "Charge the students in this class now")));
    const m = modal({ title: "Add school fee", body: f, actions: [button("Cancel", { onClick: () => m.close() }), button("Save fee", { kind: "primary", ico: "check", onClick: async () => {
      try { const r = await post("/api/fees/structures", { category_id: cat.value, term_id: term.value, class_id: klass.value || null, amount: amount.value, due_date: due.value || null, assign: assign.checked }); m.close(); toast(`Fee saved. ${r.assigned} student${r.assigned === 1 ? "" : "s"} charged.`, "success"); drawList(); } catch (e) { applyErrors(f, e); }
    } })] });
  }
  function editFee(s) {
    const amount = input({ type: "text", inputmode: "decimal", value: s.amount.toFixed(2) }), due = input({ type: "date", value: s.due_date || "" });
    const active = h("input", { type: "checkbox", checked: !!s.is_active });
    const f = h("form", { class: "stack-sm", novalidate: true }, notice("Changing the amount affects students assigned from now on. Students already charged keep the amount they were charged, so past records never change.", "info", "info"),
      named("amount", field("Amount per student (GH₵)", amount, { required: true })), named("due_date", field("Payment deadline", due)), h("label", { class: "switch" }, active, h("span", { class: "track" }), h("span", null, "Fee is active")));
    const m = modal({ title: `Edit ${s.category_name}${s.class_name ? " | " + s.class_name : ""}`, body: f, actions: [button("Cancel", { onClick: () => m.close() }), button("Save", { kind: "primary", onClick: async () => {
      try { await put(`/api/fees/structures/${s.id}`, { amount: amount.value, due_date: due.value || null, is_active: active.checked }); m.close(); toast("Fee updated.", "success"); drawList(); } catch (e) { applyErrors(f, e); }
    } })] });
  }
  function assignFee(s) {
    let chosen = [];
    const chips = h("div", { class: "chips" });
    const drawChips = () => mount(chips, ...chosen.map((c) => h("span", { class: "chip" }, c.full_name, h("button", { type: "button", "aria-label": `Remove ${c.full_name}`, onclick: () => { chosen = chosen.filter((x) => x.id !== c.id); drawChips(); } }, icon("x")))));
    const picker = studentPicker({ onPick: (st) => { if (!chosen.some((c) => c.id === st.id)) chosen.push(st); drawChips(); } });
    const m = modal({ title: `Assign ${s.category_name}`, body: h("div", { class: "stack" }, h("p", null, `Charge ${fm(s.amount)} to ${s.class_name ? "every active student in " + s.class_name : "every active student"}. Students who already have this fee are skipped, so nobody is charged twice.`),
      h("div", null, button(`Assign to ${s.class_name || "all classes"}`, { kind: "primary", onClick: async () => { try { const r = await post(`/api/fees/structures/${s.id}/assign`, {}); toast(`${r.assigned} charged, ${r.skipped} already had it.`, "success"); m.close(); drawList(); } catch (e) { errorToast(e); } } })),
      h("hr"), h("p", { class: "small muted" }, "Or charge only selected students:"), picker.node, chips),
      actions: [button("Close", { onClick: () => m.close() }), button("Assign to selected", { onClick: async () => { if (!chosen.length) return toast("Choose at least one student.", "warn"); try { const r = await post(`/api/fees/structures/${s.id}/assign`, { student_ids: chosen.map((c) => c.id) }); toast(`${r.assigned} charged, ${r.skipped} already had it.`, "success"); m.close(); drawList(); } catch (e) { errorToast(e); } } })] });
  }
  const tools = h("div", { class: "toolbar no-print" }, ...pick.node, field("Class", cls), S.manage ? button("Add school fee", { kind: "primary", ico: "plus", onClick: () => addFee() }) : null);
  mount(root, h("div", { class: "stack" }, cats, tools, listHost));
  await drawCats(); drawList();
}

// ================================================================== dues
async function dues(S, root) {
  const host = h("div");
  const sc = S.fm.default_scope;
  const pick = scopePicker(S, () => draw(), { year: sc.year_id || "", term: sc.term_id || "" });
  async function draw() {
    mount(host, loading());
    try {
      const r = await get("/api/fees/dues", { year_id: pick.y.value, term_id: pick.t.value });
      mount(host, r.dues.length ? dataTable({ columns: [
        { key: "title", label: "Due", render: (d) => h("b", null, d.title) }, { key: "category_name", label: "Category", render: (d) => d.category_name || "-" }, { key: "term_name", label: "Term", render: (d) => `${d.term_name} ${d.year_name}` },
        { key: "amount", label: "Amount", align: "right", render: (d) => money(d.amount) }, { key: "due_date", label: "Deadline", render: (d) => (d.due_date ? h("span", null, fmtDate(d.due_date), d.overdue ? h("span", null, " ", badge("Overdue", "bad")) : null) : "-") },
        { key: "students", label: "Students", align: "right" }, { key: "collected", label: "Collected", align: "right", render: (d) => money(d.collected) }, { key: "is_active", label: "Status", render: (d) => (d.is_active ? badge("Active", "good") : badge("Inactive", "")) },
        { key: "id", label: "", sortable: false, render: (d) => h("div", { class: "row", style: { gap: "6px" } }, button("Students", { sm: true, ico: "users", onClick: () => viewStudents(d) }), S.manage ? button("Edit", { sm: true, ico: "edit", onClick: () => editDue(d) }) : null, S.manage && d.is_active ? button("Assign more", { sm: true, onClick: () => assignMore(d) }) : null) }], rows: r.dues, sortKey: null })
        : empty("No dues yet", S.manage ? "Create a due for a class or chosen students, with its own deadline." : "No dues have been created.", "clock"));
    } catch (e) { mount(host, notice(e.message, "bad", "alert")); }
  }
  async function viewStudents(d) {
    const body = h("div", null, loading());
    const m = modal({ title: d.title, size: "lg", body, actions: [button("Close", { onClick: () => m.close() })] });
    try { const r = await get(`/api/fees/dues/${d.id}/students`); mount(body, r.students.length ? dataTable({ columns: [{ key: "admission_no", label: "Student ID" }, { key: "full_name", label: "Name", render: (s) => h("a", { href: `#/fees/student/${s.student_id}`, onclick: () => m.close() }, s.full_name) }, { key: "class_name", label: "Class" },
      { key: "amount", label: "Amount", align: "right", render: (s) => money(s.amount) }, { key: "paid", label: "Paid", align: "right", render: (s) => money(s.paid) }, { key: "balance", label: "Balance", align: "right", render: (s) => money(s.balance) }], rows: r.students, sortKey: null }) : empty("Nobody assigned", "", "users")); } catch (e) { mount(body, notice(e.message, "bad", "alert")); }
  }
  function targetPicker() {
    let chosen = [];
    const klass = select([["", "Choose a class"], ...classOptions(S.meta, { all: null })], "");
    const chips = h("div", { class: "chips" });
    const drawChips = () => mount(chips, ...chosen.map((c) => h("span", { class: "chip" }, c.full_name, h("button", { type: "button", "aria-label": `Remove ${c.full_name}`, onclick: () => { chosen = chosen.filter((x) => x.id !== c.id); drawChips(); } }, icon("x")))));
    const picker = studentPicker({ onPick: (s) => { if (!chosen.some((c) => c.id === s.id)) chosen.push(s); drawChips(); }, placeholder: "Or search students to charge individually" });
    return { node: h("div", { class: "stack-sm" }, named("class_id", field("Assign to a whole class", klass)), picker.node, chips), payload: () => (chosen.length ? { student_ids: chosen.map((c) => c.id) } : { class_id: klass.value || null }) };
  }
  function addDue() {
    const title = input({ maxlength: 100, placeholder: "e.g. Excursion levy" });
    const cat = select([["", "No category"], ...S.fm.categories.filter((c) => c.is_active).map((c) => [c.id, c.name])], "");
    const term = select([["", "Choose term"], ...termChoices(S, "", "").slice(1)], S.fm.default_scope.term_id || "");
    const amount = input({ type: "text", inputmode: "decimal", placeholder: "0.00" }), due = input({ type: "date" }), note = input({ maxlength: 300 });
    const tp = targetPicker();
    const f = h("form", { class: "stack-sm", novalidate: true }, named("title", field("Title", title, { required: true })), named("category_id", field("Category", cat)), named("term_id", field("Academic term", term, { required: true })),
      named("amount", field("Amount per student (GH₵)", amount, { required: true })), named("due_date", field("Payment deadline", due)), named("note", field("Note", note)), tp.node);
    const m = modal({ title: "Add due", body: f, actions: [button("Cancel", { onClick: () => m.close() }), button("Save due", { kind: "primary", ico: "check", onClick: async () => {
      try { const r = await post("/api/fees/dues", { title: title.value, category_id: cat.value || null, term_id: term.value, amount: amount.value, due_date: due.value || null, note: note.value, ...tp.payload() }); m.close(); toast(`Due saved. ${r.assigned} student${r.assigned === 1 ? "" : "s"} charged.`, "success"); draw(); } catch (e) { applyErrors(f, e); }
    } })] });
  }
  function editDue(d) {
    const title = input({ value: d.title, maxlength: 100 }), amount = input({ type: "text", value: d.amount.toFixed(2) }), due = input({ type: "date", value: d.due_date || "" });
    const active = h("input", { type: "checkbox", checked: !!d.is_active });
    const f = h("form", { class: "stack-sm", novalidate: true }, notice("A new amount applies only to students who have not paid towards this due yet. Students with payments keep their original amount.", "info", "info"), named("title", field("Title", title, { required: true })),
      named("amount", field("Amount per student (GH₵)", amount, { required: true })), named("due_date", field("Payment deadline", due)), h("label", { class: "switch" }, active, h("span", { class: "track" }), h("span", null, "Due is active")));
    const m = modal({ title: "Edit due", body: f, actions: [button("Cancel", { onClick: () => m.close() }), button("Save", { kind: "primary", onClick: async () => {
      try { const r = await put(`/api/fees/dues/${d.id}`, { title: title.value, amount: amount.value, due_date: due.value || null, is_active: active.checked }); m.close(); toast(r.kept ? `Saved. ${r.kept} charge(s) with payments kept their amount.` : "Due updated.", "success"); draw(); } catch (e) { applyErrors(f, e); }
    } })] });
  }
  function assignMore(d) {
    const tp = targetPicker();
    const m = modal({ title: `Assign ${d.title}`, body: h("div", { class: "stack-sm" }, h("p", { class: "small muted" }, "Students who already have this due are skipped."), tp.node), actions: [button("Cancel", { onClick: () => m.close() }), button("Assign", { kind: "primary", onClick: async () => {
      try { const r = await post(`/api/fees/dues/${d.id}/assign`, tp.payload()); m.close(); toast(`${r.assigned} charged, ${r.skipped} already had it.`, "success"); draw(); } catch (e) { errorToast(e); }
    } })] });
  }
  mount(root, h("div", { class: "stack" }, h("div", { class: "toolbar no-print" }, ...pick.node, S.manage ? button("Add due", { kind: "primary", ico: "plus", onClick: addDue }) : null), host));
  draw();
}

// ================================================================== reports
const REPORTS = [["daily", "Daily collections"], ["weekly", "Weekly collections"], ["monthly", "Monthly collections"], ["termly", "Termly collections"], ["yearly", "Academic-year collections"],
  ["by_class", "Fees collected by class"], ["by_category", "Fees collected by category"], ["outstanding", "Outstanding fees"], ["fully_paid", "Fully paid students"], ["partial", "Partially paid students"],
  ["unpaid", "Unpaid students"], ["methods", "Payment methods"]];
async function reports(S, root) {
  const kind = select(REPORTS, "daily", { "aria-label": "Report" });
  const sc = S.fm.default_scope;
  const pick = scopePicker(S, () => {}, { year: "", term: "" });
  const cls = select(classOptions(S.meta), "");
  const method = select([["", "All methods"], ...S.fm.methods.map((m) => [m.id, m.label])], "");
  const from = input({ type: "date" }), to = input({ type: "date" });
  const out = h("div", { class: "stack" }), bar = h("div", { class: "row no-print", style: { justifyContent: "flex-end" } });
  const params = () => ({ year_id: pick.y.value, term_id: pick.t.value, class_id: cls.value, method: method.value, date_from: from.value, date_to: to.value });
  async function run() {
    mount(out, loading("Generating report...")); mount(bar);
    try {
      const r = await get(`/api/fees/reports/${kind.value}`, params());
      mount(out, renderDoc(r.report));
      const dl = (format) => async (e, b) => { try { await download(`/api/fees/reports/${kind.value}`, { ...params(), format }, `report.${format}`); toast("Download started.", "success"); } catch (err) { errorToast(err); } };
      mount(bar, button("Print", { ico: "printer", onClick: () => window.print() }), button("Excel", { ico: "download", onClick: dl("xlsx") }), button("CSV", { ico: "download", onClick: dl("csv") }), button("Download PDF", { kind: "primary", ico: "download", onClick: dl("pdf") }));
    } catch (e) { mount(out, notice(e.message, "bad", "alert")); }
  }
  mount(root, h("div", { class: "stack" }, h("div", { class: "toolbar no-print" }, field("Report", kind), ...pick.node, field("Class", cls), field("Method", method), field("From", from), field("To", to), button("Generate", { kind: "primary", ico: "chart", onClick: run })), bar, out));
  run();
}

// ================================================================== student account
async function studentAccount(S, root, sid) {
  const back = h("a", { href: "#/fees/outstanding", class: "small" }, "Back to fees");
  async function draw() {
    mount(root, loading());
    let a;
    try { a = await get(`/api/fees/students/${sid}/account`); } catch (e) { return mount(root, notice(e.message, "bad", "alert")); }
    const t = a.overall;
    const head = card(null, h("div", { class: "row between" }, h("div", null, h("h2", { style: { margin: 0 } }, a.student.full_name), h("div", { class: "muted" }, `${a.student.admission_no} | ${a.student.class_name || "No class"} | Guardian: ${a.student.guardian_name || "-"} ${a.student.guardian_contact || ""}`)),
      h("div", { class: "row" }, sBadge(t.status, t.status_label), S.manage ? h("a", { class: "btn primary", href: `#/fees/record/${sid}` }, "Record payment") : null)));
    const stats = h("div", { class: "grid g-stats" }, stat({ label: "Total expected", value: fm(t.expected), ico: "wallet" }), stat({ label: "Total paid", value: fm(t.paid), ico: "check", tone: "good" }),
      stat({ label: "Outstanding balance", value: fm(t.balance), ico: "alert", tone: t.balance ? "bad" : "good" }), stat({ label: "Paid", value: pct(t.percent), ico: "chart" }),
      stat({ label: "Waivers & discounts", value: fm(t.waived), ico: "shield" }), stat({ label: "Credit held", value: fm(t.credit), ico: "up", tone: t.credit ? "info" : "" }));
    const prev = a.previous_outstanding > 0 ? notice(`Outstanding from previous terms: ${fm(a.previous_outstanding)}.`, "warn", "alert") : null;
    const charges = card("Assigned fees and dues", a.charges.length ? dataTable({ columns: [
      { key: "description", label: "Fee", render: (c) => h("span", null, c.description, c.kind === "due" ? h("span", { class: "small muted" }, " (due)") : null) }, { key: "term_name", label: "Term", render: (c) => `${c.term_name} ${c.year_name}` },
      { key: "due_date", label: "Deadline", render: (c) => (c.due_date ? h("span", null, fmtDate(c.due_date), c.overdue ? h("span", null, " ", badge("Overdue", "bad")) : null) : "-") },
      { key: "amount", label: "Charged", align: "right", render: (c) => money(c.amount) }, { key: "waived", label: "Waived", align: "right", render: (c) => (c.waived ? money(c.waived) : "-") },
      { key: "paid", label: "Paid", align: "right", render: (c) => money(c.paid) }, { key: "balance", label: "Balance", align: "right", render: (c) => h("b", { class: "money", style: { color: c.balance ? "var(--crit-ink)" : "var(--good-ink)" } }, fm(c.balance)) },
      { key: "charge_id", label: "", sortable: false, render: (c) => (S.manage ? h("div", { class: "row", style: { gap: "6px" } }, button("Waive", { sm: true, onClick: () => waive(c) }), button("Remove", { sm: true, onClick: () => cancelCharge(c) })) : null) }], rows: a.charges, sortKey: null })
      : empty("No fees assigned", "Assign a fee to this student's class or to this student from Set School Fees.", "wallet"), { flush: true });
    const terms = a.terms.length > 1 ? card("By term", dataTable({ columns: [{ key: "term_name", label: "Term", render: (x) => `${x.term_name} ${x.year_name}` }, { key: "expected", label: "Expected", align: "right", render: (x) => money(x.expected) }, { key: "paid", label: "Paid", align: "right", render: (x) => money(x.paid) }, { key: "balance", label: "Balance", align: "right", render: (x) => money(x.balance) }], rows: a.terms, sortKey: null }), { flush: true }) : null;
    const pays = card("Payment history and receipts", a.payments.length ? dataTable({ columns: [
      { key: "receipt_no", label: "Receipt", render: (p) => h("b", null, p.receipt_no) }, { key: "paid_on", label: "Date", render: (p) => fmtDate(p.paid_on) }, { key: "amount", label: "Amount", align: "right", render: (p) => money(p.amount) },
      { key: "method_label", label: "Method" }, { key: "reference", label: "Reference" }, { key: "status", label: "Status", render: (p) => (p.status === "reversed" ? badge("Reversed", "bad") : badge("Valid", "good")) }, { key: "recorded_by", label: "Recorded by" },
      { key: "id", label: "", sortable: false, render: (p) => h("div", { class: "row", style: { gap: "6px" } }, button("Receipt", { sm: true, ico: "file", onClick: () => receiptModal(S, p.id) }), S.manage && p.status === "valid" ? button("Reverse", { sm: true, onClick: () => reverseDialog(S, { ...p, full_name: a.student.full_name }, draw) }) : null) }], rows: a.payments, sortKey: null })
      : empty("No payments yet", "Payments recorded for this student will appear here.", "wallet"), { flush: true });
    const adj = a.adjustments.length ? card("Discounts, waivers and scholarships", dataTable({ columns: [{ key: "kind", label: "Type", render: (x) => x.kind[0].toUpperCase() + x.kind.slice(1) }, { key: "description", label: "Applied to" }, { key: "amount", label: "Amount", align: "right", render: (x) => money(x.amount) },
      { key: "reason", label: "Reason" }, { key: "created_by", label: "Approved by" }, { key: "status", label: "Status", render: (x) => (x.status === "active" ? badge("Active", "good") : badge("Cancelled", "")) },
      { key: "id", label: "", sortable: false, render: (x) => (S.manage && x.status === "active" ? button("Cancel", { sm: true, onClick: async () => { if (await confirmDialog({ title: "Cancel this waiver?", message: `The ${fm(x.amount)} reduction will be removed and the student will owe it again.`, confirmText: "Cancel waiver", danger: true })) { try { await post(`/api/fees/adjustments/${x.id}/cancel`); toast("Waiver cancelled.", "success"); draw(); } catch (e) { errorToast(e); } } } }) : null) }], rows: a.adjustments, sortKey: null }), { flush: true }) : null;
    const trail = card("Financial audit trail", a.audit.length ? h("ul", { class: "list" }, a.audit.map((x) => h("li", null, h("div", null, h("b", null, x.action.replace(/\./g, " ")), h("div", { class: "small muted" }, `${x.actor_name} | ${x.created_at.replace("T", " ").replace("Z", "")}`))))) : empty("No activity yet", "", "info"), { flush: true });
    mount(root, h("div", { class: "stack" }, back, head, prev, stats, charges, terms, pays, adj, trail));
  }
  function waive(c) {
    const kind = select([["waiver", "Fee waiver"], ["discount", "Discount"], ["scholarship", "Scholarship"]], "waiver");
    const amount = input({ type: "text", inputmode: "decimal", value: c.balance > 0 ? c.balance.toFixed(2) : "" }), reason = textarea({ rows: 2, maxlength: 200, placeholder: "Reason and who approved it (required)" });
    const f = h("form", { class: "stack-sm", novalidate: true }, h("p", null, `${c.description}: charged ${fm(c.amount)}, balance ${fm(c.balance)}.`), named("kind", field("Type", kind)), named("amount", field("Amount to reduce (GH₵)", amount, { required: true })), named("reason", field("Reason", reason, { required: true })));
    const m = modal({ title: "Waive or discount a fee", size: "sm", body: f, actions: [button("Cancel", { onClick: () => m.close() }), button("Apply", { kind: "primary", onClick: async () => {
      if (!(await confirmDialog({ title: "Reduce this fee?", message: `Reduce ${c.description} by ${fm(Number(amount.value) || 0)} for ${a_name()}? This is recorded in the audit trail.`, confirmText: "Apply reduction" }))) return;
      try { await post("/api/fees/adjustments", { charge_id: c.charge_id, kind: kind.value, amount: amount.value, reason: reason.value }); m.close(); toast("Reduction applied.", "success"); draw(); } catch (e) { applyErrors(f, e); }
    } })] });
  }
  const a_name = () => root.querySelector("h2")?.textContent || "this student";
  async function cancelCharge(c) {
    const reason = textarea({ rows: 2, maxlength: 200, placeholder: "Why is this charge being removed? (required)" });
    const f = named("reason", field("Reason", reason, { required: true }));
    const m = modal({ title: "Remove this charge?", size: "sm", body: h("div", { class: "stack-sm" }, notice(`${c.description} (${fm(c.amount)}) will be removed from this student. ${c.paid > 0 ? `Money already paid towards it (${fm(c.paid)}) is applied to their other fees or kept as credit.` : ""}`, "warn", "alert"), f),
      actions: [button("Keep it", { onClick: () => m.close() }), button("Remove charge", { kind: "danger", onClick: async () => { setFieldError(f, ""); if (reason.value.trim().length < 5) return setFieldError(f, "Please give a reason (at least 5 characters)."); try { await post(`/api/fees/charges/${c.charge_id}/cancel`, { reason: reason.value.trim() }); m.close(); toast("Charge removed.", "success"); draw(); } catch (e) { errorToast(e); } } })] });
  }
  draw();
}
