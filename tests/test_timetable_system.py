from conftest import make_teacher


def _periods(a, n=4):
    ids = []
    for i in range(n):
        h = 8 + i
        ids.append(a.post("/api/timetable/periods", {"label": f"P{i+1}", "start_time": f"{h:02d}:00", "end_time": f"{h:02d}:45"}).j["id"])
    return ids


def test_sets_validation_publish_permissions(admin, school, app):
    a = admin
    A, B, M, E = school["class"]["A"], school["class"]["B"], school["subject"]["M"], school["subject"]["E"]
    ta, tb = school["ta_id"], school["tb_id"]
    p = _periods(a)
    brk = a.post("/api/timetable/periods", {"label": "Lunch", "start_time": "12:00", "end_time": "12:30", "kind": "lunch"}).j["id"]
    s = a.post("/api/timetable/sets", {"name": "Draft 1", "term_id": school["term"]}).j["id"]
    assert a.get(f"/api/timetable/sets/{s}/validate").j["status"] == "red"  # empty
    assert a.post(f"/api/timetable/sets/{s}/publish").status_code == 409
    assert a.put("/api/timetable/slot", {"set_id": s, "class_id": A, "weekday": 1, "period_id": brk, "subject_id": M}).status_code == 422
    assert a.put("/api/timetable/slot", {"set_id": s, "class_id": A, "weekday": 1, "period_id": p[0], "subject_id": M, "teacher_id": ta}).status_code == 200
    busy = a.put("/api/timetable/slot", {"set_id": s, "class_id": B, "weekday": 1, "period_id": p[0], "subject_id": M, "teacher_id": ta})
    assert busy.status_code == 409 and busy.j["error"]["code"] == "teacher_busy" and busy.j["error"]["suggestions"]
    # unavailability blocks
    assert a.put("/api/timetable/availability", {"teacher_id": tb, "unavailable": [{"weekday": 2, "period_id": p[0]}]}).status_code == 200
    un = a.put("/api/timetable/slot", {"set_id": s, "class_id": B, "weekday": 2, "period_id": p[0], "subject_id": E, "teacher_id": tb})
    assert un.status_code == 409 and un.j["error"]["code"] == "teacher_unavailable"
    assert a.put("/api/timetable/slot", {"set_id": s, "class_id": B, "weekday": 2, "period_id": p[1], "subject_id": E, "teacher_id": tb}).status_code == 200
    v = a.get(f"/api/timetable/sets/{s}/validate").j
    assert v["status"] in ("green", "orange")  # warnings only (class_empty/not_assigned)
    # a teacher cannot publish or edit
    t = school["tA"]
    assert t.post(f"/api/timetable/sets/{s}/publish").status_code == 403
    assert t.put("/api/timetable/slot", {"set_id": s, "class_id": A, "weekday": 3, "period_id": p[0], "subject_id": M}).status_code == 403
    assert t.get(f"/api/timetable/sets/{s}/validate").status_code == 403
    assert t.get("/api/timetable", set_id=s, class_id=A).status_code == 403  # draft hidden
    pub = a.post(f"/api/timetable/sets/{s}/publish")
    assert pub.status_code == 200 and pub.j["set"]["version"] == 1
    assert t.get("/api/timetable", class_id=A).j["slots"]  # published visible
    # live edit flags pending changes, republish bumps version
    a.put("/api/timetable/slot", {"set_id": s, "class_id": A, "weekday": 3, "period_id": p[0], "subject_id": M, "teacher_id": ta})
    import time; time.sleep(1.1)
    a.put("/api/timetable/slot", {"set_id": s, "class_id": A, "weekday": 4, "period_id": p[0], "subject_id": M, "teacher_id": ta})
    assert a.get("/api/timetable/sets").j["sets"][0]["pending_changes"] is True
    assert a.post(f"/api/timetable/sets/{s}/publish").j["set"]["version"] == 2
    # duplicate to another term/draft, publish the copy archives the old one
    c = a.post("/api/timetable/sets", {"name": "Copy", "term_id": school["term"], "copy_from": s}).j
    assert c["copied"] == 4
    assert a.post(f"/api/timetable/sets/{c['id']}/publish").status_code == 200
    sets = {x["id"]: x for x in a.get("/api/timetable/sets").j["sets"]}
    assert sets[s]["status"] == "archived" and sets[c["id"]]["status"] == "published"
    assert a.delete(f"/api/timetable/sets/{c['id']}").status_code == 409
    assert len(a.get(f"/api/timetable/sets/{s}/history").j["history"]) >= 3
    # notices: staff see all, a teacher sees only their own
    assert a.get("/api/timetable/notices").j["notices"]
    assert all(n["teacher_id"] == ta for n in school["tA"].get("/api/timetable/notices").j["notices"])
    # exports
    r = a.get(f"/api/timetable/sets/{c['id']}/export", class_id=A, format="pdf")
    assert r.status_code == 200 and r.data[:4] == b"%PDF"
    assert a.get(f"/api/timetable/sets/{c['id']}/export", teacher_id=ta, format="csv").status_code == 200
    an = a.get("/api/timetable/analytics").j
    assert an["lessons"] == 4 and an["teachers_total"] >= 2


