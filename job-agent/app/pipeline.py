"""collect -> filter -> read with Ollama -> rank -> Telegram"""
import html
import json
import logging
import os
import re
import threading
import time
import xml.etree.ElementTree as ET
from datetime import date, datetime, timedelta, timezone

import httpx
import yaml

from . import llm, rules, sources, store

log = logging.getLogger("job-agent")
CONFIG = os.getenv("CONFIG_PATH", "/config/config.yaml")
PAUSE = float(os.getenv("REQUEST_PAUSE", "1.5"))
busy = threading.Lock()


def config() -> dict:
    with open(CONFIG, encoding="utf-8") as f:
        return yaml.safe_load(f)


class Known(set):
    """URLs already stored, plus the title filter, so that a slow source can skip needless page loads."""
    def __init__(self, urls, cfg, window=3):
        super().__init__(urls)
        self.window = window
        self.wants = lambda title: rules.title_ok(title, cfg)


def refresh_fx():
    try:
        root = ET.fromstring(httpx.get("https://www.ecb.europa.eu/stats/eurofxref/eurofxref-daily.xml", timeout=20).content)
        for node in root.iter():
            if node.get("currency"):
                rules.FX[node.get("currency")] = 1 / float(node.get("rate"))
    except Exception as exc:
        log.warning("ECB rates unavailable, using the built-in ones: %s", exc)


def why_skip(job: dict, cfg: dict, window: int) -> str | None:
    if any(c in job["company"].lower() for c in cfg["profile"]["exclude_companies"]):
        return "изключена компания"
    if not rules.title_ok(job["title"], cfg):
        return "друга роля"
    age = rules.age_days(job["posted"])
    if age is not None and age > window:
        return "стара обява"
    if job["eligible"] == "no":
        return job["reason"]
    language = rules.foreign_language(job["description"])
    return f"изисква {language}" if language else None


def save(job: dict, cfg: dict, window: int, day: str) -> bool:
    """True when the posting is new."""
    stamp, fp = store.now(), rules.fingerprint(job["company"], job["title"])
    pay = job["pay"] or (None, None)
    with store.db() as con:
        row = con.execute("SELECT id, pay_high FROM jobs WHERE url=? OR (fp=? AND company<>'' AND skip IS NULL) LIMIT 1", (job["url"], fp)).fetchone()
        if row:                                   # same job again, perhaps from another platform
            con.execute("UPDATE jobs SET last_seen=? WHERE id=?", (stamp, row["id"]))
            if pay[1] and not row["pay_high"]:
                con.execute("UPDATE jobs SET pay_low=?, pay_high=? WHERE id=?", (*pay, row["id"]))
            return False
        job["eligible"], job["reason"] = rules.eligibility(job["location"], job["description"])
        location = ", ".join(job["location"]) if isinstance(job["location"], list) else job["location"]
        con.execute(
            "INSERT INTO jobs(url,fp,source,title,company,location,description,posted,pay_low,pay_high,eligible,reason,skip,"
            "first_seen,last_seen,day) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
            (job["url"], fp, job["source"], job["title"][:200], job["company"][:120], location[:300], job["description"][:30000],
             job["posted"], *pay, job["eligible"], job["reason"], why_skip(job, cfg, window), stamp, stamp, day))
    return True


def window_for(name: str, cfg: dict, today: str) -> int:
    """How many days back to look: 3 the first time a platform answers, then only since its last good run."""
    last = store.get(f"ok:{name}")
    if not last:
        return cfg["limits"]["first_run_days"]
    return max(cfg["limits"]["daily_days"], (date.fromisoformat(today) - date.fromisoformat(last)).days)


