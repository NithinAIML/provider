# #!/usr/bin/env python3
# # doctor_react_agent.py — v2.6 (fix: Person-only JSON-LD, slug name fallback, phone cleanup, incremental CSV)

# import asyncio, csv, json, os, re, sys, time, random, urllib.parse as up
# from dataclasses import dataclass, asdict
# from typing import Optional, List, Iterable
# from playwright.async_api import async_playwright, BrowserContext
# from selectolax.parser import HTMLParser

# # ---- Config ----
# USER_AGENT = "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/126.0.0.0 Safari/537.36"
# REQUEST_TIMEOUT = 45000
# ROBOT_DELAY = 0.5
# VISIT_SLEEP_MS = (600, 1100)     # give JS time to render
# DEFAULT_VISIT_LIMIT = 200
# MAX_PROFILES = 10000

# PRIORITY_ROUTES = [
#     "/sitemap-providers", "/providers", "/find-a-doctor", "/find-a-provider",
#     "/doctor-directory", "/our-doctors", "/physicians", "/care-team", "/directory"
# ]

# PROFILE_PATTERNS = [
#     r"/providers?/[^/?#]+", r"/physicians?/[^/?#]+", r"/doctor[s]?/[^/?#]+",
#     r"/provider/[^/?#]+", r"/physician/[^/?#]+",
#     r"/find[- ]a[- ]doctor/[^?#]+", r"/find[- ]a[- ]provider/[^?#]+",
#     r"/care[- ]team/[^/?#]+", r"/find-care/(doctor|provider)/[^/?#]+",
# ]
# PROFILE_RE = re.compile("|".join(PROFILE_PATTERNS), re.I)

# ZIP_RE     = re.compile(r"\b\d{5}(?:-\d{4})?\b")
# STATE_RE   = re.compile(r"\b(AL|AK|AS|AZ|AR|CA|CO|CT|DC|DE|FL|GA|GU|HI|IA|ID|IL|IN|KS|KY|LA|MA|MD|ME|MI|MN|MO|MP|MS|MT|NC|ND|NE|NH|NJ|NM|NV|NY|OH|OK|OR|PA|PR|RI|SC|SD|TN|TX|UT|VA|VI|VT|WA|WI|WV|WY)\b")
# PHONE_RE   = re.compile(r"(?:\+?1[\s\-\.])?(?:\(?\d{3}\)?[\s\-\.]?\d{3}[\s\-\.]?\d{4})")
# NPI_RE     = re.compile(r"\b\d{10}\b")
# DEG_TOKENS = {"MD","DO","MBBS","PA","PA-C","NP","FNP","APRN","DNP","CNM","CRNA","DDS","DMD","PHD","MS"}

# CSV_FIELDS = [
#     "source_domain","profile_url","full_name","credentials","specialties","languages",
#     "phone","email","npi","employment_status","accepting_new_patients",
#     "address_line1","address_line2","city","state","zip","location_name","rating_value","rating_count"
# ]

# # ---- Data ----
# @dataclass
# class Doctor:
#     source_domain: str = ""
#     profile_url: str = ""
#     full_name: str = ""
#     credentials: str = ""
#     specialties: str = ""
#     languages: str = ""
#     phone: str = ""
#     email: str = ""
#     npi: str = ""
#     employment_status: str = ""
#     accepting_new_patients: str = ""
#     address_line1: str = ""
#     address_line2: str = ""
#     city: str = ""
#     state: str = ""
#     zip: str = ""
#     location_name: str = ""
#     rating_value: str = ""
#     rating_count: str = ""

# # ---- Utils ----
# def norm(x: Optional[str]) -> str:
#     return re.sub(r"\s+"," ", x or "").strip()

# def join_list(xs: Iterable[str]) -> str:
#     return "|".join(sorted({norm(s) for s in xs if norm(s)}))

# def safe_urljoin(base: str, href: str) -> str:
#     try: return up.urljoin(base, href)
#     except Exception: return href

# def domain_of(url: str) -> str:
#     try: return up.urlparse(url).netloc.lower()
#     except Exception: return ""

# def tokens_near_name(txt: str):
#     t = norm(txt)
#     # reject generic headers
#     if re.fullmatch(r"(find a doctor|provider directory|providers?|physicians?)", t, re.I):
#         return "", ""
#     if "," in t:
#         name, rest = t.split(",",1)
#         creds = [c.strip().upper() for c in re.split(r"[,\|/]+", rest)
#                  if c.strip().upper() in DEG_TOKENS or len(c.strip())<=5]
#         return name.strip(), "|".join(creds)
#     parts = t.split()
#     creds = []
#     while parts and parts[-1].upper().strip(",") in DEG_TOKENS:
#         creds.append(parts.pop(-1).upper().strip(","))
#     name = " ".join(parts)
#     if re.fullmatch(r"(find a doctor|provider directory|providers?|physicians?)", name or "", re.I):
#         name = ""
#     return name, "|".join(reversed(creds))

# def looks_person_name(s: str) -> bool:
#     s = norm(s)
#     return bool(s and len(s.split()) >= 2 and not re.search(r"\b(Find a Doctor|Provider|Locations?)\b", s, re.I))

# def smart_name_from_slug(url: str) -> str:
#     slug = up.urlparse(url).path.split("/")[-1]
#     slug = re.sub(r"-\d{10}$", "", slug)  # strip trailing NPI digits
#     parts = [p for p in slug.split("-") if p and not p.isdigit()]
#     name = " ".join(w.capitalize() for w in parts if len(w) > 1)
#     return name if looks_person_name(name) else ""

