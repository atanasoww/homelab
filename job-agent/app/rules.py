"""Deterministic rules: eligibility, pay, language and scoring. No network, no LLM."""
import html
import re
from datetime import datetime, timezone

from bs4 import BeautifulSoup

# ---------------------------------------------------------------- text

def clean(value) -> str:
    """HTML or plain text -> readable plain text."""
    text = str(value or "")
    if "<" in text or "&" in text:
        text = html.unescape(text)
        soup = BeautifulSoup(text, "html.parser")
        for tag in soup(["script", "style"]):
            tag.decompose()
        text = soup.get_text("\n")
    text = re.sub(r"[ \t\xa0]+", " ", text)
    return re.sub(r"\s*\n\s*", "\n", text).strip()


def fingerprint(company: str, title: str) -> str:
    title = re.sub(r"\(.*?\)|\[.*?\]", " ", title.lower())
    title = re.sub(r"\b(remote|m/f/d|m/w/d|f/m/d|all genders)\b", " ", title)
    norm = lambda s: re.sub(r"[^a-z0-9а-я]+", "", s)
    return f"{norm(company.lower())}|{norm(title)}"


# ---------------------------------------------------------------- eligibility

OPEN = re.compile(r"\b(worldwide|anywhere(?! (?:in|within) (?:the )?(?:us|u\.s|united|canada|uk))|global(ly)?|international|europe|european union|eu|eea|emea|bulgaria)\b", re.I)
EU = re.compile(
    r"\b(austria|belgium|croatia|cyprus|czechia|czech republic|denmark|estonia|finland|france|germany|deutschland|"
    r"greece|hungary|ireland|italy|latvia|lithuania|luxembourg|malta|netherlands|poland|portugal|romania|slovakia|"
    r"slovenia|spain|sweden|berlin|munich|hamburg|amsterdam|dublin|warsaw|madrid|barcelona|lisbon|paris|vienna)\b", re.I)
ELSEWHERE = re.compile(
    r"\b(usa?|u\.s\.a?|united states|north america|south america|americas|latam|latin america|canada|mexico|brazil|"
    r"argentina|colombia|chile|india|pakistan|philippines|vietnam|indonesia|singapore|japan|china|apac|asia|oceania|"
    r"australia|new zealand|africa|nigeria|kenya|south africa|israel|turkey|uk|united kingdom|england|scotland|"
    r"switzerland|ukraine|serbia)\b", re.I)

# "US" is matched with its capitals: in running text "us" is a pronoun.
_US = r"(?:the )?(?:US|U\.S\.|USA|U\.S\.A\.|United States|Canada|UK|United Kingdom)\b"
DENY = [re.compile(p) for p in (
    r"(?i:must|need to|required to|have to) (?i:be |currently |physically |permanently )*(?i:located|based|reside|residing|live|living) (?i:in|within) " + _US,
    r"(?i:authori[sz]ed|authori[sz]ation|eligible|right) to (?i:legally )?work (?i:in |within )" + _US,
    r"(?i:open|available|limited|restricted) (?i:only )?to (?i:candidates|applicants|residents|those|people)[^.\n]{0,40}(?i:in|of) " + _US,
    _US + r"[ -]+(?i:only|citizens?(?:hip)?|residents only|persons? only)",
    r"(?i:active|current|obtain and maintain)[^.\n]{0,30}(?i:security clearance)",
)]
ALLOW = re.compile(
    r"work from anywhere(?! (?:in|within))|anywhere in (the world|europe|the eu)|remote[ -]*(\(|-|–|in|within|across|from)? ?\(?(the )?"
    r"(eu\b|europe|emea|bulgaria|worldwide)|(based|located|reside|live|work) (anywhere )?(in|within|from) (the )?"
    r"(eu\b|europe|european union|emea|bulgaria)", re.I)


def eligibility(location, text: str) -> tuple[str, str]:
    """('yes' | 'maybe' | 'no', reason). The question: can he do this job from Bulgaria?"""
    loc = ", ".join(location) if isinstance(location, (list, tuple)) else str(location or "")
    if "bulgaria" in loc.lower():
        return "yes", "България е в списъка с локации"
    for pattern in DENY:
        hit = pattern.search(text)
        if hit:
            return "no", f"ограничение в текста: „{hit.group(0)[:80]}“"
    if OPEN.search(loc):
        return "yes", f"локация: {loc[:80]}"
    hit = ALLOW.search(text)
    if hit:
        return "yes", f"в текста: „{hit.group(0)[:80]}“"
    if EU.search(loc):
        return "maybe", f"само {loc[:60]}, питай дали наемат от България"
    if ELSEWHERE.search(loc):
        return "no", f"само за {loc[:60]}"
    return "maybe", "не пише от кои държави наемат"


