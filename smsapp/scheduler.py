"""Timetable rules: validation, conflict explanations and the constraint-based generator.

Everything here is deterministic and rule based. The generator does a depth-first search with a node
budget over real constraints (teacher and class cannot be in two places, teacher unavailability,
lessons per week, one subject at most once a day where possible). It never invents data: when the
information is missing or the constraints cannot be met it says exactly why.
"""
from __future__ import annotations

from collections import defaultdict
from datetime import date, datetime, timedelta

from .db import row, rows, scalar

DAYS = {1: "Monday", 2: "Tuesday", 3: "Wednesday", 4: "Thursday", 5: "Friday", 6: "Saturday", 7: "Sunday"}
MAX_WEEKLY_LOAD = 30  # lessons per week above which a teacher is flagged as overloaded
NODE_BUDGET = 60000

EXAM_TYPES = {
    "mid_semester": "Mid-semester", "end_of_term": "End of term", "mock": "Mock", "class_test": "Class test",
    "mid_term_assessment": "Mid-term assessment", "final": "Final", "resit": "Resit",
}


def _mins(t: str) -> int:
    h, m = t.split(":")
    return int(h) * 60 + int(m)


def lesson_periods():
    return rows("SELECT * FROM timetable_periods WHERE kind='lesson' AND is_break=0 ORDER BY start_time, id")


def _issue(level, code, message, **extra):
    return {"level": level, "code": code, "message": message, **extra}


def _verdict(issues):
    if any(i["level"] == "error" for i in issues):
        return "red"
    return "orange" if issues else "green"


# ------------------------------------------------------------------ class timetable validation
def validate_set(set_id: int) -> dict:
    slots = rows(
        "SELECT s.*, c.name class_name, sub.name subject_name, u.full_name teacher_name, p.label period_label, p.kind, p.is_break, r.name room_name "
        "FROM timetable_slots s JOIN classes c ON c.id=s.class_id JOIN subjects sub ON sub.id=s.subject_id "
        "JOIN timetable_periods p ON p.id=s.period_id LEFT JOIN teachers t ON t.id=s.teacher_id LEFT JOIN users u ON u.id=t.user_id "
        "LEFT JOIN rooms r ON r.id=s.room_id WHERE s.set_id=?", (set_id,))
    issues: list[dict] = []
    if not slots:
        issues.append(_issue("error", "empty", "This timetable has no lessons yet."))
        return {"status": "red", "issues": issues, "counts": {"error": 1, "warning": 0}, "stats": {"lessons": 0}}
    unavail = {(r["teacher_id"], r["weekday"], r["period_id"]) for r in rows("SELECT teacher_id, weekday, period_id FROM teacher_unavailability")}
    by_teacher, by_room = defaultdict(list), defaultdict(list)
    per_class_subject, teacher_load = defaultdict(int), defaultdict(int)
    for s in slots:
        where = f"{DAYS[s['weekday']]} {s['period_label']}"
        if s["is_break"] or s["kind"] != "lesson":
            issues.append(_issue("error", "lesson_in_break", f"{s['class_name']}: {s['subject_name']} is placed in {s['period_label']} ({where}), which is not a lesson period.", slot_id=s["id"]))
        if s["teacher_id"]:
            by_teacher[(s["teacher_id"], s["weekday"], s["period_id"])].append(s)
            teacher_load[s["teacher_id"]] += 1
            if (s["teacher_id"], s["weekday"], s["period_id"]) in unavail:
                issues.append(_issue("error", "teacher_unavailable", f"{s['teacher_name']} is marked unavailable on {where} but teaches {s['class_name']} then.", slot_id=s["id"]))
            assigned = scalar("SELECT 1 FROM class_teacher_assignments WHERE class_id=? AND teacher_id=? AND subject_id=?", (s["class_id"], s["teacher_id"], s["subject_id"]))
            if not assigned:
                issues.append(_issue("warning", "not_assigned", f"{s['teacher_name']} is not assigned to teach {s['subject_name']} in {s['class_name']}.", slot_id=s["id"]))
        else:
            issues.append(_issue("warning", "no_teacher", f"{s['class_name']}: {s['subject_name']} on {where} has no teacher.", slot_id=s["id"]))
        if s["room_id"]:
            by_room[(s["room_id"], s["weekday"], s["period_id"])].append(s)
        per_class_subject[(s["class_id"], s["subject_id"])] += 1
    for (tid, wd, pid), group in by_teacher.items():
        if len(group) > 1:
            issues.append(_issue("error", "teacher_clash", f"{group[0]['teacher_name']} is in {len(group)} classes at once on {DAYS[wd]} {group[0]['period_label']}: " + ", ".join(g["class_name"] for g in group) + ".", slot_id=group[0]["id"]))
    for (rid, wd, pid), group in by_room.items():
        if len(group) > 1:
            issues.append(_issue("error", "room_clash", f"Room {group[0]['room_name']} is booked by {len(group)} classes on {DAYS[wd]} {group[0]['period_label']}.", slot_id=group[0]["id"]))
    for r in rows("SELECT cs.class_id, cs.subject_id, cs.lessons_per_week n, c.name cn, s.name sn FROM class_subjects cs JOIN classes c ON c.id=cs.class_id JOIN subjects s ON s.id=cs.subject_id WHERE cs.lessons_per_week>0 AND c.is_active=1"):
        have = per_class_subject.get((r["class_id"], r["subject_id"]), 0)
        if have != r["n"] and any(s["class_id"] == r["class_id"] for s in slots):
            issues.append(_issue("warning", "lesson_count", f"{r['cn']}: {r['sn']} has {have} lesson(s) per week, expected {r['n']}."))
    names = {r["teacher_id"]: r["teacher_name"] for r in slots if r["teacher_id"]}
    for tid, n in teacher_load.items():
        if n > MAX_WEEKLY_LOAD:
            issues.append(_issue("warning", "overload", f"{names.get(tid)} teaches {n} lessons a week (more than {MAX_WEEKLY_LOAD})."))
    classes_in = {s["class_id"] for s in slots}
    for c in rows("SELECT id, name FROM classes WHERE is_active=1"):
        if c["id"] not in classes_in:
            issues.append(_issue("warning", "class_empty", f"{c['name']} has no lessons in this timetable."))
    return {"status": _verdict(issues), "issues": issues,
            "counts": {"error": sum(i["level"] == "error" for i in issues), "warning": sum(i["level"] == "warning" for i in issues)},
            "stats": {"lessons": len(slots), "classes": len(classes_in), "teachers": len(teacher_load)}}


