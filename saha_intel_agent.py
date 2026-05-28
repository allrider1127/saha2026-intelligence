"""
SAHA 2026 Intelligence Agent — v5 (Llama 3.2 + Native JSON + i7 CPU Optimized)
=============================================================================
State-persistent, crash-safe, thermally-throttled researcher.
"""

import asyncio, csv, json, os, re, signal, sqlite3, sys, time, warnings
from urllib.parse import quote_plus
from urllib.request import Request, urlopen

import ollama, pandas as pd
from playwright.async_api import async_playwright

warnings.filterwarnings("ignore", message="(?i).*renamed.*ddgs.*")

_SHUTDOWN_REQUESTED = False

def _handle_kill_signal(signum, frame):
    global _SHUTDOWN_REQUESTED
    sig_name = signal.Signals(signum).name
    print(f"\n🛑 [{sig_name}] Kill switch activated — finishing current firm and exiting...", flush=True)
    _SHUTDOWN_REQUESTED = True

INPUT_LIST = "istanbul_official_firms.txt"
EXCEL_DATA = "saha2026co.xlsx"
DB_FILE = "saha_intelligence.db"
FINAL_CSV = "KOR_Intelligence_Final.csv"
FINAL_TXT = "internship_targets.txt"
# Auto-detect if running inside Docker to route Ollama host correctly
is_docker = os.path.exists("/.dockerenv")
default_ollama_host = "http://host.docker.internal:11434" if is_docker else "http://localhost:11434"
OLLAMA_HOST = os.getenv("OLLAMA_HOST", default_ollama_host)
MODEL_NAME = os.getenv("OLLAMA_MODEL", "llama3.2")
THERMAL_SLEEP = float(os.getenv("THERMAL_SLEEP", "0.5"))

client = ollama.Client(host=OLLAMA_HOST, timeout=120.0)

ISTANBUL_DISTRICTS = {
    "adalar","arnavutkoy","arnavutköy","atasehir","ataşehir","avcilar",
    "avcılar","bagcilar","bağcılar","bahcelievler","bahçelievler",
    "bakirkoy","bakırköy","basaksehir","başakşehir","bayrampasa",
    "bayrampaşa","besiktas","beşiktaş","beykoz","beylikduzu",
    "beylikdüzü","beyoglu","beyoğlu","buyukcekmece","büyükçekmece",
    "catalca","çatalca","cekmekoy","çekmeköy","esenler","esenyurt",
    "eyupsultan","eyüpsultan","fatih","gaziosmanpasa","gaziosmanpaşa",
    "gungoren","güngören","kadikoy","kadıköy","kagithane","kağıthane",
    "kartal","kucukcekmece","küçükçekmece","maltepe","pendik",
    "sancaktepe","sariyer","sarıyer","silivri","sile","şile","sisli",
    "şişli","sultanbeyli","sultangazi","tuzla","umraniye","ümraniye",
    "uskudar","üsküdar","zeytinburnu","maslak","ikitelli",
}
FATIH_NEARBY = {
    "fatih","beyoglu","beyoğlu","sisli","şişli","besiktas","beşiktaş",
    "zeytinburnu","eyupsultan","eyüpsultan","bayrampasa","bayrampaşa",
    "kagithane","kağıthane","bakirkoy","bakırköy",
}
FAR_DISTRICTS = {
    "sile","şile","silivri","catalca","çatalca","tuzla","beylikduzu",
    "beylikdüzü","buyukcekmece","büyükçekmece","arnavutkoy","arnavutköy",
}
BLOCKED_CITIES = ("ankara","izmir","eskişehir","eskisehir","gebze","kocaeli","bursa")
HARD_ENTRY = {
    "baykar","aselsan","roketsan","havelsan","tai","tusas","tüsaş",
    "tei","bmc","fnss","otokar","stm","mke",
}

def normalize_turkish(text):
    if not text: return ""
    return str(text).replace("İ","i").replace("I","ı").lower().strip()

