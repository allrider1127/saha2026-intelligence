"""
SAHA 2026 Intelligence Agent — v4 (Qwen + Context Isolation)
=============================================================
State-persistent, crash-safe, thermally-throttled researcher.
Processes companies LIFO (latest first), saves after every firm.
Kill switch: Ctrl+C / Ctrl+Z cleanly exports and exits.
"""

import asyncio
import csv
import json
import os
import re
import signal
import sqlite3
import sys
import time
import warnings
from urllib.parse import quote_plus
from urllib.request import Request, urlopen

# ── Global shutdown flag ────────────────────────────────────────────
_SHUTDOWN_REQUESTED = False


def _handle_kill_signal(signum, frame):
    """Handle Ctrl+C / Ctrl+Z / SIGTERM gracefully."""
    global _SHUTDOWN_REQUESTED
    sig_name = signal.Signals(signum).name
    print(f"\n🛑 [{sig_name}] Kill switch activated — finishing current firm and exiting...", flush=True)
    _SHUTDOWN_REQUESTED = True

import ollama
import pandas as pd
from playwright.async_api import async_playwright

warnings.filterwarnings("ignore", message="(?i).*renamed.*ddgs.*")

# ── Config ──────────────────────────────────────────────────────────
INPUT_LIST = "istanbul_official_firms.txt"
EXCEL_DATA = "saha2026co.xlsx"
DB_FILE = "saha_intelligence.db"
FINAL_CSV = "KOR_Intelligence_Final.csv"
FINAL_TXT = "internship_targets.txt"
OLLAMA_HOST = os.getenv("OLLAMA_HOST", "http://host.docker.internal:11434")
MODEL_NAME = os.getenv("OLLAMA_MODEL", "qwen2.5-coder:7b")
THERMAL_SLEEP = float(os.getenv("THERMAL_SLEEP", "0.5"))

client = ollama.Client(host=OLLAMA_HOST)

# ── Turkish normalization ───────────────────────────────────────────
ISTANBUL_DISTRICTS = {
    "adalar", "arnavutkoy", "arnavutköy", "atasehir", "ataşehir", "avcilar",
    "avcılar", "bagcilar", "bağcılar", "bahcelievler", "bahçelievler",
    "bakirkoy", "bakırköy", "basaksehir", "başakşehir", "bayrampasa",
    "bayrampaşa", "besiktas", "beşiktaş", "beykoz", "beylikduzu",
    "beylikdüzü", "beyoglu", "beyoğlu", "buyukcekmece", "büyükçekmece",
    "catalca", "çatalca", "cekmekoy", "çekmeköy", "esenler", "esenyurt",
    "eyupsultan", "eyüpsultan", "fatih", "gaziosmanpasa", "gaziosmanpaşa",
    "gungoren", "güngören", "kadikoy", "kadıköy", "kagithane", "kağıthane",
    "kartal", "kucukcekmece", "küçükçekmece", "maltepe", "pendik",
    "sancaktepe", "sariyer", "sarıyer", "silivri", "sile", "şile", "sisli",
    "şişli", "sultanbeyli", "sultangazi", "tuzla", "umraniye", "ümraniye",
    "uskudar", "üsküdar", "zeytinburnu", "maslak", "ikitelli",
}
FATIH_NEARBY = {
    "fatih", "beyoglu", "beyoğlu", "sisli", "şişli", "besiktas", "beşiktaş",
    "zeytinburnu", "eyupsultan", "eyüpsultan", "bayrampasa", "bayrampaşa",
    "kagithane", "kağıthane", "bakirkoy", "bakırköy",
}
FAR_DISTRICTS = {
    "sile", "şile", "silivri", "catalca", "çatalca", "tuzla", "beylikduzu",
    "beylikdüzü", "buyukcekmece", "büyükçekmece", "arnavutkoy", "arnavutköy",
}
BLOCKED_CITIES = ("ankara", "izmir", "eskişehir", "eskisehir", "gebze", "kocaeli", "bursa")
HARD_ENTRY = {
    "baykar", "aselsan", "roketsan", "havelsan", "tai", "tusas", "tüsaş",
    "tei", "bmc", "fnss", "otokar", "stm", "mke",
}


