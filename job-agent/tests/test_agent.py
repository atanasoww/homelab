import json, os, sys, tempfile, threading
from datetime import date, datetime, timedelta, timezone
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path

ROOT = Path(__file__).parent.parent
sys.path.insert(0, str(ROOT))
os.environ.update(DB_PATH=os.path.join(tempfile.mkdtemp(), "t.db"), CONFIG_PATH=str(ROOT / "config.yaml"), REQUEST_PAUSE="0")
import httpx, pytest
from app import llm, pipeline, rules, sources, store

CFG = pipeline.config()
flat = lambda cfg, **k: [j for _, jobs in pipeline.top(cfg, **k) for j in jobs]
NOW = datetime.now(timezone.utc).isoformat()
LONG = " We run hybrid infrastructure for enterprise customers." * 6


@pytest.mark.parametrize("loc,text,want", [
    (["Canada", "Bulgaria", "Spain"], "", "yes"), ("Anywhere in the World", "", "yes"), ("USA, Europe", "", "yes"),
    ("US Only", "", "no"), ("Czechia", "", "maybe"), ("", "", "maybe"), ("Berlin, Germany", "Remote within the EU", "yes"),
    ("Worldwide", "Candidates must be based in the United States.", "no"),
    ("Anywhere", "You must be authorized to work in the US", "no"), ("Worldwide", "Join us only if you like Linux. Contact us.", "yes"),
    ("Remote", "US citizenship required", "no"), ("Remote", "You need to live within the UK", "no"),
    ("United States", "Work from anywhere in the US", "no"),
    ("Anywhere in the US", "", "no"), ("Remote", "Work from anywhere!", "yes")])
def test_eligibility(loc, text, want):
    assert rules.eligibility(loc, text)[0] == want


@pytest.mark.parametrize("text,want", [
    ("2 900 - 6 000 € B2B контракт", (2900, 6000)), ("Salary: €60,000 - €84,000 per year", (5000, 7000)),
    ("We raised $50 - $100M", None), ("Compensation €4k–€5k per month", (4000, 5000)), ("24/7 - 365 $", None),
    ("salary 48.000 - 60.000 EUR", (4000, 5000)), ("pay range €25 - €30 per hour", (4000, 4800))])
def test_pay(text, want):
    assert rules.pay_from_text(text) == want


def test_annual_units():
    assert rules.eur_month(1520000, 1900000, "CZK", "yearly")[0] == pytest.approx(5193, abs=5)
    assert rules.eur_month(0, 0, "USD", "annual") is None and rules.eur_month(None, None, "USD", "annual") is None


@pytest.mark.parametrize("text,want", [
    ("Fluent German (C1) is required", "немски"), ("German is a nice to have, fluent German a plus", None),
    ("Fluent in English", None), ("Wir suchen dich für die Stelle und bieten dir ein Team mit der besten Technik " * 6, "немски")])
def test_language(text, want):
    assert rules.foreign_language(text) == want


def test_titles_and_dates():
    ok = lambda t: rules.title_ok(t, CFG)
    assert ok("Senior DevOps Engineer") and ok("Systems Administrator") and ok("Senior Hybrid Infrastructure Engineer") and ok("Omnissa Horizon VDI Engineer")
    assert not ok("Azure Data Platform Engineer") and not ok("Senior React Full-stack Developer") and not ok("Talent Partner")
    assert sources.bg_date("DevOps\n29 дек.", date(2027, 1, 3)) == "2026-12-29"


def reply(body, kind="json"):
    return httpx.Response(200, request=httpx.Request("GET", "https://x"), **({"json": body} if kind == "json" else {"content": body}))


