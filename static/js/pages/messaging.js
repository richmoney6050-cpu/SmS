// Parent communication: send published results by SMS / WhatsApp, message history, provider settings.
// Statuses shown here come from the server and, ultimately, from the provider. Nothing is shown as sent or delivered unless confirmed.
import { get, post, put } from "../lib/api.js";
import { badge, button, card, confirmDialog, dataTable, debounce, empty, errorToast, field, fmtDateTime, h, input, load, mount, notice, pageHead, select, tabs, textarea, toast } from "../lib/ui.js";

const TONE = { pending: "warn", sending: "info", sent: "info", delivered: "good", read: "good", failed: "bad", invalid_number: "bad", missing_contact: "bad" };
const LABEL = { pending: "Pending", sending: "Sending", sent: "Sent", delivered: "Delivered", read: "Read", failed: "Failed", invalid_number: "Invalid number", missing_contact: "Missing contact" };
const sBadge = (s) => badge(LABEL[s] || s, TONE[s] || "");

export async function render(ctx, view, params) {
  const [tab = "send", arg] = params;
  const items = [{ id: "send", label: "Send results", icon: "send" }, { id: "history", label: "Message history", icon: "clock" }];
  if (ctx.can("messaging.manage")) items.push({ id: "settings", label: "Settings", icon: "settings" });
  const active = items.some((t) => t.id === tab) ? tab : "send";
  const body = h("div", { class: "view" });
  mount(view, pageHead("Send Results to Parents", "Publish results, then send them to the parents and guardians registered on each student's profile."),
    tabs(items, active, (t) => { location.hash = "#/messaging/" + t; }), body);
  return { send: sendTab, history: historyTab, settings: settingsTab }[active](ctx, body, arg);
}