def normalize_turkish(text):
    if not text:
        return ""
    return str(text).replace("İ", "i").replace("I", "ı").lower().strip()


def is_istanbul(text):
    n = normalize_turkish(text)
    if "istanbul" in n:
        return True
    return any(normalize_turkish(d) in n for d in ISTANBUL_DISTRICTS)


def is_blocked(text):
    n = normalize_turkish(text)
    return any(normalize_turkish(c) in n for c in BLOCKED_CITIES)


# ── SQLite helpers ──────────────────────────────────────────────────
def init_db():
    conn = sqlite3.connect(DB_FILE)
    conn.execute("PRAGMA journal_mode=WAL")
    conn.execute("""
        CREATE TABLE IF NOT EXISTS exhibitors (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            company_name TEXT UNIQUE,
            excel_context TEXT DEFAULT '',
            web_context TEXT DEFAULT '',
            website_url TEXT DEFAULT '',
            ai_decision TEXT DEFAULT 'PENDING',
            tech_stack TEXT DEFAULT '',
            pitch_hook TEXT DEFAULT '',
            location_status TEXT DEFAULT '',
            location_proximity TEXT DEFAULT '',
            entry_accessibility TEXT DEFAULT '',
            relevance_score REAL DEFAULT 0,
            location_score REAL DEFAULT 0,
            status_confidence REAL DEFAULT 0,
            accessibility_score REAL DEFAULT 0,
            overall_score REAL DEFAULT 0,
            source_url TEXT DEFAULT '',
            evidence_snippet TEXT DEFAULT '',
            search_query TEXT DEFAULT '',
            processed_at TEXT DEFAULT ''
        )
    """)
    conn.commit()
    return conn


def populate_db(conn):
    """Load firms from txt, dedup, INSERT OR IGNORE into DB."""
    if not os.path.exists(INPUT_LIST):
        print(f"❌ Missing {INPUT_LIST}. Run heartbeat scraper first.")
        return 0
    with open(INPUT_LIST, "r", encoding="utf-8") as f:
        raw = [line.strip() for line in f if line.strip() and not line.startswith("---")]
    unique = list(dict.fromkeys(raw))  # preserve order, deduplicate
    inserted = 0
    for name in unique:
        try:
            conn.execute("INSERT OR IGNORE INTO exhibitors (company_name) VALUES (?)", (name,))
            inserted += 1
        except sqlite3.IntegrityError:
            pass
    conn.commit()
    total = conn.execute("SELECT COUNT(*) FROM exhibitors").fetchone()[0]
    pending = conn.execute("SELECT COUNT(*) FROM exhibitors WHERE ai_decision='PENDING'").fetchone()[0]
    print(f"📊 DB: {total} total firms, {pending} PENDING, {total - pending} already done")
    return pending


def get_pending_lifo(conn):
    """Return pending firms in LIFO order (latest first)."""
    rows = conn.execute(
        "SELECT id, company_name FROM exhibitors WHERE ai_decision='PENDING' ORDER BY id DESC"
    ).fetchall()
    return rows


def save_result(conn, row_id, data):
    """Immediately persist one firm's results."""
    conn.execute("""
        UPDATE exhibitors SET
            excel_context=?, web_context=?, website_url=?,
            ai_decision=?, tech_stack=?, pitch_hook=?,
            location_status=?, location_proximity=?, entry_accessibility=?,
            relevance_score=?, location_score=?, status_confidence=?,
            accessibility_score=?, overall_score=?,
            source_url=?, evidence_snippet=?, search_query=?,
            processed_at=?
        WHERE id=?
    """, (
        data.get("excel_context", "")[:2000],
        data.get("web_context", "")[:2000],
        data.get("website_url", ""),
        data["ai_decision"],
        data.get("tech_stack", ""),
        data.get("pitch_hook", ""),
        data.get("location_status", ""),
        data.get("location_proximity", ""),
        data.get("entry_accessibility", ""),
        data.get("relevance_score", 0),
        data.get("location_score", 0),
        data.get("status_confidence", 0),
        data.get("accessibility_score", 0),
        data.get("overall_score", 0),
        data.get("source_url", ""),
        data.get("evidence_snippet", "")[:1500],
        data.get("search_query", ""),
        time.strftime("%Y-%m-%d %H:%M:%S"),
        row_id,
    ))
    conn.commit()


