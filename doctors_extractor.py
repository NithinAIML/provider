#!/usr/bin/env python3
"""
Doctor / Provider Extractor v2 (Windows-safe)
- Discovers provider/doctor directory or uses a --force-route
- Harvests ALL provider profile links from a listing (A–Z sitemap etc.)
- Visits each profile and extracts structured fields
- Exports CSV
- Remembers best route per domain in SQLite

Python 3.10+
"""

import asyncio
import csv
import json
import logging
import re
import sqlite3
import sys
import time
import urllib.parse as up
from dataclasses import dataclass, asdict
from datetime import datetime, timezone
from typing import Iterable, Optional

from selectolax.parser import HTMLParser
from extruct.jsonld import JsonLdExtractor
from playwright.async_api import async_playwright, Page, TimeoutError as PWTimeout

# ---------- Config ----------
DEFAULT_MAX_HOPS = 2
DEFAULT_MAX_PAGES = 200
DEFAULT_CONCURRENCY = 8
REQUEST_TIMEOUT = 25000  # ms
ROBOT_FRIENDLY_DELAY = 0.5
USER_AGENT = "DoctorFinderBot/1.1 (+contact: your-email@example.com)"

PROVIDER_TERMS = [
    r"find[- ]a[- ]doctor", r"providers?", r"doctors?", r"physicians?",
    r"care[- ]team", r"medical[- ]staff", r"directory", r"provider[- ]directory",
    r"specialt(y|ies)", r"clinicians?"
]
NEGATIVE_TERMS = [r"careers?", r"jobs?", r"billing", r"news", r"blog", r"events?",
                  r"privacy", r"terms", r"portal", r"foundation", r"volunteer"]

PROFILE_PATTERNS = [
    r"/providers?/", r"/physicians?/", r"/doctor/", r"/find[- ]a[- ]doctor/[-\w]+",
]

LINK_RE = re.compile("|".join(PROVIDER_TERMS), re.I)
NEG_RE  = re.compile("|".join(NEGATIVE_TERMS), re.I)
PROFILE_RE = re.compile("|".join(PROFILE_PATTERNS), re.I)

ZIP_RE   = re.compile(r"\b\d{5}(?:-\d{4})?\b")
STATE_RE = re.compile(r"\b(AL|AK|AS|AZ|AR|CA|CO|CT|DC|DE|FL|GA|GU|HI|IA|ID|IL|IN|KS|KY|LA|MA|MD|ME|MI|MN|MO|MP|MS|MT|NC|ND|NE|NH|NJ|NM|NV|NY|OH|OK|OR|PA|PR|RI|SC|SD|TN|TX|UT|VA|VI|VT|WA|WI|WV|WY)\b")
NPI_RE   = re.compile(r"\b\d{10}\b")

DEG_TOKENS = ["MD","DO","MBBS","PA","PA-C","NP","FNP","APRN","DNP","CNM","CRNA","DDS","DMD","PHD","MS"]

CSV_FIELDS = [
    "source_domain","profile_url","full_name","credentials","specialties","languages",
    "phone","email","npi","employment_status","accepting_new_patients",
    "address_line1","address_line2","city","state","zip","location_name","rating_value","rating_count"
]

# ---------- Utils ----------
def norm_space(x: str | None) -> str:
    return re.sub(r"\s+", " ", x or "").strip()

def join_list(xs: Iterable[str]) -> str:
    return "|".join(sorted({norm_space(x) for x in xs if norm_space(x)}))

def safe_urljoin(base: str, href: str) -> str:
    try: return up.urljoin(base, href)
    except Exception: return href

def domain_of(url: str) -> str:
    try: return up.urlparse(url).netloc.lower()
    except Exception: return ""

def now_iso() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")

def is_valid_npi(npi: str) -> bool:
    npi = re.sub(r"\D", "", npi)
    if len(npi) != 10: return False
    prefix = "80840" + npi[:-1]
    digits = [int(d) for d in prefix]
    s = 0; dbl = True
    for d in reversed(digits):
        if dbl:
            d *= 2
            if d > 9: d -= 9
        s += d; dbl = not dbl
    check = (10 - (s % 10)) % 10
    return check == int(npi[-1])