def is_istanbul(text):
    n = normalize_turkish(text)
    if "istanbul" in n: return True
    return any(normalize_turkish(d) in n for d in ISTANBUL_DISTRICTS)

def is_blocked(text):
    n = normalize_turkish(text)
    return any(normalize_turkish(c) in n for c in BLOCKED_CITIES)

def init_db():
    conn = sqlite3.connect(DB_FILE)
    try: os.chmod(DB_FILE, 0o666)
    except OSError: pass
    conn.execute("PRAGMA journal_mode=WAL")
    conn.execute("""CREATE TABLE IF NOT EXISTS exhibitors (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        company_name TEXT UNIQUE,
        excel_context TEXT DEFAULT '', web_context TEXT DEFAULT '',
        website_url TEXT DEFAULT '', ai_decision TEXT DEFAULT 'PENDING',
        tech_stack TEXT DEFAULT '', pitch_hook TEXT DEFAULT '',
        location_status TEXT DEFAULT '', location_proximity TEXT DEFAULT '',
        entry_accessibility TEXT DEFAULT '',
        relevance_score REAL DEFAULT 0, location_score REAL DEFAULT 0,
        status_confidence REAL DEFAULT 0, accessibility_score REAL DEFAULT 0,
        overall_score REAL DEFAULT 0,
        source_url TEXT DEFAULT '', evidence_snippet TEXT DEFAULT '',
        search_query TEXT DEFAULT '', processed_at TEXT DEFAULT ''
    )""")
    conn.commit()
    return conn

def populate_db(conn):
    if not os.path.exists(INPUT_LIST):
        print(f"❌ Missing {INPUT_LIST}. Run heartbeat scraper first."); return 0
    with open(INPUT_LIST,"r",encoding="utf-8") as f:
        raw = [l.strip() for l in f if l.strip() and not l.startswith("---")]
    unique = list(dict.fromkeys(raw))
    for name in unique:
        try: conn.execute("INSERT OR IGNORE INTO exhibitors (company_name) VALUES (?)",(name,))
        except sqlite3.IntegrityError: pass
    conn.commit()
    total = conn.execute("SELECT COUNT(*) FROM exhibitors").fetchone()[0]
    pending = conn.execute("SELECT COUNT(*) FROM exhibitors WHERE ai_decision='PENDING'").fetchone()[0]
    failed = conn.execute("SELECT COUNT(*) FROM exhibitors WHERE ai_decision='FAILED'").fetchone()[0]
    done = total - pending - failed
    print(f"📊 DB: {total} total | ⏳ {pending} PENDING | 🔁 {failed} FAILED (will retry) | ✅ {done} done")
    return pending + failed

def get_pending_lifo(conn):
    """Return PENDING and FAILED firms for (re)processing. FAILED firms are retried first."""
    return conn.execute(
        "SELECT id, company_name FROM exhibitors WHERE ai_decision IN ('PENDING','FAILED') ORDER BY ai_decision ASC, id DESC"
    ).fetchall()

def save_result(conn, row_id, data):
    conn.execute("""UPDATE exhibitors SET
        excel_context=?, web_context=?, website_url=?,
        ai_decision=?, tech_stack=?, pitch_hook=?,
        location_status=?, location_proximity=?, entry_accessibility=?,
        relevance_score=?, location_score=?, status_confidence=?,
        accessibility_score=?, overall_score=?,
        source_url=?, evidence_snippet=?, search_query=?, processed_at=?
        WHERE id=?""", (
        data.get("excel_context","")[:2000], data.get("web_context","")[:2000],
        data.get("website_url",""), data["ai_decision"],
        data.get("tech_stack",""), data.get("pitch_hook",""),
        data.get("location_status",""), data.get("location_proximity",""),
        data.get("entry_accessibility",""),
        data.get("relevance_score",0), data.get("location_score",0),
        data.get("status_confidence",0), data.get("accessibility_score",0),
        data.get("overall_score",0),
        data.get("source_url",""), data.get("evidence_snippet","")[:1500],
        data.get("search_query",""), time.strftime("%Y-%m-%d %H:%M:%S"), row_id,
    ))
    conn.commit()

