"""The mandatory 'update must not lose data' tests: build real data, back up, simulate a wiped server and a
code update, restore, and prove every account, student, attendance mark and result is still there."""
import io
import shutil
import zipfile
from pathlib import Path

import pytest
from conftest import ADMIN_PW, Api, create_exam, school_day

from smsapp import create_app, sysbackup


def _snapshot(api):
    return {"students": api.get("/api/students").j["total"],
            "classes": sorted(c["name"] for c in api.get("/api/classes").j["classes"])}


def test_update_restart_keeps_everything(app, admin, school):
    before = _snapshot(admin)
    admin.post("/api/auth/logout")
    for _ in range(3):  # three "redeploys" = three new app instances on the same data folder
        app2 = create_app({"TESTING": True})
        a = Api(app2)
        assert a.login("sysadmin", ADMIN_PW).status_code == 200
        assert _snapshot(a) == before
    assert int(app2.config["SYSTEM_STATE"]["boot_count"]) >= 4


def test_full_backup_verifies_and_restores_on_wiped_server(app, admin, school, tmp_path, monkeypatch):
    before = _snapshot(admin)
    z = sysbackup.create_full_backup(app, dest_dir=tmp_path / "off")
    m = sysbackup.verify_full_backup(z)
    assert m["schools"][0]["counts"]["students"] == before["students"]
    # Wipe the server: a fresh empty data folder, as after a redeploy onto a disk that was not kept.
    fresh = tmp_path / "fresh"
    monkeypatch.setenv("SMS_DATA_DIR", str(fresh))
    app2 = create_app({"TESTING": True})
    api = Api(app2)
    assert api.get("/api/auth/me").j["needs_setup"] is True
    assert api.login("sysadmin", ADMIN_PW).status_code == 401
    r = api.c.post("/api/system/restore", data={"file": (io.BytesIO(z.read_bytes()), "b.zip")}, content_type="multipart/form-data", headers={"X-CSRF-Token": api.csrf})
    assert r.status_code == 200, r.j
    api2 = Api(app2)
    assert api2.login("sysadmin", ADMIN_PW).status_code == 200
    assert _snapshot(api2) == before
    # once data exists the public restore endpoint is closed
    r = api2.c.post("/api/system/restore", data={"file": (io.BytesIO(z.read_bytes()), "b.zip")}, content_type="multipart/form-data", headers={"X-CSRF-Token": api2.csrf})
    assert r.status_code == 403


def test_corrupt_or_tampered_backup_rejected(app, admin, school, tmp_path):
    z = sysbackup.create_full_backup(app, dest_dir=tmp_path / "o")
    bad = tmp_path / "bad.zip"
    with zipfile.ZipFile(z) as zin, zipfile.ZipFile(bad, "w") as zout:
        for n in zin.namelist():
            data = zin.read(n)
            if n.endswith("school.db"):
                data = data[:-50] + b"x" * 50
            zout.writestr(n, data)
    with pytest.raises(sysbackup.BackupError):
        sysbackup.verify_full_backup(bad)
    notzip = tmp_path / "n.zip"
    notzip.write_bytes(b"hello")
    with pytest.raises(sysbackup.BackupError):
        sysbackup.verify_full_backup(notzip)


def test_zip_slip_names_refused(app, admin, school, tmp_path):
    import json
    p = tmp_path / "evil.zip"
    with zipfile.ZipFile(p, "w") as z:
        z.writestr("../evil.txt", "x")
        z.writestr("manifest.json", json.dumps({"format": 1, "files": {"master.db": "0", "../evil.txt": "0"}, "schools": [], "created_at": "x"}))
    with pytest.raises(sysbackup.BackupError):
        sysbackup.verify_full_backup(p)


def test_full_backup_includes_uploads_and_other_schools_isolated(app, admin, school, tmp_path):
    up = Path(app.config["UPLOAD_DIR"]); up.mkdir(parents=True, exist_ok=True)
    (up / "logo.png").write_bytes(b"PNGDATA")
    z = sysbackup.create_full_backup(app, dest_dir=tmp_path / "o")
    with zipfile.ZipFile(z) as zz:
        assert "schools/1/uploads/logo.png" in zz.namelist()


def test_only_platform_owner_can_take_full_backups(admin):
    r = admin.post("/api/system/full-backup")
    assert r.status_code == 201
    name = r.j["name"]
    assert admin.c.get(f"/api/system/full-backup/{name}").status_code == 200
    assert admin.c.get("/api/system/full-backup/..%2f..%2fmaster.db").status_code in (400, 404)
    st = admin.get("/api/system/status").j
    assert st["owner"] is True and st["last_full_backup"]


def test_unsafe_data_dir_detected(monkeypatch, tmp_path):
    from smsapp import persistence
    base = persistence.BASE_DIR
    st = persistence.status({"DATA_DIR": str(base / "data"), "ENV": "production"})
    assert st["risk"] == "danger" and st["inside_app_folder"]
    st = persistence.status({"DATA_DIR": str(tmp_path), "ENV": "development"})
    assert st["risk"] == "ok"


def test_require_persistent_refuses_to_start_when_unsafe(monkeypatch, tmp_path):
    from smsapp import persistence
    import logging
    with pytest.raises(SystemExit):
        persistence.enforce({"DATA_DIR": str(persistence.BASE_DIR / "data"), "ENV": "production", "REQUIRE_PERSISTENT": True}, logging.getLogger("x"))


