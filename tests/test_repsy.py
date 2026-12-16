from datetime import date

import pytest

import server
import store
import transfer


@pytest.fixture()
def isolated_data(tmp_path, monkeypatch):
    monkeypatch.setattr(store, "DATA_DIR", tmp_path)
    monkeypatch.setattr(store, "LOG_PATH", tmp_path / "log.json")
    monkeypatch.setattr(store, "CONFIG_PATH", tmp_path / "config.json")
    monkeypatch.setattr(store, "STATE_PATH", tmp_path / "state.json")
    return tmp_path


def test_storage_keeps_goal_categories_separate(isolated_data):
    store.add_set("squats", "Squats", "🦵")
    store.add_activity("sauna", minutes=25)
    store.add_protein(grams="32")
    store.add_morning_stack(meditation=True, morning_pages=False)

    log = store.load_log()
    assert store.count_on(log, date.today()) == 1
    assert store.totals_on(log, date.today())["sauna_minutes"] == 25
    assert store.protein_total_on(log, date.today())["grams"] == 32
    assert store.morning_stack_today(log)["meditation"] is True


def test_web_api_logs_and_rejects_bad_activity(isolated_data):
    client = server.create_app().test_client()

    response = client.post("/log", json={"exercise": "pushups", "label": "Pushups", "emoji": "💪"})
    payload = response.get_json()
    assert response.status_code == 200
    assert payload["count"] == 1
    assert {item["key"] for item in payload["activity_types"]} == {"sauna", "shaky_chair"}

    response = client.post("/activity", json={"activity": "sauna", "minutes": 0})
    assert response.status_code == 400
    assert "between 1 and 300" in response.get_json()["error"]


def test_web_api_supports_month_calendar(isolated_data):
    client = server.create_app().test_client()
    response = client.get("/data?month=2026-02")
    payload = response.get_json()
    assert response.status_code == 200
    assert payload["calendar"]["month"] == "2026-02"
    assert len(payload["calendar"]["days"]) >= 28


def test_profile_export_and_import(isolated_data, tmp_path):
    store.add_set("pushups", "Pushups", "💪")
    export_path = tmp_path / "profile.json"
    transfer.export_profile(export_path)

    store.add_set("squats", "Squats", "🦵")
    transfer.import_profile(export_path)

    assert len(store.load_log()["sets"]) == 1
    assert store.load_log()["sets"][0]["label"] == "Pushups"


_WORKER = """
import sys
import store
for i in range(int(sys.argv[2])):
    store.add_set("w" + sys.argv[1], "W", "")
"""


def test_concurrent_processes_do_not_lose_entries(isolated_data):
    import os
    import subprocess
    import sys
    from pathlib import Path

    root = str(Path(__file__).resolve().parent.parent)
    env = {**os.environ, "REPSY_HOME": str(isolated_data), "PYTHONPATH": root}
    procs = [
        subprocess.Popen([sys.executable, "-c", _WORKER, str(n), "25"], env=env, cwd=root)
        for n in range(4)
    ]
    for proc in procs:
        assert proc.wait(timeout=120) == 0
    assert len(store.load_log()["sets"]) == 100


def test_concurrent_threads_do_not_lose_entries(isolated_data):
    import threading

    def work(n):
        for _ in range(20):
            store.add_protein(grams="5", note=f"t{n}")

    threads = [threading.Thread(target=work, args=(n,)) for n in range(5)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert len(store.load_log()["protein"]) == 100


def test_every_mutator_holds_the_lock_during_load(isolated_data, monkeypatch):
    depth_at_load = {}
    current = []
    real = store._read

    def spy(path, default):
        if path == store.LOG_PATH and current:
            depth_at_load.setdefault(current[0], []).append(getattr(store._lock_state, "depth", 0))
        return real(path, default)

    monkeypatch.setattr(store, "_read", spy)
    entry = store.add_dose("tirzepatide", amount=1)
    calls = {
        "add_set": lambda: store.add_set("a", "A", ""),
        "add_activity": lambda: store.add_activity("sauna", minutes=5),
        "add_dose": lambda: store.add_dose("tirzepatide", amount=1),
        "add_protein": lambda: store.add_protein(grams="5"),
        "add_morning_stack": lambda: store.add_morning_stack(meditation=True),
        "undo_last_today": store.undo_last_today,
        "undo_last_activity_today": store.undo_last_activity_today,
        "undo_last_dose": lambda: store.undo_last_dose(entry["id"]),
        "undo_last_protein": store.undo_last_protein,
        "undo_morning_stack": store.undo_morning_stack,
    }
    for name, call in calls.items():
        current[:] = [name]
        call()
    assert set(depth_at_load) == set(calls)
    for name, depths in depth_at_load.items():
        assert depths and all(d > 0 for d in depths), name


def test_corrupt_log_is_quarantined_not_overwritten(isolated_data):
    store.LOG_PATH.write_text('{"sets": [ {"exercise": "x"', encoding="utf-8")

    assert store.load_log() == {"sets": []}
    quarantined = list(isolated_data.glob("log.json.corrupt-*"))
    assert len(quarantined) == 1
    assert quarantined[0].read_text(encoding="utf-8").startswith('{"sets"')

    store.add_set("pushups", "Pushups", "💪")
    assert quarantined[0].exists()
    assert len(store.load_log()["sets"]) == 1


def test_corrupt_config_is_quarantined(isolated_data):
    store.CONFIG_PATH.write_text("not json", encoding="utf-8")
    cfg = store.load_config()
    assert cfg["activities"]
    assert len(list(isolated_data.glob("config.json.corrupt-*"))) == 1


def test_atomic_write_fsyncs_file_and_directory(isolated_data, monkeypatch):
    import os

    synced = []
    real_fsync = os.fsync
    monkeypatch.setattr(os, "fsync", lambda fd: (synced.append(fd), real_fsync(fd))[1])
    store._atomic_write(store.LOG_PATH, {"sets": []})
    # temp file + directory before replace, directory again after
    assert len(synced) >= 2