# ── Excel context ───────────────────────────────────────────────────
def load_excel():
    if not os.path.exists(EXCEL_DATA):
        print(f"⚠️ No Excel file ({EXCEL_DATA}), running without enrichment.")
        return None
    return pd.read_excel(EXCEL_DATA)


def get_excel_context(df, firm):
    """Pull Faaliyet Alanı + Hakkında + Web Sitesi for a firm from Excel."""
    if df is None:
        return "", ""
    match = df[
        df.iloc[:, 0].astype(str).str.strip().str.contains(
            re.escape(firm.strip()), case=False, na=False
        )
    ]
    # Prefer Turkish firms
    if "Ülke" in df.columns and not match.empty:
        tr = match[match["Ülke"].astype(str).str.contains("Türkiye", case=False, na=False)]
        if not tr.empty:
            match = tr
    if match.empty:
        return "", ""
    row = match.iloc[0]
    parts = []
    for col in ["Faaliyet Alanı", "Hakkında (TR)"]:
        if col in row.index and pd.notna(row[col]):
            parts.append(str(row[col]).strip())
    context = " ".join(parts)
    website = str(row.get("Web Sitesi", "")).strip() if "Web Sitesi" in row.index else ""
    if website in ("nan", "None", ""):
        website = ""
    return context, website


# ── Location verification via company website + Nominatim ───────────
async def scrape_company_contact_page(page, base_url):
    """Visit a company website and look for address/contact info."""
    if not base_url or not base_url.startswith("http"):
        return ""
    try:
        await page.goto(base_url, wait_until="domcontentloaded", timeout=12000)
        await asyncio.sleep(0.5)
        # Try to find contact/about/iletisim links
        contact_links = await page.evaluate("""
            () => {
                const keywords = ['contact', 'iletisim', 'iletişim', 'about', 'hakkimizda',
                                  'hakkımızda', 'adres', 'address', 'location', 'konum'];
                const links = Array.from(document.querySelectorAll('a[href]'));
                const matches = [];
                for (const a of links) {
                    const href = (a.getAttribute('href') || '').toLowerCase();
                    const text = (a.innerText || '').toLowerCase();
                    if (keywords.some(k => href.includes(k) || text.includes(k))) {
                        let full = a.href;
                        if (full && !matches.includes(full)) matches.push(full);
                    }
                    if (matches.length >= 2) break;
                }
                return matches;
            }
        """)
        # Also grab footer text from main page
        footer_text = await page.evaluate("""
            () => {
                const footer = document.querySelector('footer');
                return footer ? footer.innerText.trim().substring(0, 1500) : '';
            }
        """)
        all_text = [footer_text]
        for link in (contact_links or [])[:2]:
            try:
                await page.goto(link, wait_until="domcontentloaded", timeout=10000)
                await asyncio.sleep(0.4)
                body = await page.evaluate("""
                    () => {
                        const main = document.querySelector('main, article, .content, #content');
                        return main ? main.innerText.trim().substring(0, 2000)
                                    : document.body.innerText.trim().substring(0, 2000);
                    }
                """)
                all_text.append(body or "")
            except Exception:
                continue
        return " ".join(all_text).strip()[:3000]
    except Exception:
        return ""