LANGS = {"german": "немски", "deutsch": "немски", "french": "френски", "dutch": "нидерландски", "spanish": "испански",
         "italian": "италиански", "polish": "полски", "swedish": "шведски", "danish": "датски", "norwegian": "норвежки",
         "finnish": "фински", "czech": "чешки", "portuguese": "португалски", "romanian": "румънски",
         "hungarian": "унгарски", "japanese": "японски"}
_L = "|".join(LANGS)
LANG_REQ = re.compile(
    rf"(?:(?:fluen\w*|native|proficien\w*|business.level|excellent|verhandlungssicher\w*|flie(?:ß|ss)end\w*)"
    rf"(?: \w+){{0,3}} ({_L})\b)|(?:\b({_L})\w*[ ,(:–-]*(?:language )?(?:skills )?(?:level )?\(?(?:c1|c2|b2|fluent|native|required))", re.I)
SOFT = re.compile(r"nice to have|a plus|is a plus|advantage|bonus|preferred|optional|von vorteil|не е задължител", re.I)
FOREIGN = {"немски": r"\b(und|der|die|wir|mit|für|eine[rn]?|deine?|bei|sie)\b",
           "френски": r"\b(nous|vous|des|les|une|avec|votre|dans|pour)\b",
           "испански": r"\b(los|las|una|para|con|nuestro|experiencia|del)\b",
           "нидерландски": r"\b(het|een|wij|voor|jouw|zijn|met|van)\b",
           "полски": r"\b(oraz|jest|się|pracy|dla|doświadczenie)\b"}


def foreign_language(text: str) -> str | None:
    """A language other than Bulgarian/English that the job needs, if the text says so."""
    words = max(len(text.split()), 1)
    if words > 40:
        for name, pattern in FOREIGN.items():
            if len(re.findall(pattern, text, re.I)) / words > 0.08:
                return name
    for hit in LANG_REQ.finditer(text):
        line_start = text.rfind("\n", 0, hit.start()) + 1
        line_end = text.find("\n", hit.end())
        line = text[line_start: line_end if line_end > 0 else len(text)]
        if not SOFT.search(line[:400]):
            return LANGS[(hit.group(1) or hit.group(2)).lower()]
    return None


# ---------------------------------------------------------------- pay

FX = {"EUR": 1.0, "USD": 0.87, "GBP": 1.15, "CHF": 1.07, "PLN": 0.235, "CZK": 0.041, "RON": 0.196, "SEK": 0.092,
      "DKK": 0.134, "NOK": 0.086, "HUF": 0.0026, "CAD": 0.62, "AUD": 0.56}   # fallback; refreshed from the ECB
MONTHS = {"hourly": 160, "hour": 160, "daily": 21, "day": 21, "weekly": 4.333, "week": 4.333, "fortnightly": 2.167,
          "monthly": 1, "month": 1, "annual": 1 / 12, "yearly": 1 / 12, "year": 1 / 12, "annually": 1 / 12}


def eur_month(low, high, currency, period) -> tuple[int, int] | None:
    try:
        low, high = float(low or 0), float(high or 0)
    except (TypeError, ValueError):
        return None
    low, high = low or high, high or low
    rate, factor = FX.get((currency or "").upper()), MONTHS.get((period or "").lower())
    if not high or high != high or low != low or not rate or not factor:
        return None
    pair = round(low * rate * factor), round(high * rate * factor)
    return pair if 300 <= pair[1] <= 60000 else None


_NUM = r"(\d{1,3}(?:[ ,.]\d{3})+|\d+(?:\.\d+)?)\s?([kK])?"
_CUR = r"(€|\$|£|EUR|USD|GBP)"
RANGE = re.compile(rf"(?:{_CUR}\s?)?{_NUM}\s?(?:{_CUR})?\s?(?:-|–|—|to)\s?(?:{_CUR}\s?)?{_NUM}\s?(?:{_CUR})?")
PAY_WORD = re.compile(r"salary|compensation|pay\b|pay range|base|gross|remuneration|rate|заплата|контракт|нет[оа]|per (year|month|hour|annum)", re.I)
SYMBOL = {"€": "EUR", "$": "USD", "£": "GBP"}


