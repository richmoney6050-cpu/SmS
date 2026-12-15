// Report Card Centre: validate, generate, review, approve, publish and print report cards.
import { download, get, post, put, request } from "../lib/api.js";
import { badge, button, card, confirmDialog, empty, errorToast, field, h, input, load, modal, mount, notice, pageHead, select, stat, tabs, textarea, toast } from "../lib/ui.js";

const STATUS = { draft: ["Draft", ""], awaiting_approval: ["Awaiting approval", "warn"], approved: ["Approved", "good"], published: ["Published", "good"], revised: ["Revised: regenerate", "bad"] };
const PROMO = [["", "Not decided"], ["promoted", "Promoted"], ["repeat", "To repeat"], ["probation", "Promoted on probation"], ["graduated", "Graduated"], ["pending", "Decision pending"]];

export async function render(ctx, view, params) {
  const active = params[0] === "branding" ? "branding" : "cards";
  const body = h("div", { class: "stack" });
  mount(view, pageHead("Report Cards", "Marks are checked, reports are generated, reviewed and approved, then printed."),
    tabs([{ id: "cards", label: "Reports", icon: "file" }, ...(ctx.can("settings.manage") ? [{ id: "branding", label: "Branding & setup", icon: "settings" }] : [])], active, (t) => { location.hash = "#/reportcards/" + t; }), body);
  return active === "branding" ? brandingTab(ctx, body) : cardsTab(ctx, body);
}

async function cardsTab(ctx, root) {
  const classes = ctx.meta.classes.filter((c) => c.is_active);
  const exams = (await get("/api/exams")).exams;
  if (!exams.length) return mount(root, empty("No examinations yet", "Create an examination and enter marks first.", "exam"));
  const ex = select(exams.map((e) => [e.id, e.name]), exams[0].id), cls = select(classes.map((c) => [c.id, c.name]), classes[0]?.id);
  const out = h("div", { class: "stack" });
  const approver = ctx.can("reports.approve");
  const draw = () => load(out, async () => {
    const r = await get("/api/report-cards", { class_id: cls.value, exam_id: ex.value });
    const c = r.counts;
    const ids = (pred) => r.items.filter(pred).map((i) => i.student_id);
    const act = (label, url, pick, opts = {}) => button(label, { ...opts, onClick: async () => { const sel = pick(); if (!sel.length) return toast("Nothing to do for the current selection.", "warn"); try { const x = await post(url, { exam_id: Number(ex.value), class_id: Number(cls.value), student_ids: sel, ...(opts.extra || {}) }); toast(`${x.done ?? x.generated} done${x.skipped?.length ? `, ${x.skipped.length} skipped: ${x.skipped[0].reason}` : ""}.`, x.skipped?.length ? "warn" : "success"); draw(); } catch (e) { errorToast(e); } } });
    const bulk = h("div", { class: "row", style: { gap: "6px", flexWrap: "wrap" } },
      act("Generate drafts", "/api/report-cards/generate", () => ids((i) => i.ready && (!i.card || ["draft", "awaiting_approval"].includes(i.card.status))), { kind: "primary", ico: "refresh" }),
      act("Submit for approval", "/api/report-cards/submit", () => ids((i) => i.card?.status === "draft" && !i.card.stale), { ico: "check" }),
      approver ? act("Approve all awaiting", "/api/report-cards/approve", () => ids((i) => i.card?.status === "awaiting_approval"), { kind: "primary", ico: "check" }) : null,
      approver ? act("Publish approved", "/api/report-cards/publish", () => ids((i) => i.card?.status === "approved"), { ico: "check" }) : null,
      button("Class PDF (approved)", { ico: "download", onClick: async () => { try { await download(`/api/report-cards/class/${cls.value}/pdf`, { exam_id: ex.value, mode: "final" }, "report-cards.pdf"); } catch (e) { errorToast(e); } } }),
      button("Class preview PDF", { onClick: async () => { try { await download(`/api/report-cards/class/${cls.value}/pdf`, { exam_id: ex.value, mode: "preview" }, "report-cards-preview.pdf"); } catch (e) { errorToast(e); } } }));
    const rows = r.items.map((i) => {
      const st = i.card ? STATUS[i.card.status] : null;
      return h("tr", null, h("td", null, h("b", null, i.name), h("div", { class: "tiny muted" }, i.admission_no)),
        h("td", null, st ? badge(st[0], st[1]) : badge(i.ready ? "Ready to generate" : "Marks incomplete", i.ready ? "info" : "warn"), i.card?.stale ? h("div", { class: "tiny" }, badge("Marks changed", "bad")) : null, !i.ready && !i.card ? h("div", { class: "tiny muted" }, i.problems[0]) : null),
        h("td", null, i.card ? `v${i.card.version}` : "-"),
        h("td", { class: "row", style: { gap: "4px", flexWrap: "wrap" } }, i.ready || i.card ? button(i.card ? "Review" : "Preview", { sm: true, onClick: () => reviewDialog(ctx, i, Number(ex.value), Number(cls.value), draw) }) : null));
    });
    return h("div", { class: "stack" },
      h("div", { class: "grid g-stats" }, stat({ label: "Students", value: r.items.length }), stat({ label: "Ready", value: c.ready || 0, tone: "" }), stat({ label: "Incomplete marks", value: c.incomplete || 0, tone: c.incomplete ? "warn" : "" }), stat({ label: "Awaiting approval", value: c.awaiting_approval || 0 }), stat({ label: "Approved or published", value: (c.approved || 0) + (c.published || 0), tone: "good" }), stat({ label: "Need regenerating", value: c.revised || 0, tone: c.revised ? "bad" : "" })),
      notice("A report is produced only after every subject's marks have been submitted by the teachers. Final PDFs are available after approval. Preview PDFs are watermarked.", "info", "info"),
      card("Class reports", h("div", { class: "stack" }, bulk, h("div", { class: "table-wrap" }, h("table", { class: "table" }, h("thead", null, h("tr", null, ["Student", "Status", "Version", ""].map((x) => h("th", null, x)))), h("tbody", null, rows))))));
  });
  [ex, cls].forEach((e) => e.addEventListener("change", draw));
  mount(root, h("div", { class: "toolbar" }, field("Examination", ex), field("Class", cls)), out);
  draw();
}