def load_excel():
    if not os.path.exists(EXCEL_DATA):
        print(f"⚠️ No Excel file ({EXCEL_DATA}), running without enrichment."); return None
    return pd.read_excel(EXCEL_DATA)

def get_excel_context(df, firm):
    if df is None: return "", ""
    pattern = r'(?i)\b' + re.escape(firm.strip()) + r'\b'
    match = df[df.iloc[:,0].astype(str).str.strip().str.contains(pattern, regex=True, na=False)]
    if "Ülke" in df.columns and not match.empty:
        tr = match[match["Ülke"].astype(str).str.contains("Türkiye", case=False, na=False)]
        if not tr.empty: match = tr
    if match.empty: return "", ""
    row = match.iloc[0]
    parts = []
    for col in ["Faaliyet Alanı","Hakkında (TR)"]:
        if col in row.index and pd.notna(row[col]): parts.append(str(row[col]).strip())
    context = " ".join(parts)
    website = str(row.get("Web Sitesi","")).strip() if "Web Sitesi" in row.index else ""
    if website in ("nan","None",""): website = ""
    return context, website

async def scrape_company_contact_page(page, base_url):
    if not base_url or not base_url.startswith("http"): return ""
    try:
        await page.goto(base_url, wait_until="domcontentloaded", timeout=12000)
        await asyncio.sleep(0.5)
        contact_links = await page.evaluate("""() => {
            const kw = ['contact','iletisim','iletişim','about','hakkimizda',
                         'hakkımızda','adres','address','location','konum'];
            const links = Array.from(document.querySelectorAll('a[href]'));
            const m = [];
            for (const a of links) {
                const href = (a.getAttribute('href')||'').toLowerCase();
                const text = (a.innerText||'').toLowerCase();
                if (kw.some(k => href.includes(k)||text.includes(k))) {
                    let full = a.href;
                    if (full && !m.includes(full)) m.push(full);
                }
                if (m.length >= 2) break;
            }
            return m;
        }""")
        footer_text = await page.evaluate("""() => {
            const f = document.querySelector('footer');
            return f ? f.innerText.trim().substring(0,1500) : '';
        }""")
        all_text = [footer_text]
        for link in (contact_links or [])[:2]:
            try:
                await page.goto(link, wait_until="domcontentloaded", timeout=10000)
                await asyncio.sleep(0.4)
                body = await page.evaluate("""() => {
                    const m = document.querySelector('main, article, .content, #content');
                    return m ? m.innerText.trim().substring(0,2000)
                             : document.body.innerText.trim().substring(0,2000);
                }""")
                all_text.append(body or "")
            except Exception: continue
        return " ".join(all_text).strip()[:3000]
    except Exception: return ""

def nominatim_verify(company_name, address_fragment=""):
    try:
        query = f"{company_name} {address_fragment} Turkey".strip()
        url = f"https://nominatim.openstreetmap.org/search?q={quote_plus(query)}&format=jsonv2&addressdetails=1&limit=3"
        req = Request(url, headers={"User-Agent":"saha2026-scout/2.0"})
        with urlopen(req, timeout=8) as resp:
            data = json.loads(resp.read().decode("utf-8"))
        if not data: return "UNKNOWN"
        for item in data:
            addr = item.get("address",{}) or {}
            blob = " ".join([str(addr.get("city","")),str(addr.get("town","")),
                str(addr.get("state","")),str(addr.get("county","")),
                str(item.get("display_name",""))])
            if is_blocked(blob): return "BLOCKED"
            if is_istanbul(blob): return "ISTANBUL"
        return "UNKNOWN"
    except Exception: return "UNKNOWN"