# def clean_phone(s: str) -> str:
#     s = re.sub(r"(?i)\b(call|phone|tel|office)\b[: ]*", "", s)
#     m = PHONE_RE.search(s)
#     return norm(m.group(0)) if m else norm(s)

# def extract_addresses(text: str) -> dict:
#     text = norm(text)
#     city = state = zipc = ""
#     mzip = ZIP_RE.search(text)
#     if mzip:
#         zipc = mzip.group(0)
#         before = text[:mzip.start()]
#         ms = re.search(r"([A-Za-z .'-]+),\s*(%s)\b" % STATE_RE.pattern, before)
#         if ms:
#             city = norm(ms.group(1)); state = ms.group(2)
#     lines = [l.strip() for l in re.split(r"[\n;│]|  ", text) if l.strip()]
#     line1 = lines[0] if lines else ""
#     return {"address_line1": line1, "address_line2":"", "city": city, "state": state, "zip": zipc}

# # ---- HTML helpers ----
# def profile_links_from_html(html: str, base_url: str) -> List[str]:
#     doc = HTMLParser(html)
#     cand = []
#     for a in doc.css("a[href]"):
#         href = a.attributes.get("href","")
#         label = (a.text() or "").lower()
#         if href and (PROFILE_RE.search(href) or "profile" in label or "view profile" in label):
#             cand.append(safe_urljoin(base_url, href))
#     for node in doc.css("[data-profile-url]"):
#         cand.append(safe_urljoin(base_url, node.attributes.get("data-profile-url","")))
#     out, seen = [], set()
#     for u in cand:
#         if u and u not in seen:
#             seen.add(u); out.append(u)
#     return out

# def json_nodes_from_ld(html: str):
#     """Yield all JSON-LD nodes (objects) from script[type='application/ld+json']."""
#     doc = HTMLParser(html)
#     for s in doc.css('script[type*="ld+json"]'):
#         txt = s.text() or ""
#         try:
#             data = json.loads(txt)
#         except Exception:
#             # sometimes multiple JSON objects concatenated; try array-like extraction
#             for m in re.finditer(r"\{.*?\}", txt, re.S):
#                 try:
#                     yield json.loads(m.group(0))
#                 except Exception:
#                     pass
#             continue
#         # flatten
#         if isinstance(data, list):
#             for it in data: yield it
#         elif isinstance(data, dict):
#             # @graph may contain multiple nodes
#             if "@graph" in data and isinstance(data["@graph"], list):
#                 for it in data["@graph"]: yield it
#             else:
#                 yield data

# def jsonld_person_fields(html: str):
#     """Pick Person/Physician nodes only; ignore Organization."""
#     out = {}
#     for node in json_nodes_from_ld(html):
#         t = node.get("@type")
#         types = []
#         if isinstance(t, str): types = [t]
#         elif isinstance(t, list): types = [str(x) for x in t]
#         if not any(x.lower() in ("person","physician","doctor") for x in types):
#             continue  # skip non-person
#         name = node.get("name") or node.get("givenName")
#         if isinstance(name, str) and looks_person_name(name):
#             out["full_name"] = name
#         suff = node.get("honorificSuffix")
#         if isinstance(suff, list): suff = "|".join(suff)
#         if isinstance(suff, str): out["credentials"] = norm(suff)
#         tel = node.get("telephone")
#         if isinstance(tel, str): out["phone"] = clean_phone(tel)
#         spec = node.get("medicalSpecialty") or node.get("specialty")
#         if isinstance(spec, list): spec = "|".join([norm(str(x)) for x in spec])
#         if isinstance(spec, str): out["specialties"] = norm(spec)
#         addr = node.get("address")
#         if isinstance(addr, list) and addr: addr = addr[0]
#         if isinstance(addr, dict):
#             out["address_line1"] = norm(addr.get("streetAddress",""))
#             out["city"]  = norm(addr.get("addressLocality",""))
#             out["state"] = norm(addr.get("addressRegion",""))
#             out["zip"]   = norm(addr.get("postalCode",""))
#         ident = node.get("identifier")
#         if isinstance(ident, dict):
#             if str(ident.get("propertyID","")).lower().startswith("npi"):
#                 out["npi"] = str(ident.get("value",""))
#         if isinstance(ident, list):
#             for it in ident:
#                 if isinstance(it, dict) and str(it.get("propertyID","")).lower().startswith("npi"):
#                     out["npi"] = str(it.get("value",""))
#         # we only need the first good person block
#         if out.get("full_name"):
#             break
#     return out

# def extract_from_profile(url: str, html: str, text: str) -> Doctor:
#     d = Doctor(source_domain=domain_of(url), profile_url=url)

#     # 1) Person-only JSON-LD
#     j = jsonld_person_fields(html)
#     if j.get("full_name"): d.full_name = j["full_name"]
#     if j.get("credentials"): d.credentials = j["credentials"]
#     if j.get("specialties"): d.specialties = j["specialties"]
#     if j.get("phone"): d.phone = j["phone"]
#     for k in ("address_line1","city","state","zip","npi"):
#         if j.get(k): setattr(d, k, j[k])

