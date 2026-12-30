"""python -m app.main          web page + scheduler
python -m app.main check    try every platform once and report, without touching the database"""
import logging
import sys
import threading
import time
from contextlib import asynccontextmanager
from datetime import datetime
from pathlib import Path
from zoneinfo import ZoneInfo

import uvicorn
from fastapi import FastAPI, Form, HTTPException, Request
from fastapi.responses import RedirectResponse
from fastapi.templating import Jinja2Templates

from . import llm, pipeline, sources, store

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
logging.getLogger("httpx").setLevel(logging.WARNING)      # its INFO lines print URLs, and Telegram's holds the token
log = logging.getLogger("job-agent")
wake = threading.Event()
force = threading.Event()


def loop():
    while True:
        try:
            cfg = pipeline.config()
            with pipeline.busy:
                local = datetime.now(ZoneInfo(cfg["schedule"]["timezone"]))
                if force.is_set():
                    force.clear()
                    pipeline.collect(cfg, local.date().isoformat())
                pipeline.tick(cfg, local)
        except Exception:
            log.exception("the round failed, trying again in 5 minutes")
        wake.wait(300)
        wake.clear()


@asynccontextmanager
async def lifespan(_):
    store.init()
    threading.Thread(target=loop, daemon=True).start()
    yield


app = FastAPI(lifespan=lifespan, docs_url=None, redoc_url=None, openapi_url=None)
templates = Jinja2Templates(directory=Path(__file__).parent / "templates")
templates.env.globals["pay_label"] = pipeline.pay_label
VIEWS = {"today": "Днес", "older": "По-стари"}
LISTS = {"applied": "Кандидатствах", "rejected": "Не ме интересува"}


@app.get("/")
def index(request: Request, show: str = "today"):
    cfg = pipeline.config()
    if show not in {**VIEWS, **LISTS}:
        show = "today"
    with store.db() as con:
        health = con.execute("SELECT * FROM sources ORDER BY name").fetchall()
        skipped = con.execute("SELECT skip, count(*) n FROM jobs WHERE skip IS NOT NULL GROUP BY "
                              "CASE WHEN skip LIKE 'огранич%' OR skip LIKE 'само%' THEN 'x' ELSE skip END ORDER BY n DESC").fetchall()
        rows = con.execute("SELECT * FROM jobs WHERE status=? ORDER BY last_seen DESC LIMIT 200", (show,)).fetchall() if show in LISTS else []
    return templates.TemplateResponse(request, "index.html", {
        "show": show, "tabs": {**VIEWS, **LISTS}, "marked": show in LISTS, "day": store.get("day") or "",
        "groups": [(LISTS[show], [store.as_job(r) for r in rows])] if rows else [] if show in LISTS else pipeline.top(cfg, older=show == "older"),
        "health": health, "skipped": skipped, "queue": len(pipeline.waiting(cfg)),
        "problem": llm.problem(cfg["llm"]["model"]), "running": pipeline.busy.locked()})


@app.post("/job/{job_id}")
def set_status(job_id: int, status: str = Form(), back: str = Form("today")):
    if status not in ("new", *LISTS):
        raise HTTPException(400)
    with store.db() as con:
        con.execute("UPDATE jobs SET status=? WHERE id=?", (status, job_id))
    return RedirectResponse(f"/?show={back}" if back in {**VIEWS, **LISTS} else "/", 303)


@app.post("/run")
def run_now():
    force.set()
    wake.set()
    return RedirectResponse("/", 303)


@app.get("/health")
def health():
    return {"ok": True}


def check():
    cfg = pipeline.config()
    for name, fetch in sources.ALL.items():
        settings = cfg["sources"].get(name) or {}
        if not settings.get("enabled"):
            print(f"-  {name}: изключен")
            continue
        small = {k: (v[:1] if isinstance(v, list) and k != "senders" else 1 if k == "pages" else 3 if k == "max_details" else v)
                 for k, v in settings.items()}
        start = time.time()
        try:
            jobs = list(fetch(small, pipeline.Known([], cfg)))
            sample = f", напр. {jobs[0]['title'][:60]}" if jobs else ""
            print(f"{'OK' if jobs else '??'} {name}: {len(jobs)} обяви за {time.time() - start:.0f} сек.{sample}")
        except Exception as exc:
            print(f"X  {name}: {type(exc).__name__}: {str(exc)[:200]}")
    trouble = llm.problem(cfg["llm"]["model"])
    print(f"X  Ollama: {trouble}" if trouble else f"OK Ollama: {cfg['llm']['model']}")


if __name__ == "__main__":
    if sys.argv[1:] == ["check"]:
        check()
    else:
        uvicorn.run(app, host="0.0.0.0", port=8000, log_level="warning")