# Field names and shapes below follow the live answers of each API on 2026-12-30.
FEEDS = {
    "himalayas.app": {"jobs": [{"title": "Azure Engineer", "guid": "https://himalayas.app/j/1", "applicationLink": "https://himalayas.app/j/1?utm_source=api",
        "companyName": "Alpha", "minSalary": 60000, "maxSalary": 84000, "salaryPeriod": "annual", "currency": "EUR",
        "locationRestrictions": ["Bulgaria", "Spain"], "description": "<p>Azure, Terraform, PowerShell, Windows Server</p>" + LONG, "pubDate": int(datetime.now().timestamp())}]},
    "remoteok.com": [{"legal": "x"}, {"id": "9", "position": "Cloud Engineer", "company": "Beta", "location": "US Only", "url": "https://remoteOK.com/9",
        "date": NOW, "salary_min": 0, "salary_max": 0, "description": "AWS" + LONG}],
    "jobicy.com": {"jobs": [{"url": "https://jobicy.com/jobs/1", "jobTitle": "Staff DevOps Engineer", "companyName": "Gamma", "jobGeo": "Czechia", "jobDescription": "Kubernetes, AWS, Python" + LONG,
        "pubDate": NOW, "salaryMin": 1520000, "salaryMax": 1900000, "salaryCurrency": "CZK", "salaryPeriod": "yearly"}]},
    "workingnomads.com": [{"url": "https://www.workingnomads.com/job/go/1/", "title": "Azure Engineer", "company_name": "Alpha", "location": "Europe", "description": "x", "pub_date": NOW},
        {"url": "https://www.workingnomads.com/job/go/2/", "title": "Systems Administrator", "company_name": "Lirex", "location": "Europe", "description": "x", "pub_date": NOW}],
    "arbeitnow.com": {"data": [{"url": "https://www.arbeitnow.com/1", "title": "DevOps Engineer", "company_name": "Delta", "remote": True, "location": "Berlin", "description": "Fluent German required." + LONG, "created_at": 1798592124}]},
}
RSS = f"""<?xml version="1.0"?><rss version="2.0"><channel><item><title>Omega: VMware &amp; Windows Engineer</title><region>Anywhere in the World</region>
<description>&lt;p&gt;VMware vSphere, Active Directory, PowerShell, Horizon {LONG}&lt;/p&gt;</description><pubDate>{datetime.now(timezone.utc):%a, %d %b %Y %H:%M:%S +0000}</pubDate>
<link>https://weworkremotely.com/remote-jobs/omega</link></item></channel></rss>""".encode()


class Ollama(BaseHTTPRequestHandler):
    def log_message(self, *a): pass
    def send(self, body):
        data = json.dumps(body).encode()
        self.send_response(200); self.send_header("Content-Length", str(len(data))); self.end_headers(); self.wfile.write(data)
    def do_GET(self): self.send({"models": [{"name": CFG["llm"]["model"]}]})
    def do_POST(self):
        q = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        assert q["format"]["type"] == "object"
        self.send({"message": {"content": json.dumps({"required_skills": ["PowerShell", "Active Directory", "Kubernetes"], "years_required": 5,
                   "region_limit_quote": "Only people in the United States may apply", "summary": "Runs <b>servers</b>."})}})