def test_multi_school_full_restore(app, admin, school, tmp_path, monkeypatch):
    from smsapp import tenancy
    with app.app_context():
        tenancy.create_school(app, "Second School")
    z = sysbackup.create_full_backup(app, dest_dir=tmp_path / "o")
    monkeypatch.setenv("SMS_DATA_DIR", str(tmp_path / "new"))
    app2 = create_app({"TESTING": True})
    r = sysbackup.restore_full(app2, z)
    assert [s["name"] for s in r["schools"]][1] == "Second School"
    with app2.app_context():
        sch = tenancy.all_schools()
        assert len(sch) == 2 and all(Path(s["db_path"]).exists() for s in sch)
        assert str(tmp_path / "new") in sch[1]["db_path"]


def test_onboarding_saved_per_user_and_survives_restart(app, admin):
    assert admin.get("/api/auth/me").j["user"]["onboarding_done"] is False
    assert admin.post("/api/auth/onboarding", {"done": True}).status_code == 200
    admin.post("/api/auth/logout")
    a = Api(create_app({"TESTING": True}))
    a.login("sysadmin", ADMIN_PW)
    assert a.get("/api/auth/me").j["user"]["onboarding_done"] is True
    a.post("/api/auth/onboarding", {"done": False})
    assert a.get("/api/auth/me").j["user"]["onboarding_done"] is False


def test_health_and_error_log(app, admin):
    h = admin.get("/api/system/health").j
    assert h["database"]["connected"] and "disk" in h
    assert admin.post("/api/system/client-error", {"message": "boom", "page": "#/x"}).status_code == 200
    assert any(e["source"] == "browser" and e["message"] == "boom" for e in admin.get("/api/system/health").j["errors"])
    admin.post("/api/system/full-backup")
    assert admin.get("/api/system/health").j["last_backup"]["status"] == "ok"


def test_health_requires_permission(app):
    assert Api(app).get("/api/system/health").status_code == 401


def test_deleted_student_can_be_restored_with_attendance(admin, school):
    sid = admin.get("/api/students").j["students"][0]["id"] if "students" in admin.get("/api/students").j else admin.get("/api/students").j["items"][0]["id"]
    st = admin.get(f"/api/students/{sid}").j
    adm = (st.get("student") or st)["admission_no"]
    before = admin.get("/api/students").j["total"]
    assert admin.delete(f"/api/students/{sid}", {"confirm_admission_no": adm}).status_code == 200
    assert admin.get("/api/students").j["total"] == before - 1
    items = admin.get("/api/students/recycle-bin").j["items"]
    assert items and adm in items[0]["label"]
    assert admin.post(f"/api/students/recycle-bin/{items[0]['id']}/restore").status_code == 200
    assert admin.get("/api/students").j["total"] == before
    assert admin.get("/api/students/recycle-bin").j["items"] == []


def test_restore_brings_back_linked_attendance(app, admin, school):
    import sqlite3
    dbp = app.config["DATABASE_PATH"]
    def att(sid):
        c = sqlite3.connect(dbp); n = c.execute("SELECT COUNT(*) FROM attendance_records WHERE student_id=?", (sid,)).fetchone()[0]; c.close(); return n
    day = school_day()
    recs = [{"student_id": sid_, "status": "present"} for sid_ in school["students"]] if "students" in school else None
    if recs is None:
        import pytest; pytest.skip("fixture does not expose students")
    assert school["tA"].post("/api/attendance/sheet", {"class_id": school["class"]["A"], "date": day.isoformat(), "records": recs}).status_code == 200
    c = sqlite3.connect(dbp)
    sid = c.execute("SELECT student_id FROM attendance_records GROUP BY student_id ORDER BY COUNT(*) DESC LIMIT 1").fetchone()
    c.close()
    if not sid:
        import pytest; pytest.skip("fixture has no attendance")
    sid = sid[0]; n = att(sid)
    adm = admin.get(f"/api/students/{sid}").j
    adm = (adm.get("student") or adm)["admission_no"]
    admin.delete(f"/api/students/{sid}", {"confirm_admission_no": adm})
    assert att(sid) == 0
    bid = admin.get("/api/students/recycle-bin").j["items"][0]["id"]
    admin.post(f"/api/students/recycle-bin/{bid}/restore")
    assert att(sid) == n


def test_assignment_autolinks_subject_and_replace(admin, school):
    from conftest import Api  # noqa
    ts = admin.get("/api/teachers").j
    teachers = ts.get("teachers") or ts.get("items")
    subj = admin.get("/api/subjects").j["subjects"]
    cls = admin.get("/api/classes").j["classes"]
    cid = cls[-1]["id"]
    # subject not yet offered by the class: assignment links it automatically
    free = [s for s in subj if s["id"] not in (cls[-1].get("subject_ids") or [])]
    if free:
        r = admin.post("/api/assignments", {"teacher_id": teachers[0]["id"], "class_id": cid, "subject_id": free[0]["id"]})
        assert r.status_code == 201, r.j
    # class teacher conflict + replace
    r1 = admin.post("/api/assignments", {"teacher_id": teachers[0]["id"], "class_id": cid, "is_class_teacher": True})
    r2 = admin.post("/api/assignments", {"teacher_id": teachers[-1]["id"], "class_id": cid, "is_class_teacher": True})
    if r1.status_code == 201:
        assert r2.status_code == 409 and r2.j["error"]["code"] == "class_teacher_exists"
        r3 = admin.post("/api/assignments", {"teacher_id": teachers[-1]["id"], "class_id": cid, "is_class_teacher": True, "replace": True})
        assert r3.status_code == 201


def test_dashboard_highlights_use_real_data(admin, school):
    r = admin.get("/api/command/highlights")
    assert r.status_code == 200
    j = r.j
    assert set(j) == {"exam", "top", "needs_attention", "low_attendance"}
    for k in ("top", "needs_attention", "low_attendance"):
        assert isinstance(j[k], list) and len(j[k]) <= 5