async function reviewDialog(ctx, item, eid, classId, done) {
  const sid = item.student_id;
  const r = await get(`/api/report-cards/${sid}/${eid}`).catch((e) => { errorToast(e); return null; });
  if (!r) return;
  const c = r.card, st = r.status, locked = st && ["approved", "published"].includes(st.status);
  const body = h("div", { class: "stack" });
  const traitSel = {};
  const tr = textarea({ rows: 3, maxlength: 600 }), hm = textarea({ rows: 3, maxlength: 600 });
  tr.value = c.remarks.teacher; hm.value = c.remarks.headmaster;
  const promo = select(PROMO, c.promotion.status || ""), to = input({ value: c.promotion.promoted_to || "", maxlength: 60 }), reopen = input({ type: "date", value: c.promotion.reopening_date || "" });
  const canHead = ctx.can("reports.school"), canPromo = ctx.can("reports.school") || ctx.can("reports.approve");
  c.conduct.traits.forEach((t) => { traitSel[t.trait] = select([["", "Not rated"], ...c.conduct.scale.map((l, i) => [i + 1, `${i + 1} - ${l}`])], t.rating || ""); });
  const results = h("div", { class: "table-wrap" }, h("table", { class: "table" }, h("thead", null, h("tr", null, h("th", null, "Subject"), c.columns.map((x) => h("th", null, `${x.name} /${x.max}`)), h("th", null, "Total"), h("th", null, "Grade"), h("th", null, "Pos."))),
    h("tbody", null, c.subjects.map((s) => h("tr", null, h("td", null, h("b", null, s.subject)), c.columns.map((x) => h("td", null, s.scores[String(x.id)] ?? "-")), h("td", null, s.complete ? s.total : "-"), h("td", null, s.grade ? badge(s.grade, s.is_pass ? "good" : "bad") : "-"), h("td", null, s.position || "-"))))));
  const sm = c.summary;
  const prob = !r.ready && !locked ? notice("Marks are incomplete: " + r.problems.join(" "), "warn", "alert") : null;
  mount(body, prob,
    h("div", { class: "row", style: { gap: "8px", flexWrap: "wrap" } }, st ? badge(STATUS[st.status][0], STATUS[st.status][1]) : badge("Not generated", ""), st ? badge(`Version ${st.version}`, "info") : null, st?.reference ? h("span", { class: "small muted" }, st.reference) : null, st?.stale ? badge("Marks changed since generation", "bad") : null),
    h("div", { class: "grid g-stats" }, stat({ label: "Total", value: `${sm.total}/${sm.max}` }), stat({ label: "Average", value: sm.percent !== null ? sm.percent + "%" : "-" }), stat({ label: "Grade", value: sm.grade || "-" }), stat({ label: "Position", value: sm.position ? `${sm.position}/${sm.class_size}` : "-" }), stat({ label: "Passed / failed", value: `${sm.passed} / ${sm.failed}` }),
      stat({ label: "Attendance", value: c.attendance ? c.attendance.percent + "%" : "-", sub: c.attendance ? `${c.attendance.present} present, ${c.attendance.absent} absent, ${c.attendance.late} late` : "Not recorded" })),
    results,
    locked ? notice("This report is approved and locked. To change it, regenerate it as a new version.", "info", "check") : [
      h("h3", null, "Conduct and skills (rated by the class teacher)"), h("div", { class: "grid g2" }, Object.entries(traitSel).map(([k, el]) => field(k, el))),
      field("Class teacher's remark", tr), field("Headmaster's remark", hm, { hint: canHead ? "" : "Only the Headmaster can change this." }),
      h("div", { class: "grid g2" }, field("Promotion", promo, { hint: canPromo ? "Never set automatically." : "Set by the Headmaster." }), field("Promoted to", to), field("Next term begins", reopen))]);
  if (!canHead) hm.disabled = true;
  if (!canPromo) [promo, to, reopen].forEach((e) => { e.disabled = true; });
  let m;
  const bar = [];
  const run = (fn) => async () => { try { await fn(); m.close(); done(); } catch (e) { errorToast(e); } };
  const save = async () => { const conduct = {}; Object.entries(traitSel).forEach(([k, el]) => { conduct[k] = el.value ? Number(el.value) : null; }); const p = { teacher_remark: tr.value, conduct }; if (canHead) p.headmaster_remark = hm.value; if (canPromo) Object.assign(p, { promotion_status: promo.value || null, promoted_to: to.value, reopening_date: reopen.value || null }); await put(`/api/report-cards/${sid}/${eid}/edit`, p); };
  const dlPdf = (mode) => button(mode === "final" ? "Download final PDF" : "Preview PDF", { ico: "download", kind: mode === "final" ? "primary" : "", onClick: async () => { try { await download(`/api/report-cards/${sid}/${eid}/pdf`, { mode }, `report-card-${c.student.admission_no}.pdf`); } catch (e) { errorToast(e); } } });
  bar.push(button("Close", { onClick: () => m.close() }));
  if (!locked) bar.push(button("Save changes", { onClick: async () => { try { await save(); toast("Saved.", "success"); m.close(); done(); } catch (e) { errorToast(e); } } }));
  if (r.ready || locked) bar.push(dlPdf(locked ? "final" : "preview"));
  if (locked) bar.push(button("Print", { ico: "printer", onClick: async () => { try { const res = await request("GET", `/api/report-cards/${sid}/${eid}/pdf`, { params: { mode: "final" } }); const url = URL.createObjectURL(await res.blob()); window.open(url, "_blank"); } catch (e) { errorToast(e); } } }));
  if (r.ready && (!st || st.status === "revised" || st.stale)) bar.push(button(st ? "Regenerate (new version)" : "Generate draft", { kind: "primary", onClick: run(async () => { await post("/api/report-cards/generate", { exam_id: eid, class_id: classId, student_ids: [sid], revise: true }); }) }));
  const flow = (label, url, kind) => bar.push(button(label, { kind, onClick: run(async () => { if (!locked && url.includes("submit")) await save(); const x = await post(url, { exam_id: eid, student_ids: [sid] }); if (x.skipped?.length) throw new Error(x.skipped[0].reason); toast("Done.", "success"); }) }));
  if (st?.status === "draft" && !st.stale && r.ready) flow("Submit for approval", "/api/report-cards/submit", "primary");
  if (ctx.can("reports.approve")) {
    if (st?.status === "awaiting_approval") { flow("Approve", "/api/report-cards/approve", "primary"); flow("Return to draft", "/api/report-cards/return"); }
    if (st?.status === "approved") flow("Publish", "/api/report-cards/publish", "primary");
  }
  m = modal({ title: `${c.student.name} | ${c.student.class_name}`, body, actions: bar });
}