#     # 2) DOM name (reject "Find a Doctor")
#     if not d.full_name:
#         doc = HTMLParser(html)
#         h = doc.css_first("h1, .provider-name, .doctor-name, [itemprop='name']")
#         if h:
#             nm, cr = tokens_near_name(h.text())
#             if looks_person_name(nm):
#                 d.full_name = nm
#                 d.credentials = d.credentials or cr

#     # 3) Meta/title fallback
#     if not d.full_name:
#         doc = HTMLParser(html)
#         mt = doc.css_first('meta[property="og:title"], meta[name="og:title"], meta[name="twitter:title"]')
#         title = (mt.attributes.get("content","") if mt else "") or (doc.css_first("title").text() if doc.css_first("title") else "")
#         nm, cr = tokens_near_name(title.split("|")[0].split("-")[0])
#         if looks_person_name(nm):
#             d.full_name = nm
#             d.credentials = d.credentials or cr

#     # 4) Slug fallback
#     if not d.full_name:
#         nm = smart_name_from_slug(url)
#         if looks_person_name(nm):
#             d.full_name = nm

#     # specialties from DOM or text
#     if not d.specialties:
#         doc = HTMLParser(html)
#         sec = doc.css_first("section:has(h2:matches(Specialt)), .specialties, .specialty, [itemprop='medicalSpecialty']")
#         if sec:
#             tags = [norm(x.text()) for x in sec.css("li, a, span, [itemprop='medicalSpecialty']")][:12]
#             d.specialties = join_list([t for t in tags if t])
#         else:
#             m = re.search(r"Specialties?\s*[:\n]+\s*([^\n]+)", text, re.I)
#             if m: d.specialties = norm(m.group(1))

#     # phone
#     if not d.phone:
#         doc = HTMLParser(html)
#         tel = doc.css_first("a[href^='tel:'], [itemprop='telephone']")
#         if tel:
#             d.phone = clean_phone(tel.text() or tel.attributes.get("href","").replace("tel:",""))
#         if not d.phone:
#             m = PHONE_RE.search(text)
#             if m: d.phone = norm(m.group(0))

#     # email
#     if not d.email:
#         doc = HTMLParser(html)
#         mail = doc.css_first("a[href^='mailto:'], [itemprop='email']")
#         if mail:
#             d.email = norm(mail.attributes.get("href","").replace("mailto:","")) or norm(mail.text())

#     # address
#     if not (d.city and d.state and d.zip):
#         doc = HTMLParser(html)
#         for a in doc.css("address, .address, .location, .addr, [itemprop='address']")[:3]:
#             txt = norm(a.text())
#             if ZIP_RE.search(txt):
#                 ad = extract_addresses(txt)
#                 d.address_line1 = d.address_line1 or ad["address_line1"]
#                 d.address_line2 = d.address_line2 or ad["address_line2"]
#                 d.city = d.city or ad["city"]
#                 d.state = d.state or ad["state"]
#                 d.zip = d.zip or ad["zip"]
#                 break
#         if not d.zip:
#             mzip = ZIP_RE.search(text)
#             if mzip:
#                 s = max(0, mzip.start()-120); e = min(len(text), mzip.end()+120)
#                 ad = extract_addresses(text[s:e])
#                 d.address_line1 = d.address_line1 or ad["address_line1"]
#                 d.address_line2 = d.address_line2 or ad["address_line2"]
#                 d.city = d.city or ad["city"]
#                 d.state = d.state or ad["state"]
#                 d.zip = d.zip or ad["zip"]

#     # NPI (fallback from URL or page)
#     if not d.npi:
#         m = re.search(r"-([0-9]{10})(?:$|[^0-9])", up.urlparse(url).path)
#         if m: d.npi = m.group(1)
#     if not d.npi:
#         m = NPI_RE.search(html)
#         if m: d.npi = m.group(0)

#     # accepting & employment
#     if re.search(r"Accepting new patients", html, re.I): d.accepting_new_patients = "true"
#     elif re.search(r"Not accepting new patients|Closed to new", html, re.I): d.accepting_new_patients = "false"
#     if re.search(r"Employed Provider", html, re.I): d.employment_status = "Employed Provider"
#     elif re.search(r"Independent Provider", html, re.I): d.employment_status = "Independent Provider"

#     return d

# def looks_empty(d: Doctor) -> bool:
#     return not looks_person_name(d.full_name or "")

# # ---- Agent ----
# class Agent:
#     def __init__(self, visit_limit: int = DEFAULT_VISIT_LIMIT):
#         self.visit_limit = visit_limit
#         self.harvested: List[str] = []
#         self.base = ""
#         self.static_dir_url = ""

#     async def run(self, start_url: str, out_csv: str):
#         async with async_playwright() as p:
#             browser = await p.chromium.launch(
#                 headless=True,
#                 args=["--disable-blink-features=AutomationControlled"]
#             )
#             context = await browser.new_context(
#                 user_agent=USER_AGENT,
#                 extra_http_headers={"Referer": start_url, "Accept-Language": "en-US,en;q=0.9"}
#             )
#             await context.add_init_script("Object.defineProperty(navigator, 'webdriver', {get: () => undefined});")
#             page = await context.new_page()
#             page.set_default_timeout(REQUEST_TIMEOUT)

#             base = f"{up.urlparse(start_url).scheme}://{up.urlparse(start_url).netloc}"
#             self.base = base
#             self.static_dir_url = safe_urljoin(base, "/sitemap-providers")

