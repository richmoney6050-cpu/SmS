"""Fees & Dues ledger. Money is held as whole pesewas (integers).

The books are kept simple and self-consistent:
  * a student's *charges* are what they owe (minus any active discount/waiver),
  * their *valid payments* are what they have paid,
  * `payment_allocations` / `student_credits` show which charge each payment settled. They are rebuilt for the
    student inside the same transaction after every change (payment, reversal, new charge, waiver), so the
    balance, the status and the reports can never drift apart.
"""
from __future__ import annotations

import json
import re
from datetime import date
from decimal import Decimal, InvalidOperation

from flask import request

from .db import execute, insert, marks, row, rows, scalar
from .security import current_user
from .util import ApiError, utcnow_iso

METHODS = {
    "cash": "Cash",
    "mtn_momo": "MTN Mobile Money",
    "telecel_cash": "Telecel Cash",
    "at_money": "AT Money",
    "bank_transfer": "Bank Transfer",
}
CASH_LIKE = {"cash"}
CURRENCY = "GH₵"
STATUS_LABELS = {"fully_paid": "Fully Paid", "partial": "Partially Paid", "unpaid": "Unpaid", "overpaid": "Overpaid", "none": "No fees assigned"}
MAX_CENTS = 100_000_000_00  # GH₵ 100 million: far beyond any real payment, stops typing accidents


# ------------------------------------------------------------------ money
def to_cents(value, field="amount", allow_zero=False) -> int:
    """Parse a user amount into pesewas. Rejects negatives, zero, NaN, more than two decimals and absurd sizes."""
    if isinstance(value, bool) or value is None or (isinstance(value, str) and not value.strip()):
        raise ApiError(422, "Please enter an amount.", fields={field: "Amount is required."})
    try:
        d = Decimal(str(value).strip().replace(",", ""))
    except (InvalidOperation, ValueError):
        raise ApiError(422, "The amount must be a number.", fields={field: "Enter a valid amount."})
    if not d.is_finite():
        raise ApiError(422, "The amount must be a number.", fields={field: "Enter a valid amount."})
    if d < 0:
        raise ApiError(422, "The amount cannot be negative.", fields={field: "Cannot be negative."})
    if d == 0 and not allow_zero:
        raise ApiError(422, "The amount must be greater than zero.", fields={field: "Must be greater than zero."})
    if d > Decimal(MAX_CENTS) / 100:
        raise ApiError(422, "That amount is too large.", fields={field: "Amount is too large."})
    if d != d.quantize(Decimal("0.01")):
        raise ApiError(422, "Use at most two decimal places (pesewas).", fields={field: "At most two decimal places."})
    cents = int(d * 100)
    if cents > MAX_CENTS:
        raise ApiError(422, "That amount is too large.", fields={field: "Amount is too large."})
    return cents


def m(cents) -> float:
    """Pesewas -> GH₵ for JSON."""
    return round((cents or 0) / 100, 2)


def money(cents) -> str:
    return f"{CURRENCY} {(cents or 0) / 100:,.2f}"


# ------------------------------------------------------------------ audit
def fee_audit(action: str, entity_type=None, entity_id=None, student_id=None, details=None) -> None:
    u = current_user()
    try:
        ip = request.remote_addr
    except RuntimeError:
        ip = None
    execute(
        "INSERT INTO fee_audit_logs(user_id, actor_name, action, entity_type, entity_id, student_id, details, ip, created_at) VALUES (?,?,?,?,?,?,?,?,?)",
        (u["id"] if u else None, u["full_name"] if u else "System", action, entity_type, None if entity_id is None else str(entity_id), student_id,
         json.dumps(details, default=str) if details is not None else None, ip, utcnow_iso()),
    )


