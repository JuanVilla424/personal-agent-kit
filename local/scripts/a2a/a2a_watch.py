#!/usr/bin/env python3
"""local/scripts/a2a/a2a_watch.py — wakes an idle Claude Code session when an A2A message is
queued for it.

A hook cannot wake a session that waits for the human: hooks only run when something happens
inside it. Claude Code's `Monitor` tool can — every stdout line of the command it watches is a
notification that re-invokes the model. So the session arms `a2a.py watch <session_id>` with
`Monitor` (local/hooks/a2a_inbox.py tells it how at SessionStart) and this prints ONE fixed line
per kind="a2a" event addressed to claude:<session_id> on the bus.

It only notifies: the message, with its envelope and the delivery ack, still arrives through the
hook (a2a_inbox.py drains at the next prompt AND after every tool). The line carries nothing
from the bus — no text, no sender, no cid — so nothing reaches the model outside the envelope.

Each round it also refreshes temp/a2a-watch-<session_id>.json: that heartbeat is how the peer
bridge (peer_bridge.py `sessions`) tells a live interactive session from a one-shot run. It
never writes the bus, the inbox cursor or the registry.

Usage: a2a_watch.py <session_id> [--interval 1.0]   (or: a2a.py watch <session_id>)
"""

from __future__ import annotations

import argparse
import json
import os
import re
import sys
import time
from pathlib import Path

THIS = Path(__file__).resolve()
REPO_ROOT = THIS.parents[3]
BUS = THIS.parent / "logs" / "a2a_bus.jsonl"
CURSORS_DIR = REPO_ROOT / "temp"

CID_RE = re.compile(r"^[a-zA-Z0-9-]{4,32}$")  # the rule a2a.py applies to every cid
SID_RE = re.compile(r"^[A-Za-z0-9-]{8,64}$")
NOTICE = (
    "An A2A message is queued for this session. Run any read-only tool: the hook delivers it "
    "with its envelope; acknowledge it in one visible line."
)


def drained_ts(sid: str, cursors_dir: Path) -> str:
    """The last timestamp the session's drain delivered: older events are not announced."""
    try:
        state = json.loads((cursors_dir / f"a2a-workspace-{sid}.json").read_text("utf-8"))
        return str(state.get("drained_ts") or "")
    except (OSError, ValueError, AttributeError):
        return ""


def heartbeat(sid: str, cursors_dir: Path) -> None:
    try:
        cursors_dir.mkdir(parents=True, exist_ok=True)
        (cursors_dir / f"a2a-watch-{sid}.json").write_text(
            json.dumps({"sid": sid, "pid": os.getpid(), "ts": time.time()}), encoding="utf-8"
        )
    except OSError:
        pass  # a heartbeat that cannot be written only hides the session from the peers


def notices(lines: list[str], sid: str, seen: set[str], after: str = "") -> list[str]:
    """One FIXED notice per new A2A event addressed to this session, deduplicated by cid and
    newer than `after`. An event whose cid breaks CID_RE is not announced: the drain skips it
    as well."""
    out = []
    for line in lines:
        try:
            event = json.loads(line)
        except ValueError:
            continue
        if not isinstance(event, dict) or event.get("kind") != "a2a":
            continue
        if event.get("to") != f"claude:{sid}" or str(event.get("ts", "")) <= after:
            continue
        cid = str(event.get("cid") or "")
        if not CID_RE.match(cid) or cid in seen:
            continue
        seen.add(cid)
        out.append(NOTICE)
    return out


def watch(
    sid: str,
    interval: float,
    bus: Path | None = None,
    cursors_dir: Path | None = None,
    rounds: int | None = None,
) -> None:
    """Reads the bus once from the start (a message queued before the watch was armed and not
    drained yet is announced too), then only the appended bytes. A replaced bus (new inode) or
    a smaller one restarts from the beginning; `seen` keeps the cids already announced."""
    bus = bus or BUS
    cursors_dir = cursors_dir or CURSORS_DIR
    after = drained_ts(sid, cursors_dir)
    offset, ino = 0, None
    seen: set[str] = set()
    done = 0
    while rounds is None or done < rounds:
        done += 1
        heartbeat(sid, cursors_dir)
        try:
            st = bus.stat()
        except OSError:
            st = None
        if st is not None:
            if st.st_ino != ino or st.st_size < offset:
                offset, ino = 0, st.st_ino
            if st.st_size > offset:
                with open(bus, "rb") as fh:
                    fh.seek(offset)
                    data = fh.read()
                complete = data[: data.rfind(b"\n") + 1]  # a half-written line waits
                offset += len(complete)
                lines = complete.decode("utf-8", errors="replace").splitlines()
                for notice in notices(lines, sid, seen, after):
                    print(notice, flush=True)
        if rounds is None or done < rounds:
            time.sleep(interval)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Wake an idle Claude session on A2A messages")
    parser.add_argument("session_id")
    parser.add_argument("--interval", type=float, default=1.0)
    args = parser.parse_args(argv)
    sid = args.session_id.strip()
    if not SID_RE.match(sid):
        print("a valid session id is required ([A-Za-z0-9-], 8-64)", file=sys.stderr)
        return 2
    try:
        watch(sid, args.interval)
    except KeyboardInterrupt:
        pass
    return 0


if __name__ == "__main__":  # pragma: no cover
    sys.exit(main())
