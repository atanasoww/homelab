"""One function per platform. Each yields dicts: source, url, title, company, location, description, posted, pay."""
import calendar
import email
import email.utils
import imaplib
import logging
import os
import re
import time
from datetime import date, datetime, timedelta, timezone
from urllib.parse import urljoin

import feedparser
import httpx
from bs4 import BeautifulSoup

from .rules import age_days, clean, eur_month, pay_from_text

log = logging.getLogger("job-agent")

UA = "job-agent/1.0 (personal job search)"
PAUSE = float(os.getenv("REQUEST_PAUSE", "1.5"))


def _get(url: str, **params):
    for attempt in range(3):
        r = httpx.get(url, params=params or None, headers={"User-Agent": UA}, timeout=60, follow_redirects=True)
        if r.status_code == 429 and attempt < 2:
            wait = r.headers.get("Retry-After", "")
            time.sleep(min(int(wait) if wait.isdigit() else 30, 120))
            continue
        r.raise_for_status()
        time.sleep(PAUSE)
        return r


def _iso(epoch) -> str | None:
    try:
        return datetime.fromtimestamp(int(epoch), timezone.utc).isoformat()
    except (TypeError, ValueError, OSError):
        return None


def _job(source, url, title, company="", location="", description="", posted=None, pay=None) -> dict:
    description = clean(description)
    return dict(source=source, url=url, title=clean(title), company=clean(company), location=location or "",
                description=description, posted=posted, pay=pay or pay_from_text(description))


def himalayas(cfg, known):
    seen = set()
    for q in cfg["queries"]:
        for scope in ({"worldwide": "true"}, {"country": "BG"}):
            for page in range(1, cfg["pages"] + 1):
                jobs = _get("https://himalayas.app/jobs/api/search", q=q, sort="recent", page=page, **scope).json()["jobs"]
                if not jobs:
                    break
                for j in jobs:
                    if j["guid"] in seen:
                        continue
                    seen.add(j["guid"])
                    yield _job("Himalayas", j.get("applicationLink") or j["guid"], j["title"], j.get("companyName"),
                               j.get("locationRestrictions") or "Worldwide", j.get("description") or j.get("excerpt"),
                               _iso(j.get("pubDate")),
                               eur_month(j.get("minSalary"), j.get("maxSalary"), j.get("currency"), j.get("salaryPeriod")))


def weworkremotely(cfg, known):
    for url in cfg["feeds"]:
        for e in feedparser.parse(_get(url).content).entries:
            company, sep, title = e.title.partition(": ")
            place = ", ".join(x for x in (e.get("region"), e.get("country")) if x)
            stamp = e.get("published_parsed")
            yield _job("We Work Remotely", e.link, title if sep else e.title, company if sep else "", place,
                       e.get("summary"), _iso(calendar.timegm(stamp)) if stamp else None)


def remoteok(cfg, known):
    for tag in cfg["tags"]:
        for j in _get("https://remoteok.com/api", tag=tag).json():
            if "position" not in j:      # the first element is a legal notice
                continue
            yield _job("Remote OK", j["url"], j["position"], j.get("company"), j.get("location"), j.get("description"),
                       j.get("date"), eur_month(j.get("salary_min"), j.get("salary_max"), "USD", "annual"))


def jobicy(cfg, known):
    for geo in cfg["geo"]:
        data = _get("https://jobicy.com/api/v2/remote-jobs", count=100, geo=geo, tag=cfg["tag"]).json()
        for j in data.get("jobs") or []:
            yield _job("Jobicy", j["url"], j["jobTitle"], j.get("companyName"), j.get("jobGeo"),
                       j.get("jobDescription") or j.get("jobExcerpt"), j.get("pubDate"),
                       eur_month(j.get("salaryMin"), j.get("salaryMax"), j.get("salaryCurrency"), j.get("salaryPeriod")))


