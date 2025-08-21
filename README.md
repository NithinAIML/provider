
# Doctor / Provider Extractor (Small App)

This is a compact Python app that discovers a provider directory starting from ANY hospital/clinic URL, extracts doctor information, and exports a CSV. It also **remembers** the best route per domain for faster future runs.

## Features
- Route discovery (BFS) with weighted link scoring: "find-a-doctor", "providers", "physicians", etc.
- Listing detection via heuristics; optional LLM check (OpenAI) for edge-cases.
- Extraction pipeline:
  - JSON-LD / Microdata (schema.org) if present
  - Heuristic card parsing (names, credentials, specialties, phone, address)
  - Profile-page enrichment (visits each profile URL when available)
- CSV export with consistent fields
- Domain **memory** in `doctors_cache.sqlite`

## Install
```bash
python -m venv .venv
source .venv/bin/activate  # Windows: .venv\Scripts\activate
pip install -r requirements.txt
playwright install
```

## Run
```bash
python doctors_extractor.py "https://www.slhn.org/" -o slhn_doctors.csv
```

Optional LLM assist for tricky pages:
```bash
export OPENAI_API_KEY=sk-...  # or use --openai-key
python doctors_extractor.py "https://example-hospital.org" -o doctors.csv --use-llm
```

## Output schema
CSV columns:
```
source_domain,profile_url,full_name,credentials,specialties,languages,phone,email,
npi,employment_status,accepting_new_patients,address_line1,address_line2,city,state,zip,
location_name,rating_value,rating_count
```

Notes:
- Multi-valued fields (specialties, languages) are `|`-delimited.
- Address parsing is best-effort; profiles usually contain structured blocks we parse.
- NPI validated with checksum when present on page.

## Tips
- Be respectful: honor robots.txt and Terms of Use.
- Rate-limited by design; adjust constants in the script if necessary.
- The recipe store auto-saves the discovered provider index route per domain.

## Known limitations
- Some directories require form submissions or JS-heavy filters; Playwright is used to render pages but sites vary.
- If a site hides details behind async API calls, you may need a site-specific plugin.
- LLM assist can help classify/extract edge-cases but is optional.

## License
MIT (adapt as you wish)