def teacher_workload(set_id: int) -> list[dict]:
    """Lessons, free periods and availability per teacher, from the saved lessons only."""
    periods = lesson_periods()
    days = [d for d in (1, 2, 3, 4, 5)]
    total_cells = len(periods) * len(days)
    unav = defaultdict(int)
    for r in rows("SELECT teacher_id, COUNT(*) n FROM teacher_unavailability WHERE weekday BETWEEN 1 AND 5 GROUP BY teacher_id"):
        unav[r["teacher_id"]] = r["n"]
    out = []
    for t in rows("SELECT t.id, u.full_name FROM teachers t JOIN users u ON u.id=t.user_id WHERE u.is_active=1 ORDER BY u.full_name"):
        used = rows("SELECT weekday, period_id FROM timetable_slots WHERE set_id=? AND teacher_id=? AND weekday BETWEEN 1 AND 5", (set_id, t["id"]))
        per_day = defaultdict(int)
        for u in used:
            per_day[u["weekday"]] += 1
        free = max(0, total_cells - len(used) - unav[t["id"]])
        out.append({"teacher_id": t["id"], "name": t["full_name"], "lessons": len(used), "free_periods": free, "unavailable_periods": unav[t["id"]],
                    "per_day": {str(d): per_day.get(d, 0) for d in days}, "classes": scalar("SELECT COUNT(DISTINCT class_id) FROM timetable_slots WHERE set_id=? AND teacher_id=?", (set_id, t["id"])) or 0,
                    "overloaded": len(used) > MAX_WEEKLY_LOAD})
    return out