#             # open start and jump to a directory-like route
#             await page.goto(start_url, wait_until="domcontentloaded")
#             await page.wait_for_load_state("networkidle"); await asyncio.sleep(ROBOT_DELAY)
#             for route in ["/sitemap-providers"] + [r for r in PRIORITY_ROUTES if r != "/sitemap-providers"]:
#                 try:
#                     target = safe_urljoin(base, route)
#                     await page.goto(target, wait_until="domcontentloaded")
#                     await page.wait_for_load_state("networkidle"); await asyncio.sleep(ROBOT_DELAY)
#                     html = await page.content()
#                     if "/providers/" in html or "Provider Directory" in html or "A to Z" in html:
#                         break
#                 except Exception:
#                     continue

#             # harvest
#             html = await page.content()
#             links = profile_links_from_html(html, page.url)
#             self.harvested = links[:MAX_PROFILES]
#             print(f"[harvest] collected {len(self.harvested)} profile links")
#             print("[harvest] sample:", self.harvested[:5])

#             if not self.harvested:
#                 self._write_header(out_csv)
#                 print(f"[visit] wrote 0 rows to {out_csv}")
#                 await context.close(); await browser.close(); return

#             # smoke test (requires a person name)
#             ok = await self._smoke(context, self.harvested[0])
#             if not ok:
#                 await context.close(); await browser.close()
#                 # headful slow mode
#                 browser = await p.chromium.launch(headless=False, args=["--disable-blink-features=AutomationControlled"])
#                 context = await browser.new_context(
#                     user_agent=USER_AGENT,
#                     extra_http_headers={"Referer": start_url, "Accept-Language": "en-US,en;q=0.9"}
#                 )
#                 await context.add_init_script("Object.defineProperty(navigator, 'webdriver', {get: () => undefined});")
#                 page = await context.new_page()
#                 page.set_default_timeout(REQUEST_TIMEOUT)
#                 print("[mode] switched to HEADFUL")

#             # persistent tab, sequential visits
#             self._write_header(out_csv)
#             limit = min(self.visit_limit, len(self.harvested))
#             urls = self.harvested[:limit]
#             print(f"[visit] visiting {limit} profiles ...")
#             wrote = await self._visit_seq(context, urls, out_csv, domain_of(start_url))
#             print(f"[visit] wrote {wrote} rows to {out_csv}")

#             await context.close(); await browser.close()

#     async def _smoke(self, context: BrowserContext, url: str) -> bool:
#         p = await context.new_page()
#         p.set_default_timeout(REQUEST_TIMEOUT)
#         try:
#             await p.goto(url, wait_until="load")
#             try: await p.wait_for_load_state("networkidle")
#             except Exception: pass
#             await asyncio.sleep(random.uniform(*[x/1000 for x in VISIT_SLEEP_MS]))
#             html = await p.content()
#             text = await p.inner_text("body")
#             d = extract_from_profile(url, html, text)
#             ok = looks_person_name(d.full_name or "")
#             print(f"[smoke] {'OK' if ok else 'EMPTY'} name for {url} -> {repr(d.full_name)}")
#             return ok
#         except Exception:
#             return False
#         finally:
#             await p.close()

#     async def _visit_seq(self, context: BrowserContext, urls: List[str], out_csv: str, dom: str) -> int:
#         p = await context.new_page()
#         p.set_default_timeout(REQUEST_TIMEOUT)
#         wrote = 0
#         try:
#             for i, u in enumerate(urls, 1):
#                 try:
#                     await p.goto(u, wait_until="load")
#                     try: await p.wait_for_load_state("networkidle")
#                     except Exception: pass
#                     await asyncio.sleep(random.uniform(*[x/1000 for x in VISIT_SLEEP_MS]))
#                     html = await p.content()
#                     text = await p.inner_text("body")
#                     d = extract_from_profile(u, html, text)
#                     if not looks_empty(d):
#                         self._append(out_csv, d); wrote += 1
#                         if wrote <= 5:
#                             print(f"[row] {d.full_name} | {d.credentials} | {d.specialties} | {d.phone} | {d.city}, {d.state} {d.zip}")
#                 except Exception:
#                     pass
#                 await asyncio.sleep(random.uniform(0.10, 0.25))
#                 if i % 25 == 0:
#                     print(f"[progress] visited {i}/{len(urls)}")
#         finally:
#             await p.close()
#         return wrote

#     def _write_header(self, out_path: str):
#         base_dir = os.path.dirname(out_path) or "."
#         os.makedirs(base_dir, exist_ok=True)
#         if not os.path.exists(out_path):
#             with open(out_path, "w", encoding="utf-8", newline="") as f:
#                 csv.DictWriter(f, fieldnames=CSV_FIELDS).writeheader()

#     def _append(self, out_path: str, d: Doctor):
#         with open(out_path, "a", encoding="utf-8", newline="") as f:
#             w = csv.DictWriter(f, fieldnames=CSV_FIELDS)
#             w.writerow({k: asdict(d).get(k, "") for k in CSV_FIELDS})

# # ---- CLI ----
# def parse_args(argv: List[str]):
#     import argparse
#     ap = argparse.ArgumentParser(description="Doctor/Provider extractor (Person-only JSON-LD + slug fallback)")
#     ap.add_argument("url", help="Starting URL")
#     ap.add_argument("-o","--out", default="doctors.csv", help="Output CSV path")
#     ap.add_argument("--visit-limit", type=int, default=DEFAULT_VISIT_LIMIT, help="Max profiles to visit")
#     return ap.parse_args(argv)

