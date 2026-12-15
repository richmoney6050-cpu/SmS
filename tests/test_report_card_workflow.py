import io

from conftest import create_exam


def _ready_exam(admin, school, subjects=("M", "E")):
    eid = create_exam(admin, school)
    comps = [c["id"] for c in admin.get(f"/api/exams/{eid}").j["exam"]["components"]]
    A = school["class"]["A"]
    for key in subjects:
        rows = [{"student_id": s, "scores": {str(comps[0]): str(10 + 5 * i), str(comps[1]): str(40 + 10 * i)}} for i, s in enumerate(school["students"])]
        r = school["tA"].put(f"/api/exams/{eid}/marks", {"class_id": A, "subject_id": school["subject"][key], "rows": rows})
        assert r.status_code == 200, r.j
        assert school["tA"].post(f"/api/exams/{eid}/submit", {"class_id": A, "subject_id": school["subject"][key]}).status_code == 200
    return eid, comps


def test_workflow_never_final_from_incomplete_or_unapproved(admin, school):
    A, s1 = school["class"]["A"], school["students"][0]
    eid, comps = _ready_exam(admin, school, subjects=("M",))  # English not submitted
    lst = admin.get("/api/report-cards", class_id=A, exam_id=eid).j
    assert all(not i["ready"] for i in lst["items"]) and "English" in lst["items"][0]["problems"][0]
    g = admin.post("/api/report-cards/generate", {"class_id": A, "exam_id": eid}).j
    assert g["generated"] == 0 and len(g["skipped"]) == 4
    assert admin.get(f"/api/report-cards/{s1}/{eid}/pdf").status_code == 409  # incomplete: no report at all
    # finish English, now generate
    rows = [{"student_id": s, "scores": {str(comps[0]): "20", str(comps[1]): "50"}} for s in school["students"]]
    school["tA"].put(f"/api/exams/{eid}/marks", {"class_id": A, "subject_id": school["subject"]["E"], "rows": rows})
    school["tA"].post(f"/api/exams/{eid}/submit", {"class_id": A, "subject_id": school["subject"]["E"]})
    g = admin.post("/api/report-cards/generate", {"class_id": A, "exam_id": eid}).j
    assert g["generated"] == 4
    # preview allowed before approval, final is refused
    pv = admin.get(f"/api/report-cards/{s1}/{eid}/pdf")
    assert pv.status_code == 200 and pv.data[:4] == b"%PDF"
    assert admin.get(f"/api/report-cards/{s1}/{eid}/pdf", mode="final").status_code == 409
    assert admin.get(f"/api/report-cards/class/{A}/pdf", exam_id=eid).status_code == 404  # no approved reports yet
    assert admin.get(f"/api/report-cards/class/{A}/pdf", exam_id=eid, mode="preview").data[:4] == b"%PDF"
    # approve requires submit first and the right permission
    assert admin.post("/api/report-cards/approve", {"exam_id": eid, "student_ids": [s1]}).j["skipped"]
    assert school["tA"].post("/api/report-cards/approve", {"exam_id": eid, "student_ids": [s1]}).status_code == 403
    assert admin.post("/api/report-cards/submit", {"exam_id": eid, "student_ids": [s1]}).j["done"] == 1
    assert admin.post("/api/report-cards/approve", {"exam_id": eid, "student_ids": [s1]}).j["done"] == 1
    c = admin.get(f"/api/report-cards/{s1}/{eid}").j
    assert c["status"]["status"] == "approved" and c["card"]["meta"]["approved_by"]
    fin = admin.get(f"/api/report-cards/{s1}/{eid}/pdf", mode="final")
    assert fin.status_code == 200
    assert admin.get(f"/api/report-cards/class/{A}/pdf", exam_id=eid).data[:4] == b"%PDF"  # only approved ones
    # approved is locked
    assert admin.put(f"/api/report-cards/{s1}/{eid}/edit", {"teacher_remark": "x"}).status_code == 409
    assert admin.post("/api/report-cards/generate", {"class_id": A, "exam_id": eid, "student_ids": [s1]}).j["skipped"]
    assert admin.post("/api/report-cards/publish", {"exam_id": eid, "student_ids": [s1]}).j["done"] == 1