def nominatim_verify(company_name, address_fragment=""):
    """Geocode via Nominatim. Returns 'ISTANBUL', 'BLOCKED', or 'UNKNOWN'."""
    try:
        query = f"{company_name} {address_fragment} Turkey".strip()
        url = (
            "https://nominatim.openstreetmap.org/search"
            f"?q={quote_plus(query)}&format=jsonv2&addressdetails=1&limit=3"
        )
        req = Request(url, headers={"User-Agent": "saha2026-scout/2.0"})
        with urlopen(req, timeout=8) as resp:
            data = json.loads(resp.read().decode("utf-8"))
        if not data:
            return "UNKNOWN"
        for item in data:
            addr = item.get("address", {}) or {}
            blob = " ".join([
                str(addr.get("city", "")), str(addr.get("town", "")),
                str(addr.get("state", "")), str(addr.get("county", "")),
                str(item.get("display_name", "")),
            ])
            if is_blocked(blob):
                return "BLOCKED"
            if is_istanbul(blob):
                return "ISTANBUL"
        return "UNKNOWN"
    except Exception:
        return "UNKNOWN"


def infer_location(excel_ctx, web_text, website_text, company_name):
    """Combine all signals to determine location status."""
    combined = normalize_turkish(f"{excel_ctx} {web_text} {website_text}")
    # Check company website text for address signals
    if is_blocked(combined):
        return "NON_ISTANBUL"
    if is_istanbul(combined):
        return "VERIFIED_ISTANBUL"
    # Fallback: Nominatim geocoding
    geo = nominatim_verify(company_name)
    if geo == "ISTANBUL":
        return "VERIFIED_ISTANBUL"
    if geo == "BLOCKED":
        return "NON_ISTANBUL"
    return "AMBIGUOUS"


# ── DDG search (with strict timeout) ───────────────────────────────
async def safe_ddg_search(company_name):
    """Search DDG with a 5s timeout. Returns snippets list + source URL."""
    query = f"{company_name} Turkey defense aerospace manufacturing products"
    try:
        from ddgs import DDGS
        loop = asyncio.get_event_loop()
        def _search():
            snippets, urls = [], []
            with DDGS() as ddgs:
                for r in ddgs.text(query, max_results=3):
                    body = str(r.get("body", "")).strip()
                    href = str(r.get("href", "")).strip()
                    if body:
                        snippets.append(body)
                    if href and href not in urls:
                        urls.append(href)
                    if len(urls) >= 2:
                        break
            return snippets, urls
        snippets, urls = await asyncio.wait_for(
            loop.run_in_executor(None, _search), timeout=8.0
        )
        return snippets, urls, query
    except asyncio.TimeoutError:
        print("    ⏱️ DDG timeout", flush=True)
        return [], [], query
    except Exception as e:
        print(f"    ⚠️ DDG error: {str(e)[:60]}", flush=True)
        return [], [], query


# ── Ollama with regex JSON recovery ─────────────────────────────────
def parse_slm_json(raw_text):
    """Try direct JSON parse, then regex recovery."""
    if not raw_text:
        return None
    # Direct
    try:
        return json.loads(raw_text.strip())
    except (json.JSONDecodeError, ValueError):
        pass
    # Regex: extract first {...} block
    m = re.search(r"\{[^{}]*\}", raw_text, re.DOTALL)
    if m:
        try:
            return json.loads(m.group())
        except (json.JSONDecodeError, ValueError):
            pass
    # Relaxed regex: nested braces
    m = re.search(r"\{.*\}", raw_text, re.DOTALL)
    if m:
        try:
            return json.loads(m.group())
        except (json.JSONDecodeError, ValueError):
            pass
    return None


def flush_model_context():
    """Unload the model from Ollama memory to guarantee a fresh context window."""
    try:
        client.generate(model=MODEL_NAME, prompt="", keep_alive=0)
    except Exception:
        pass  # non-critical — model may not be loaded yet