def _amount(number: str, k) -> float:
    if re.fullmatch(r"\d{1,3}(?:[ ,.]\d{3})+", number):
        number = re.sub(r"[ ,.]", "", number)
    return float(number) * (1000 if k else 1)


def pay_from_text(text: str) -> tuple[int, int] | None:
    for hit in RANGE.finditer(text):
        cur1, n1, k1, cur2, cur3, n2, k2, cur4 = hit.groups()
        cur = cur1 or cur2 or cur3 or cur4
        around = text[max(0, hit.start() - 100): hit.end() + 60]
        if not cur or not PAY_WORD.search(around):
            continue
        low, high = _amount(n1, k1 or k2), _amount(n2, k2)
        if high < low:
            continue
        near = text[hit.end(): hit.end() + 40].lower()
        if re.search(r"hour|/ ?hr?\b", near):
            period = "hourly"
        elif re.search(r"month|месец|заплата|контракт", near):
            period = "monthly"
        elif high >= 20000:
            period = "annual"
        elif high >= 1500 and re.search(r"month|месец", around, re.I):
            period = "monthly"
        else:
            continue
        pay = eur_month(low, high, SYMBOL.get(cur, cur), period)
        if pay:
            return pay
    return None


# ---------------------------------------------------------------- score

def find_skills(text: str, cfg: dict) -> dict[str, str]:
    """{skill name: strong|learning|gap} for every configured skill named in the text."""
    found = {}
    for level, skills in cfg["profile"]["skills"].items():
        for name, aliases in skills.items():
            if any(re.search(rf"(?<![\w+]){re.escape(a)}(?![\w+])", text, re.I) for a in aliases):
                found[name] = level
    return found


def title_ok(title: str, cfg: dict) -> bool:
    return bool(re.search(cfg["titles"]["include"], title, re.I)) and not re.search(cfg["titles"]["exclude"], title, re.I)


def age_days(posted: str | None) -> int | None:
    if not posted:
        return None
    try:
        when = datetime.fromisoformat(posted)
    except ValueError:
        return None
    if when.tzinfo is None:
        when = when.replace(tzinfo=timezone.utc)
    return max(0, (datetime.now(timezone.utc) - when).days)


VALUE = {"strong": 1.0, "learning": 0.5, "gap": 0.0}


def score(job: dict, facts: dict | None, cfg: dict) -> dict:
    """100 = skills 35 + direction 25 + can work from Bulgaria 15 + pay 15 + experience 5 + freshness 5."""
    text = f"{job['title']}\n{job['description']}"
    skills = find_skills(text, cfg)
    if facts:   # the model only separates must-have from nice-to-have; it cannot add skills the text lacks
        must = find_skills("\n".join(facts.get("required_skills") or []), cfg)
        must = {k: v for k, v in must.items() if k in skills}
        if len(must) >= 2:
            skills = must
    # +1 neutral skill, so that a posting naming a single technology does not get a perfect score
    fit = (sum(VALUE[v] for v in skills.values()) + 0.5) / (len(skills) + 1)

    direction = next((w for w, p in cfg["direction"] if re.search(p, job["title"], re.I)), 0.3)
    place = {"yes": 1.0, "maybe": 0.4, "no": 0.0}[job["eligible"]]

    floor = cfg["pay"]["min_eur_month"]
    low, high = job.get("pay_low"), job.get("pay_high")
    pay = 0.25 if not high else 1.0 if low >= floor else 0.7 if high >= floor else 0.0

    years = (facts or {}).get("years_required")
    level = 0.6 if not years else 1.0 if years <= cfg["profile"]["years_experience"] else 0.2
    age = age_days(job.get("posted"))
    fresh = 0.4 if age is None else max(0.0, 1 - age / cfg["limits"]["max_age_days"])

    by = lambda lv: [k for k, v in skills.items() if v == lv]
    return {"total": round(35 * fit + 25 * direction + 15 * place + 15 * pay + 5 * level + 5 * fresh),
            "match": by("strong"), "learning": by("learning"), "missing": by("gap")}
