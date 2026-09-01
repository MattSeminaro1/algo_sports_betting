"""A queue of typed instructions, from the phone UI to the agent daemon.

WHY A TABLE AND NOT THE ntfy TOPIC
----------------------------------
The daemon already listens on an ntfy topic, so routing typed instructions
through it would need no new plumbing. Two reasons not to:

  * ntfy.sh topics are PUBLIC. A button command is a fixed verb from a known
    table and is signed; a typed instruction is free text that becomes a prompt
    with write access. Publishing it to a public topic would broadcast what you
    are asking for, and the whole point of signing was that the topic is a
    hostile channel.
  * Both ends are on this machine. The UI and the daemon share a filesystem and
    a SQLite database; sending the message via a public server on the internet
    to get it across one process boundary is the wrong shape.

So the UI writes a row and the daemon claims it. Authentication is the UI's
existing bearer token, which is what pairing the phone already established.

CLAIMING IS ATOMIC
------------------
`claim` moves a row from queued to running in a single UPDATE guarded by its
current status, so two daemons -- or a daemon restarted while one was in
flight -- cannot both run the same instruction. Running an instruction twice
means committing it twice.
"""

from __future__ import annotations

import json
import time

from shared import db

_SCHEMA = """
CREATE TABLE IF NOT EXISTS jobs(
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    kind        TEXT NOT NULL,          -- 'instruct'
    text        TEXT NOT NULL,
    status      TEXT NOT NULL,          -- queued | running | done | failed
    created_ts  REAL NOT NULL,
    started_ts  REAL,
    finished_ts REAL,
    result      TEXT,                   -- JSON blob: sha, pushed, why, output
    source      TEXT                    -- where it came from, for the audit log
);
CREATE INDEX IF NOT EXISTS ix_jobs_status ON jobs(status, id);
"""

db.register(_SCHEMA)

MAX_TEXT = 4000


def enqueue(text: str, source: str = "ui", kind: str = "instruct") -> int:
    text = (text or "").strip()
    if not text:
        raise ValueError("empty instruction")
    if len(text) > MAX_TEXT:
        raise ValueError(f"instruction too long ({len(text)} > {MAX_TEXT})")
    con = db.connect()
    with db.write_lock:
        cur = con.execute(
            """INSERT INTO jobs(kind,text,status,created_ts,source)
               VALUES(?,?,'queued',?,?)""", (kind, text, time.time(), source))
        con.commit()
    return cur.lastrowid


def claim() -> dict | None:
    """Take the oldest queued job, atomically. None if there is nothing."""
    con = db.connect()
    with db.write_lock:
        row = con.execute(
            "SELECT * FROM jobs WHERE status='queued' ORDER BY id LIMIT 1"
        ).fetchone()
        if row is None:
            return None
        # Guarded on status, so a racing claimer updates 0 rows and loses.
        cur = con.execute(
            "UPDATE jobs SET status='running', started_ts=? "
            "WHERE id=? AND status='queued'", (time.time(), row["id"]))
        con.commit()
        if cur.rowcount == 0:
            return None
    return dict(row)


def finish(job_id: int, ok: bool, result: dict) -> None:
    con = db.connect()
    with db.write_lock:
        con.execute(
            "UPDATE jobs SET status=?, finished_ts=?, result=? WHERE id=?",
            ("done" if ok else "failed", time.time(),
             json.dumps(result, default=str)[:20000], job_id))
        con.commit()


def recent(limit: int = 20) -> list[dict]:
    rows = db.connect().execute(
        "SELECT * FROM jobs ORDER BY id DESC LIMIT ?", (limit,)).fetchall()
    out = []
    for r in rows:
        d = dict(r)
        if d.get("result"):
            try:
                d["result"] = json.loads(d["result"])
            except json.JSONDecodeError:
                pass
        out.append(d)
    return out


def reset_stuck(max_run_s: float = 3600.0) -> int:
    """Fail jobs left running by a daemon that died mid-flight.

    Without this a crash during a job leaves it 'running' forever, and the UI
    shows work in progress that nothing is doing.
    """
    con = db.connect()
    with db.write_lock:
        cur = con.execute(
            """UPDATE jobs SET status='failed', finished_ts=?,
                      result=json_object('why','daemon died while running')
               WHERE status='running' AND started_ts < ?""",
            (time.time(), time.time() - max_run_s))
        con.commit()
    return cur.rowcount
