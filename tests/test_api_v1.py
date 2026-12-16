import pytest

import api_v1
import server
import store


@pytest.fixture()
def isolated_data(tmp_path, monkeypatch):
    monkeypatch.setattr(store, "DATA_DIR", tmp_path)
    monkeypatch.setattr(store, "LOG_PATH", tmp_path / "log.json")
    monkeypatch.setattr(store, "CONFIG_PATH", tmp_path / "config.json")
    monkeypatch.setattr(store, "STATE_PATH", tmp_path / "state.json")
    monkeypatch.delenv("REPSY_API_TOKEN", raising=False)
    return tmp_path


@pytest.fixture()
def client(isolated_data):
    return server.create_app().test_client()


LOCAL = {"Host": "127.0.0.1:8842"}
BASE = "http://127.0.0.1:8842"  # sets SERVER_PORT=8842 like the real server socket


def _defaults(kw):
    kw.setdefault("headers", LOCAL)
    kw.setdefault("base_url", BASE)
    kw.setdefault("environ_base", {"REMOTE_ADDR": "127.0.0.1"})
    return kw


def get(client, path, **kw):
    return client.get(path, **_defaults(kw))


def post(client, path, body=None, **kw):
    return client.post(path, json=body, **_defaults(kw))


def test_status_reports_version_data_dir_and_empty_counts(client, isolated_data):
    response = get(client, "/api/v1/status")
    payload = response.get_json()
    assert response.status_code == 200
    assert payload["app"] == "repsy"
    assert payload["version"] == api_v1.app_version()
    assert payload["data_dir"] == str(isolated_data)
    today = payload["today"]
    assert today["sets"] == 0
    assert today["activities"]["minutes"] == 0
    assert today["activities"]["puffs"] == 0
    assert today["protein"]["grams"] == 0
    assert today["morning_stack"]["done"] is False


def test_log_then_today_lists_entries_and_counts(client):
    r = post(
        client,
        "/api/v1/log",
        {"type": "set", "exercise": "pushups", "label": "Pushups", "emoji": "💪"},
    )
    assert r.status_code == 201
    assert r.get_json()["entry"]["exercise"] == "pushups"

    r = post(
        client, "/api/v1/log", {"type": "activity", "activity": "sauna", "minutes": 25}
    )
    assert r.status_code == 201
    entry = r.get_json()["entry"]
    assert entry["activity"] == "sauna"
    assert entry["minutes"] == 25

    r = post(client, "/api/v1/log", {"type": "protein", "grams": 32})
    assert r.status_code == 201
    assert r.get_json()["entry"]["grams"] == 32

    payload = get(client, "/api/v1/today").get_json()
    assert payload["sets"] == 1
    assert payload["activities"]["minutes"] == 25
    assert payload["protein"] == {"grams": 32, "entries": 1}
    assert {e["type"] for e in payload["entries"]} == {"set", "activity", "protein"}
    assert get(client, "/api/v1/status").get_json()["today"]["sets"] == 1


def test_puffs_merge_returns_the_updated_entry(client):
    cfg = store.load_config()
    cfg["activities"] = [
        *store.ACTIVITY_TYPES,
        {"key": "breaths", "label": "Breaths", "kind": "puffs", "default": 1},
    ]
    store.save_config(cfg) if hasattr(store, "save_config") else store._atomic_write(
        store.CONFIG_PATH, cfg
    )
    store.add_activity("sauna", minutes=10)  # an unrelated entry must not be returned
    first = post(
        client, "/api/v1/log", {"type": "activity", "activity": "breaths", "puffs": 2}
    )
    assert first.status_code == 201, first.get_json()
    assert first.get_json()["entry"]["puffs"] == 2
    second = post(
        client, "/api/v1/log", {"type": "activity", "activity": "breaths", "puffs": 3}
    )
    entry = second.get_json()["entry"]
    assert entry["activity"] == "breaths"
    assert entry["puffs"] == 5
    today = get(client, "/api/v1/today").get_json()
    assert today["activities"]["puffs"] == 5
    assert today["activities"]["by_type"]["breaths"]["entries"] == 1


