from conftest import make_teacher


def test_timetable_conflicts_and_calendar(admin, school, app):
    a = admin
    cls = a.get("/api/meta").j["classes"]
    subs = a.get("/api/meta").j["subjects"]
    c1, c2 = cls[0]["id"], cls[1]["id"]
    s1 = subs[0]["id"]
    p1 = a.post("/api/timetable/periods", {"label": "Period 1", "start_time": "08:00", "end_time": "08:45"})
    assert p1.status_code == 201, p1.j
    assert a.post("/api/timetable/periods", {"label": "Clash", "start_time": "08:30", "end_time": "09:00"}).status_code == 409
    brk = a.post("/api/timetable/periods", {"label": "Break", "start_time": "10:00", "end_time": "10:20", "is_break": True}).j["id"]
    pid = p1.j["id"]
    t = make_teacher(app, a, "tt_teacher", "Tee Teacher")
    tid = [x for x in a.get("/api/teachers").j["teachers"] if x["full_name"] == "Tee Teacher"][0]["id"]
    ok = a.put("/api/timetable/slot", {"class_id": c1, "weekday": 1, "period_id": pid, "subject_id": s1, "teacher_id": tid})
    assert ok.status_code == 200, ok.j
    busy = a.put("/api/timetable/slot", {"class_id": c2, "weekday": 1, "period_id": pid, "subject_id": s1, "teacher_id": tid})
    assert busy.status_code == 409 and busy.j["error"]["code"] == "teacher_busy"
    assert a.put("/api/timetable/slot", {"class_id": c1, "weekday": 2, "period_id": brk, "subject_id": s1}).status_code == 422
    # replacing the same cell is allowed
    assert a.put("/api/timetable/slot", {"class_id": c1, "weekday": 1, "period_id": pid, "subject_id": s1, "teacher_id": tid, "room": "R2"}).status_code == 200
    g = a.get("/api/timetable", teacher_id=tid).j
    assert len(g["slots"]) == 1 and g["slots"][0]["room"] == "R2"
    e = a.post("/api/calendar", {"title": "Mid-term break", "kind": "holiday", "start_date": "2026-10-20", "end_date": "2026-10-24"})
    assert e.status_code == 201
    assert a.post("/api/calendar", {"title": "Bad", "start_date": "2026-10-20", "end_date": "2026-10-10"}).status_code == 422
    assert len(a.get("/api/calendar", **{"from": "2026-10-01", "to": "2026-10-31"}).j["events"]) == 1
