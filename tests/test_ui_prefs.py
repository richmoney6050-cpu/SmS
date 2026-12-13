from smsapp import prefs


def test_mode_saved_and_returned(admin, school):
    assert admin.get("/api/auth/me").j["user"]["ui_prefs"] is None
    r = admin.put("/api/auth/preferences", {"mode": "dark"})
    assert r.status_code == 200 and r.j["ui_prefs"] == {"mode": "dark"}
    assert admin.get("/api/auth/me").j["user"]["ui_prefs"] == {"mode": "dark"}


def test_only_light_dark_system_are_accepted(admin):
    for bad in ({"mode": "purple"}, {"mode": 3}):
        assert admin.put("/api/auth/preferences", bad).status_code == 422
    # old colour-theme fields are ignored, not stored
    r = admin.put("/api/auth/preferences", {"mode": "light", "theme": "rainbow", "rainbow": True})
    assert r.j["ui_prefs"] == {"mode": "light"}


def test_old_saved_preferences_still_load():
    assert prefs.load('{"theme":"sunset","mode":"dark","rainbow":true,"custom":null}') == {"mode": "dark"}
    assert prefs.load('{"theme":"sunset"}') is None and prefs.load("not json") is None


def test_preferences_are_per_user_and_need_login(app, admin, school):
    from conftest import new_client
    client = new_client(app)
    client.get("/api/auth/me")
    assert client.put("/api/auth/preferences", {"mode": "dark"}).status_code in (401, 403)
    admin.put("/api/auth/preferences", {"mode": "dark"})
    assert school["tA"].get("/api/auth/me").j["user"]["ui_prefs"] is None