# ---------- Models ----------
@dataclass
class Doctor:
    source_domain: str = ""
    profile_url: str = ""
    full_name: str = ""
    credentials: str = ""
    specialties: str = ""
    languages: str = ""
    phone: str = ""
    email: str = ""
    npi: str = ""
    employment_status: str = ""
    accepting_new_patients: str = ""
    address_line1: str = ""
    address_line2: str = ""
    city: str = ""
    state: str = ""
    zip: str = ""
    location_name: str = ""
    rating_value: str = ""
    rating_count: str = ""

# ---------- Recipe memory ----------
class RecipeStore:
    def __init__(self, path: str = "doctors_cache.sqlite") -> None:
        self.conn = sqlite3.connect(path)
        cur = self.conn.cursor()
        cur.execute("""
            CREATE TABLE IF NOT EXISTS domains(
                domain TEXT PRIMARY KEY,
                recipe_json TEXT NOT NULL,
                last_ok TEXT
            )""")
        self.conn.commit()

    def get(self, domain: str) -> Optional[dict]:
        cur = self.conn.cursor()
        cur.execute("SELECT recipe_json FROM domains WHERE domain=?", (domain,))
        row = cur.fetchone()
        if not row: return None
        try: return json.loads(row[0])
        except json.JSONDecodeError: return None

    def upsert(self, domain: str, recipe: dict):
        cur = self.conn.cursor()
        cur.execute(
            "INSERT INTO domains(domain, recipe_json, last_ok) VALUES(?,?,?) "
            "ON CONFLICT(domain) DO UPDATE SET recipe_json=excluded.recipe_json, last_ok=excluded.last_ok",
            (domain, json.dumps(recipe), now_iso())
        )
        self.conn.commit()

# ---------- Navigation ----------
def score_link(text: str, href: str) -> int:
    score = 0
    if LINK_RE.search(text) or LINK_RE.search(href): score += 10
    if NEG_RE.search(text) or NEG_RE.search(href): score -= 6
    if re.search(r"/providers?(/|$)", href, re.I): score += 4
    if re.search(r"/find[- ]a[- ]doctor", href, re.I): score += 5
    if "/sitemap-providers" in href: score += 12
    return score

async def collect_links(page: Page, base_url: str) -> list[tuple[int,str]]:
    anchors = await page.locator("a").all()
    seen, out = set(), []
    base_dom = domain_of(base_url)
    for a in anchors:
        try:
            href = await a.get_attribute("href")
            text = await a.text_content()
        except Exception:
            continue
        if not href: continue
        href = href.strip()
        if href.startswith(("#","mailto:","tel:")): continue
        url = safe_urljoin(page.url, href)
        if domain_of(url) != base_dom: continue
        if url in seen: continue
        seen.add(url)
        out.append((score_link(text or "", href), url))
    out.sort(key=lambda x: -x[0])
    return out

def looks_like_listing(html: str) -> bool:
    if html.count("MD") + html.count("DO") > 8: return True
    if re.search(r"Find a Doctor|Provider Directory|Providers|Physicians|A-Z", html, re.I): return True
    if html.count("provider-card") >= 5 or html.count("doctor-card") >= 5: return True
    return False

def collect_provider_profile_links_from_html(html: str, base_url: str) -> list[str]:
    """Harvest any <a> that looks like a provider profile link."""
    doc = HTMLParser(html)
    links = []
    for a in doc.css("a[href]"):
        href = a.attributes.get("href","")
        if not href: continue
        if PROFILE_RE.search(href):
            links.append(safe_urljoin(base_url, href))
    # dedupe
    seen, out = set(), []
    for u in links:
        if u not in seen:
            seen.add(u)
            out.append(u)
    return out