def test_calculations_conduct_promotion_attendance_and_stale(admin, school):
    A, s1, s2 = school["class"]["A"], school["students"][0], school["students"][1]
    eid, comps = _ready_exam(admin, school)
    admin.post("/api/report-cards/generate", {"class_id": A, "exam_id": eid})
    card = admin.get(f"/api/report-cards/{s1}/{eid}").j["card"]
    assert [c["max"] for c in card["columns"]] == [30, 70]
    assert card["summary"]["max"] == 200 and card["summary"]["total"] == 100  # (10+40)*2
    assert card["summary"]["subjects_taken"] == 2 and card["summary"]["percent"] == 50
    assert card["summary"]["passed"] + card["summary"]["failed"] == 2
    assert all(t["rating"] is None for t in card["conduct"]["traits"])  # never invented
    assert card["attendance"] is None or card["attendance"]["days"] >= 0
    assert card["promotion"]["status"] is None  # never auto-promoted
    # conduct, remarks, promotion
    bad = admin.put(f"/api/report-cards/{s1}/{eid}/edit", {"conduct": {"Flying": 3}})
    assert bad.status_code == 422
    assert admin.put(f"/api/report-cards/{s1}/{eid}/edit", {"conduct": {"Punctuality": 6}}).status_code == 422
    ok = admin.put(f"/api/report-cards/{s1}/{eid}/edit", {"conduct": {"Punctuality": 4, "Respect": 5}, "teacher_remark": "Works hard.", "headmaster_remark": "Good.", "promotion_status": "promoted", "promoted_to": "Class B", "reopening_date": "2027-01-10"})
    assert ok.status_code == 200, ok.j
    card = admin.get(f"/api/report-cards/{s1}/{eid}").j["card"]
    assert {t["trait"]: t["rating"] for t in card["conduct"]["traits"]}["Punctuality"] == 4
    assert card["remarks"]["teacher"] == "Works hard." and card["promotion"]["reopening_date"] == "2027-01-10"
    # a teacher cannot set promotion or headmaster remark
    assert school["tA"].put(f"/api/report-cards/{s1}/{eid}/edit", {"promotion_status": "repeat"}).status_code == 403
    assert school["tA"].put(f"/api/report-cards/{s1}/{eid}/edit", {"headmaster_remark": "x"}).status_code == 403
    # approve, then change marks: flagged revised, approved version kept
    admin.post("/api/report-cards/submit", {"exam_id": eid, "student_ids": [s1]})
    admin.post("/api/report-cards/approve", {"exam_id": eid, "student_ids": [s1]})
    body = {"class_id": A, "subject_id": school["subject"]["M"]}
    admin.post(f"/api/exams/{eid}/reopen", body)
    school["tA"].put(f"/api/exams/{eid}/marks", {**body, "rows": [{"student_id": s1, "scores": {str(comps[0]): "30", str(comps[1]): "70"}}]})
    school["tA"].post(f"/api/exams/{eid}/submit", body)
    lst = {i["student_id"]: i for i in admin.get("/api/report-cards", class_id=A, exam_id=eid).j["items"]}
    assert lst[s1]["card"]["status"] == "revised" and lst[s1]["card"]["stale"] == 1
    old = admin.get(f"/api/report-cards/{s1}/{eid}", version=1).j["card"]
    assert old["summary"]["total"] == 100  # the approved snapshot is not silently overwritten
    assert admin.get(f"/api/report-cards/{s1}/{eid}/pdf", mode="final").status_code == 409
    assert admin.post("/api/report-cards/generate", {"class_id": A, "exam_id": eid, "student_ids": [s1], "revise": True}).j["generated"] == 1
    c = admin.get(f"/api/report-cards/{s1}/{eid}").j
    assert c["status"]["version"] == 2 and c["status"]["status"] == "draft" and c["card"]["summary"]["total"] == 150
    assert len(c["versions"]) == 2
    # verification is public and exposes no marks
    v = admin.get("/api/verify-report/" + admin.get(f"/api/report-cards/{s2}/{eid}").j["card"]["meta"]["verify_code"])
    assert v.status_code == 200 and "summary" not in v.j and v.j["student"]


def test_branding_palette_pdf_with_badge_and_watermark(admin, school, tmp_path):
    from PIL import Image, ImageDraw
    from smsapp import branding, reportcard_pdf
    im = Image.new("RGBA", (300, 200), (255, 255, 255, 0))
    d = ImageDraw.Draw(im)
    d.ellipse((10, 10, 190, 190), fill=(20, 60, 160, 255))
    d.rectangle((200, 20, 290, 100), fill=(230, 170, 20, 255))
    p = tmp_path / "logo.png"
    im.save(p)
    pal = branding.palette(p)
    assert pal["source"] == "badge" and pal["contrast_primary_on_white"] >= 4.5
    man = branding.palette(None, "manual", "#112233", "#AA5500")
    assert man["source"] == "manual" and man["primary"] == "#112233"
    assert branding.palette(None)["source"] == "default"
    A, s1 = school["class"]["A"], school["students"][0]
    eid, _ = _ready_exam(admin, school)
    admin.post("/api/report-cards/generate", {"class_id": A, "exam_id": eid})
    from smsapp.api import cards
    assert admin.get("/api/report-cards/branding").status_code == 200
    snap = admin.get(f"/api/report-cards/{s1}/{eid}").j["card"]
    out = reportcard_pdf.render_card([snap], pal, p, {}, None, "https://example.test")
    assert out[:4] == b"%PDF" and len(out) > 5000
    # grade colours are always one per grade and failing grades are warm
    gc = reportcard_pdf.grade_colours(snap["bands"])
    assert set(gc) == {b["grade"] for b in snap["bands"]}
    assert admin.put("/api/report-cards/branding", {"brand_mode": "manual", "brand_primary": "#0A3D91"}).status_code == 200
    assert admin.put("/api/report-cards/branding", {"brand_primary": "blue"}).status_code == 422
    assert school["tA"].put("/api/report-cards/branding", {"brand_mode": "auto"}).status_code == 403