def workingnomads(cfg, known):
    for j in _get("https://www.workingnomads.com/api/exposed_jobs/").json():
        yield _job("Working Nomads", j["url"], j["title"], j.get("company_name"), j.get("location"),
                   j.get("description"), j.get("pub_date"))


def arbeitnow(cfg, known):
    for page in range(1, cfg["pages"] + 1):
        rows = _get("https://www.arbeitnow.com/api/job-board-api", page=page).json().get("data") or []
        for j in rows:
            if j.get("remote"):
                yield _job("Arbeitnow", j["url"], j["title"], j.get("company_name"), f"{j.get('location')}, Germany",
                           j.get("description"), _iso(j.get("created_at")))
        if not rows:
            return


def indeed(cfg, known):
    from jobspy import scrape_jobs
    text = lambda v: "" if v is None or v != v else str(v)
    errors, count = [], 0
    for country in cfg["countries"]:
        for q in cfg["queries"]:
            try:
                rows = scrape_jobs(site_name=["indeed"], search_term=q, country_indeed=country, is_remote=True,
                                   results_wanted=cfg["results"], hours_old=(known.window + 1) * 24, verbose=0)
            except Exception as exc:                      # one blocked country must not lose the others
                errors.append(f"{country}: {exc}")
                break
            for j in rows.to_dict("records"):
                count += 1
                posted = text(j.get("date_posted"))
                yield _job("Indeed", j["job_url"], text(j.get("title")), text(j.get("company")),
                           f"{text(j.get('location'))}, {country}", text(j.get("description")), posted[:10] or None,
                           eur_month(text(j.get("min_amount")), text(j.get("max_amount")), text(j.get("currency")),
                                     text(j.get("interval"))))
            time.sleep(PAUSE * 2)
    if errors and not count:
        raise RuntimeError("; ".join(errors)[:300])


# ---------------------------------------------------------------- dev.bg (real browser)

BG_MONTHS = ["яну", "фев", "мар", "апр", "май", "юни", "юли", "авг", "сеп", "окт", "ное", "дек"]
CARDS_JS = """() => {
  const out = {};
  for (const a of document.querySelectorAll('a[href*="/company/jobads/"]')) {
    let box = a;
    while (box && !box.querySelector('h6')) box = box.parentElement;
    if (!box || box.querySelectorAll('h6').length > 1) continue;
    out[a.href] = {title: box.querySelector('h6').innerText, text: box.parentElement.innerText};
  }
  return out;
}"""


def bg_date(text: str, today: date | None = None) -> str | None:
    today = today or date.today()
    hit = re.search(r"\b(\d{1,2})\s+(" + "|".join(BG_MONTHS) + r")", text.lower())
    if not hit:
        return None
    try:
        found = date(today.year, BG_MONTHS.index(hit.group(2)) + 1, int(hit.group(1)))
    except ValueError:
        return None
    if found > today + timedelta(days=1):
        found = found.replace(year=today.year - 1)
    return found.isoformat()


def _page_text(page) -> str:
    text = "\n".join(f.locator("body").inner_text(timeout=15000) for f in page.frames if f.url.startswith("http"))
    start = text.find("Tech Stack")
    end = text.find("Кандидатура за позиция", max(start, 0))
    return text[max(start, 0): end if end > 0 and len(page.frames) == 1 else len(text)]