async def discover_provider_route(page: Page, start_url: str, max_hops: int, max_pages: int) -> Optional[str]:
    visited, q, pages = set(), [(start_url,0)], 0
    while q and pages < max_pages:
        url, depth = q.pop(0)
        if url in visited or depth > max_hops: continue
        visited.add(url)
        try:
            await page.goto(url, wait_until="domcontentloaded", timeout=REQUEST_TIMEOUT)
            await page.wait_for_load_state("networkidle", timeout=REQUEST_TIMEOUT)
        except PWTimeout:
            continue
        await asyncio.sleep(ROBOT_FRIENDLY_DELAY); pages += 1
        html = await page.content()
        if looks_like_listing(html): return url
        # prioritize special routes on same domain
        base = f"{up.urlparse(url).scheme}://{up.urlparse(url).netloc}"
        for special in ["/sitemap-providers", "/find-a-doctor", "/providers"]:
            cand = safe_urljoin(base, special)
            if cand not in visited:
                q.insert(0, (cand, depth+1))  # try immediately
        for score, href in (await collect_links(page, start_url))[:50]:
            if href not in visited and score >= 0:
                q.append((href, depth+1))
    return None

# ---------- Extraction ----------
def extract_jsonld(html: str) -> list[dict]:
    out: list[dict] = []
    try:
        jex = JsonLdExtractor()
        out.extend(jex.extract(html) or [])
    except Exception:
        pass
    return out

def tokens_near_name(txt: str) -> tuple[str,str]:
    t = norm_space(txt)
    if "," in t:
        name, rest = t.split(",", 1)
        creds = [c.strip().upper() for c in re.split(r"[,\|/]+", rest) if c.strip().upper() in DEG_TOKENS or len(c.strip())<=5]
        return name.strip(), "|".join(creds)
    parts = t.split(); creds = []
    while parts and parts[-1].upper().strip(",") in DEG_TOKENS:
        creds.append(parts.pop(-1).upper().strip(","))
    return " ".join(parts), "|".join(reversed(creds))

def extract_addresses(text: str) -> dict:
    text = norm_space(text)
    city = state = zipc = ""
    mzip = ZIP_RE.search(text)
    if mzip:
        zipc = mzip.group(0)
        before = text[:mzip.start()]
        ms = re.search(r"([A-Za-z .'-]+),\s*(%s)\b" % STATE_RE.pattern, before)
        if ms:
            city = norm_space(ms.group(1)); state = ms.group(2)
    lines = [l.strip() for l in re.split(r"[;\n]|  ", text) if l.strip()]
    line1 = lines[0] if lines else ""
    return {"address_line1": line1, "address_line2": "", "city": city, "state": state, "zip": zipc}

def parse_card_nodes(html: str) -> list[HTMLParser]:
    doc = HTMLParser(html)
    nodes = doc.css("[class*='provider'],[class*='doctor'],[data-test*='provider'],[data-test*='doctor'],.card")
    out = []
    for n in nodes:
        name_el = n.css_first("h1, h2, h3, .name, .provider-name, .doctor-name, a")
        if not name_el: continue
        if len(norm_space(name_el.text()).split()) >= 2:
            out.append(n)
    return out[:400]

def grab_text(n, sels: list[str]) -> str:
    for s in sels:
        el = n.css_first(s)
        if el:
            tx = norm_space(el.text())
            if tx: return tx
    return ""

def find_profile_href(n, base_url: str) -> str:
    for a in n.css("a"):
        href = a.attributes.get("href","")
        if not href: continue
        if PROFILE_RE.search(href):
            return safe_urljoin(base_url, href)
    return ""

def parse_doctor_from_profile(html: str, url: str) -> Doctor:
    d = Doctor(source_domain=domain_of(url), profile_url=url)
    d = enrich_from_profile_html(d, html)
    # If still missing a name, try headers
    doc = HTMLParser(html)
    if not d.full_name:
        h = doc.css_first("h1, h2, .name, .provider-name, .doctor-name")
        if h:
            nm, cr = tokens_near_name(h.text())
            d.full_name, d.credentials = d.full_name or nm, d.credentials or cr
    # If JSON-LD exists, merge
    for b in extract_jsonld(html):
        merged = extract_from_jsonld_blob(b, d.source_domain, url)
        if merged and merged.full_name:
            for k in CSV_FIELDS:
                if getattr(d, k, "") == "":
                    setattr(d, k, getattr(merged, k, ""))
    return d