async function brandingTab(ctx, root) {
  const b = await get("/api/report-cards/branding");
  const pal = b.palette;
  const mode = select([["auto", "Take colours from the school badge"], ["manual", "Choose colours myself"]], b.mode), pc = input({ type: "color", value: b.primary || pal.primary }), sc = input({ type: "color", value: b.secondary || pal.secondary });
  const traits = textarea({ rows: 3 }); traits.value = b.traits.join(", ");
  const scale = input({ value: b.scale.join(", ") });
  const sw = (hex, name) => h("div", { class: "row", style: { gap: "8px" } }, h("span", { style: { width: "28px", height: "28px", borderRadius: "6px", background: hex, border: "1px solid var(--border)" } }), h("span", null, `${name} ${hex}`));
  const sig = input({ type: "file", accept: "image/png,image/jpeg,image/webp" });
  mount(root, h("div", { class: "grid g2" },
    card("Report colours", h("div", { class: "stack" }, b.has_logo ? null : notice("No badge has been uploaded yet (Settings > School profile). Colours fall back to the default palette.", "warn", "info"),
      h("div", { class: "stack-sm" }, sw(pal.primary, "Primary"), sw(pal.secondary, "Secondary"), sw(pal.complementary, "Complementary"), h("div", { class: "small muted" }, `Source: ${pal.source}. Colours are adjusted automatically to stay readable (contrast ${pal.contrast_primary_on_white}:1 on white).`)),
      field("Colour source", mode), h("div", { class: "grid g2" }, field("Primary", pc), field("Secondary", sc)),
      button("Save colours", { kind: "primary", onClick: async () => { try { await put("/api/report-cards/branding", { brand_mode: mode.value, brand_primary: pc.value, brand_secondary: sc.value }); toast("Saved.", "success"); location.reload(); } catch (e) { errorToast(e); } } }))),
    card("Conduct, skills and signature", h("div", { class: "stack" },
      field("Traits teachers rate (comma separated)", traits), field("Rating labels, lowest to highest (5)", scale),
      button("Save conduct settings", { onClick: async () => { try { await put("/api/report-cards/branding", { conduct_traits: traits.value, conduct_scale: scale.value }); toast("Saved.", "success"); } catch (e) { errorToast(e); } } }),
      h("hr"), field("Headmaster signature image (optional)", sig, { hint: b.has_signature ? "A signature is on file; uploading replaces it." : "PNG with a transparent background works best." }),
      button("Upload signature", { onClick: async () => { if (!sig.files[0]) return toast("Choose an image first.", "warn"); const fd = new FormData(); fd.append("signature", sig.files[0]); try { await request("POST", "/api/report-cards/signature", { form: fd }); toast("Signature saved.", "success"); } catch (e) { errorToast(e); } } })))));
}