def collect(cfg: dict, today: str):
    refresh_fx()
    store.put("day", today)
    with store.db() as con:
        urls = [r["url"] for r in con.execute("SELECT url FROM jobs")]
    for name, fetch in sources.ALL.items():
        settings = cfg["sources"].get(name) or {}
        if not settings.get("enabled"):
            continue
        found = added = 0
        error, window = None, window_for(name, cfg, today)
        try:
            for job in fetch(settings, Known(urls, cfg, window)):
                if job["url"].startswith("https://") and job["title"]:
                    found += 1
                    added += save(job, cfg, window, today)
        except Exception as exc:                  # one broken platform must not stop the rest
            error = f"{type(exc).__name__}: {exc}"[:300]
            log.warning("%s: %s", name, error)
        if not found and not error:
            error = "0 обяви"
        if not error:
            store.put(f"ok:{name}", today)
        with store.db() as con:
            con.execute("INSERT OR REPLACE INTO sources VALUES(?,?,?,?,?)", (name, store.now(), found, added, error))
        log.info("%s: %d found, %d new, last %d days", name, found, added, window)
    rank(cfg)


LIVE = "skip IS NULL AND status='new' AND last_seen > ?"


def _fresh() -> str:
    return (datetime.now(timezone.utc) - timedelta(days=5)).isoformat()


def rank(cfg: dict):
    with store.db() as con:
        for row in con.execute(f"SELECT * FROM jobs WHERE {LIVE}", (_fresh(),)).fetchall():
            job = store.as_job(row)
            age = rules.age_days(job["posted"] or job["first_seen"])
            if age and age > cfg["limits"]["max_age_days"]:
                con.execute("UPDATE jobs SET skip='стара обява' WHERE id=?", (job["id"],))
                continue
            parts = rules.score(job, job["facts"], cfg)
            con.execute("UPDATE jobs SET score=?, parts=? WHERE id=?",
                        (parts["total"], json.dumps(parts, ensure_ascii=False), job["id"]))


def waiting(cfg: dict) -> list[dict]:
    """The best few of every platform that the model has not read yet, best places first."""
    with store.db() as con:
        rows = con.execute(
            f"SELECT * FROM (SELECT *, row_number() OVER (PARTITION BY source, day ORDER BY score DESC, id) place FROM jobs WHERE {LIVE}) "
            "WHERE place<=? AND facts IS NULL AND llm_error IS NULL AND length(description)>200 ORDER BY day DESC, place, score DESC",
            (_fresh(), cfg["limits"]["read_per_platform"])).fetchall()
    return [store.as_job(r) for r in rows]


def _budget(cfg) -> int:
    today = datetime.now(timezone.utc).date().isoformat()
    day, _, used = (store.get("llm_used") or "").partition("|")
    return cfg["limits"]["llm_per_day"] - (int(used) if day == today else 0)


def analyse(cfg: dict):
    left = _budget(cfg)
    today = datetime.now(timezone.utc).date().isoformat()
    for job in waiting(cfg)[:max(left, 0)]:
        try:
            facts, error = llm.read(job, cfg["llm"]), None
        except (httpx.TransportError, httpx.HTTPStatusError) as exc:
            log.warning("Ollama stopped answering, the rest stays in the queue: %s", exc)
            break
        except (ValueError, KeyError) as exc:     # bad JSON for this posting only
            facts, error = None, str(exc)[:200]
        left -= 1
        store.put("llm_used", f"{today}|{cfg['limits']['llm_per_day'] - left}")
        with store.db() as con:
            con.execute("UPDATE jobs SET facts=?, llm_error=? WHERE id=?",
                        (json.dumps(facts, ensure_ascii=False) if facts else None, error, job["id"]))
            quote = (facts or {}).get("region_limit_quote")
            if quote and job["eligible"] != "yes":
                verdict, _ = rules.eligibility(quote, "")
                if verdict == "no":
                    con.execute("UPDATE jobs SET eligible='no', skip=? WHERE id=?", (f"ограничение: „{quote[:100]}“", job["id"]))
    rank(cfg)


