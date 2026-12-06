"""local/scripts/a2a/a2a_watch.py — wakes an idle Claude session, never carries the message."""

import json
import os
import sys
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parents[4]
sys.path.insert(0, str(REPO / "local" / "scripts" / "a2a"))

import a2a  # noqa: E402
import a2a_watch as watch  # noqa: E402

SID = "2ba2c3d2-84a8-443e-838d-1a454768dae7"


def _event(sid: str, cid: str, ts: str, text: str = "secret text") -> str:
    return json.dumps(
        {"ts": ts, "kind": "a2a", "to": f"claude:{sid}", "from": "x", "cid": cid, "text": text}
    )


@pytest.fixture()
def box(tmp_path):
    return {"bus": tmp_path / "a2a_bus.jsonl", "cursors": tmp_path}


def test_notices_are_fixed_text_one_per_new_cid_for_this_session_only():
    seen: set[str] = set()
    lines = [
        _event(SID, "a2a-00000001", "2026-12-06T10:00:00.000+00:00"),
        _event(SID, "a2a-00000001", "2026-12-06T10:00:00.000+00:00"),  # duplicate cid
        _event("other-session-1", "a2a-00000002", "2026-12-06T10:00:01.000+00:00"),
        _event(SID, "bad cid!", "2026-12-06T10:00:02.000+00:00"),
        "not json",
        json.dumps(["a", "list"]),
        json.dumps({"kind": "human", "to": f"claude:{SID}", "cid": "a2a-00000003"}),
    ]
    out = watch.notices(lines, SID, seen)
    assert out == [watch.NOTICE]
    assert "secret text" not in watch.NOTICE and "a2a-00000001" not in watch.NOTICE


def test_notices_skip_what_the_session_already_drained():
    lines = [
        _event(SID, "a2a-00000001", "2026-12-06T10:00:00.000+00:00"),
        _event(SID, "a2a-00000002", "2026-12-06T10:05:00.000+00:00"),
    ]
    out = watch.notices(lines, SID, set(), after="2026-12-06T10:00:00.000+00:00")
    assert len(out) == 1


def test_watch_announces_pending_and_appended_messages_and_beats(box, capsys):
    box["cursors"].joinpath(f"a2a-workspace-{SID}.json").write_text(
        json.dumps({"sid": SID, "drained_ts": "2026-12-06T09:00:00.000+00:00"})
    )
    box["bus"].write_text(
        _event(SID, "a2a-00000000", "2026-12-06T08:00:00.000+00:00")  # already drained
        + "\n"
        + _event(SID, "a2a-00000001", "2026-12-06T10:00:00.000+00:00")  # pending
        + "\n"
    )
    watch.watch(SID, 0, bus=box["bus"], cursors_dir=box["cursors"], rounds=1)
    assert capsys.readouterr().out.count(watch.NOTICE) == 1
    beat = json.loads(box["cursors"].joinpath(f"a2a-watch-{SID}.json").read_text())
    assert beat["sid"] == SID and beat["pid"] == os.getpid()


def test_watch_restarts_when_the_bus_is_replaced_and_waits_for_half_lines(box, capsys):
    bus = box["bus"]
    bus.write_text(_event(SID, "a2a-00000001", "2026-12-06T10:00:00.000+00:00") + "\n")
    state = {"rounds": 0}
    real_sleep = watch.time.sleep

    def fake_sleep(_s):
        state["rounds"] += 1
        if state["rounds"] == 1:
            # compaction: the bus is replaced (new inode), then a half-written line
            fresh = bus.with_name("compacted.jsonl")
            fresh.write_text(
                _event(SID, "a2a-00000002", "2026-12-06T10:01:00.000+00:00") + "\n" + '{"ts": "2026'
            )
            os.replace(fresh, bus)

    watch.time.sleep = fake_sleep
    try:
        watch.watch(SID, 0, bus=bus, cursors_dir=box["cursors"], rounds=2)
    finally:
        watch.time.sleep = real_sleep
    assert capsys.readouterr().out.count(watch.NOTICE) == 2


def test_watch_survives_a_missing_bus(box, capsys):
    watch.watch(SID, 0, bus=box["bus"], cursors_dir=box["cursors"], rounds=2)
    assert capsys.readouterr().out == ""


def test_heartbeat_that_cannot_be_written_is_not_fatal(box):
    blocker = box["cursors"] / "a-file"
    blocker.write_text("x")
    watch.heartbeat(SID, blocker / "sub")  # a file in the way: OSError, swallowed
    assert not (blocker / "sub").exists()


def test_main_validates_the_session_id(capsys, monkeypatch):
    assert watch.main(["bad id!"]) == 2
    assert "session id" in capsys.readouterr().err
    calls = []
    monkeypatch.setattr(watch, "watch", lambda sid, interval: calls.append((sid, interval)))
    assert watch.main([SID, "--interval", "2"]) == 0
    assert calls == [(SID, 2.0)]

    def interrupted(_sid, _interval):
        raise KeyboardInterrupt

    monkeypatch.setattr(watch, "watch", interrupted)
    assert watch.main([SID]) == 0


def test_cli_watch_is_wired(monkeypatch):
    calls = []
    monkeypatch.setattr(watch, "main", lambda argv: calls.append(argv) or 0)
    assert a2a.main(["watch", SID, "--interval", "3"]) == 0
    assert calls == [[SID, "--interval", "3.0"]]