# ------------------------------------------------------------------ numbering
def next_receipt_no(year: int) -> str:
    """REC-<year>-000123. Called inside the payment transaction, so numbers are unique and never reused."""
    name = f"receipt-{year}"
    execute("INSERT INTO fee_counters(name, value) VALUES (?, 0) ON CONFLICT(name) DO NOTHING", (name,))
    execute("UPDATE fee_counters SET value = value + 1 WHERE name=?", (name,))
    n = scalar("SELECT value FROM fee_counters WHERE name=?", (name,))
    return f"REC-{year}-{n:06d}"


# ------------------------------------------------------------------ the rebuild
def rebuild_student(sid: int) -> None:
    """Re-apply the student's valid payments, oldest first, to their charges, oldest first."""
    execute("DELETE FROM payment_allocations WHERE payment_id IN (SELECT id FROM payments WHERE student_id=?)", (sid,))
    execute("DELETE FROM student_credits WHERE student_id=?", (sid,))
    charges = rows(
        "SELECT c.charge_id, c.gross_cents - c.waived_cents AS net FROM v_charges c "
        "JOIN academic_years y ON y.id=c.year_id JOIN academic_terms t ON t.id=c.term_id "
        "WHERE c.student_id=? ORDER BY y.start_date, t.start_date, IFNULL(c.due_date,'9999-12-31'), c.charge_id", (sid,))
    left = [[c["charge_id"], max(0, c["net"])] for c in charges]
    for p in rows("SELECT id, amount_cents FROM payments WHERE student_id=? AND status='valid' ORDER BY paid_on, id", (sid,)):
        rest = p["amount_cents"]
        for slot in left:
            if rest <= 0:
                break
            if slot[1] <= 0:
                continue
            take = min(rest, slot[1])
            execute("INSERT INTO payment_allocations(payment_id, charge_id, amount_cents) VALUES (?,?,?)", (p["id"], slot[0], take))
            slot[1] -= take
            rest -= take
        if rest > 0:
            execute("INSERT INTO student_credits(student_id, payment_id, amount_cents) VALUES (?,?,?)", (sid, p["id"], rest))


# ------------------------------------------------------------------ balances and status
def status_of(net: int, paid: int, credit: int, gross: int | None = None) -> str:
    """`gross` is what was charged before waivers: a fully waived fee counts as settled, not as 'no fees'."""
    if credit > 0:
        return "overpaid"
    if (gross if gross is not None else net) <= 0 and paid <= 0:
        return "none"
    if net - paid <= 0:
        return "fully_paid"
    return "partial" if paid > 0 else "unpaid"


def _scope_sql(year_id=None, term_id=None, class_id=None, alias="c"):
    where, args = [], []
    if year_id:
        where.append(f"{alias}.year_id=?"); args.append(year_id)
    if term_id:
        where.append(f"{alias}.term_id=?"); args.append(term_id)
    if class_id:
        where.append(f"{alias}.class_id=?"); args.append(class_id)
    return (" AND " + " AND ".join(where)) if where else "", args


def student_totals(sid: int, year_id=None, term_id=None) -> dict:
    sql, args = _scope_sql(year_id, term_id)
    t = row(f"SELECT IFNULL(SUM(gross_cents),0) AS gross, IFNULL(SUM(waived_cents),0) AS waived, IFNULL(SUM(paid_cents),0) AS paid, COUNT(*) AS n "
            f"FROM v_charges c WHERE student_id=?{sql}", [sid, *args])
    credit = scalar("SELECT IFNULL(SUM(amount_cents),0) FROM student_credits WHERE student_id=?", (sid,), 0)
    net = t["gross"] - t["waived"]
    return {"gross": t["gross"], "waived": t["waived"], "net": net, "paid": t["paid"], "balance": net - t["paid"], "credit": credit, "charges": t["n"],
            "percent": round(100 * t["paid"] / net, 1) if net > 0 else None, "status": status_of(net, t["paid"], credit, t["gross"])}


def outstanding_balance(sid: int) -> int:
    """What the student still owes across every term (never negative)."""
    return max(0, student_totals(sid)["balance"])


