import sqlite3

def check_state_drift():
    # 1. Load the target list from the scraper
    with open('istanbul_official_firms.txt', 'r', encoding='utf-8') as f:
        txt_firms = set(line.strip() for line in f if line.strip() and not line.startswith('---'))

    # 2. Load the locked state from the DB
    try:
        conn = sqlite3.connect('saha_intelligence.db')
        db_firms = set(row[0] for row in conn.execute("SELECT company_name FROM exhibitors").fetchall())
        conn.close()
    except Exception as e:
        print(f"DB Error: {e}")
        return

    # 3. Calculate the delta
    missing_in_db = txt_firms - db_firms
    stale_in_db = db_firms - txt_firms

    print("══════════════════════════════════════════════════")
    print(" 🔍 STATE DRIFT DIAGNOSTICS")
    print("══════════════════════════════════════════════════")
    print(f"🎯 Target firms in TXT: {len(txt_firms)}")
    print(f"🗄️  Firms locked in DB:   {len(db_firms)}")
    print(f"\n⚠️  Firms in TXT but completely MISSING from DB: {len(missing_in_db)}")
    print(f"👻 Stale firms in DB but NOT in TXT: {len(stale_in_db)}")
    
    if missing_in_db:
        print("\n--- Top 10 Missing Firms (Skipped by Agent) ---")
        for f in list(missing_in_db)[:10]:
            print(f" - {f}")

if __name__ == "__main__":
    check_state_drift()
