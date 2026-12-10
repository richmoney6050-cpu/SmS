"""Durable storage in PostgreSQL: data pushed from one server is restored automatically onto a brand-new empty disk.
Needs a PostgreSQL server: set TEST_PG_URL (skipped otherwise)."""
import os

import pytest
from conftest import ADMIN_PW, Api, create_exam, school_day

from smsapp import create_app, pgstore
from smsapp.pgwire import Conn

PG = os.environ.get("TEST_PG_URL")
pytestmark = pytest.mark.skipif(not PG, reason="TEST_PG_URL not set")


@pytest.fixture()
def pg(monkeypatch):
    monkeypatch.setenv("DATABASE_URL", PG)
    with Conn(PG) as c:
        c.query("DROP TABLE IF EXISTS sms_snapshot_chunks; DROP TABLE IF EXISTS sms_snapshots")
    yield PG


def _snap(api):
    return {"students": api.get("/api/students").j["total"], "classes": sorted(c["name"] for c in api.get("/api/classes").j["classes"])}


def test_full_cycle_survives_wiped_disk(app, admin, school, pg, tmp_path, monkeypatch):
    t, cid = school["tA"], school["class"]["A"]
    recs = [{"student_id": s, "status": "present"} for s in school["students"]]
    assert t.post("/api/attendance/sheet", {"class_id": cid, "date": school_day().isoformat(), "records": recs}).status_code == 200
    create_exam(admin, school)
    before = _snap(admin)
    r = pgstore.push(app)
    assert r["schools"] == 1 and r["size"] > 1000
    # --- "redeploy onto an empty disk": brand-new data folder, same PostgreSQL
    monkeypatch.setenv("SMS_DATA_DIR", str(tmp_path / "newdisk"))
    app2 = create_app({"TESTING": True})
    a = Api(app2)
    assert a.login("sysadmin", ADMIN_PW).status_code == 200
    assert _snap(a) == before
    n = a.get("/api/attendance/analysis", class_id=cid, period="custom", **{"from": school_day().isoformat(), "to": school_day().isoformat()}).j
    assert n  # attendance analysis answers from the restored data


def test_local_data_wins_and_empty_server_never_overwrites(app, admin, school, pg, tmp_path, monkeypatch):
    pgstore.push(app)
    before = pgstore.latest_info()["id"]
    # a server with local data does not restore over itself
    assert pgstore.restore_if_needed(app) is None
    # an empty server (no schools) pushes nothing, so good snapshots are never replaced by emptiness
    monkeypatch.setenv("SMS_DATA_DIR", str(tmp_path / "empty"))
    monkeypatch.setenv("DATABASE_URL", "")  # empty app startup must not restore for this check
    empty = create_app({"TESTING": True})
    monkeypatch.setenv("DATABASE_URL", PG)
    assert pgstore.push(empty) == {"skipped": "no schools yet"}
    assert pgstore.latest_info()["id"] == before


def test_corrupt_snapshot_is_refused_and_app_still_starts(app, admin, school, pg, tmp_path, monkeypatch):
    pgstore.push(app)
    with Conn(PG) as c:
        c.query("UPDATE sms_snapshot_chunks SET data = overlay(data placing '\\x00ff00ff'::bytea from 100 for 4)")
    with pytest.raises(Exception):
        pgstore.fetch_latest()
    monkeypatch.setenv("SMS_DATA_DIR", str(tmp_path / "d2"))
    app2 = create_app({"TESTING": True})  # must not crash
    assert Api(app2).get("/api/auth/me").j["needs_setup"] is True


def test_keeps_only_recent_snapshots(app, admin, school, pg):
    for _ in range(4):
        pgstore.push(app, keep=2)
    with Conn(PG) as c:
        assert int(c.query("SELECT count(*) FROM sms_snapshots WHERE complete")[0][0]) == 2


def test_health_reports_postgres(app, admin, school, pg):
    h = admin.get("/api/system/health").j["postgres"]
    assert h["enabled"] and h["reachable"]
    assert admin.post("/api/system/postgres-sync").status_code == 200
    assert admin.get("/api/system/health").j["postgres"]["latest_snapshot"]["schools"] == 1


def test_scram_and_wrong_password(pg):
    from smsapp.pgwire import PgError
    bad = PG.replace(PG.split(":")[2].split("@")[0], "nope")
    with pytest.raises(PgError):
        Conn(bad)