# async def main_async():
#     args = parse_args(sys.argv[1:])
#     agent = Agent(visit_limit=args.visit_limit)
#     t0 = time.time()
#     print(f"[agent] starting on {args.url}")
#     await agent.run(args.url, args.out)
#     print(f"[agent] finished in {time.time()-t0:.1f}s")

# def main():
#     try:
#         asyncio.run(main_async())
#     except KeyboardInterrupt:
#         pass

# if __name__ == "__main__":
#     main()

#!/usr/bin/env python3
# doctor_react_agent.py — v2.7
# - SPA bootstrap: click "Use Current Location" on JS directories (e.g., MedStar)
# - Fallback: crawl /locations pages to harvest /doctors/... links
# - Robust profile parsing (Person-only JSON-LD + slug fallback)
# - Incremental CSV writes

import asyncio, csv, json, os, re, sys, time, random, urllib.parse as up
from dataclasses import dataclass, asdict
from typing import Optional, List, Iterable
from playwright.async_api import async_playwright, BrowserContext, Page
from selectolax.parser import HTMLParser

USER_AGENT = "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/126.0.0.0 Safari/537.36"
REQUEST_TIMEOUT = 45000
ROBOT_DELAY = 0.5
VISIT_SLEEP_MS = (600, 1100)
DEFAULT_VISIT_LIMIT = 200
MAX_PROFILES = 10000
LOC_FALLBACK_VISITS = 6  # how many /locations/* pages to scan if SPA yields 0

PRIORITY_ROUTES = [
    "/sitemap-providers", "/providers", "/find-a-doctor", "/find-a-provider",
    "/doctor-directory", "/our-doctors", "/physicians", "/care-team", "/directory",
    "/doctors"  # added
]

PROFILE_PATTERNS = [
    r"/providers?/[^/?#]+", r"/physicians?/[^/?#]+", r"/doctor[s]?/[^/?#]+",
    r"/provider/[^/?#]+", r"/physician/[^/?#]+",
    r"/find[- ]a[- ]doctor/[^?#]+", r"/find[- ]a[- ]provider/[^?#]+",
    r"/care[- ]team/[^/?#]+", r"/find-care/(doctor|provider)/[^/?#]+",
    r"/doctors/[^/?#]+"  # MedStar pattern
]
PROFILE_RE = re.compile("|".join(PROFILE_PATTERNS), re.I)

ZIP_RE     = re.compile(r"\b\d{5}(?:-\d{4})?\b")
STATE_RE   = re.compile(r"\b(AL|AK|AS|AZ|AR|CA|CO|CT|DC|DE|FL|GA|GU|HI|IA|ID|IL|IN|KS|KY|LA|MA|MD|ME|MI|MN|MO|MP|MS|MT|NC|ND|NE|NH|NJ|NM|NV|NY|OH|OK|OR|PA|PR|RI|SC|SD|TN|TX|UT|VA|VI|VT|WA|WI|WV|WY)\b")
PHONE_RE   = re.compile(r"(?:\+?1[\s\-\.])?(?:\(?\d{3}\)?[\s\-\.]?\d{3}[\s\-\.]?\d{4})")
NPI_RE     = re.compile(r"\b\d{10}\b")
DEG_TOKENS = {"MD","DO","MBBS","PA","PA-C","NP","FNP","APRN","DNP","CNM","CRNA","DDS","DMD","PHD","MS"}

CSV_FIELDS = [
    "source_domain","profile_url","full_name","credentials","specialties","languages",
    "phone","email","npi","employment_status","accepting_new_patients",
    "address_line1","address_line2","city","state","zip","location_name","rating_value","rating_count"
]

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

# ---------- utils
def norm(x: Optional[str]) -> str:
    return re.sub(r"\s+"," ", x or "").strip()

def join_list(xs: Iterable[str]) -> str:
    return "|".join(sorted({norm(s) for s in xs if norm(s)}))

def safe_urljoin(base: str, href: str) -> str:
    try: return up.urljoin(base, href)
    except Exception: return href

def domain_of(url: str) -> str:
    try: return up.urlparse(url).netloc.lower()
    except Exception: return ""

def tokens_near_name(txt: str):
    t = norm(txt)
    if re.fullmatch(r"(find a doctor|provider directory|providers?|physicians?)", t, re.I):
        return "", ""
    if "," in t:
        name, rest = t.split(",",1)
        creds = [c.strip().upper() for c in re.split(r"[,\|/]+", rest)
                 if c.strip().upper() in DEG_TOKENS or len(c.strip())<=5]
        return name.strip(), "|".join(creds)
    parts = t.split()
    creds = []
    while parts and parts[-1].upper().strip(",") in DEG_TOKENS:
        creds.append(parts.pop(-1).upper().strip(","))
    name = " ".join(parts)
    if re.fullmatch(r"(find a doctor|provider directory|providers?|physicians?)", name or "", re.I):
        name = ""
    return name, "|".join(reversed(creds))

def looks_person_name(s: str) -> bool:
    s = norm(s); return bool(s and len(s.split())>=2 and not re.search(r"\b(Find a Doctor|Provider|Locations?)\b", s, re.I))

def smart_name_from_slug(url: str) -> str:
    slug = up.urlparse(url).path.split("/")[-1]
    slug = re.sub(r"-\d{10}$", "", slug)
    parts = [p for p in slug.split("-") if p and not p.isdigit()]
    name = " ".join(w.capitalize() for w in parts if len(w) > 1)
    return name if looks_person_name(name) else ""