// ------------------------------------------------------------------ send
async function sendTab(ctx, root) {
  const [exams, st] = await Promise.all([get("/api/exams"), get("/api/messaging/status")]);
  const qs = new URLSearchParams(location.hash.split("?")[1] || "");
  const examSel = select([["", "Choose examination"], ...exams.exams.map((e) => [e.id, `${e.name} (${e.term_name})`])], qs.get("exam") || "", { "aria-label": "Examination" });
  const classSel = select([["", "Choose class"], ...ctx.meta.classes.filter((c) => c.is_active).map((c) => [c.id, c.name])], qs.get("class") || "", { "aria-label": "Class" });
  const out = h("div", { class: "stack" });
  const bar = h("div", { class: "toolbar" }, field("Examination", examSel), field("Class", classSel), button("Load", { kind: "primary", ico: "refresh", onClick: () => draw() }));
  mount(root, bar, out);
  const warn = [];
  if (!st.sms.ready) warn.push(`SMS is not ready: ${st.sms.problem}`);
  if (!st.whatsapp.ready) warn.push(`WhatsApp is not ready: ${st.whatsapp.problem}`);

  async function draw() {
    if (!examSel.value || !classSel.value) return mount(out, empty("Choose an examination and a class", "The students, their parents and results will be listed here.", "exam"));
    await load(out, async () => {
      const pubs = await get(`/api/exams/${examSel.value}/publications`);
      if (!pubs.published.some((p) => String(p.class_id) === classSel.value)) {
        return card("Results are not published yet", h("div", { class: "stack" },
          notice("Results can only be sent to parents after the marks for every subject are submitted and the results are published.", "warn", "alert"),
          ctx.can("exams.publish") ? button("Publish results for this class", { kind: "primary", ico: "check", onClick: async (e, b) => {
            if (!(await confirmDialog({ title: "Publish results?", message: "Marks for this class will be locked, and results can then be sent to parents.", confirmText: "Publish" }))) return;
            try { await post(`/api/exams/${examSel.value}/publish`, { class_id: Number(classSel.value) }); toast("Results published.", "success"); draw(); } catch (err) { errorToast(err); }
          } }) : h("p", { class: "muted" }, "Ask a headteacher or administrator to publish them.")));
      }
      const tpl = textarea({ rows: 4, value: st.template, "aria-label": "Message template" });
      const data = await get("/api/messaging/results/preview", { exam_id: examSel.value, class_id: classSel.value });
      return panel(data, tpl);
    });
  }

  function panel(data, tpl) {
    const sel = new Map(); // student_id -> {on, guardian}
    data.students.forEach((s) => sel.set(s.student_id, { on: !!s.guardians.length && s.ready, guardian: "primary" }));
    const smsCb = h("input", { type: "checkbox", id: "ch-sms", checked: st.sms.ready, disabled: !st.sms.ready });
    const waCb = h("input", { type: "checkbox", id: "ch-wa", disabled: !st.whatsapp.ready });
    const resend = h("input", { type: "checkbox", id: "resend" });
    const meter = h("div", { class: "small muted" }), previewBox = h("div", { class: "notice" });
    const progress = h("div"), bar2 = h("div", { class: "progress" }, h("span", { style: { width: "0%" } }));
    progress.style.display = "none";
    const refreshPreview = debounce(async () => {
      try {
        const r = await get("/api/messaging/results/preview", { exam_id: examSel.value, class_id: classSel.value, template: tpl.value });
        const first = r.students.find((s) => sel.get(s.student_id)?.on) || r.students[0];
        if (first) { previewBox.textContent = first.preview; meter.textContent = `${first.sms.length} characters, ${first.sms.parts} SMS part${first.sms.parts > 1 ? "s" : ""} (${first.sms.encoding})${first.sms.parts > 1 ? ". Longer messages cost more and may be split." : ""}`; }
      } catch (e) { /* preview is advisory */ }
    }, 350);
    tpl.addEventListener("input", refreshPreview);
    const first = data.students[0];
    if (first) { previewBox.textContent = first.preview; meter.textContent = `${first.sms.length} characters, ${first.sms.parts} SMS part${first.sms.parts > 1 ? "s" : ""} (${first.sms.encoding})`; }

    const stat = (s) => (s.messages.length ? h("span", { class: "row", style: { gap: "4px", flexWrap: "wrap" } }, s.messages.map((m) => h("span", { title: m.error || "" }, `${m.channel === "sms" ? "SMS" : "WA"}: `, sBadge(m.status)))) : h("span", { class: "muted" }, "Not sent"));
    const rows = data.students.map((s) => {
      const cb = h("input", { type: "checkbox", checked: sel.get(s.student_id).on, disabled: !s.ready, "aria-label": `Select ${s.student_name}`, onchange: () => { sel.get(s.student_id).on = cb.checked; count(); } });
      const gsel = s.guardians.length > 1 ? select([["primary", "Primary guardian"], ["all", "All guardians"], ...s.guardians.map((g) => [g.id, `${g.name} (${g.relationship})`])], "primary", { "aria-label": "Guardian", onchange: (e) => { sel.get(s.student_id).guardian = e.target.value; } }) : null;
      const g0 = s.guardians.find((g) => g.is_primary) || s.guardians[0];
      return { s, cb, gsel, g0 };
    });
    const count = () => { sendBtn.textContent = `Send to ${[...sel.values()].filter((v) => v.on).length} student(s)`; };
    const table = dataTable({ rows: rows.map((r) => r.s), columns: [
      { key: "pick", label: "", sortable: false, render: (s) => rows.find((r) => r.s === s).cb },
      { key: "student_name", label: "Student", render: (s) => h("div", null, h("b", null, s.student_name), h("div", { class: "tiny muted" }, `${s.admission_no} | ${s.class_name}`)) },
      { key: "g", label: "Parent / guardian", sortable: false, render: (s) => { const r = rows.find((x) => x.s === s); return s.guardians.length ? h("div", null, h("div", null, r.g0.name), h("div", { class: "tiny " + (r.g0.sms_to ? "muted" : ""), style: r.g0.sms_to ? null : { color: "var(--bad)" } }, r.g0.phone || "No phone number"), r.gsel) : badge("No guardian registered", "bad"); } },
      { key: "total", label: "Total", align: "right", render: (s) => s.total ?? "-" }, { key: "average", label: "Average", align: "right", render: (s) => (s.average == null ? "-" : `${s.average}%`) },
      { key: "grade", label: "Grade", render: (s) => s.grade || "-" }, { key: "position", label: "Position", align: "right", render: (s) => s.position || "-" },
      { key: "st", label: "Status", sortable: false, render: (s) => (s.ready ? stat(s) : badge("Marks incomplete", "warn")) }] });

    const sendBtn = button("Send", { kind: "primary", ico: "send", onClick: async () => {
      const channels = [smsCb.checked ? "sms" : null, waCb.checked ? "whatsapp" : null].filter(Boolean);
      const items = data.students.filter((s) => sel.get(s.student_id).on).map((s) => {
        const g = sel.get(s.student_id).guardian;
        return { student_id: s.student_id, guardian_ids: g === "primary" ? [] : g === "all" ? s.guardians.map((x) => x.id) : [Number(g)] };
      });
      if (!channels.length) return toast("Choose SMS, WhatsApp or both.", "warn");
      if (!items.length) return toast("Select at least one student.", "warn");
      if (!(await confirmDialog({ title: "Send results to parents?", message: `${items.length} student(s) by ${channels.map((c) => (c === "sms" ? "SMS" : "WhatsApp")).join(" and ")}. This sends real messages and cannot be undone. Students already sent to are skipped unless you tick Resend.`, confirmText: "Send now" }))) return;
      try {
        const q = await post("/api/messaging/results/queue", { exam_id: Number(examSel.value), class_id: Number(classSel.value), channels, items, template: tpl.value, resend: resend.checked });
        progress.style.display = "";
        let total = q.queued, done = 0;
        mount(progress, h("p", { class: "small" }, `Sending ${total} message(s)... keep this page open.`), bar2);
        while (total > 0) {
          const r = await post("/api/messaging/process", { exam_id: Number(examSel.value), limit: 5 });
          done = total - r.remaining;
          bar2.firstChild.style.width = Math.min(100, Math.round((done / total) * 100)) + "%";
          if (!r.processed || r.remaining === 0) break;
        }
        const c = (await get("/api/messaging/progress", { exam_id: examSel.value })).counts;
        toast(`Done. Sent: ${(c.sent || 0) + (c.delivered || 0) + (c.read || 0)}, failed: ${(c.failed || 0) + (c.invalid_number || 0)}, no contact: ${c.missing_contact || 0}. Delivery confirmation arrives from the provider later.`, c.failed ? "warn" : "success", 9000);
        draw();
      } catch (e) { errorToast(e); }
    } });
    count();
    return h("div", { class: "stack" },
      warn.length ? notice(warn.join(" "), "warn", "alert") : null,
      card("Message", h("div", { class: "stack" }, field("Template (editable)", tpl, { hint: "Placeholders: {parent_name} {school_name} {student_name} {class} {exam} {total} {average} {grade} {position}" }),
        h("div", null, h("div", { class: "small muted" }, "Preview for the first selected student:"), previewBox, meter),
        h("div", { class: "row", style: { gap: "18px", flexWrap: "wrap" } }, h("label", { class: "row", style: { gap: "6px" } }, smsCb, "SMS"), h("label", { class: "row", style: { gap: "6px" } }, waCb, "WhatsApp"), h("label", { class: "row small", style: { gap: "6px" } }, resend, "Resend to students already messaged")),
        button("Save as the default template", { sm: true, onClick: async () => { try { await put("/api/messaging/settings", { msg_template: tpl.value }); toast("Template saved.", "success"); } catch (e) { errorToast(e); } } }))),
      card(`${data.exam} | ${data.class}`, h("div", { class: "stack" }, table, h("div", { class: "row", style: { padding: "0 18px 18px" } }, sendBtn)), { flush: true }),
      progress);
  }
  draw();
}

