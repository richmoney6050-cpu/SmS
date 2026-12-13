// School announcements: staff see notices for everyone or for teachers; administrators can post and remove them.
import { del, get, post } from "../lib/api.js";
import { badge, button, card, confirmDialog, empty, errorToast, field, fmtDate, h, input, load, mount, pageHead, select, textarea, toast } from "../lib/ui.js";

export async function render(ctx, view) {
  const box = h("div", { class: "stack" });
  mount(view, pageHead("Announcements", "Notices from the school office to staff."), box);
  const draw = () => load(box, async () => {
    const r = await get("/api/announcements");
    const t = input({ maxlength: 120 }), b = textarea({ rows: 4, maxlength: 2000 }), a = select([["all", "Everyone"], ["teachers", "Teachers only"]], "all"), x = input({ type: "date" });
    const form = ctx.can("setup.manage") ? card("New announcement", h("div", { class: "stack" }, field("Title", t, { required: true }), field("Message", b, { required: true }), h("div", { class: "grid g2" }, field("Audience", a), field("Hide after (optional)", x)),
      h("div", null, button("Post announcement", { kind: "primary", ico: "plus", onClick: async () => {
        try { await post("/api/announcements", { title: t.value, body: b.value, audience: a.value, expires_at: x.value || null }); toast("Posted.", "success"); draw(); } catch (e) { errorToast(e); } } })))) : null;
    const list = r.items.length ? r.items.map((n) => card(n.title, h("div", { class: "stack-sm" }, h("p", { style: { whiteSpace: "pre-wrap" } }, n.body),
      h("div", { class: "row small muted" }, badge(n.audience === "all" ? "Everyone" : "Teachers", "info"), `${n.author_name} | ${fmtDate((n.created_at || "").slice(0, 10))}`,
        ctx.can("setup.manage") ? button("Delete", { sm: true, kind: "danger", ico: "trash", onClick: async () => {
          if (!(await confirmDialog({ title: "Delete announcement?", message: n.title, confirmText: "Delete", danger: true }))) return;
          try { await del(`/api/announcements/${n.id}`); draw(); } catch (e) { errorToast(e); } } }) : null)))) : [empty("No announcements", "Notices posted by the school office appear here.", "info")];
    return h("div", { class: "stack" }, form, ...list);
  });
  draw();
}