def test_whole_day(monkeypatch):
    calls = []
    def fake_get(url, **params):
        calls.append(url)
        host = next((h for h in FEEDS if h in url), None)
        if params.get("page", 1) > 1:
            return reply({"jobs": [], "data": []})
        return reply(FEEDS[host]) if host else reply(RSS, "xml")
    monkeypatch.setattr(sources, "_get", fake_get)
    monkeypatch.setattr(pipeline, "refresh_fx", lambda: None)
    cfg = json.loads(json.dumps(CFG))
    cfg["limits"]["max_age_days"] = 9999
    for off in ("indeed", "devbg"):
        cfg["sources"][off]["enabled"] = False
    store.init()
    morning = datetime(2027, 1, 4, 7, 45)
    monkeypatch.setattr(llm, "URL", "http://127.0.0.1:9")           # the laptop is asleep
    pipeline.tick(cfg, morning)
    titles = [j["title"] for j in flat(cfg)]
    assert [s for s, _ in pipeline.top(cfg)] == ["Himalayas", "We Work Remotely", "Jobicy"]
    assert "Staff DevOps Engineer" in titles
    assert titles.count("Azure Engineer") == 1                       # two platforms, one job
    assert "Systems Administrator" not in titles and "Cloud Engineer" not in titles and "DevOps Engineer" not in titles
    assert len(pipeline.waiting(cfg)) == 3

    server = HTTPServer(("127.0.0.1", 0), Ollama)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    monkeypatch.setattr(llm, "URL", f"http://127.0.0.1:{server.server_port}")
    sent = []
    monkeypatch.setenv("TELEGRAM_TOKEN", "t"); monkeypatch.setenv("TELEGRAM_CHAT_ID", "1")
    real = httpx.post
    monkeypatch.setattr(httpx, "post", lambda url, **k: (sent.append(k["json"]["text"]), reply({"ok": True}))[1] if "telegram" in url else real(url, **k))
    before = len(calls)
    pipeline.tick(cfg, morning + timedelta(hours=1))
    assert len(calls) == before and not pipeline.waiting(cfg)           # no second collection the same day
    assert len(sent) == 3 and "<b>Himalayas: 1 нови</b>" in sent[0] and "VMware &amp; Windows Engineer" in sent[1] and "€/мес." in sent[0]
    top = flat(cfg)
    assert len(top) == 3 and all(j["facts"]["region_limit_quote"] == "" for j in top)   # invented quote is dropped
    assert "Kubernetes" not in next(j for j in top if "VMware" in j["title"])["parts"]["missing"]   # nor invented skills
    pipeline.tick(cfg, morning + timedelta(hours=2)); assert len(sent) == 3

    from fastapi.testclient import TestClient
    from app.main import app
    client = TestClient(app)
    page = client.get("/").text
    assert "Runs &lt;b&gt;servers" in page
    client.post(f"/job/{top[0]['id']}", data={"status": "applied"})
    assert top[0]["title"] not in [j["title"] for j in flat(cfg)]
    assert top[0]["company"] in client.get("/?show=applied").text
    assert client.post("/job/1", data={"status": "x"}).status_code == 400


def test_days_and_order(monkeypatch, tmp_path):
    monkeypatch.setattr(store, "PATH", str(tmp_path / "d.db")); monkeypatch.setattr(pipeline, "refresh_fx", lambda: None)
    store.init()
    ago = lambda d: (datetime.now(timezone.utc) - timedelta(days=d, hours=1)).isoformat()
    batch, windows = [], []
    def fake(settings, known):
        windows.append(known.window)
        yield from (dict(j) for j in batch)
    monkeypatch.setattr(sources, "ALL", {"himalayas": fake})
    def job(source, n, days):
        return dict(source=source, url=f"https://e.com/{source}{n}", title=f"DevOps Engineer {n}", company=f"C{source}{n}", location="Europe",
                    description="Terraform" + LONG, posted=ago(days), pay=None)
    batch[:] = [job("Himalayas", n, 2) for n in range(14)] + [job("dev.bg", 1, 3), job("dev.bg", 2, 4)]
    pipeline.collect(CFG, "2027-01-04")
    groups = pipeline.top(CFG)
    assert [(s, len(j)) for s, j in groups] == [("dev.bg", 1), ("Himalayas", 10)]      # Bulgarian first, 10 each, 4 days is too old
    batch[:] = [job("Himalayas", 0, 2), job("Himalayas", 50, 0), job("Himalayas", 51, 2)]
    pipeline.collect(CFG, "2027-01-05")
    assert [j["title"] for j in flat(CFG)] == ["DevOps Engineer 50"]                     # only what is new since yesterday
    assert len(flat(CFG, older=True)) == 11
    pipeline.collect(CFG, "2027-01-09")
    assert windows == [3, 1, 4]                                                          # missed days are caught up