def clean_phone(s: str) -> str:
    s = re.sub(r"(?i)\b(call|phone|tel|office)\b[: ]*", "", s)
    m = PHONE_RE.search(s)
    return norm(m.group(0)) if m else norm(s)

def extract_addresses(text: str) -> dict:
    text = norm(text)
    city = state = zipc = ""
    mzip = ZIP_RE.search(text)
    if mzip:
        zipc = mzip.group(0)
        before = text[:mzip.start()]
        ms = re.search(r"([A-Za-z .'-]+),\s*(%s)\b" % STATE_RE.pattern, before)
        if ms:
            city = norm(ms.group(1)); state = ms.group(2)
    lines = [l.strip() for l in re.split(r"[\n;│]|  ", text) if l.strip()]
    line1 = lines[0] if lines else ""
    return {"address_line1": line1, "address_line2":"", "city": city, "state": state, "zip": zipc}

# ---------- harvest helpers
def profile_links_from_html(html: str, base_url: str) -> List[str]:
    doc = HTMLParser(html)
    cand = []
    for a in doc.css("a[href]"):
        href = a.attributes.get("href","")
        label = (a.text() or "").lower()
        if href and (PROFILE_RE.search(href) or "profile" in label or "view profile" in label):
            cand.append(safe_urljoin(base_url, href))
    for node in doc.css("[data-profile-url]"):
        cand.append(safe_urljoin(base_url, node.attributes.get("data-profile-url","")))
    out, seen = [], set()
    for u in cand:
        if u and u not in seen:
            seen.add(u); out.append(u)
    return out

async def spa_bootstrap_doctors(page: Page, base: str) -> List[str]:
    """Try to make SPA directories render results: click 'Use Current Location' or set any-distance."""
    print("[bootstrap] trying SPA location enable…")
    try:
        # Try the "Use Current Location" button
        btn = page.locator("text=Use Current Location")
        if await btn.count():
            await btn.first.click()
            try: await page.wait_for_load_state("networkidle")
            except: pass
            await asyncio.sleep(1.0)
    except: pass

    # Try selecting "any distance" if present
    try:
        anydist = page.locator("text=any distance")
        if await anydist.count():
            await anydist.first.click()
            await asyncio.sleep(0.5)
    except: pass

    # Wait a bit for results to mount
    await asyncio.sleep(1.2)
    html = await page.content()
    links = profile_links_from_html(html, page.url)
    if links:
        print(f"[bootstrap] got {len(links)} links after enabling location")
    return links

async def fallback_locations_harvest(context: BrowserContext, base: str, limit: int = 200) -> List[str]:
    """Crawl a few /locations pages to harvest /doctors/* links (works on MedStar)."""
    print("[fallback-locs] crawling /locations for provider links…")
    urls: List[str] = []
    visited: set = set()
    start = safe_urljoin(base, "/locations")
    p = await context.new_page()
    p.set_default_timeout(REQUEST_TIMEOUT)
    try:
        await p.goto(start, wait_until="domcontentloaded")
        try: await p.wait_for_load_state("networkidle")
        except: pass
        await asyncio.sleep(0.8)
        html = await p.content()
        urls += profile_links_from_html(html, p.url)

        # collect a few location pages and scan them
        doc = HTMLParser(html)
        loc_links = []
        for a in doc.css("a[href]"):
            href = a.attributes.get("href","")
            if href and "/locations/" in href:
                loc_links.append(safe_urljoin(p.url, href))
        # unique & cap
        seen = set(); loc_links = [u for u in loc_links if not (u in seen or seen.add(u))][:LOC_FALLBACK_VISITS]

        for u in loc_links:
            if u in visited: continue
            visited.add(u)
            try:
                await p.goto(u, wait_until="domcontentloaded")
                try: await p.wait_for_load_state("networkidle")
                except: pass
                await asyncio.sleep(0.6)
                html = await p.content()
                urls += profile_links_from_html(html, p.url)
                if len(urls) >= limit: break
            except: pass
    finally:
        await p.close()
    # uniquify
    seen = set(); out = []
    for u in urls:
        if u not in seen and "/doctors/" in u:
            seen.add(u); out.append(u)
    print(f"[fallback-locs] found {len(out)} doctor links")
    return out

# ---------- JSON-LD parsing
def json_nodes_from_ld(html: str):
    doc = HTMLParser(html)
    for s in doc.css('script[type*="ld+json"]'):
        txt = s.text() or ""
        try:
            data = json.loads(txt)
        except Exception:
            for m in re.finditer(r"\{.*?\}", txt, re.S):
                try:
                    yield json.loads(m.group(0))
                except Exception:
                    pass
            continue
        if isinstance(data, list):
            for it in data: yield it
        elif isinstance(data, dict):
            if "@graph" in data and isinstance(data["@graph"], list):
                for it in data["@graph"]: yield it
            else:
                yield data

