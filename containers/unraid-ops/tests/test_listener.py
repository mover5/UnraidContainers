import importlib.util
import threading
import time
from pathlib import Path

import pytest

PROFILE = Path(__file__).resolve().parents[1] / "agent-profile"
spec = importlib.util.spec_from_file_location("listener", PROFILE / "listener.py")
listener_mod = importlib.util.module_from_spec(spec)
spec.loader.exec_module(listener_mod)


@pytest.fixture
def lst(monkeypatch):
    monkeypatch.setattr(listener_mod, "PROFILE", PROFILE)
    cfg = listener_mod.Config({"LISTENER_SECRET": "s", "DOWN_GRACE_SECONDS": "0", "DEDUPE_SECONDS": "1800"})
    runs, done = [], threading.Event()

    def runner(prompt, session_id):
        runs.append(prompt)
        done.set()
        return {"result": "ok", "num_turns": 3}

    obj = listener_mod.Listener(cfg, runner=runner)
    obj.ingested = []
    obj.ingest = lambda event, session_id=None, summary=None, **d: obj.ingested.append((event, summary))
    return obj, runs, done


def kuma(status, mid=7, name="Deluge WebUI"):
    return {"heartbeat": {"status": status, "msg": "timeout", "time": "t"},
            "monitor": {"id": mid, "name": name, "url": "http://deluge:8112", "type": "keyword"}}


def wait(cond, timeout=3):
    end = time.time() + timeout
    while time.time() < end and not cond():
        time.sleep(0.02)
    return cond()


def test_down_runs_incident_with_details(lst):
    obj, runs, done = lst
    obj.handle_kuma(kuma(0))
    assert done.wait(3)
    assert "Deluge WebUI" in runs[0] and "http://deluge:8112" in runs[0]
    assert wait(lambda: any(e == "run_finished" for e, _ in obj.ingested))


def test_recovered_within_grace_is_skipped(lst):
    obj, runs, _ = lst
    obj.cfg.down_grace = 0.3
    obj.handle_kuma(kuma(0))
    obj.handle_kuma(kuma(1))
    assert wait(lambda: ("incident_skipped", "Deluge WebUI: recovered") in obj.ingested)
    assert runs == []


def test_dedupe_and_test_payload(lst):
    obj, runs, done = lst
    obj.handle_kuma(kuma(0))
    assert done.wait(3)
    obj.handle_kuma(kuma(0))
    assert wait(lambda: ("incident_skipped", "Deluge WebUI: deduped") in obj.ingested)
    assert len(runs) == 1
    assert obj.handle_kuma({"msg": "Uptime Kuma Testing"}) == "test received"


def test_next_sweep():
    import datetime as dt
    obj = listener_mod.Listener(listener_mod.Config({"SWEEP_TIME": "07:00"}), runner=lambda p, s: {})
    assert obj.next_sweep(dt.datetime(2026, 1, 1, 6, 0)) == dt.datetime(2026, 1, 1, 7, 0)
    assert obj.next_sweep(dt.datetime(2026, 1, 1, 8, 0)) == dt.datetime(2026, 1, 2, 7, 0)