def test_upgrade_keeps_what_the_model_read(monkeypatch, tmp_path):
    import sqlite3
    path = str(tmp_path / "old.db"); monkeypatch.setattr(store, "PATH", path)
    con = sqlite3.connect(path); con.executescript(store.DDL.replace(", day TEXT);", ");"))
    now = datetime.now(timezone.utc)
    for n, (days, status) in enumerate([(1, "new"), (3, "new"), (10, "new"), (10, "applied")]):
        con.execute("INSERT INTO jobs(url,source,title,posted,status,facts,description,first_seen,last_seen,score) VALUES(?,?,?,?,?,?,?,?,?,1)",
                    (f"https://e/{n}", "Indeed", "x", (now - timedelta(days=days)).isoformat(), status, "{}", "d", now.isoformat(), now.isoformat()))
    con.execute("INSERT INTO sources VALUES('indeed',?,4,4,NULL)", (now.isoformat(),)); con.commit(); con.close()
    store.init(); store.init()
    assert len(flat(CFG)) == 2 and store.get("ok:indeed") == now.date().isoformat() == store.get("day")
    with store.db() as con:
        assert con.execute("SELECT count(*) FROM jobs WHERE status='applied' AND facts IS NOT NULL").fetchone()[0] == 1


def test_mail():
    body = """<a href="https://www.linkedin.com/comm/jobs/view/4012345678/?trackingId=a"><img></a><a href="https://www.linkedin.com/comm/jobs/view/4012345678/?x">DevOps Engineer</a>
    <a href="https://www.jobs.bg/job/8661683?utm=1">Senior DevOps Engineer</a><a href="https://evil.example/">x</a>"""
    assert [(j["url"], j["title"]) for j in sources.parse_alert(body, None)] == [
        ("https://www.linkedin.com/jobs/view/4012345678/", "DevOps Engineer"), ("https://www.jobs.bg/job/8661683", "Senior DevOps Engineer")]


LIST = """<html><body>{}</body></html>"""
CARD = """<div class=c><div><a href="/company/jobads/{0}/"></a></div><div><a href="/company/jobads/{0}/"></a><div><h6>{1}</h6><span>{2}</span></div><div>{3}</div></div></div>"""
DETAIL = """<html><body><a href="/company/{0}/#jobs">All</a><h6>Tech Stack / x</h6><p>VMware, PowerShell, Azure</p><h5>Кандидатура за позиция</h5>FORM</body></html>"""


@pytest.mark.skipif(not os.getenv("BROWSER_CHANNEL"), reason="needs a browser")
def test_devbg_in_a_real_browser():
    opened = []
    class Site(BaseHTTPRequestHandler):
        def log_message(self, *a): pass
        def do_GET(self):
            opened.append(self.path)
            if "/jobads/" in self.path:
                body = DETAIL.format("ict-strypes")
            else:
                body = LIST.format(CARD.format("ict-strypes-senior", "Senior DevOps Engineer", "25 дек.", "2 900 - 6 000 € B2B контракт")
                                   + CARD.format("x-ml", "Senior Data Streaming Engineer", "24 дек.", ""))
            body = body.encode()
            self.send_response(200); self.send_header("Content-Type", "text/html; charset=utf-8"); self.end_headers(); self.wfile.write(body)
    server = HTTPServer(("127.0.0.1", 0), Site)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    jobs = list(sources.devbg({"lists": [f"http://127.0.0.1:{server.server_port}/remote/"], "pages": 4, "max_details": 5}, pipeline.Known([], CFG, 400)))
    first = next(j for j in jobs if "DevOps" in j["title"])
    old = list(sources.devbg({"lists": [f"http://127.0.0.1:{server.server_port}/remote/"], "pages": 1, "max_details": 5}, pipeline.Known([], CFG, 0)))
    assert all(j["description"] == "" for j in old)                  # too old: the posting itself is not opened
    assert first["company"] == "Ict Strypes" and first["pay"] == (2900, 6000) and first["posted"].endswith("-12-25")
    assert "VMware" in first["description"] and "FORM" not in first["description"]
    assert len(jobs) == 2 and sum("/jobads/" in p for p in opened if "favicon" not in p) == 1     # irrelevant title: page never opened