def infer_location(excel_ctx, web_text, website_text, company_name):
    combined = normalize_turkish(f"{excel_ctx} {web_text} {website_text}")
    if is_blocked(combined): return "NON_ISTANBUL"
    if is_istanbul(combined): return "VERIFIED_ISTANBUL"
    geo = nominatim_verify(company_name)
    if geo == "ISTANBUL": return "VERIFIED_ISTANBUL"
    if geo == "BLOCKED": return "NON_ISTANBUL"
    return "AMBIGUOUS"

# Domains that produce generic/off-topic results for company lookups
_DDG_BLOCKLIST = ("wikipedia.org", "investopedia.com", "linkedin.com",
                  "bloomberg.com", "reuters.com", "crunchbase.com")

async def safe_ddg_search(company_name):
    query = f"{company_name} Turkey manufacturing products technologies"
    try:
        from ddgs import DDGS
        loop = asyncio.get_event_loop()
        def _search():
            snippets, urls = [], []
            with DDGS() as ddgs:
                for r in ddgs.text(query, max_results=6):
                    href = str(r.get("href","")).strip()
                    # Skip generic reference sites
                    if any(bl in href for bl in _DDG_BLOCKLIST): continue
                    body = str(r.get("body","")).strip()
                    if body: snippets.append(body)
                    if href and href not in urls: urls.append(href)
                    if len(urls) >= 2: break
            return snippets, urls
        snippets, urls = await asyncio.wait_for(
            loop.run_in_executor(None, _search), timeout=10.0)
        return snippets, urls, query
    except asyncio.TimeoutError:
        print("    ⏱️ DDG timeout", flush=True); return [], [], query
    except Exception as e:
        print(f"    ⚠️ DDG error: {str(e)[:60]}", flush=True); return [], [], query

# Hard reject keywords — if found in context, decision is forced NO
_HARD_REJECT_TERMS = (
    "katılım bankası", "yatırım bankası", "sigorta", "finans",
    "vakıf", "dernek", "hayır kurumu", "sosyal sorumluluk",
    "insurance", "investment fund", "private equity",
)

def _ground_tech(tech_str: str, context: str) -> str:
    """Strip claimed technologies that have zero evidence in the context."""
    if not tech_str or tech_str.strip().upper() in ("N/A", "NONE", ""):
        return "N/A"
    ctx_lower = context.lower()
    grounded = []
    for term in re.split(r"[,;/]+", tech_str):
        term = term.strip()
        if not term:
            continue
        # Accept if ANY word from the term (>3 chars) appears in context
        words = [w for w in term.lower().split() if len(w) > 3]
        if words and any(w in ctx_lower for w in words):
            grounded.append(term)
    return ", ".join(grounded) if grounded else "N/A"