def ask_slm(company_name, context, location_status):
    """Query Ollama with strict JSON system prompt + regex recovery.
    Each call starts with a completely clean context window."""
    # ── Flush any residual context from previous company ──
    flush_model_context()

    system_msg = (
        "You are a strict binary classifier for a Mechanical Engineering internship search. "
        "You output ONLY raw JSON — no prose, no markdown, no explanations outside the JSON object. "
        "Your task: decide if the company is a HARDWARE / PHYSICAL-ENGINEERING company "
        "where an ITU Mechanical Engineering student could do a hands-on internship."
    )
    prompt = f"""Evaluate this company for a Mechanical Engineering internship.

Company: {company_name}
Context: {context[:6000]}
Known location: {location_status}

Return ONLY valid JSON:
{{"decision":"YES or NO","tech_stack":"3-4 keywords","pitch_hook":"1 sentence why relevant for ITU Mech Eng intern"}}

=== ACCEPT (decision=YES) — companies that do ANY of these ===
Additive Manufacturing, 3D Printing, CNC Machining, Metal Forging, Metal Casting,
Welding, Fasteners, Valves, Bearings, Seals, Hydraulics, Pneumatics,
CFD/FEA simulation for physical products, Prototyping, Physical Testing,
Defense hardware/weapons systems, Naval/ship systems, Aerospace structures,
Rocket/jet propulsion, Turbomachinery, Engine manufacturing, Automotive parts,
Composite manufacturing, Tooling/die-making, Robotics hardware, Mechatronics.

=== REJECT (decision=NO) — companies that are ANY of these ===
Banking, Finance, Investment, Insurance, Accounting, Auditing,
Participation banking (katılım bankacılığı), Islamic finance,
Stock brokerage, Fund management, Fintech (unless hardware),
Pure software/IT/SaaS, Cybersecurity (no hardware), Recruitment/HR,
Legal services, Consulting (management/strategy), Marketing/Advertising,
Retail/E-commerce, Food/Beverage, Hospitality/Tourism, Healthcare/Pharma (non-device),
Media/Publishing, Real estate, Telecom (non-hardware), Education (non-engineering lab).

IMPORTANT: If the company name or description mentions banking, finance, katılım,
yatırım, sigorta, or similar financial terms → decision MUST be NO.

Respond with the JSON object only:"""

    try:
        resp = client.generate(
            model=MODEL_NAME,
            system=system_msg,
            prompt=prompt,
            options={"temperature": 0.1, "num_ctx": 4096},
        )
        raw = resp.get("response", "").strip()
        data = parse_slm_json(raw)
        if data:
            decision = str(data.get("decision", "NO")).strip().upper()
            tech = data.get("tech_stack", "")
            if isinstance(tech, list):
                tech = ", ".join(str(t) for t in tech)
            return {
                "decision": "YES" if "YES" in decision else "NO",
                "tech_stack": str(tech).strip()[:200],
                "pitch_hook": str(data.get("pitch_hook", "")).strip()[:300],
            }
        # If JSON parse totally failed, try keyword heuristic on raw text
        if "YES" in raw.upper()[:30]:
            return {"decision": "YES", "tech_stack": "", "pitch_hook": "JSON parse failed but YES detected"}
        return {"decision": "NO", "tech_stack": "", "pitch_hook": "JSON parse failed"}
    except Exception as e:
        print(f"    ❌ Ollama error: {str(e)[:80]}", flush=True)
        return {"decision": "FAILED", "tech_stack": "", "pitch_hook": f"Error: {str(e)[:100]}"}


# ── Scoring ─────────────────────────────────────────────────────────
def score_relevance(decision, tech, summary):
    text = normalize_turkish(f"{tech} {summary}")
    tokens = [
        "additive", "3d", "printing", "cnc", "forging", "casting", "welding",
        "fastener", "bearing", "seal", "valve", "cfd", "fea", "testing",
        "prototyp", "propulsion", "turbomach", "manufactur", "machining",
        "engine", "nozzle", "composite", "defense", "naval", "aerospace",
    ]
    hits = sum(1 for t in tokens if t in text)
    base = 35 if str(decision).upper() == "YES" else 8
    return min(100, base + hits * 5)