def current_class(sid: int):
    return row("SELECT c.id, c.name FROM student_class_assignments a JOIN classes c ON c.id=a.class_id WHERE a.student_id=? AND a.is_current=1", (sid,))


def default_scope() -> dict:
    t = row("SELECT id, year_id FROM academic_terms WHERE is_current=1")
    if t:
        return {"year_id": t["year_id"], "term_id": t["id"]}
    y = row("SELECT id FROM academic_years WHERE is_current=1")
    return {"year_id": y["id"] if y else None, "term_id": None}


# ------------------------------------------------------------------ aggregates (dashboard, outstanding, reports)
def student_rows(year_id=None, term_id=None, class_id=None, q=None) -> list[dict]:
    """One row per student with charges in scope: totals and status. Status uses the student's overall credit."""
    sql, args = _scope_sql(year_id, term_id, class_id)
    extra, eargs = "", []
    if q:
        from .util import like

        extra = " AND (s.full_name LIKE ? ESCAPE '\\' OR s.admission_no LIKE ? ESCAPE '\\')"
        eargs = [like(q), like(q)]
    data = rows(
        "SELECT s.id AS student_id, s.full_name, s.admission_no, s.guardian_name, s.guardian_contact, s.status AS student_status, "
        "IFNULL(SUM(c.gross_cents),0) AS gross, IFNULL(SUM(c.waived_cents),0) AS waived, IFNULL(SUM(c.paid_cents),0) AS paid, "
        "(SELECT cl.id FROM student_class_assignments a JOIN classes cl ON cl.id=a.class_id WHERE a.student_id=s.id AND a.is_current=1) AS class_id, "
        "(SELECT cl.name FROM student_class_assignments a JOIN classes cl ON cl.id=a.class_id WHERE a.student_id=s.id AND a.is_current=1) AS class_name, "
        "(SELECT IFNULL(SUM(sc.amount_cents),0) FROM student_credits sc WHERE sc.student_id=s.id) AS credit, "
        "(SELECT MAX(p.paid_on) FROM payments p WHERE p.student_id=s.id AND p.status='valid') AS last_payment "
        f"FROM students s JOIN v_charges c ON c.student_id=s.id WHERE 1=1{sql}{extra} GROUP BY s.id", [*args, *eargs])
    for r in data:
        r["net"] = r["gross"] - r["waived"]
        r["balance"] = r["net"] - r["paid"]
        r["percent"] = round(100 * r["paid"] / r["net"], 1) if r["net"] > 0 else None
        r["status"] = status_of(r["net"], r["paid"], r["credit"], r["gross"])
    return data


def scope_totals(year_id=None, term_id=None, class_id=None) -> dict:
    data = student_rows(year_id, term_id, class_id)
    gross = sum(r["gross"] for r in data)
    waived = sum(r["waived"] for r in data)
    paid = sum(r["paid"] for r in data)
    net = gross - waived
    counts = {k: sum(1 for r in data if r["status"] == k) for k in ("fully_paid", "partial", "unpaid", "overpaid")}
    return {"gross": gross, "waived": waived, "expected": net, "collected": paid, "outstanding": max(0, net - paid),
            "percent": round(100 * paid / net, 1) if net > 0 else None, "students": len(data), "counts": counts}


def class_performance(year_id=None, term_id=None) -> list[dict]:
    sql, args = _scope_sql(year_id, term_id)
    data = rows(
        "SELECT c.class_id, IFNULL(cl.name,'No class') AS class_name, SUM(c.gross_cents - c.waived_cents) AS expected, SUM(c.paid_cents) AS collected, "
        f"COUNT(DISTINCT c.student_id) AS students FROM v_charges c LEFT JOIN classes cl ON cl.id=c.class_id WHERE 1=1{sql} GROUP BY c.class_id ORDER BY cl.name COLLATE NOCASE", args)
    for r in data:
        r["outstanding"] = max(0, r["expected"] - r["collected"])
        r["percent"] = round(100 * r["collected"] / r["expected"], 1) if r["expected"] > 0 else None
    return data