def ask_slm(company_name, context, location_status):
    """Query Ollama with Native JSON Mode — Llama 3.2 optimized."""
    # Hard reject check before spending a token on the LLM
    ctx_low = context.lower()
    name_low = company_name.lower()
    for term in _HARD_REJECT_TERMS:
        if term in ctx_low or term in name_low:
            return {"decision": "NO",
                    "tech_stack": "N/A",
                    "pitch_hook": f"{company_name} rejected: matched hard-reject term '{term}'."}

    system_msg = (
        "You are a strict classifier for a MECHANICAL ENGINEERING internship search in Turkey. "
        "You return ONLY a JSON object. Never invent information not present in the context."
    )
    # Trim context to reduce prompt processing time on CPU
    ctx_trimmed = context[:1800]
    prompt = f"""Classify this company for a Mechanical Engineering internship.

Company: {company_name}
Context: {ctx_trimmed}
Known location: {location_status}

=== ACCEPT (YES) — context must EXPLICITLY mention one of: ===
CNC Machining, Metal Forging, Casting, Stamping, Welding & Fabrication,
Additive Manufacturing / 3D Printing (physical parts), Composite Manufacturing,
Fluid Systems (Valves, Pumps, Hydraulics), Naval / Shipbuilding,
Defense Hardware (missiles, vehicles, weapons systems, radar hardware),
Aerospace Structures / Propulsion / Turbomachinery, Industrial Machinery,
CFD / FEA simulation services, Mechatronics with physical actuators.

=== REJECT (NO) — auto-reject if ANY applies: ===
Banking / Finance / Insurance / Investment / Participation banking,
Pure Software / SaaS / Mobile / Cybersecurity (no physical product),
Recruitment / HR / Consulting / Legal / Audit,
Retail / E-commerce / Logistics / Food / Tourism / Healthcare,
Textile (unless technical-industrial fabric only),
NGO / Foundation / Charity / Social organization (vakıf, dernek),
Pure Electronics / Semiconductor / IC design (no mechanical manufacturing),
Pure AI / ML / Data Science company with no physical product.
Keywords -> NO: katılım, yatırım, sigorta, banka, vakıf, dernek, yazılım, danışmanlık.

CRITICAL:
- tech_stack: List ONLY technologies EXPLICITLY stated in the context. If none found, write "N/A".
- pitch_hook: One sentence — what physical product does this company build and sell?
- If context is empty or unclear, decision = NO.

JSON only, no extra text:
{{"decision":"YES or NO","tech_stack":"from context only, or N/A","pitch_hook":"what they physically build"}}
"""
    try:
        resp = client.generate(
            model=MODEL_NAME, system=system_msg, prompt=prompt,
            format="json",
            options={"temperature": 0.0, "num_ctx": 4096, "num_predict": 256},
            keep_alive=0,
        )
        raw = resp.get("response", "").strip()
        data = json.loads(raw)
        decision = str(data.get("decision", "NO")).strip().upper()
        raw_tech = str(data.get("tech_stack", ""))[:300]
        # Ground-check: strip any tech claims not evidenced in the context
        grounded_tech = _ground_tech(raw_tech, context)
        return {
            "decision": "YES" if "YES" in decision else "NO",
            "tech_stack": grounded_tech,
            "pitch_hook": str(data.get("pitch_hook", ""))[:300],
        }
    except Exception as e:
        print(f"    ❌ Ollama error: {str(e)[:80]}", flush=True)
        return {"decision": "FAILED", "tech_stack": "", "pitch_hook": f"Error: {str(e)[:100]}"}

def score_relevance(decision, tech, summary):
    text = normalize_turkish(f"{tech} {summary}")
    tokens = ["additive","3d","printing","cnc","forging","casting","welding",
        "fastener","bearing","seal","valve","cfd","fea","testing",
        "prototyp","propulsion","turbomach","manufactur","machining",
        "engine","nozzle","composite","defense","naval","aerospace"]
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
    sscore = 95 if "VERIFIED" in str(loc_status).upper() else (55 if "AMBIGUOUS" in str(loc_status).upper() else 20)
    return prox, pscore, sscore

def score_access(name, text):
    nn, nt = normalize_turkish(name), normalize_turkish(text)
    if any(k in nn for k in HARD_ENTRY): return 20, "Very Competitive"
    if any(k in nt for k in ["global","fortune","holding","conglomerate"]): return 35, "Competitive"
    if any(k in nt for k in ["kobi","sme","workshop","atelier","sanayi","local"]): return 85, "Accessible"
    return 60, "Moderate"

def compute_overall(rel, loc, stat, acc):
    return round(0.42*rel + 0.24*loc + 0.14*stat + 0.20*acc, 2)

def _safe_write(target_path, write_fn):
    """Write to a temp file, then atomically replace the target. Handles root-owned files."""
    import tempfile
    tmp_fd, tmp_path = tempfile.mkstemp(dir=".", suffix=".tmp")
    os.close(tmp_fd)
    try:
        write_fn(tmp_path)
        try: os.chmod(tmp_path, 0o666)
        except OSError: pass
        try:
            os.replace(tmp_path, target_path)
        except OSError:
            # target may be root-owned; try removing first
            try: os.remove(target_path)
            except OSError: pass
            try:
                os.replace(tmp_path, target_path)
            except OSError:
                # Last resort: keep the tmp file and print a warning
                alt = target_path + ".new"
                os.replace(tmp_path, alt)
                try: os.chmod(alt, 0o666)
                except OSError: pass
                print(f"    ⚠️ Could not overwrite {target_path} (root-owned?) → wrote to {alt}")
                return
    except Exception:
        try: os.remove(tmp_path)
        except OSError: pass
        raise