def score_location(loc_status, text_blob):
    n = normalize_turkish(f"{loc_status} {text_blob}")
    if any(normalize_turkish(d) in n for d in FATIH_NEARBY):
        prox, pscore = "Near Fatih", 95
    elif any(normalize_turkish(d) in n for d in FAR_DISTRICTS):
        prox, pscore = "Far from Fatih", 35
    elif "istanbul" in n:
        prox, pscore = "Istanbul (district unclear)", 75
    else:
        prox, pscore = "Non-Istanbul or ambiguous", 20
    if "VERIFIED" in str(loc_status).upper():
        sscore = 95
    elif "AMBIGUOUS" in str(loc_status).upper():
        sscore = 55
    else:
        sscore = 20
    return prox, pscore, sscore


def score_access(name, text):
    nn = normalize_turkish(name)
    nt = normalize_turkish(text)
    if any(k in nn for k in HARD_ENTRY):
        return 20, "Very Competitive"
    if any(k in nt for k in ["global", "fortune", "holding", "conglomerate"]):
        return 35, "Competitive"
    if any(k in nt for k in ["kobi", "sme", "workshop", "atelier", "sanayi", "local"]):
        return 85, "Accessible"
    return 60, "Moderate"


def compute_overall(rel, loc, stat, acc):
    return round(0.42 * rel + 0.24 * loc + 0.14 * stat + 0.20 * acc, 2)


# ── Export ──────────────────────────────────────────────────────────
def export_csv(conn):
    """Export full ranked table to CSV."""
    rows = conn.execute("""
        SELECT company_name, ai_decision, tech_stack, pitch_hook,
               location_status, location_proximity, entry_accessibility,
               relevance_score, location_score, status_confidence,
               accessibility_score, overall_score, source_url,
               evidence_snippet, website_url
        FROM exhibitors
        WHERE ai_decision != 'PENDING'
        ORDER BY overall_score DESC
    """).fetchall()
    cols = [
        "Rank", "Company Name", "Decision", "Technologies", "Pitch Hook",
        "Location Status", "Location Proximity", "Entry Accessibility",
        "Relevance Score", "Location Score", "Status Confidence",
        "Accessibility Score", "Overall Score", "Source URL",
        "Evidence Snippet", "Company Website",
    ]
    with open(FINAL_CSV, "w", newline="", encoding="utf-8") as f:
        w = csv.writer(f)
        w.writerow(cols)
        yes_names = []
        for rank, r in enumerate(rows, 1):
            w.writerow([rank, *r])
            if r[1] == "YES":
                yes_names.append(r[0])
    with open(FINAL_TXT, "w", encoding="utf-8") as f:
        for name in yes_names:
            f.write(f"{name}\n")
    print(f"📄 Exported {len(rows)} rows → {FINAL_CSV}")
    print(f"🎯 {len(yes_names)} YES targets → {FINAL_TXT}")