def jsonld_person_fields(html: str):
    out = {}
    for node in json_nodes_from_ld(html):
        t = node.get("@type")
        types = []
        if isinstance(t, str): types = [t]
        elif isinstance(t, list): types = [str(x) for x in t]
        if not any(x.lower() in ("person","physician","doctor") for x in types):
            continue
        name = node.get("name") or node.get("givenName")
        if isinstance(name, str) and looks_person_name(name):
            out["full_name"] = name
        suff = node.get("honorificSuffix")
        if isinstance(suff, list): suff = "|".join(suff)
        if isinstance(suff, str): out["credentials"] = norm(suff)
        tel = node.get("telephone")
        if isinstance(tel, str): out["phone"] = clean_phone(tel)
        spec = node.get("medicalSpecialty") or node.get("specialty")
        if isinstance(spec, list): spec = "|".join([norm(str(x)) for x in spec])
        if isinstance(spec, str): out["specialties"] = norm(spec)
        addr = node.get("address")
        if isinstance(addr, list) and addr: addr = addr[0]
        if isinstance(addr, dict):
            out["address_line1"] = norm(addr.get("streetAddress",""))
            out["city"]  = norm(addr.get("addressLocality",""))
            out["state"] = norm(addr.get("addressRegion",""))
            out["zip"]   = norm(addr.get("postalCode",""))
        ident = node.get("identifier")
        if isinstance(ident, dict):
            if str(ident.get("propertyID","")).lower().startswith("npi"):
                out["npi"] = str(ident.get("value",""))
        if isinstance(ident, list):
            for it in ident:
                if isinstance(it, dict) and str(it.get("propertyID","")).lower().startswith("npi"):
                    out["npi"] = str(it.get("value",""))
        if out.get("full_name"): break
    return out

# ---------- profile extractor
def extract_from_profile(url: str, html: str, text: str) -> Doctor:
    d = Doctor(source_domain=domain_of(url), profile_url=url)
    j = jsonld_person_fields(html)
    for k in ("full_name","credentials","specialties","phone","address_line1","city","state","zip","npi"):
        if j.get(k): setattr(d, k, j[k])

    if not d.full_name:
        doc = HTMLParser(html)
        h = doc.css_first("h1, .provider-name, .doctor-name, [itemprop='name']")
        if h:
            nm, cr = tokens_near_name(h.text())
            if looks_person_name(nm):
                d.full_name = nm
                d.credentials = d.credentials or cr
    if not d.full_name:
        doc = HTMLParser(html)
        mt = doc.css_first('meta[property="og:title"], meta[name="og:title"], meta[name="twitter:title"]')
        title = (mt.attributes.get("content","") if mt else "") or (doc.css_first("title").text() if doc.css_first("title") else "")
        nm, cr = tokens_near_name(title.split("|")[0].split("-")[0])
        if looks_person_name(nm):
            d.full_name = nm; d.credentials = d.credentials or cr
    if not d.full_name:
        nm = smart_name_from_slug(url)
        if looks_person_name(nm): d.full_name = nm

    if not d.specialties:
        doc = HTMLParser(html)
        sec = doc.css_first("section:has(h2:matches(Specialt)), .specialties, .specialty, [itemprop='medicalSpecialty']")
        if sec:
            tags = [norm(x.text()) for x in sec.css("li, a, span, [itemprop='medicalSpecialty']")][:12]
            d.specialties = join_list([t for t in tags if t])
        else:
            m = re.search(r"Specialties?\s*[:\n]+\s*([^\n]+)", text, re.I)
            if m: d.specialties = norm(m.group(1))

    if not d.phone:
        doc = HTMLParser(html)
        tel = doc.css_first("a[href^='tel:'], [itemprop='telephone']")
        if tel: d.phone = clean_phone(tel.text() or tel.attributes.get("href","").replace("tel:",""))
        if not d.phone:
            m = PHONE_RE.search(text)
            if m: d.phone = norm(m.group(0))

    if not d.email:
        doc = HTMLParser(html)
        mail = doc.css_first("a[href^='mailto:'], [itemprop='email']")
        if mail: d.email = norm(mail.attributes.get("href","").replace("mailto:","")) or norm(mail.text())

    if not (d.city and d.state and d.zip):
        doc = HTMLParser(html)
        for a in doc.css("address, .address, .location, .addr, [itemprop='address']")[:3]:
            txt = norm(a.text())
            if ZIP_RE.search(txt):
                ad = extract_addresses(txt)
                d.address_line1 = d.address_line1 or ad["address_line1"]
                d.address_line2 = d.address_line2 or ad["address_line2"]
                d.city = d.city or ad["city"]
                d.state = d.state or ad["state"]
                d.zip = d.zip or ad["zip"]
                break
        if not d.zip:
            mzip = ZIP_RE.search(text)
            if mzip:
                s = max(0, mzip.start()-120); e = min(len(text), mzip.end()+120)
                ad = extract_addresses(text[s:e])
                d.address_line1 = d.address_line1 or ad["address_line1"]
                d.address_line2 = d.address_line2 or ad["address_line2"]
                d.city = d.city or ad["city"]
                d.state = d.state or ad["state"]
                d.zip = d.zip or ad["zip"]

    if not d.npi:
        m = re.search(r"-([0-9]{10})(?:$|[^0-9])", up.urlparse(url).path)
        if m: d.npi = m.group(1)
    if not d.npi:
        m = NPI_RE.search(html)
        if m: d.npi = m.group(0)

    if re.search(r"Accepting new patients", html, re.I): d.accepting_new_patients = "true"
    elif re.search(r"Not accepting new patients|Closed to new", html, re.I): d.accepting_new_patients = "false"
    if re.search(r"Employed Provider", html, re.I): d.employment_status = "Employed Provider"
    elif re.search(r"Independent Provider", html, re.I): d.employment_status = "Independent Provider"

    return d

def looks_empty(d: Doctor) -> bool:
    return not looks_person_name(d.full_name or "")