def export_csv(conn):
    rows = conn.execute("""SELECT company_name, ai_decision, tech_stack, pitch_hook,
        location_status, location_proximity, entry_accessibility,
        relevance_score, location_score, status_confidence,
        accessibility_score, overall_score, source_url,
        evidence_snippet, website_url
        FROM exhibitors WHERE ai_decision != 'PENDING'
        ORDER BY overall_score DESC""").fetchall()
    cols = ["Rank","Company Name","Decision","Technologies","Pitch Hook",
        "Location Status","Location Proximity","Entry Accessibility",
        "Relevance Score","Location Score","Status Confidence",
        "Accessibility Score","Overall Score","Source URL",
        "Evidence Snippet","Company Website"]
    yes_names = []
    def write_csv(path):
        with open(path,"w",newline="",encoding="utf-8") as f:
            w = csv.writer(f); w.writerow(cols)
            for rank, r in enumerate(rows,1):
                w.writerow([rank,*r])
                if r[1] == "YES": yes_names.append(r[0])
    _safe_write(FINAL_CSV, write_csv)
    def write_txt(path):
        with open(path,"w",encoding="utf-8") as f:
            for name in yes_names: f.write(f"{name}\n")
    _safe_write(FINAL_TXT, write_txt)
    print(f"📄 Exported {len(rows)} rows → {FINAL_CSV}")
    print(f"🎯 {len(yes_names)} YES targets → {FINAL_TXT}")

async def process_one_firm(firm_id, firm_name, df, browser, conn):
    excel_ctx, website_url = get_excel_context(df, firm_name)
    website_text = ""
    if website_url:
        page = await browser.new_page()
        try: website_text = await scrape_company_contact_page(page, website_url)
        finally: await page.close()
    combined_context = f"{excel_ctx} {website_text}".strip()
    snippets, urls, query = [], [], ""
    if len(combined_context) < 100:
        snippets, urls, query = await safe_ddg_search(firm_name)
        combined_context = f"{combined_context} {' '.join(snippets)}".strip()
    else:
        query = f"{firm_name} (Excel + website used)"
    loc_status = infer_location(excel_ctx, " ".join(snippets), website_text, firm_name)
    slm = ask_slm(firm_name, combined_context, loc_status)
    rel = score_relevance(slm["decision"], slm["tech_stack"], slm["pitch_hook"])
    prox, lscore, sscore = score_location(loc_status, combined_context)
    ascore, aband = score_access(firm_name, combined_context)
    overall = compute_overall(rel, lscore, sscore, ascore)
    save_result(conn, firm_id, {
        "excel_context": excel_ctx, "web_context": " ".join(snippets),
        "website_url": website_url, "ai_decision": slm["decision"],
        "tech_stack": slm["tech_stack"], "pitch_hook": slm["pitch_hook"],
        "location_status": loc_status, "location_proximity": prox,
        "entry_accessibility": aband,
        "relevance_score": rel, "location_score": lscore,
        "status_confidence": sscore, "accessibility_score": ascore,
        "overall_score": overall,
        "source_url": urls[0] if urls else website_url,
        "evidence_snippet": " ".join(snippets)[:1500], "search_query": query,
    })
    icon = "🎯" if slm["decision"]=="YES" else "🗑️" if slm["decision"]=="NO" else "❌"
    print(f"  {icon} {firm_name} → {slm['decision']} (score={overall}) [{loc_status}]", flush=True)