def extract_from_jsonld_blob(blob: dict, source_domain: str, profile_url: str) -> Optional[Doctor]:
    t = blob.get("@type", "")
    if isinstance(t, list): t = "|".join(t)
    if "Person" not in str(t) and "Physician" not in str(t) and "Doctor" not in str(t):
        return None
    name = blob.get("name","") or blob.get("givenName","")
    creds = ""
    hs = blob.get("honorificSuffix")
    if isinstance(hs, list): creds = "|".join(hs)
    elif isinstance(hs, str): creds = hs
    tel = blob.get("telephone",""); email = blob.get("email","")
    spec = blob.get("medicalSpecialty") or blob.get("specialty") or ""
    if isinstance(spec, list): spec = "|".join(spec)
    address = blob.get("address") or {}
    if isinstance(address, list) and address: address = address[0]
    addr1 = address.get("streetAddress","") if isinstance(address, dict) else ""
    city = address.get("addressLocality","") if isinstance(address, dict) else ""
    state = address.get("addressRegion","") if isinstance(address, dict) else ""
    zipc = address.get("postalCode","") if isinstance(address, dict) else ""
    npi = ""
    ident = blob.get("identifier")
    if isinstance(ident, list):
        for it in ident:
            if isinstance(it, dict) and str(it.get("propertyID","")).lower().startswith("npi"):
                npi = str(it.get("value",""))
    elif isinstance(ident, dict):
        if str(ident.get("propertyID","")).lower().startswith("npi"):
            npi = str(ident.get("value",""))
    return Doctor(
        source_domain=source_domain, profile_url=profile_url,
        full_name=norm_space(name), credentials=norm_space(creds),
        specialties=norm_space(spec), languages="", phone=norm_space(tel),
        email=norm_space(email), npi=norm_space(npi),
        address_line1=norm_space(addr1), city=norm_space(city),
        state=norm_space(state), zip=norm_space(zipc)
    )

def enrich_from_profile_html(d: Doctor, html: str) -> Doctor:
    doc = HTMLParser(html)
    if not d.full_name:
        h = doc.css_first("h1, .provider-name, .doctor-name, .name")
        if h:
            name, creds = tokens_near_name(h.text())
            d.full_name = d.full_name or name
            d.credentials = d.credentials or creds
    if not d.specialties:
        spec_el = doc.css_first("section:has(h2:matches(Specialt)), .specialties, .specialty")
        if spec_el:
            tags = [norm_space(x.text()) for x in spec_el.css("li, a, span")][:10]
            d.specialties = join_list([t for t in tags if t])
    if not d.phone:
        tel = doc.css_first("a[href^='tel:']")
        if tel:
            d.phone = norm_space(tel.text()) or tel.attributes.get("href","").replace("tel:","")
    if not d.email:
        mail = doc.css_first("a[href^='mailto:']")
        if mail:
            d.email = norm_space(mail.attributes.get("href","").replace("mailto:",""))
    if not (d.city and d.state and d.zip):
        for a in doc.css("address, .address, .location, .addr, [itemprop='address']")[:3]:
            text = norm_space(a.text())
            if ZIP_RE.search(text):
                ad = extract_addresses(text)
                d.address_line1 = d.address_line1 or ad["address_line1"]
                d.address_line2 = d.address_line2 or ad["address_line2"]
                d.city = d.city or ad["city"]
                d.state = d.state or ad["state"]
                d.zip = d.zip or ad["zip"]
                break
    if not d.npi:
        m = NPI_RE.search(html)
        if m and is_valid_npi(m.group(0)):
            d.npi = m.group(0)
    if not d.accepting_new_patients:
        if re.search(r"Accepting new patients", html, re.I): d.accepting_new_patients = "true"
        elif re.search(r"Not accepting new patients|Closed to new", html, re.I): d.accepting_new_patients = "false"
    if not d.employment_status:
        if re.search(r"Employed Provider", html, re.I): d.employment_status = "Employed Provider"
        elif re.search(r"Independent Provider", html, re.I): d.employment_status = "Independent Provider"
    if not d.languages:
        lang_sec = doc.css_first("section:has(h2:matches(Language)), .languages, .language")
        if lang_sec:
            langs = [norm_space(x.text()) for x in lang_sec.css("li, span, a")]
            d.languages = join_list(langs)
    if not d.rating_value or not d.rating_count:
        rv = doc.css_first("[itemprop='ratingValue'], .rating-value")
        rc = doc.css_first("[itemprop='ratingCount'], .rating-count")
        if rv: d.rating_value = norm_space(rv.text())
        if rc: d.rating_count = norm_space(rc.text())
    return d