# ---------- Agent
class Agent:
    def __init__(self, visit_limit: int = DEFAULT_VISIT_LIMIT):
        self.visit_limit = visit_limit
        self.harvested: List[str] = []
        self.base = ""

    async def run(self, start_url: str, out_csv: str):
        async with async_playwright() as p:
            browser = await p.chromium.launch(
                headless=True,
                args=["--disable-blink-features=AutomationControlled"]
            )
            context = await browser.new_context(
                user_agent=USER_AGENT,
                geolocation={"latitude":38.9072,"longitude":-77.0369},  # DC
                permissions=["geolocation"],
                extra_http_headers={"Referer": start_url, "Accept-Language": "en-US,en;q=0.9"}
            )
            await context.add_init_script("Object.defineProperty(navigator, 'webdriver', {get: () => undefined});")
            page = await context.new_page()
            page.set_default_timeout(REQUEST_TIMEOUT)

            base = f"{up.urlparse(start_url).scheme}://{up.urlparse(start_url).netloc}"
            self.base = base

            # open start and try common routes
            await page.goto(start_url, wait_until="domcontentloaded")
            try: await page.wait_for_load_state("networkidle")
            except: pass
            await asyncio.sleep(ROBOT_DELAY)

            for route in PRIORITY_ROUTES:
                try:
                    target = safe_urljoin(base, route) if not start_url.endswith(route) else start_url
                    await page.goto(target, wait_until="domcontentloaded")
                    try: await page.wait_for_load_state("networkidle")
                    except: pass
                    await asyncio.sleep(ROBOT_DELAY)
                    html = await page.content()
                    links = profile_links_from_html(html, page.url)
                    if links:
                        self.harvested = links[:MAX_PROFILES]; break
                except: continue

            # if still nothing, try to enable SPA directories (e.g., MedStar)
            if not self.harvested:
                self.harvested = await spa_bootstrap_doctors(page, base)

            # if still nothing, crawl a few /locations pages
            if not self.harvested:
                self.harvested = await fallback_locations_harvest(context, base, limit=MAX_PROFILES)

            print(f"[harvest] collected {len(self.harvested)} profile links")
            print("[harvest] sample:", self.harvested[:5])

            if not self.harvested:
                self._write_header(out_csv)
                print(f"[visit] wrote 0 rows to {out_csv}")
                await context.close(); await browser.close(); return

            # visit (sequential, persistent tab)
            self._write_header(out_csv)
            limit = min(self.visit_limit, len(self.harvested))
            urls = self.harvested[:limit]
            wrote = await self._visit_seq(context, urls, out_csv, domain_of(start_url))
            print(f"[visit] wrote {wrote} rows to {out_csv}")

            await context.close(); await browser.close()

    async def _visit_seq(self, context: BrowserContext, urls: List[str], out_csv: str, dom: str) -> int:
        p = await context.new_page()
        p.set_default_timeout(REQUEST_TIMEOUT)
        wrote = 0
        try:
            for i, u in enumerate(urls, 1):
                try:
                    await p.goto(u, wait_until="load")
                    try: await p.wait_for_load_state("networkidle")
                    except: pass
                    await asyncio.sleep(random.uniform(*[x/1000 for x in VISIT_SLEEP_MS]))
                    html = await p.content()
                    text = await p.inner_text("body")
                    d = extract_from_profile(u, html, text)
                    if not looks_empty(d):
                        self._append(out_csv, d); wrote += 1
                        if wrote <= 5:
                            print(f"[row] {d.full_name} | {d.credentials} | {d.specialties} | {d.phone} | {d.city}, {d.state} {d.zip}")
                except Exception:
                    pass
                await asyncio.sleep(random.uniform(0.10, 0.25))
                if i % 25 == 0:
                    print(f"[progress] visited {i}/{len(urls)}")
        finally:
            await p.close()
        return wrote

    def _write_header(self, out_path: str):
        base_dir = os.path.dirname(out_path) or "."
        os.makedirs(base_dir, exist_ok=True)
        if not os.path.exists(out_path):
            with open(out_path, "w", encoding="utf-8", newline="") as f:
                csv.DictWriter(f, fieldnames=CSV_FIELDS).writeheader()

    def _append(self, out_path: str, d: Doctor):
        with open(out_path, "a", encoding="utf-8", newline="") as f:
            w = csv.DictWriter(f, fieldnames=CSV_FIELDS)
            w.writerow({k: asdict(d).get(k, "") for k in CSV_FIELDS})

# ---------- CLI
def parse_args(argv: List[str]):
    import argparse
    ap = argparse.ArgumentParser(description="Doctor/Provider extractor with SPA & locations fallback")
    ap.add_argument("url", help="Starting URL")
    ap.add_argument("-o","--out", default="doctors.csv", help="Output CSV path")
    ap.add_argument("--visit-limit", type=int, default=DEFAULT_VISIT_LIMIT, help="Max profiles to visit")
    return ap.parse_args(argv)

async def main_async():
    args = parse_args(sys.argv[1:])
    agent = Agent(visit_limit=args.visit_limit)
    t0 = time.time()
    print(f"[agent] starting on {args.url}")
    await agent.run(args.url, args.out)
    print(f"[agent] finished in {time.time()-t0:.1f}s")

def main():
    try:
        asyncio.run(main_async())
    except KeyboardInterrupt:
        pass

if __name__ == "__main__":
    main()
