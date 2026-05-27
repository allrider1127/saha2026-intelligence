#!/usr/bin/env bash
# ═══════════════════════════════════════════════════════════════════
#  SAHA 2026 — Dual Pipeline Launcher (Heartbeat + Intel Agent)
#  Kill switch: Ctrl+C  or  Ctrl+Z  kills BOTH processes instantly
# ═══════════════════════════════════════════════════════════════════
set -uo pipefail

# ── Color codes ──
RED='\033[0;31m'
GREEN='\033[0;32m'
CYAN='\033[0;36m'
YELLOW='\033[1;33m'
MAGENTA='\033[0;35m'
BOLD='\033[1m'
NC='\033[0m' # No Color

SCRAPER_PID=""
AGENT_PID=""
KILLED=0

cleanup() {
    if [[ "$KILLED" -eq 1 ]]; then return; fi
    KILLED=1
    echo ""
    echo -e "${RED}${BOLD}══════════════════════════════════════════${NC}"
    echo -e "${RED}${BOLD}  🛑 KILL SWITCH ACTIVATED — Shutting down${NC}"
    echo -e "${RED}${BOLD}══════════════════════════════════════════${NC}"

    # Kill children if they exist
    if [[ -n "$SCRAPER_PID" ]] && kill -0 "$SCRAPER_PID" 2>/dev/null; then
        echo -e "${YELLOW}  ⏹  Killing Heartbeat Scraper (PID $SCRAPER_PID)...${NC}"
        kill -TERM "$SCRAPER_PID" 2>/dev/null
        wait "$SCRAPER_PID" 2>/dev/null
    fi
    if [[ -n "$AGENT_PID" ]] && kill -0 "$AGENT_PID" 2>/dev/null; then
        echo -e "${YELLOW}  ⏹  Killing Intel Agent     (PID $AGENT_PID)...${NC}"
        kill -TERM "$AGENT_PID" 2>/dev/null
        wait "$AGENT_PID" 2>/dev/null
    fi

    echo ""
    echo -e "${GREEN}  ✅ Both processes terminated cleanly.${NC}"

    # Show DB stats if available
    if [[ -f "saha_intelligence.db" ]]; then
        python3 -c "
import sqlite3
c = sqlite3.connect('saha_intelligence.db')
total = c.execute('SELECT COUNT(*) FROM exhibitors').fetchone()[0]
yes = c.execute(\"SELECT COUNT(*) FROM exhibitors WHERE ai_decision='YES'\").fetchone()[0]
no = c.execute(\"SELECT COUNT(*) FROM exhibitors WHERE ai_decision='NO'\").fetchone()[0]
failed = c.execute(\"SELECT COUNT(*) FROM exhibitors WHERE ai_decision='FAILED'\").fetchone()[0]
pending = c.execute(\"SELECT COUNT(*) FROM exhibitors WHERE ai_decision='PENDING'\").fetchone()[0]
print(f'📊 DB Stats: {total} total | ✅ {yes} YES | ❌ {no} NO | 💥 {failed} FAILED | ⏳ {pending} PENDING')
c.close()
" 2>/dev/null || true
    fi

    echo -e "${NC}"
    exit 0
}

# Catch Ctrl+C (SIGINT), Ctrl+Z (SIGTSTP), and SIGTERM
trap cleanup SIGINT SIGTSTP SIGTERM

# ── Preflight checks ──
if [[ ! -f "saha_hover_heartbeat.py" ]]; then
    echo -e "${RED}❌ Missing saha_hover_heartbeat.py${NC}"; exit 1
fi
if [[ ! -f "saha_intel_agent.py" ]]; then
    echo -e "${RED}❌ Missing saha_intel_agent.py${NC}"; exit 1
fi

echo -e "${BOLD}${CYAN}══════════════════════════════════════════════════${NC}"
echo -e "${BOLD}${CYAN}  SAHA 2026 — Dual Pipeline (Parallel Mode)${NC}"
echo -e "${BOLD}${CYAN}══════════════════════════════════════════════════${NC}"
echo -e "${YELLOW}  🔧 Heartbeat Scraper + Intel Agent running side by side${NC}"
echo -e "${YELLOW}  🛑 Press ${BOLD}Ctrl+C${NC}${YELLOW} or ${BOLD}Ctrl+Z${NC}${YELLOW} to kill both processes${NC}"
echo ""

# ── Launch Heartbeat Scraper (prefixed logs) ──
echo -e "${GREEN}▶ Starting Heartbeat Scraper...${NC}"
python3 -u saha_hover_heartbeat.py 2>&1 | while IFS= read -r line; do
    echo -e "${GREEN}[SCRAPER]${NC} $line"
done &
SCRAPER_PID=$!

# Small delay so scraper starts first
sleep 2

# ── Launch Intel Agent (prefixed logs) ──
echo -e "${MAGENTA}▶ Starting Intel Agent (Llama 3.2)...${NC}"
python3 -u saha_intel_agent.py 2>&1 | while IFS= read -r line; do
    echo -e "${MAGENTA}[INTEL]${NC}   $line"
done &
AGENT_PID=$!

echo ""
echo -e "${BOLD}${CYAN}  Both processes launched. Logs interleaved below.${NC}"
echo -e "${BOLD}${CYAN}  ${GREEN}[SCRAPER]${CYAN} = Heartbeat   ${MAGENTA}[INTEL]${CYAN} = Agent${NC}"
echo -e "${BOLD}${YELLOW}  Press Ctrl+C or Ctrl+Z to kill both.${NC}"
echo ""

# Wait for both — if either exits, wait for the other
wait "$SCRAPER_PID" 2>/dev/null
SCRAPER_EXIT=$?
wait "$AGENT_PID" 2>/dev/null
AGENT_EXIT=$?

echo ""
echo -e "${BOLD}${CYAN}══════════════════════════════════════════${NC}"
echo -e "${BOLD}${CYAN}  ✅ Pipeline Complete${NC}"
echo -e "${BOLD}${CYAN}══════════════════════════════════════════${NC}"
echo -e "  Scraper exit code: $SCRAPER_EXIT"
echo -e "  Agent exit code:   $AGENT_EXIT"
echo -e "  Output files:"
echo -e "    📄 KOR_Intelligence_Final.csv  (ranked intelligence board)"
echo -e "    🎯 internship_targets.txt      (YES-only shortlist)"
echo -e "    🗄️  saha_intelligence.db        (persistent state DB)"

# Show DB stats
if [[ -f "saha_intelligence.db" ]]; then
    python3 -c "
import sqlite3
c = sqlite3.connect('saha_intelligence.db')
total = c.execute('SELECT COUNT(*) FROM exhibitors').fetchone()[0]
yes = c.execute(\"SELECT COUNT(*) FROM exhibitors WHERE ai_decision='YES'\").fetchone()[0]
no = c.execute(\"SELECT COUNT(*) FROM exhibitors WHERE ai_decision='NO'\").fetchone()[0]
failed = c.execute(\"SELECT COUNT(*) FROM exhibitors WHERE ai_decision='FAILED'\").fetchone()[0]
pending = c.execute(\"SELECT COUNT(*) FROM exhibitors WHERE ai_decision='PENDING'\").fetchone()[0]
print(f'📊 DB Stats: {total} total | ✅ {yes} YES | ❌ {no} NO | 💥 {failed} FAILED | ⏳ {pending} PENDING')
c.close()
" 2>/dev/null || true
fi