def devbg(cfg, known):
    from playwright.sync_api import Error as PlaywrightError, sync_playwright
    with sync_playwright() as p:
        browser = p.chromium.launch(channel=os.getenv("BROWSER_CHANNEL") or None)
        try:
            page = browser.new_page()
            cards = {}
            for base in cfg["lists"]:
                for n in range(1, cfg["pages"] + 1):
                    page.goto(base if n == 1 else urljoin(base, f"?_paged={n}"), wait_until="domcontentloaded")
                    fresh = {u: c for u, c in page.evaluate(CARDS_JS).items() if u not in cards}
                    if not fresh:
                        break
                    cards.update(fresh)
                    time.sleep(PAUSE)
            if not cards:
                raise RuntimeError("няма намерени обяви, вероятно страницата е променена или блокирана")
            details = 0
            for url, card in cards.items():
                item = dict(company=url.split("/jobads/")[1].split("-")[0].title(), location="Bulgaria",
                            posted=bg_date(card["text"]), pay=pay_from_text(re.sub(r"\s+", " ", card["text"])))
                age = age_days(item["posted"])
                if url in known or not known.wants(card["title"]) or (age or 0) > known.window:
                    yield _job("dev.bg", url, card["title"], description="", **item)
                    continue
                if details >= cfg["max_details"]:
                    continue
                details += 1
                try:
                    page.goto(url, wait_until="domcontentloaded")
                    company = page.locator('a[href*="/company/"][href$="/#jobs"]').first
                    if company.count():
                        item["company"] = (company.get_attribute("href") or "").removesuffix("/#jobs").split("/")[-1].replace("-", " ").title()
                    text = _page_text(page)
                except PlaywrightError as exc:         # one bad page must not lose the rest; it is retried next time
                    log.warning("dev.bg: %s: %s", url, str(exc)[:120])
                    continue
                yield _job("dev.bg", url, card["title"], description=text, **item)
                time.sleep(PAUSE)
        finally:
            browser.close()


# ---------------------------------------------------------------- e-mail alerts (LinkedIn, jobs.bg)

MAIL_LINKS = [("LinkedIn", re.compile(r"linkedin\.com/(?:comm/)?jobs/view/(?:[^/?]*-)?(\d+)"), "https://www.linkedin.com/jobs/view/{}/"),
              ("jobs.bg", re.compile(r"jobs\.bg/(?:en/)?job/(\d+)"), "https://www.jobs.bg/job/{}")]


def parse_alert(body: str, posted: str | None):
    best = {}
    for a in BeautifulSoup(body, "html.parser").find_all("a", href=True):
        for source, pattern, template in MAIL_LINKS:
            hit = pattern.search(a["href"])
            if hit:
                url, title = template.format(hit.group(1)), clean(a.get_text(" ")).split("\n")[0]
                if len(title) > len(best.get(url, (source, ""))[1]) and len(title) < 160:
                    best[url] = (source, title)
    for url, (source, title) in best.items():
        yield _job(source, url, title, posted=posted)


def email_alerts(cfg, known):
    host, user, password = (os.getenv(k) for k in ("IMAP_HOST", "IMAP_USER", "IMAP_PASSWORD"))
    if not (host and user and password):
        raise RuntimeError("липсват IMAP_HOST, IMAP_USER или IMAP_PASSWORD в .env")
    since = (date.today() - timedelta(days=cfg["days"])).strftime("%d-%b-%Y")
    with imaplib.IMAP4_SSL(host) as box:
        box.login(user, password)
        box.select("INBOX", readonly=True)
        for sender in cfg["senders"]:
            _, found = box.search(None, "SINCE", since, "FROM", f'"{sender}"')
            for num in found[0].split():
                _, data = box.fetch(num, "(BODY.PEEK[])")
                msg = email.message_from_bytes(data[0][1])
                stamp = email.utils.parsedate_to_datetime(msg["Date"]).isoformat() if msg["Date"] else None
                for part in msg.walk():
                    if part.get_content_type() == "text/html":
                        body = part.get_payload(decode=True).decode(part.get_content_charset() or "utf-8", "replace")
                        yield from parse_alert(body, stamp)


# dev.bg goes first: a job found on several platforms stays with the first one
ALL = {"devbg": devbg, "himalayas": himalayas, "weworkremotely": weworkremotely, "remoteok": remoteok, "jobicy": jobicy,
       "workingnomads": workingnomads, "arbeitnow": arbeitnow, "indeed": indeed, "email": email_alerts}