# ---------- Scraper ----------
class Scraper:
    def __init__(self,
                 max_hops: int = DEFAULT_MAX_HOPS,
                 max_pages: int = DEFAULT_MAX_PAGES,
                 concurrency: int = DEFAULT_CONCURRENCY,
                 recipe_store: Optional[RecipeStore] = None,
                 force_route: Optional[str] = None,
                 all_profiles: bool = False,
                 max_profiles: int = 10000) -> None:
        self.max_hops = max_hops
        self.max_pages = max_pages
        self.sema = asyncio.Semaphore(concurrency)
        self.store = recipe_store or RecipeStore()
        self.force_route = force_route
        self.all_profiles = all_profiles
        self.max_profiles = max_profiles

    async def discover_or_reuse_route(self, page: Page, start_url: str) -> Optional[str]:
        if self.force_route:
            # Accept absolute URL or path
            if self.force_route.startswith("http"):
                return self.force_route
            base = f"{up.urlparse(start_url).scheme}://{up.urlparse(start_url).netloc}"
            return safe_urljoin(base, self.force_route)
        dom = domain_of(start_url)
        recipe = self.store.get(dom)
        if recipe and recipe.get("provider_index_route"):
            return safe_urljoin(start_url, recipe["provider_index_route"])
        route = await discover_provider_route(page, start_url, self.max_hops, self.max_pages)
        if route:
            self.store.upsert(dom, {"provider_index_route": up.urlparse(route).path})
        return route

    async def paginate_listing(self, page: Page) -> str:
        html = await page.content()
        for _ in range(10):
            btn = page.locator("text=Load more, text=More, .load-more, button[aria-label*='Load']").first
            try:
                if await btn.is_visible():
                    await btn.click()
                    await page.wait_for_load_state("networkidle")
                    await asyncio.sleep(0.5)
                    html = await page.content()
                else:
                    break
            except Exception:
                break
        return html

    async def fetch_profiles(self, urls: list[str], context) -> dict[str, str]:
        urls = urls[: self.max_profiles]
        async def fetch_one(u: str) -> tuple[str, Optional[str]]:
            async with self.sema:
                page = await context.new_page()
                page.set_default_timeout(REQUEST_TIMEOUT)
                try:
                    await page.goto(u, wait_until="domcontentloaded")
                    await page.wait_for_load_state("networkidle")
                    html = await page.content()
                    return u, html
                except Exception:
                    return u, None
                finally:
                    await page.close()
        tasks = [fetch_one(u) for u in urls]
        results = await asyncio.gather(*tasks, return_exceptions=False)
        out: dict[str, str] = {}
        for u, html in results:
            if html: out[u] = html
        return out

    async def extract_from_listing(self, page: Page, base_url: str, context) -> list[Doctor]:
        html = await self.paginate_listing(page)
        provider_links = collect_provider_profile_links_from_html(html, base_url)
        logging.info("Found %d profile links on listing", len(provider_links))

        docs: list[Doctor] = []

        if self.all_profiles and provider_links:
            profiles = await self.fetch_profiles(provider_links, context)
            for url, phtml in profiles.items():
                docs.append(parse_doctor_from_profile(phtml, url))
            return self._dedupe(docs)

        for node in parse_card_nodes(html):
            name_el = node.css_first("h1,h2,h3,.name,.provider-name,.doctor-name,a")
            name_text = norm_space(name_el.text()) if name_el else ""
            prof = find_profile_href(node, base_url)
            d = Doctor(source_domain=domain_of(base_url), profile_url=prof)
            if name_text:
                nm, cr = tokens_near_name(name_text)
                d.full_name, d.credentials = nm, cr
            docs.append(d)

        to_visit = list({u for u in ([d.profile_url for d in docs if d.profile_url] + provider_links) if u})
        logging.info("Visiting %d profile pages for enrichment", len(to_visit))
        if to_visit:
            profiles = await self.fetch_profiles(to_visit, context)
            by_url = {d.profile_url: d for d in docs if d.profile_url}
            for url, phtml in profiles.items():
                if url in by_url:
                    by_url[url] = enrich_from_profile_html(by_url[url], phtml)
                else:
                    docs.append(parse_doctor_from_profile(phtml, url))

        return self._dedupe(docs)

    def _dedupe(self, docs: list[Doctor]) -> list[Doctor]:
        seen = set(); uniq = []
        for d in docs:
            key = (d.full_name.lower(), (d.profile_url or "").lower())
            if d.full_name and key not in seen:
                seen.add(key); uniq.append(d)
        return uniq

    async def run(self, start_url: str) -> list[Doctor]:
        all_doctors: list[Doctor] = []
        async with async_playwright() as p:
            browser = await p.chromium.launch(headless=True)
            context = await browser.new_context(user_agent=USER_AGENT)
            page = await context.new_page()
            page.set_default_timeout(REQUEST_TIMEOUT)
            try:
                route = await self.discover_or_reuse_route(page, start_url)
                if not route:
                    logging.warning("Could not discover a provider directory route.")
                    return []
                await page.goto(route, wait_until="domcontentloaded")
                await page.wait_for_load_state("networkidle")
                await asyncio.sleep(0.3)
                docs = await self.extract_from_listing(page, route, context)
                all_doctors.extend(docs)
            finally:
                await context.close()
                await browser.close()
        return all_doctors