def test_generator_is_constraint_following_and_explains_infeasible(admin, school):
    a = admin
    A, B, M, E = school["class"]["A"], school["class"]["B"], school["subject"]["M"], school["subject"]["E"]
    p = _periods(a, 3)  # 5 days x 3 = 15 cells
    # no lessons-per-week set: nothing to schedule, explained
    r = a.post("/api/timetable/generate", {}).j
    assert r["feasible"] is False and r["problems"]
    for cid in (A, B):
        a.put("/api/timetable/rules", {"class_id": cid, "rules": [{"subject_id": M, "lessons_per_week": 5}, {"subject_id": E, "lessons_per_week": 4}]})
    a.post("/api/assignments", {"teacher_id": school["ta_id"], "class_id": B, "subject_id": M})
    a.post("/api/assignments", {"teacher_id": school["ta_id"], "class_id": A, "subject_id": E})
    g = a.post("/api/timetable/generate", {}).j
    assert g["feasible"] and len(g["slots"]) == 18
    seen = set()
    for s in g["slots"]:
        assert (s["class_id"], s["weekday"], s["period_id"]) not in seen
        seen.add((s["class_id"], s["weekday"], s["period_id"]))
    tcells = [(s["teacher_id"], s["weekday"], s["period_id"]) for s in g["slots"] if s["teacher_id"]]
    assert len(tcells) == len(set(tcells))  # no teacher in two places
    # save into a draft and validate
    d = a.post("/api/timetable/sets", {"name": "Gen", "term_id": school["term"]}).j["id"]
    ap = a.post(f"/api/timetable/sets/{d}/apply", {"slots": g["slots"]})
    assert ap.status_code == 200 and ap.j["saved"] == 18 and ap.j["validation"]["status"] != "red"
    # infeasible: one teacher with 5+5+... lessons but unavailable almost everywhere
    cells = [{"weekday": w, "period_id": pid} for w in range(1, 6) for pid in p][:13]
    a.put("/api/timetable/availability", {"teacher_id": school["ta_id"], "unavailable": cells})
    bad = a.post("/api/timetable/generate", {}).j
    assert bad["feasible"] is False
    assert any(x["code"] == "teacher_overfull" for x in bad["problems"]) and bad["problems"][0]["fix"]
    assert school["tA"].post("/api/timetable/generate", {}).status_code == 403