def test_log_rejects_invalid_input_with_400(client):
    bad = [
        {"type": "activity", "activity": "sauna", "minutes": 0},
        {"type": "activity", "activity": "nope", "minutes": 5},
        {"type": "activity"},
        {"type": "protein", "grams": -4},
        {"type": "protein"},
        {"type": "set"},
        {"type": "set", "exercise": 7},
        {"type": "teleport"},
        {},
    ]
    for body in bad:
        response = post(client, "/api/v1/log", body)
        assert response.status_code == 400, body
        assert response.get_json()["error"]
    assert get(client, "/api/v1/today").get_json()["entries"] == []


def test_log_requires_json_object(client):
    response = client.post(
        "/api/v1/log",
        data="type=set",
        headers={**LOCAL, "Content-Type": "application/x-www-form-urlencoded"},
        base_url=BASE,
        environ_base={"REMOTE_ADDR": "127.0.0.1"},
    )
    assert response.status_code == 400
    assert post(client, "/api/v1/log", [1, 2]).status_code == 400


def test_unknown_route_is_json_404(client):
    response = get(client, "/api/v1/nope")
    assert response.status_code == 404
    assert response.get_json()["error"]


def test_rejects_foreign_host_header(client):
    for host in [
        "evil.example.com",
        "evil.example.com:8842",
        "127.0.0.1:9999",
        "localhost:1",
        "127.0.0.1.evil.com:8842",
        "",
    ]:
        response = get(client, "/api/v1/status", headers={"Host": host})
        assert response.status_code == 403, host
    assert (
        get(client, "/api/v1/status", headers={"Host": "localhost:8842"}).status_code
        == 200
    )


def test_rejects_non_loopback_remote_addr(client):
    response = get(
        client, "/api/v1/status", environ_base={"REMOTE_ADDR": "192.168.1.20"}
    )
    assert response.status_code == 403
    response = post(
        client,
        "/api/v1/log",
        {"type": "set", "exercise": "x"},
        environ_base={
            "REMOTE_ADDR": "10.0.0.5",
        },
    )
    assert response.status_code == 403
    assert get(client, "/api/v1/today").get_json()["sets"] == 0
    ok = get(
        client,
        "/api/v1/status",
        environ_base={
            "REMOTE_ADDR": "::1",
        },
    )
    assert ok.status_code == 200


def test_bearer_token_required_when_env_set(client, monkeypatch):
    monkeypatch.setenv("REPSY_API_TOKEN", "s3cret")
    assert get(client, "/api/v1/status").status_code == 401
    assert (
        get(
            client, "/api/v1/status", headers={**LOCAL, "Authorization": "Bearer wrong"}
        ).status_code
        == 401
    )
    assert (
        get(
            client, "/api/v1/status", headers={**LOCAL, "Authorization": "Basic s3cret"}
        ).status_code
        == 401
    )
    assert (
        get(
            client, "/api/v1/status", headers={**LOCAL, "Authorization": "Bearer "}
        ).status_code
        == 401
    )
    unauth = get(client, "/api/v1/status")
    assert unauth.headers["WWW-Authenticate"] == "Bearer"
    assert (
        post(client, "/api/v1/log", {"type": "set", "exercise": "x"}).status_code == 401
    )
    good = {**LOCAL, "Authorization": "Bearer s3cret"}
    assert get(client, "/api/v1/status", headers=good).status_code == 200
    assert (
        post(
            client, "/api/v1/log", {"type": "set", "exercise": "x"}, headers=good
        ).status_code
        == 201
    )


def test_token_does_not_bypass_host_or_loopback_checks(client, monkeypatch):
    monkeypatch.setenv("REPSY_API_TOKEN", "s3cret")
    headers = {"Host": "evil.example.com", "Authorization": "Bearer s3cret"}
    assert get(client, "/api/v1/status", headers=headers).status_code == 403
    far = {
        "REMOTE_ADDR": "8.8.8.8",
    }
    assert (
        get(
            client,
            "/api/v1/status",
            headers={**LOCAL, "Authorization": "Bearer s3cret"},
            environ_base=far,
        ).status_code
        == 403
    )


def test_existing_dashboard_routes_are_not_guarded(client):
    # The UI keeps working for any Host; only /api/v1/* is restricted.
    response = client.get("/data", headers={"Host": "anything.local"})
    assert response.status_code == 200