LINES = (
    "SELECT p.id AS pid, p.paid_on, p.method, p.student_id, a.amount_cents AS amt, c.class_id, c.year_id, c.term_id, c.category_id "
    "FROM payment_allocations a JOIN payments p ON p.id=a.payment_id JOIN student_charges c ON c.id=a.charge_id "
    "UNION ALL "
    "SELECT p.id, p.paid_on, p.method, p.student_id, sc.amount_cents, p.class_id, p.year_id, p.term_id, NULL "
    "FROM student_credits sc JOIN payments p ON p.id=sc.payment_id"
)


def lines_where(year_id=None, term_id=None, class_id=None, date_from=None, date_to=None, method=None):
    where, args = ["1=1"], []
    for col, val in (("year_id", year_id), ("term_id", term_id), ("class_id", class_id), ("method", method)):
        if val:
            where.append(f"l.{col}=?"); args.append(val)
    if date_from:
        where.append("l.paid_on>=?"); args.append(date_from)
    if date_to:
        where.append("l.paid_on<=?"); args.append(date_to)
    return " AND ".join(where), args


def collections(group_sql: str, **filters) -> list[dict]:
    """Money received grouped by an SQL expression over `l` (the payment lines)."""
    where, args = lines_where(**filters)
    return rows(f"SELECT {group_sql} AS grp, SUM(l.amt) AS total, COUNT(DISTINCT l.pid) AS payments FROM ({LINES}) l WHERE {where} GROUP BY grp ORDER BY grp", args)


# ------------------------------------------------------------------ charges
def student_ids_for(class_id=None) -> list[int]:
    if class_id:
        return [r["student_id"] for r in rows(
            "SELECT a.student_id FROM student_class_assignments a JOIN students s ON s.id=a.student_id WHERE a.is_current=1 AND a.class_id=? AND s.status='active' ORDER BY s.full_name COLLATE NOCASE", (class_id,))]
    return [r["student_id"] for r in rows(
        "SELECT a.student_id FROM student_class_assignments a JOIN students s ON s.id=a.student_id WHERE a.is_current=1 AND s.status='active'")]


def add_charge(sid: int, *, structure=None, due=None, description: str, category_id, year_id, term_id, amount_cents: int, due_date) -> bool:
    """Create one charge unless the student already has it. Returns True when a charge was added."""
    cls = current_class(sid)
    if structure is not None:
        exists = scalar("SELECT 1 FROM student_charges WHERE student_id=? AND structure_id=? AND status='active'", (sid, structure["id"]))
    else:
        exists = scalar("SELECT 1 FROM student_charges WHERE student_id=? AND due_id=? AND status='active'", (sid, due["id"]))
    if exists:
        return False
    u = current_user()
    insert(
        "INSERT INTO student_charges(student_id, structure_id, due_id, category_id, year_id, term_id, class_id, description, amount_cents, due_date, created_by, created_at) "
        "VALUES (?,?,?,?,?,?,?,?,?,?,?,?)",
        (sid, structure["id"] if structure else None, due["id"] if due else None, category_id, year_id, term_id, cls["id"] if cls else None,
         description, amount_cents, due_date, u["id"] if u else None, utcnow_iso()))
    return True


def valid_date(text, label="Date", not_future=False) -> str:
    if not isinstance(text, str) or not re.fullmatch(r"\d{4}-\d{2}-\d{2}", text.strip()):
        raise ApiError(422, f"{label} must be a valid date.", fields={"date": f"{label} must be a valid date."})
    try:
        d = date.fromisoformat(text.strip())
    except ValueError:
        raise ApiError(422, f"{label} must be a valid date.", fields={"date": f"{label} must be a valid date."})
    if d.year < 2000:
        raise ApiError(422, f"{label} looks wrong.", fields={"date": "Check the year."})
    if not_future:
        from .util import today

        if d > today():
            raise ApiError(422, f"{label} cannot be in the future.", fields={"date": "Cannot be in the future."})
    return d.isoformat()