# ── Main loop ───────────────────────────────────────────────────────
async def process_one_firm(firm_id, firm_name, df, browser, conn):
    """Process a single firm: enrich → locate → decide → score → save."""
    # 1. Excel context
    excel_ctx, website_url = get_excel_context(df, firm_name)

    # 2. Company website scraping for location + context
    website_text = ""
    if website_url:
        page = await browser.new_page()
        try:
            website_text = await scrape_company_contact_page(page, website_url)
        finally:
            await page.close()

    # 3. DDG search (with timeout) — only if context is thin
    combined_context = f"{excel_ctx} {website_text}".strip()
    snippets, urls, query = [], [], ""
    if len(combined_context) < 100:
        snippets, urls, query = await safe_ddg_search(firm_name)
        combined_context = f"{combined_context} {' '.join(snippets)}".strip()
    else:
        query = f"{firm_name} (Excel + website used)"

    # 4. Location verification
    loc_status = infer_location(excel_ctx, " ".join(snippets), website_text, firm_name)

    # 5. Ollama decision
    slm = ask_slm(firm_name, combined_context, loc_status)

    # 6. Scoring
    rel = score_relevance(slm["decision"], slm["tech_stack"], slm["pitch_hook"])
    prox, lscore, sscore = score_location(loc_status, combined_context)
    ascore, aband = score_access(firm_name, combined_context)
    overall = compute_overall(rel, lscore, sscore, ascore)

    # 7. Save immediately
    save_result(conn, firm_id, {
        "excel_context": excel_ctx,
        "web_context": " ".join(snippets),
        "website_url": website_url,
        "ai_decision": slm["decision"],
        "tech_stack": slm["tech_stack"],
        "pitch_hook": slm["pitch_hook"],
        "location_status": loc_status,
        "location_proximity": prox,
        "entry_accessibility": aband,
        "relevance_score": rel,
        "location_score": lscore,
        "status_confidence": sscore,
        "accessibility_score": ascore,
        "overall_score": overall,
        "source_url": urls[0] if urls else website_url,
        "evidence_snippet": " ".join(snippets)[:1500],
        "search_query": query,
    })
    icon = "🎯" if slm["decision"] == "YES" else "🗑️" if slm["decision"] == "NO" else "❌"
    print(f"  {icon} {firm_name} → {slm['decision']} (score={overall}) [{loc_status}]", flush=True)


async def main():
    global _SHUTDOWN_REQUESTED

    # Register signal handlers for graceful shutdown
    signal.signal(signal.SIGINT, _handle_kill_signal)
    signal.signal(signal.SIGTERM, _handle_kill_signal)
    # SIGTSTP (Ctrl+Z) — catch it so it doesn't just suspend
    try:
        signal.signal(signal.SIGTSTP, _handle_kill_signal)
    except (OSError, AttributeError):
        pass  # SIGTSTP not available on all platforms

    print("🧠 SAHA Intelligence Agent v4 — Qwen + Context Isolation", flush=True)
    print(f"🔌 Ollama: {OLLAMA_HOST} | Model: {MODEL_NAME}", flush=True)
    print(f"🌡️ Thermal sleep: {THERMAL_SLEEP}s between firms", flush=True)
    print(f"🔒 Context isolation: model unloaded between each firm", flush=True)
    print(f"🛑 Kill switch: Ctrl+C or Ctrl+Z to stop gracefully", flush=True)

    conn = init_db()
    pending_count = populate_db(conn)
    if pending_count == 0:
        print("✅ All firms already processed. Exporting final CSV...")
        export_csv(conn)
        conn.close()
        return

    pending = get_pending_lifo(conn)
    print(f"🔄 Processing {len(pending)} firms (LIFO — latest first)...\n", flush=True)

    df = load_excel()

    async with async_playwright() as p:
        browser = await p.firefox.launch(headless=True)
        for i, (firm_id, firm_name) in enumerate(pending, 1):
            # ── Check kill switch ──
            if _SHUTDOWN_REQUESTED:
                print(f"\n🛑 Stopping after {i-1} firms (kill switch).", flush=True)
                break

            print(f"[{i}/{len(pending)}] 🔎 {firm_name}", flush=True)
            try:
                await process_one_firm(firm_id, firm_name, df, browser, conn)
            except Exception as e:
                if _SHUTDOWN_REQUESTED:
                    break
                print(f"  ❌ CRASH on {firm_name}: {str(e)[:100]}", flush=True)
                save_result(conn, firm_id, {
                    "ai_decision": "FAILED",
                    "pitch_hook": f"Crash: {str(e)[:200]}",
                })
            export_csv(conn)
            # Thermal breather
            await asyncio.sleep(THERMAL_SLEEP)
        await browser.close()

    export_csv(conn)
    conn.close()
    if _SHUTDOWN_REQUESTED:
        print("\n🛑 Agent stopped by kill switch. Progress saved to DB.", flush=True)
    else:
        print("\n✨ DONE — All firms processed.", flush=True)
    sys.exit(0)


if __name__ == "__main__":
    asyncio.run(main())
