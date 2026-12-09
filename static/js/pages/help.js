// Help & Support: quick start, answers to common questions, and a way to replay the welcome tour.
import { button, card, h, mount, pageHead } from "../lib/ui.js";

const FAQ = [
  ["How do I add students?", "Open Manage Students > Register student, or use Import for a spreadsheet."],
  ["How do I take attendance?", "Open Attendance, choose the class and week, mark each student and save. Marks save per day."],
  ["How do I enter exam results?", "Open Examination > Marks entry, pick the exam, class and subject, enter marks and submit. The head or admin then publishes results."],
  ["How do I print a report card?", "Open Reports, choose Student or Class, then download the PDF."],
  ["I forgot my password.", "On the sign-in page choose Forgot password. If email is not set up, ask your school administrator to reset it under Users and permissions."],
  ["Will an update delete my data?", "No. Data lives on the server’s persistent volume and updates only add to it. Administrators can download a full backup under Administration > Backups before any update."],
  ["Who do I contact for support?", "Contact your school administrator first. They can reach the SMS provider with the school name and what you were doing when the problem appeared."],
];

export async function render(ctx, view) {
  mount(view, pageHead("Help & Support", "Quick answers and a guided tour of SMS."),
    card("Guided tour", h("div", { class: "stack" }, h("p", null, "Replay the welcome tour any time. It is written for your role."), button("Start the tour", { kind: "primary", onClick: () => document.dispatchEvent(new CustomEvent("sms:tour")) }))),
    card("Frequently asked questions", h("div", { class: "stack" }, FAQ.map(([q, a]) => h("details", null, h("summary", null, h("b", null, q)), h("p", { class: "muted" }, a))))));
}