# ---------- CSV ----------
def write_csv(doctors: list[Doctor], out_path: str):
    with open(out_path, "w", encoding="utf-8", newline="") as f:
        w = csv.DictWriter(f, fieldnames=CSV_FIELDS)
        w.writeheader()
        for d in doctors:
            w.writerow({k: asdict(d).get(k, "") for k in CSV_FIELDS})

# ---------- CLI ----------
def parse_args(argv: list[str]):
    import argparse
    ap = argparse.ArgumentParser(description="Extract doctor/provider info from a website URL.")
    ap.add_argument("url", help="Starting URL (e.g., https://www.slhn.org/)")
    ap.add_argument("-o","--out", default="doctors.csv", help="Output CSV path")
    ap.add_argument("--max-hops", type=int, default=DEFAULT_MAX_HOPS)
    ap.add_argument("--max-pages", type=int, default=DEFAULT_MAX_PAGES)
    ap.add_argument("--concurrency", type=int, default=DEFAULT_CONCURRENCY)
    ap.add_argument("--force-route", default=None, help="Force a starting route (path or absolute URL). Example: /sitemap-providers")
    ap.add_argument("--all-profiles", action="store_true", help="Harvest all profile links on the listing and visit every profile.")
    ap.add_argument("--max-profiles", type=int, default=10000, help="Safety cap for profile pages to visit.")
    return ap.parse_args(argv)

async def main_async():
    args = parse_args(sys.argv[1:])
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s: %(message)s")
    url = args.url
    if not up.urlparse(url).scheme:
        url = "https://" + url
    store = RecipeStore()
    scraper = Scraper(max_hops=args.max_hops, max_pages=args.max_pages,
                      concurrency=args.concurrency, recipe_store=store,
                      force_route=args.force_route, all_profiles=args.all_profiles,
                      max_profiles=args.max_profiles)
    logging.info("Starting scrape for %s", url)
    t0 = time.time()
    doctors = await scraper.run(url)
    write_csv(doctors, args.out)
    logging.info("Wrote %d doctors → %s (%.1fs)", len(doctors), args.out, time.time()-t0)

def main():
    try:
        asyncio.run(main_async())
    except KeyboardInterrupt:
        pass

if __name__ == "__main__":
    main()