def test_exam_timetable_conflicts_publish_and_filters(admin, school):
    a = admin
    A, B, M, E = school["class"]["A"], school["class"]["B"], school["subject"]["M"], school["subject"]["E"]
    ta = school["ta_id"]
    room = a.post("/api/rooms", {"name": "Hall 1", "kind": "hall", "capacity": 100}).j["id"]
    assert a.post("/api/rooms", {"name": "hall 1"}).status_code == 409
    assert a.post("/api/exam-schedules", {"name": "X", "exam_type": "bogus"}).status_code == 422
    s = a.post("/api/exam-schedules", {"name": "End of term", "exam_type": "end_of_term", "term_id": school["term"]}).j["id"]
    from datetime import date, timedelta
    d = date.today() + timedelta(days=(7 - date.today().weekday()) % 7 + 7)  # a future Monday
    day = d.isoformat()
    ok = a.post(f"/api/exam-schedules/{s}/papers", {"class_id": A, "subject_id": M, "exam_date": day, "start_time": "09:00", "duration_min": 120, "room_id": room, "invigilator_id": ta})
    assert ok.status_code == 201, ok.j
    for bad in ({"class_id": A, "subject_id": E, "exam_date": day, "start_time": "10:00", "duration_min": 60},
                {"class_id": B, "subject_id": M, "exam_date": day, "start_time": "10:00", "duration_min": 60, "invigilator_id": ta},
                {"class_id": B, "subject_id": E, "exam_date": day, "start_time": "10:00", "duration_min": 60, "room_id": room}):
        r = a.post(f"/api/exam-schedules/{s}/papers", bad)
        assert r.status_code == 409 and r.j["error"]["code"] == "exam_clash" and r.j["error"]["suggestions"], bad
    assert a.post(f"/api/exam-schedules/{s}/papers", {"class_id": B, "subject_id": E, "exam_date": day, "start_time": "09:00", "end_time": "08:00"}).status_code == 422
    assert a.post(f"/api/exam-schedules/{s}/papers", {"class_id": B, "subject_id": E, "exam_date": day, "start_time": "09:00", "duration_min": 5}).status_code == 422
    assert a.post(f"/api/exam-schedules/{s}/papers", {"class_id": B, "subject_id": E, "exam_date": day, "start_time": "13:00", "duration_min": 90}).status_code == 201
    v = a.get(f"/api/exam-schedules/{s}").j["validation"]
    assert v["status"] == "orange" and any(i["code"] == "no_venue" for i in v["issues"])
    # forced clash is detected by validation and blocks publishing
    a.post(f"/api/exam-schedules/{s}/papers", {"class_id": B, "subject_id": M, "exam_date": day, "start_time": "10:00", "duration_min": 60, "invigilator_id": ta, "allow_conflicts": True})
    assert a.get(f"/api/exam-schedules/{s}").j["validation"]["status"] == "red"
    assert a.post(f"/api/exam-schedules/{s}/publish").status_code == 409
    pid = [p for p in a.get(f"/api/exam-schedules/{s}").j["papers"] if p["class_name"] == "Class B" and p["subject_name"] == "Maths"][0]["id"]
    assert a.delete(f"/api/exam-papers/{pid}").status_code == 200
    assert school["tA"].post(f"/api/exam-schedules/{s}/publish").status_code == 403
    assert school["tA"].get(f"/api/exam-schedules/{s}").status_code == 403  # draft hidden
    assert a.post(f"/api/exam-schedules/{s}/publish").status_code == 200
    t = school["tA"]
    g = t.get(f"/api/exam-schedules/{s}", invigilator_id=ta).j
    assert len(g["papers"]) == 1 and "validation" not in g
    assert len(a.get(f"/api/exam-schedules/{s}", class_id=B).j["papers"]) == 1
    assert len(a.get(f"/api/exam-schedules/{s}", **{"from": day, "to": day}).j["papers"]) == 2
    assert a.get(f"/api/exam-schedules/{s}/export", format="pdf").data[:4] == b"%PDF"
    assert a.post(f"/api/exam-schedules/{s}/unpublish").status_code == 200
    assert a.get("/api/timetable/analytics").j["exams"]["papers"] == 2