// ------------------------------------------------------------------ history
async function historyTab(ctx, root) {
  let page = 1;
  const channel = select([["", "SMS and WhatsApp"], ["sms", "SMS"], ["whatsapp", "WhatsApp"]], "");
  const status = select([["", "Any status"], ...Object.entries(LABEL)], "");
  const q = input({ type: "search", placeholder: "Student, guardian or phone", "aria-label": "Search messages" });
  const out = h("div");
  const bar = h("div", { class: "toolbar" }, field("Channel", channel), field("Status", status), field("Search", q));
  mount(root, bar, out);
  const draw = () => load(out, async () => {
    const r = await get("/api/messaging/messages", { channel: channel.value, status: status.value, q: q.value, page });
    const pages = Math.max(1, Math.ceil(r.total / r.per_page));
    return card(`${r.total} message(s)`, h("div", { class: "stack" }, dataTable({ rows: r.items, empty: empty("No messages yet", "Messages sent to parents are recorded here.", "send"), columns: [
      { key: "created_at", label: "When", render: (m) => fmtDateTime(m.created_at) },
      { key: "student_name", label: "Student", render: (m) => h("div", null, h("b", null, m.student_name), h("div", { class: "tiny muted" }, `${m.class_name} | ${m.exam_name}`)) },
      { key: "guardian_name", label: "Parent", render: (m) => h("div", null, m.guardian_name || "-", h("div", { class: "tiny muted" }, m.to_phone || "")) },
      { key: "channel", label: "Channel", render: (m) => (m.channel === "sms" ? "SMS" : "WhatsApp") },
      { key: "status", label: "Status", render: (m) => h("div", null, sBadge(m.status), m.error ? h("div", { class: "tiny", style: { color: "var(--bad)" } }, m.error) : null, m.provider_ref ? h("div", { class: "tiny muted" }, "Ref " + m.provider_ref) : null) },
      { key: "body", label: "Message", sortable: false, render: (m) => h("span", { class: "small" }, m.body) },
      { key: "act", label: "", sortable: false, render: (m) => (["failed", "invalid_number"].includes(m.status) ? button("Retry", { sm: true, ico: "refresh", onClick: async () => {
        try { await post(`/api/messaging/messages/${m.id}/retry`, {}); await post("/api/messaging/process", { limit: 1 }); toast("Retried. Check the new status.", "success"); draw(); } catch (e) { errorToast(e); } } }) : null) }] }),
      h("div", { class: "row between" }, button("Previous", { sm: true, disabled: page <= 1, onClick: () => { page--; draw(); } }), h("span", { class: "small muted" }, `Page ${page} of ${pages}`), button("Next", { sm: true, disabled: page >= pages, onClick: () => { page++; draw(); } }))), { flush: true });
  });
  [channel, status].forEach((c) => c.addEventListener("change", () => { page = 1; draw(); }));
  q.addEventListener("input", debounce(() => { page = 1; draw(); }, 350));
  draw();
}