def check_cell(set_id: int, class_id: int, weekday: int, period_id: int, teacher_id, room_id, ignore_slot_class=True):
    """Return a reason string if the cell cannot take this lesson, else None."""
    if teacher_id:
        if scalar("SELECT 1 FROM teacher_unavailability WHERE teacher_id=? AND weekday=? AND period_id=?", (teacher_id, weekday, period_id)):
            return ("teacher_unavailable", "That teacher is not available at this time.")
        busy = row("SELECT c.name class_name FROM timetable_slots s JOIN classes c ON c.id=s.class_id WHERE s.set_id=? AND s.teacher_id=? AND s.weekday=? AND s.period_id=? AND s.class_id<>?", (set_id, teacher_id, weekday, period_id, class_id))
        if busy:
            return ("teacher_busy", f"That teacher is already teaching {busy['class_name']} at this time.")
    if room_id:
        rb = row("SELECT c.name class_name FROM timetable_slots s JOIN classes c ON c.id=s.class_id WHERE s.set_id=? AND s.room_id=? AND s.weekday=? AND s.period_id=? AND s.class_id<>?", (set_id, room_id, weekday, period_id, class_id))
        if rb:
            return ("room_busy", f"That room is already used by {rb['class_name']} at this time.")
    return None


def suggest_cells(set_id: int, class_id: int, teacher_id, limit=5):
    """Free (day, period) cells where the class is free and the teacher is free and available."""
    out = []
    taken = {(r["weekday"], r["period_id"]) for r in rows("SELECT weekday, period_id FROM timetable_slots WHERE set_id=? AND class_id=?", (set_id, class_id))}
    for wd in (1, 2, 3, 4, 5):
        for p in lesson_periods():
            if (wd, p["id"]) in taken:
                continue
            if check_cell(set_id, class_id, wd, p["id"], teacher_id, None):
                continue
            out.append({"weekday": wd, "day": DAYS[wd], "period_id": p["id"], "period": p["label"], "start_time": p["start_time"], "end_time": p["end_time"]})
            if len(out) >= limit:
                return out
    return out


