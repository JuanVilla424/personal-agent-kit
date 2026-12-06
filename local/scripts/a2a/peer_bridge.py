#!/usr/bin/env python3
"""local/scripts/a2a/peer_bridge.py — A2A between machines, with this box as the mailbox.

The other machine (a peer) is the only side that opens a connection: SSH, with a key that
authorized_keys pins to ONE command, `a2a.py bridge-serve --peer <name>`, plus `restrict`
(no shell, no forwarding, no PTY). The peer's name comes from that line, never from the
request, so a key can only speak as the peer it was issued to.

Operations: the word the peer sends as its ssh command, with the request JSON on stdin.
  sessions  the Claude sessions here: id, last activity and whether a watcher is armed
            (a2a.py watch), which tells a live interactive session from a one-shot run
  deliver   {"session", "text", "from"?, "trust"?, "cid"?} → queued on the bus for that
            session, behind the same auto-guard as `send claude`; the session is REQUIRED:
            the bridge never falls back to "the newest session"
  pull      {"after"?} → what this box left for the peer (the outbox), oldest first
  ack       {"cids"} → those messages were delivered over there (recorded in the registry)

The way back: `a2a.py send peer "<message>" --peer <name> [--session <sid over there>]`
writes the outbox; the peer collects it with `pull` and confirms with `ack`.
"""

from __future__ import annotations

import json
import os
import re
import sys
import time
import uuid
from datetime import datetime, timezone
from pathlib import Path

import a2a

THIS = Path(__file__).resolve()
REPO_ROOT = THIS.parents[3]
REGISTRY = a2a.REGISTRY
OUTBOX = THIS.parent / "logs" / "a2a_outbox.jsonl"  # messages left for the peers
PEERS_STATE = THIS.parent / "logs" / "a2a_peers.json"  # last pull per peer
CURSORS_DIR = REPO_ROOT / "temp"  # a2a-workspace-<sid>.json and a2a-watch-<sid>.json

OPS = ("sessions", "deliver", "pull", "ack")
PEER_RE = re.compile(r"^[a-z0-9][a-z0-9-]{0,31}$")
FROM_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9:._/-]{0,47}$")
SESSION_RE = re.compile(r"^[A-Za-z0-9-]{8,64}$")
STDIN_MAX = 16384  # one message (8 KiB) plus its fields, with room to spare
PULL_MAX = 50
SESSIONS_MAX = 15
WATCH_FRESH_S = 180  # a watcher refreshes its heartbeat every round; older means gone
PEER_STALE_H = 24


def _now_iso() -> str:
    # ms precision: two messages inside one second are both pulled exactly once
    return datetime.now(timezone.utc).isoformat(timespec="milliseconds")


def _trust_tag(value) -> str:
    return "[USER INPUT]" if str(value or "").upper().startswith("USER") else "[INTERNAL]"


def _rows(path: Path) -> list[dict]:
    if not path.exists():
        return []
    out = []
    for line in path.read_text(encoding="utf-8").splitlines():
        try:
            row = json.loads(line)
        except ValueError:
            continue
        if isinstance(row, dict):
            out.append(row)
    return out