async def main():
    global _SHUTDOWN_REQUESTED
    signal.signal(signal.SIGINT, _handle_kill_signal)
    signal.signal(signal.SIGTERM, _handle_kill_signal)
    try: signal.signal(signal.SIGTSTP, _handle_kill_signal)
    except (OSError, AttributeError): pass

    print("🧠 SAHA Intelligence Agent v5 — Llama 3.2 + Native JSON", flush=True)
    print(f"🔌 Ollama: {OLLAMA_HOST} | Model: {MODEL_NAME}", flush=True)
    print(f"🌡️ Thermal sleep: {THERMAL_SLEEP}s between firms", flush=True)
    print(f"🛑 Kill switch: Ctrl+C or Ctrl+Z to stop gracefully", flush=True)

    # ── Reset flag: --reset arg or RESET_ALL=1 env forces re-judgment of ALL firms ──
    do_reset = "--reset" in sys.argv or os.getenv("RESET_ALL", "0") == "1"

    # ── Pre-flight: verify Ollama is reachable before burning through firms ──
    print("🔗 Testing Ollama connectivity...", flush=True)
    try:
        client.generate(model=MODEL_NAME, prompt="ping", options={"num_predict": 1}, keep_alive=0)
        print("✅ Ollama is reachable.", flush=True)
    except Exception as e:
        print(f"❌ FATAL: Cannot reach Ollama at {OLLAMA_HOST}", flush=True)
        print(f"   Error: {str(e)[:120]}", flush=True)
        print(f"   Make sure Ollama is running and the model '{MODEL_NAME}' is pulled.", flush=True)
        sys.exit(1)

    conn = init_db()
    populate_db(conn)

    if do_reset:
        reset_n = conn.execute(
            "UPDATE exhibitors SET ai_decision='PENDING', tech_stack='', "
            "pitch_hook='', evidence_snippet='', processed_at=''"
        ).rowcount
        conn.commit()
        print(f"🔄 RESET: {reset_n} firms → PENDING for re-judgment.", flush=True)

    work_count = conn.execute(
        "SELECT COUNT(*) FROM exhibitors WHERE ai_decision IN ('PENDING','FAILED')"
    ).fetchone()[0]
    if work_count == 0:
        print("✅ All firms already processed. Exporting final CSV...")
        export_csv(conn); conn.close(); return

    pending = get_pending_lifo(conn)
    print(f"🔄 Processing {len(pending)} firms (FAILED retries first, then PENDING)...\n", flush=True)
    df = load_excel()

    async with async_playwright() as p:
        browser = await p.firefox.launch(headless=True)
        for i, (firm_id, firm_name) in enumerate(pending, 1):
            if _SHUTDOWN_REQUESTED:
                print(f"\n🛑 Stopping after {i-1} firms (kill switch).", flush=True); break
            print(f"[{i}/{len(pending)}] 🔎 {firm_name}", flush=True)
            try:
                # Wrap firm processing in a 180-second timeout to prevent getting stuck
                await asyncio.wait_for(
                    process_one_firm(firm_id, firm_name, df, browser, conn),
                    timeout=180.0
                )
            except asyncio.TimeoutError:
                if _SHUTDOWN_REQUESTED: break
                print(f"  ⏱️ TIMEOUT on {firm_name}: skipped after 180 seconds", flush=True)
                save_result(conn, firm_id, {"ai_decision":"FAILED","pitch_hook":"Timeout after 180 seconds"})
            except Exception as e:
                if _SHUTDOWN_REQUESTED: break
                print(f"  ❌ CRASH on {firm_name}: {str(e)[:100]}", flush=True)
                save_result(conn, firm_id, {"ai_decision":"FAILED","pitch_hook":f"Crash: {str(e)[:200]}"})
            export_csv(conn)
            await asyncio.sleep(THERMAL_SLEEP)
        await browser.close()

    export_csv(conn); conn.close()
    if _SHUTDOWN_REQUESTED:
        print("\n🛑 Agent stopped by kill switch. Progress saved to DB.", flush=True)
    else:
        print("\n✨ DONE — All firms processed.", flush=True)
    sys.exit(0)

if __name__ == "__main__":
    asyncio.run(main())