def top(cfg: dict, older=False, unsent=False) -> list[tuple[str, list[dict]]]:
    """[(platform, its best jobs)], Bulgarian platforms first. Today's batch, or what is left from earlier days."""
    where = f"{LIVE} AND day{'<' if older else '='}?" + (" AND sent_at IS NULL" if unsent else "")
    with store.db() as con:
        rows = con.execute(
            f"SELECT * FROM (SELECT *, row_number() OVER (PARTITION BY source ORDER BY score DESC, posted DESC, id) place FROM jobs WHERE {where}) "
            "WHERE place<=? ORDER BY place", (_fresh(), store.get("day", ""), cfg["limits"]["per_platform"])).fetchall()
    groups = {}
    for row in rows:
        groups.setdefault(row["source"], []).append(store.as_job(row))
    order = {name: n for n, name in enumerate(cfg["platform_order"])}
    return sorted(groups.items(), key=lambda g: (order.get(g[0], 99), g[0]))


def pay_label(job) -> str:
    if not job["pay_high"]:
        return "заплата: не е посочена"
    low, high = (f"{v:,}".replace(",", " ") for v in (job["pay_low"], job["pay_high"]))
    return f"≈ {high} €/мес." if low == high else f"≈ {low}–{high} €/мес."


def digest(cfg: dict) -> bool:
    """Send what has not been sent before. True when there is nothing left to do."""
    token, chat = os.getenv("TELEGRAM_TOKEN"), os.getenv("TELEGRAM_CHAT_ID")
    if not (token and chat):
        log.info("Telegram is not configured, the list is only on the web page")
        return True
    e = html.escape
    for source, jobs in top(cfg, unsent=True):
        blocks = [f"<b>{e(source)}: {len(jobs)} нови</b>"]
        for n, j in enumerate(jobs, 1):
            p = j["parts"]
            mark = f" · <b>{j['score']}</b>" if j["description"] else ""
            lines = [f"{n}. <a href=\"{e(j['url'], quote=True)}\">{e(j['title'][:120])}</a>{mark}"]
            if j["description"]:
                lines.append(e(f"{j['company']} · {pay_label(j)}"))
                if j["eligible"] == "maybe":
                    lines.append("⚠️ " + e(j["reason"]))
                if p.get("match"):
                    lines.append("✅ " + e(", ".join(p["match"][:5])))
                if p.get("missing"):
                    lines.append("➖ " + e(", ".join(p["missing"][:5])))
            blocks.append("\n".join(lines))
        messages = [""]
        for b in blocks:                          # Telegram allows 4096 characters a message
            if len(messages[-1]) + len(b) > 3800:
                messages.append("")
            messages[-1] += b + "\n\n"
        for text in messages:
            r = httpx.post(f"https://api.telegram.org/bot{token}/sendMessage", timeout=30,
                           json={"chat_id": chat, "text": text, "parse_mode": "HTML", "link_preview_options": {"is_disabled": True}})
            if r.status_code != 200:              # never log the URL: it holds the token
                log.error("Telegram refused the message: %s", re.sub(re.escape(token), "***", r.text)[:200])
                return False
            time.sleep(PAUSE)
        with store.db() as con:                   # platform by platform, so a retry does not repeat the sent ones
            con.executemany("UPDATE jobs SET sent_at=? WHERE id=?", [(store.now(), j["id"]) for j in jobs])
    return True


def tick(cfg: dict, local: datetime):
    """Called every few minutes. Each step runs once a day; the model catches up whenever the laptop is awake."""
    today, clock, plan = local.date().isoformat(), local.strftime("%H:%M"), cfg["schedule"]
    if clock >= plan["collect_at"] and store.get("collected") != today:
        store.put("collected", today)
        collect(cfg, today)
    pending = bool(waiting(cfg)) and _budget(cfg) > 0
    if pending and not llm.problem(cfg["llm"]["model"]):
        analyse(cfg)
        pending = bool(waiting(cfg)) and _budget(cfg) > 0
    due = clock >= plan["digest_deadline"] or (clock >= plan["digest_from"] and not pending)
    if due and store.get("collected") == today and store.get("digested") != today and digest(cfg):
        store.put("digested", today)