def _append(path: Path, row: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with open(path, "a", encoding="utf-8") as fh:
        fh.write(json.dumps(row, ensure_ascii=False) + "\n")


def _peers_state(path: Path | None = None) -> dict:
    try:
        state = json.loads((path or PEERS_STATE).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return state if isinstance(state, dict) else {}


def _mark_pulled(peer: str) -> None:
    state = _peers_state()
    state[peer] = {"last_pull": time.time()}
    PEERS_STATE.parent.mkdir(parents=True, exist_ok=True)
    PEERS_STATE.write_text(json.dumps(state, ensure_ascii=False), encoding="utf-8")


# ── operations ─────────────────────────────────────────────────────────────────


def _watching(sid: str) -> bool:
    """A fresh a2a-watch heartbeat: the session opted in (PAK_A2A_WATCH=1) and armed its
    watcher. Sessions that never did (an unattended bot, a scripted run) are not reachable."""
    try:
        beat = (CURSORS_DIR / f"a2a-watch-{sid}.json").stat().st_mtime
    except OSError:
        return False
    return time.time() - beat <= WATCH_FRESH_S


def _scan_verdict(text: str) -> str:
    """The injection scanner's verdict on the WHOLE message (the auto-guard judges the action
    and at most the first 500 characters of the intent: not enough for remote content)."""
    sys.path.insert(0, str(REPO_ROOT / "local" / "scripts" / "notify"))
    from security.injection_guard import scan  # pylint: disable=import-outside-toplevel

    return scan(text, source="a2a_peer").verdict.value


def sessions() -> dict:
    rows = [
        {"id": s["id"], "last_active": s["last_active"], "watching": True}
        for s in a2a.claude_sessions(CURSORS_DIR)
        if _watching(s["id"])
    ][:SESSIONS_MAX]
    return {"ok": True, "sessions": rows}


def deliver(peer: str, req: dict) -> dict:
    session = str(req.get("session") or "")
    if not SESSION_RE.match(session):
        return {
            "ok": False,
            "error": "an explicit session id (8+ characters) is required: the bridge never "
            "picks one for you — ask `sessions` first",
        }
    text = req.get("text")
    if not isinstance(text, str) or not text.strip():
        return {"ok": False, "error": "empty message"}
    peer_cid = str(req.get("cid") or "")
    if peer_cid and not a2a.CID_RE.match(peer_cid):
        return {"ok": False, "error": "invalid cid: it must match [a-zA-Z0-9-]{4,32}"}
    if not _watching(session):
        return {
            "ok": False,
            "error": f"session {session} has no fresh watcher: only sessions that opted in "
            "(PAK_A2A_WATCH=1) and armed `a2a.py watch` take messages from a peer",
        }
    sender = str(req.get("from") or "")
    sender = sender if FROM_RE.match(sender) else "agent"
    emitter = f"peer:{peer}/{sender}"
    try:
        verdict = _scan_verdict(text)
    except Exception as e:  # noqa: BLE001 — no scanner, no delivery: fail closed
        return {"ok": False, "error": f"the injection scanner is unavailable: {e}"}
    if verdict != "allow":  # remote content: a warn is not deliverable either
        rec = {
            "ts": time.time(),
            "correlation_id": f"a2a-{uuid.uuid4().hex[:8]}",
            "emitter": emitter,
            "receiver": f"claude:{session}",
            "intent": "message",
            "trust": "[USER INPUT]",
            "task": text[:200],
            "status": "blocked",
            "guard": {"action": "block", "rule": "injection_guard"},
            "peer": peer,
            "peer_cid": peer_cid,
        }
        _append(REGISTRY, rec)
        return {**rec, "ok": False}
    # Content from another machine is an external source: always [USER INPUT], whatever the
    # peer declares (the receiver's trust policy applies on its side).
    return a2a._send_claude(  # pylint: disable=protected-access
        text,
        session,
        emitter,
        "USER",
        registry=REGISTRY,
        extra={"peer": peer, "peer_cid": peer_cid},
        exact=True,  # the id the watcher gate checked, never a prefix match
    )


def pull(peer: str, req: dict) -> dict:
    after = str(req.get("after") or "")
    events = [
        {k: e.get(k, "") for k in ("ts", "cid", "from", "trust", "text", "session")}
        for e in _rows(OUTBOX)
        if e.get("kind") == "a2a-peer"
        and e.get("to") == f"peer:{peer}"
        and str(e.get("ts")) > after
    ][:PULL_MAX]
    _mark_pulled(peer)
    return {"ok": True, "events": events}


def ack(peer: str, req: dict) -> dict:
    cids = req.get("cids")
    if not isinstance(cids, list):
        return {"ok": False, "error": "cids must be a list"}
    mine = {e.get("cid") for e in _rows(OUTBOX) if e.get("to") == f"peer:{peer}"}
    acked, unknown = [], []
    for cid in [str(c) for c in cids[:PULL_MAX]]:
        if a2a.CID_RE.match(cid) and cid in mine:
            acked.append(cid)
            _append(
                REGISTRY,
                {
                    "ts": time.time(),
                    "correlation_id": cid,
                    "kind": "delivered",
                    "receiver": f"peer:{peer}",
                    "status": "delivered",
                },
            )
        else:
            unknown.append(cid)
    return {"ok": True, "acked": acked, "unknown": unknown}


def send_peer(
    peer: str, message: str, session: str = "", emitter: str = "", trust: str = "INTERNAL"
) -> dict:
    """Leave a message for a peer machine; it collects it with `pull`. Same gate as every
    other send: size limit and the auto-guard before anything is written."""
    if not PEER_RE.match(peer or ""):
        return {"ok": False, "error": f"invalid peer name: {peer!r} ([a-z0-9-], 1-32)"}
    if not message.strip():
        return {"ok": False, "error": "empty message"}
    size = len(message.encode("utf-8"))
    if size > a2a.A2A_MSG_MAX:
        return {"ok": False, "error": f"message of {size} bytes > {a2a.A2A_MSG_MAX}: split it"}
    if session and not SESSION_RE.match(session):
        return {"ok": False, "error": f"invalid session id: {session!r}"}
    emitter = emitter or a2a.default_emitter()
    cid = f"a2a-{uuid.uuid4().hex[:8]}"
    trust_tag = _trust_tag(trust)
    rec = {
        "ts": time.time(),
        "correlation_id": cid,
        "emitter": emitter,
        "receiver": f"peer:{peer}",
        "intent": "message",
        "trust": trust_tag,
        "task": message[:200],
        "status": "queued",
        "session": session,
    }
    last = _peers_state().get(peer, {}).get("last_pull")
    if not last:
        rec["warning"] = f"peer '{peer}' has never pulled from this box: queued anyway"
    elif (time.time() - float(last)) / 3600 > PEER_STALE_H:
        rec["warning"] = f"peer '{peer}' last pulled {(time.time() - float(last)) / 3600:.0f}h ago"
    sys.path.insert(0, str(REPO_ROOT / "bin"))
    from auto_guard import guard  # pylint: disable=import-outside-toplevel

    verdict = guard(
        user_intent=message, action_text=f"a2a send peer {peer}", emitter=emitter, persist=True
    )
    if verdict.action != "allow":
        rec.update(
            {"status": "blocked", "guard": {"action": verdict.action, "rule": verdict.rule_id}}
        )
        _append(REGISTRY, rec)
        return {**rec, "ok": False}
    _append(
        OUTBOX,
        {
            "ts": _now_iso(),
            "kind": "a2a-peer",
            "to": f"peer:{peer}",
            "from": emitter,
            "trust": trust_tag,
            "cid": cid,
            "session": session,
            "text": message,
        },
    )
    _append(REGISTRY, rec)
    return {**rec, "ok": True}


# ── the forced command's door ──────────────────────────────────────────────────


def serve(peer: str, op: str, raw: str) -> tuple[dict, int]:
    """One request → (answer, exit code). 2 = refused at the door, 1 = refused by the
    operation, 0 = done."""
    if not PEER_RE.match(peer or ""):
        return {"ok": False, "error": f"invalid peer name: {peer!r}"}, 2
    op = (op or "").strip()
    if op not in OPS:
        return {"ok": False, "error": f"unknown operation: {op!r} — one of {', '.join(OPS)}"}, 2
    if len(raw) > STDIN_MAX:
        return {"ok": False, "error": f"request too big (> {STDIN_MAX} bytes)"}, 2
    try:
        req = json.loads(raw) if raw.strip() else {}
    except ValueError:
        req = None
    if not isinstance(req, dict):
        return {"ok": False, "error": "the request must be a JSON object"}, 2
    if op == "sessions":
        out = sessions()
    elif op == "deliver":
        out = deliver(peer, req)
    elif op == "pull":
        out = pull(peer, req)
    else:
        out = ack(peer, req)
    return out, 0 if out.get("ok") else 1


def serve_main(peer: str, op: str = "") -> int:
    """The operation: SSH_ORIGINAL_COMMAND under a forced command (it always wins), else the
    --op argument of a peer that logs in with an ordinary key and runs this command itself.
    Either way it must be one of OPS."""
    raw = sys.stdin.read(STDIN_MAX + 1)
    out, code = serve(peer, os.getenv("SSH_ORIGINAL_COMMAND") or op, raw)
    print(json.dumps(out, ensure_ascii=False, default=str))
    return code