# ------------------------------------------------------------------ generator
def generate(class_ids: list[int] | None, days=(1, 2, 3, 4, 5), default_lessons: int = 0, fixed_set_id: int | None = None, max_per_day_subject: int | None = None) -> dict:
    """Build a proposed timetable. Nothing is saved. Returns {slots, unplaced, problems, summary, feasible}."""
    periods = lesson_periods()
    problems: list[dict] = []
    if not periods:
        return {"feasible": False, "slots": [], "unplaced": [], "problems": [_issue("error", "no_periods", "There are no lesson periods yet. Add the school day's periods (start and end times) first.", fix="Add periods in the Periods tab.")], "summary": {}}
    cells = [(d, p["id"]) for d in days for p in periods]
    cls = rows("SELECT id, name FROM classes WHERE is_active=1 ORDER BY name")
    if class_ids:
        cls = [c for c in cls if c["id"] in set(class_ids)]
    if not cls:
        return {"feasible": False, "slots": [], "unplaced": [], "problems": [_issue("error", "no_classes", "No classes to schedule.", fix="Create classes first.")], "summary": {}}
    unavail = {(r["teacher_id"], r["weekday"], r["period_id"]) for r in rows("SELECT teacher_id, weekday, period_id FROM teacher_unavailability")}
    teachers = {r["id"]: r["full_name"] for r in rows("SELECT t.id, u.full_name FROM teachers t JOIN users u ON u.id=t.user_id")}
    units = []  # one per lesson to place
    for c in cls:
        subs = rows("SELECT cs.subject_id, cs.lessons_per_week n, s.name FROM class_subjects cs JOIN subjects s ON s.id=cs.subject_id WHERE cs.class_id=? AND s.is_active=1 ORDER BY s.name", (c["id"],))
        if not subs:
            problems.append(_issue("warning", "no_subjects", f"{c['name']} has no subjects assigned, so it was skipped.", fix="Assign subjects to the class in Setup."))
            continue
        class_total = 0
        for s in subs:
            n = s["n"] or default_lessons
            if not n:
                problems.append(_issue("warning", "no_lessons_per_week", f"{c['name']}: {s['name']} has no lessons-per-week set, so it was not scheduled.", fix="Set lessons per week for the subject in the Rules tab."))
                continue
            t = row("SELECT teacher_id FROM class_teacher_assignments WHERE class_id=? AND subject_id=?", (c["id"], s["subject_id"]))
            tid = t["teacher_id"] if t else None
            if tid is None:
                problems.append(_issue("warning", "no_teacher", f"{c['name']}: {s['name']} has no teacher assigned. Lessons are placed without a teacher.", fix="Assign a subject teacher in Setup."))
            class_total += n
            for k in range(n):
                units.append({"class_id": c["id"], "class_name": c["name"], "subject_id": s["subject_id"], "subject_name": s["name"], "teacher_id": tid, "k": k, "n": n})
        if class_total > len(cells):
            problems.append(_issue("error", "class_overfull", f"{c['name']} needs {class_total} lessons a week but there are only {len(cells)} lesson periods ({len(days)} days x {len(periods)} periods).", fix="Reduce lessons per week or add lesson periods."))
    if not units:
        return {"feasible": False, "slots": [], "unplaced": [], "problems": problems or [_issue("error", "nothing", "Nothing to schedule: set lessons per week for subjects.")], "summary": {}}
    # teacher capacity pre-check
    demand = defaultdict(int)
    for u in units:
        if u["teacher_id"]:
            demand[u["teacher_id"]] += 1
    for tid, n in demand.items():
        free = sum(1 for (d, p) in cells if (tid, d, p) not in unavail)
        if n > free:
            problems.append(_issue("error", "teacher_overfull", f"{teachers.get(tid)} must teach {n} lessons a week but is only available for {free} periods.", fix=f"Assign some of {teachers.get(tid)}'s subjects to another teacher or free up their unavailable periods."))
    if any(p["level"] == "error" for p in problems):
        return {"feasible": False, "slots": [], "unplaced": [], "problems": problems, "summary": {"units": len(units)}}

    busy_t, busy_c = set(), set()
    fixed = []
    if fixed_set_id:
        keep = {c["id"] for c in cls}
        for r in rows("SELECT * FROM timetable_slots WHERE set_id=?", (fixed_set_id,)):
            if r["class_id"] in keep:
                continue
            busy_c.add((r["class_id"], r["weekday"], r["period_id"]))
            if r["teacher_id"]:
                busy_t.add((r["teacher_id"], r["weekday"], r["period_id"]))
    # hardest first: teachers with the highest utilisation, then classes with the fullest week
    util = {tid: demand[tid] / max(1, sum(1 for (d, p) in cells if (tid, d, p) not in unavail)) for tid in demand}
    units.sort(key=lambda u: (-(util.get(u["teacher_id"], 0)), -u["n"], u["class_name"], u["subject_name"], u["k"]))
    day_subject = defaultdict(int)
    day_teacher = defaultdict(int)
    cap_day = max_per_day_subject or 1
    placed = [None] * len(units)
    best = {"depth": -1, "placed": []}
    nodes = 0

    def candidates(u):
        out = []
        for (d, p) in cells:
            if (u["class_id"], d, p) in busy_c:
                continue
            if u["teacher_id"] and ((u["teacher_id"], d, p) in busy_t or (u["teacher_id"], d, p) in unavail):
                continue
            ds = day_subject[(u["class_id"], u["subject_id"], d)]
            if ds >= max(cap_day, -(-u["n"] // len(days))):
                continue
            # prefer: spread across days, balanced teacher day load, earlier periods for core load
            score = (ds, day_teacher[(u["teacher_id"], d)] if u["teacher_id"] else 0, sum(1 for (c_, d_, p_) in busy_c if c_ == u["class_id"] and d_ == d), d, p)
            out.append((score, d, p))
        out.sort()
        return out

    def dfs(i):
        nonlocal nodes
        if i == len(units):
            return True
        nodes += 1
        if nodes > NODE_BUDGET:
            return False
        if i > best["depth"]:
            best["depth"], best["placed"] = i, list(placed[:i])
        u = units[i]
        for _, d, p in candidates(u)[:6]:
            placed[i] = (d, p)
            busy_c.add((u["class_id"], d, p))
            if u["teacher_id"]:
                busy_t.add((u["teacher_id"], d, p))
                day_teacher[(u["teacher_id"], d)] += 1
            day_subject[(u["class_id"], u["subject_id"], d)] += 1
            if dfs(i + 1):
                return True
            busy_c.discard((u["class_id"], d, p))
            if u["teacher_id"]:
                busy_t.discard((u["teacher_id"], d, p))
                day_teacher[(u["teacher_id"], d)] -= 1
            day_subject[(u["class_id"], u["subject_id"], d)] -= 1
            if nodes > NODE_BUDGET:
                break
        placed[i] = None
        return False

    ok = dfs(0)
    if ok:
        final = list(placed)
        unplaced_idx = []
    else:
        final = best["placed"] + [None] * (len(units) - len(best["placed"]))
        unplaced_idx = [i for i, v in enumerate(final) if v is None]
    slots, unplaced = [], []
    for u, v in zip(units, final):
        if v is None:
            unplaced.append({"class_id": u["class_id"], "class_name": u["class_name"], "subject_id": u["subject_id"], "subject_name": u["subject_name"], "teacher_name": teachers.get(u["teacher_id"])})
        else:
            slots.append({"class_id": u["class_id"], "class_name": u["class_name"], "weekday": v[0], "period_id": v[1], "subject_id": u["subject_id"], "subject_name": u["subject_name"], "teacher_id": u["teacher_id"], "teacher_name": teachers.get(u["teacher_id"])})
    if not ok:
        miss = defaultdict(int)
        for x in unplaced:
            miss[(x["class_name"], x["subject_name"])] += 1
        problems.append(_issue("error", "no_solution", f"The rules could not all be met within the search limit: {len(unplaced)} lesson(s) could not be placed without a clash.", fix="Reduce lessons per week for the busiest teachers, assign another teacher to a subject, or remove some unavailability. Unplaced: " + "; ".join(f"{a} {b} x{n}" for (a, b), n in list(miss.items())[:6]) + "."))
    return {"feasible": ok, "slots": slots, "unplaced": unplaced, "problems": problems,
            "summary": {"lessons_requested": len(units), "lessons_placed": len(slots), "classes": len(cls), "search_nodes": nodes}}


# ------------------------------------------------------------------ exam timetable
def exam_duration(start: str, end: str) -> int:
    return _mins(end) - _mins(start)


def validate_exam_schedule(schedule_id: int) -> dict:
    sch = row("SELECT * FROM exam_schedules WHERE id=?", (schedule_id,))
    papers = rows(
        "SELECT p.*, c.name class_name, s.name subject_name, r.name venue, u.full_name invigilator FROM exam_papers p JOIN classes c ON c.id=p.class_id JOIN subjects s ON s.id=p.subject_id "
        "LEFT JOIN rooms r ON r.id=p.room_id LEFT JOIN teachers t ON t.id=p.invigilator_id LEFT JOIN users u ON u.id=t.user_id WHERE p.schedule_id=? ORDER BY p.exam_date, p.start_time", (schedule_id,))
    issues: list[dict] = []
    if not papers:
        return {"status": "red", "issues": [_issue("error", "empty", "This exam timetable has no papers yet.")], "counts": {"error": 1, "warning": 0}, "stats": {"papers": 0}}
    term = row("SELECT start_date, end_date FROM academic_terms WHERE id=?", (sch["term_id"],)) if sch and sch["term_id"] else None
    others = rows(
        "SELECT p.*, c.name class_name, e.name sched FROM exam_papers p JOIN exam_schedules e ON e.id=p.schedule_id JOIN classes c ON c.id=p.class_id WHERE e.status<>'archived' AND p.schedule_id<>?", (schedule_id,))
    pool = [dict(p, sched=sch["name"] if sch else "") for p in papers] + others

    def overlap(a, b):
        return a["exam_date"] == b["exam_date"] and a["start_time"] < b["end_time"] and b["start_time"] < a["end_time"]

    for p in papers:
        label = f"{p['class_name']} {p['subject_name']} on {p['exam_date']} {p['start_time']}-{p['end_time']}"
        if p["end_time"] <= p["start_time"]:
            issues.append(_issue("error", "bad_time", f"{label}: the end time is not after the start time.", paper_id=p["id"]))
        elif p["duration_min"] != exam_duration(p["start_time"], p["end_time"]) or p["duration_min"] < 15 or p["duration_min"] > 360:
            issues.append(_issue("error", "bad_duration", f"{label}: duration of {p['duration_min']} minutes does not suit the start and end times (allowed 15 to 360 minutes).", paper_id=p["id"]))
        if term and not (term["start_date"] <= p["exam_date"] <= term["end_date"]):
            issues.append(_issue("warning", "outside_term", f"{label} falls outside the term dates ({term['start_date']} to {term['end_date']}).", paper_id=p["id"]))
        if datetime.strptime(p["exam_date"], "%Y-%m-%d").weekday() >= 5:
            issues.append(_issue("warning", "weekend", f"{label} is on a weekend.", paper_id=p["id"]))
        if not p["room_id"]:
            issues.append(_issue("warning", "no_venue", f"{label} has no venue.", paper_id=p["id"]))
        if not p["invigilator_id"]:
            issues.append(_issue("warning", "no_invigilator", f"{label} has no invigilator.", paper_id=p["id"]))
        for q in pool:
            if q["id"] == p["id"] or (q["schedule_id"] == p["schedule_id"] and q["id"] < p["id"]) or not overlap(p, q):
                continue
            where = f" (in {q['sched']})" if q["schedule_id"] != schedule_id else ""
            other = f"{q['class_name']} {q.get('subject_name') or ''}".strip()
            if q["class_id"] == p["class_id"]:
                issues.append(_issue("error", "class_clash", f"{p['class_name']} has two papers at the same time on {p['exam_date']}: {p['subject_name']} and another paper{where}.", paper_id=p["id"]))
            if p["invigilator_id"] and q["invigilator_id"] == p["invigilator_id"]:
                issues.append(_issue("error", "invigilator_clash", f"{p['invigilator']} invigilates {p['class_name']} and {q['class_name']} at the same time on {p['exam_date']}{where}.", paper_id=p["id"]))
            if p["room_id"] and q["room_id"] == p["room_id"]:
                issues.append(_issue("error", "venue_clash", f"Venue {p['venue']} is double-booked on {p['exam_date']} for {p['class_name']} and {q['class_name']}{where}.", paper_id=p["id"]))
    return {"status": _verdict(issues), "issues": issues,
            "counts": {"error": sum(i["level"] == "error" for i in issues), "warning": sum(i["level"] == "warning" for i in issues)},
            "stats": {"papers": len(papers)}}


def suggest_exam_slots(schedule_id: int, class_id: int, duration_min: int, invigilator_id=None, room_id=None, exclude_paper=None, limit=5):
    """Next free date/time windows where the class (and optional invigilator and venue) are not already sitting a paper."""
    sch = row("SELECT * FROM exam_schedules WHERE id=?", (schedule_id,))
    term = row("SELECT start_date, end_date FROM academic_terms WHERE id=?", (sch["term_id"],)) if sch and sch["term_id"] else None
    start = date.fromisoformat(term["start_date"]) if term else date.today()
    end = date.fromisoformat(term["end_date"]) if term else start + timedelta(days=60)
    busy = rows("SELECT p.* FROM exam_papers p JOIN exam_schedules e ON e.id=p.schedule_id WHERE e.status<>'archived'")
    out, d = [], start
    starts = ["08:00", "10:30", "13:00"]
    while d <= end and len(out) < limit:
        if d.weekday() < 5:
            for st in starts:
                en_m = _mins(st) + duration_min
                en = f"{en_m // 60:02d}:{en_m % 60:02d}"
                if en_m > 17 * 60:
                    continue
                clash = False
                for q in busy:
                    if q["id"] == exclude_paper or q["exam_date"] != d.isoformat() or not (st < q["end_time"] and q["start_time"] < en):
                        continue
                    if q["class_id"] == class_id or (invigilator_id and q["invigilator_id"] == invigilator_id) or (room_id and q["room_id"] == room_id):
                        clash = True
                        break
                if not clash:
                    out.append({"exam_date": d.isoformat(), "start_time": st, "end_time": en})
                    if len(out) >= limit:
                        break
        d += timedelta(days=1)
    return out