// ------------------------------------------------------------------ settings
async function settingsTab(ctx, root) {
  await load(root, async () => {
    const c = await get("/api/messaging/settings");
    const f = (k, label, opts = {}) => { const i = input({ value: c[k].value || "", type: opts.secret ? "password" : "text", placeholder: opts.secret && c[k].set ? "Saved (leave blank to keep)" : (opts.ph || ""), autocomplete: "off" }); i.dataset.key = k; if (c[k].from_env) { i.disabled = true; i.value = ""; i.placeholder = "Set by server environment variable"; } return { i, node: field(label, i, { hint: opts.hint }) }; };
    const prov = select([["", "None (not configured)"], ["arkesel", "Arkesel"], ["hubtel", "Hubtel"]], c.msg_sms_provider.value || ""); prov.dataset.key = "msg_sms_provider";
    const wa = select([["0", "Off"], ["1", "On"]], c.msg_wa_enabled.value === "1" ? "1" : "0"); wa.dataset.key = "msg_wa_enabled";
    const fields = [f("msg_sms_sender", "Sender ID", { hint: "As registered with your SMS provider (max 11 characters for most networks)." }), f("msg_country_code", "Default country code", { ph: "233" }),
      f("msg_arkesel_key", "Arkesel API key", { secret: true }), f("msg_hubtel_id", "Hubtel client ID"), f("msg_hubtel_secret", "Hubtel client secret", { secret: true }),
      f("msg_wa_phone_id", "WhatsApp Phone Number ID"), f("msg_wa_token", "WhatsApp access token", { secret: true }), f("msg_wa_template", "WhatsApp template name (optional)", { hint: "Needed to message parents outside WhatsApp's 24-hour window. The approved template must have ONE body variable, {{1}}, which receives the whole message." }),
      f("msg_wa_app_secret", "WhatsApp app secret", { secret: true, hint: "Used to verify delivery callbacks from Meta." })];
    const tpl = textarea({ rows: 4, value: c.msg_template.value });
    tpl.dataset.key = "msg_template";
    const origin = location.origin;
    const save = button("Save settings", { kind: "primary", onClick: async () => {
      const body = {};
      root.querySelectorAll("[data-key]").forEach((el) => { if (!el.disabled) body[el.dataset.key] = el.value; });
      try { await put("/api/messaging/settings", body); toast("Settings saved.", "success"); settingsTab(ctx, root); } catch (e) { errorToast(e); }
    } });
    const test = (ch) => button(`Test ${ch === "sms" ? "SMS" : "WhatsApp"} connection`, { sm: true, onClick: async () => { try { const r = await post("/api/messaging/test", { channel: ch }); toast(r.message, r.ok ? "success" : "warn", 9000); } catch (e) { errorToast(e); } } });
    return h("div", { class: "stack" },
      notice("Save first, then test. API keys stay on the server and are never shown again. Messages are only marked sent or delivered when the provider confirms it.", "", "info"),
      card("SMS provider", h("div", { class: "stack" }, field("Provider", prov), ...fields.slice(0, 5).map((x) => x.node), test("sms"))),
      card("WhatsApp Business (Cloud API)", h("div", { class: "stack" }, field("WhatsApp sending", wa), ...fields.slice(5).map((x) => x.node), test("whatsapp"),
        h("p", { class: "small muted" }, "Callback URL for Meta's webhook: ", h("code", null, origin + c.webhook_path), ". Verify token: ", h("code", null, c.whatsapp_verify_token), "."))),
      card("Delivery reports for SMS", h("p", { class: "small" }, "Give your SMS provider this callback URL so delivery reports reach the system: ", h("code", null, origin + c.webhook_path), ". Until a report arrives, SMS stay at \"Sent\".")),
      card("Default message", h("div", { class: "stack" }, field("Template", tpl, { hint: "Placeholders: {parent_name} {school_name} {student_name} {class} {exam} {total} {average} {grade} {position}" }))),
      h("div", null, save));
  });
}
