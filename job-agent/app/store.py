"""SQLite: what was seen, shown, applied to and rejected."""
import json
import os
import sqlite3
from contextlib import contextmanager
from datetime import datetime, timezone

PATH = os.getenv("DB_PATH", "/data/jobs.db")
DDL = """
CREATE TABLE IF NOT EXISTS jobs(
  id INTEGER PRIMARY KEY, url TEXT UNIQUE NOT NULL, fp TEXT, source TEXT, title TEXT, company TEXT, location TEXT,
  description TEXT, posted TEXT, pay_low INTEGER, pay_high INTEGER, eligible TEXT, reason TEXT, skip TEXT,
  facts TEXT, llm_error TEXT, score INTEGER, parts TEXT, status TEXT NOT NULL DEFAULT 'new',
  first_seen TEXT, last_seen TEXT, sent_at TEXT, day TEXT);
CREATE INDEX IF NOT EXISTS jobs_fp ON jobs(fp);
CREATE TABLE IF NOT EXISTS sources(name TEXT PRIMARY KEY, ran_at TEXT, found INTEGER, added INTEGER, error TEXT);
CREATE TABLE IF NOT EXISTS kv(k TEXT PRIMARY KEY, v TEXT);
"""


def now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


@contextmanager
def db():
    con = sqlite3.connect(PATH, timeout=30)
    con.row_factory = sqlite3.Row
    try:
        with con:
            yield con
    finally:
        con.close()


def init():
    with db() as con:
        con.execute("PRAGMA journal_mode=WAL")
        con.executescript(DDL)
        if "day" not in [r["name"] for r in con.execute("PRAGMA table_info(jobs)")]:
            _to_daily(con)


def _to_daily(con):
    """Databases from the first version: keep everything read so far, but show only the last 3 days."""
    con.execute("ALTER TABLE jobs ADD COLUMN day TEXT")
    con.execute("UPDATE jobs SET day=date(first_seen)")
    con.execute("UPDATE jobs SET skip='стара обява' WHERE skip IS NULL AND status='new' "
                "AND julianday('now')-julianday(posted) >= 4")
    con.execute("INSERT OR REPLACE INTO kv SELECT 'day', max(day) FROM jobs WHERE day IS NOT NULL HAVING max(day) IS NOT NULL")
    con.execute("INSERT OR REPLACE INTO kv SELECT 'ok:'||name, date(ran_at) FROM sources WHERE error IS NULL")


def get(key, default=None):
    with db() as con:
        row = con.execute("SELECT v FROM kv WHERE k=?", (key,)).fetchone()
    return row["v"] if row else default


def put(key, value):
    with db() as con:
        con.execute("INSERT INTO kv VALUES(?,?) ON CONFLICT(k) DO UPDATE SET v=excluded.v", (key, str(value)))


def as_job(row) -> dict:
    job = dict(row)
    job["facts"] = json.loads(job["facts"]) if job["facts"] else None
    job["parts"] = json.loads(job["parts"]) if job["parts"] else {}
    return job
