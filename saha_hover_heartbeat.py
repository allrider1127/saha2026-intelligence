import asyncio
import json
import os
import signal
import sys
from urllib.parse import quote_plus
from urllib.request import Request, urlopen
from playwright.async_api import async_playwright
from playwright_stealth import Stealth

# ── Global shutdown flag ────────────────────────────────────────────
_SHUTDOWN_REQUESTED = False


def _handle_kill_signal(signum, frame):
    """Handle Ctrl+C / Ctrl+Z / SIGTERM gracefully."""
    global _SHUTDOWN_REQUESTED
    sig_name = signal.Signals(signum).name
    print(f"\n🛑 [{sig_name}] Kill switch activated — saving checkpoint and exiting...", flush=True)
    _SHUTDOWN_REQUESTED = True

OUTPUT_FILE = "istanbul_official_firms.txt"
TOTAL_PAGES = 33
CHECKPOINT_FILE = "heartbeat_checkpoint.json"


def normalize_turkish(text):
    if not text:
        return ""
    text = str(text).replace("İ", "i").replace("I", "ı")
    return text.lower().strip()


def external_verify_istanbul(company_name, address_text):
    """
    Fallback geo verification for ambiguous addresses via public geocoding.
    Returns True (Istanbul), False (non-Istanbul), or None (inconclusive).
    """
    try:
        # IMPORTANT: do not inject "Istanbul" into query; that biases results.
        query = f"{company_name} {address_text} Turkey"
        url = (
            "https://nominatim.openstreetmap.org/search"
            f"?q={quote_plus(query)}&format=jsonv2&addressdetails=1&limit=3"
        )
        req = Request(url, headers={"User-Agent": "saha2026-scout/1.0"})
        with urlopen(req, timeout=8) as resp:
            payload = json.loads(resp.read().decode("utf-8"))
        if not payload:
            return None

        blocked_cities = ("ankara", "izmir", "eskişehir", "eskisehir", "gebze")
        for item in payload:
            address = item.get("address", {}) or {}
            city_blob = " ".join(
                [
                    str(address.get("city", "")),
                    str(address.get("town", "")),
                    str(address.get("municipality", "")),
                    str(address.get("county", "")),
                    str(address.get("state_district", "")),
                    str(address.get("state", "")),
                    str(item.get("display_name", "")),
                ]
            )
            normalized = normalize_turkish(city_blob)
            if any(normalize_turkish(city) in normalized for city in blocked_cities):
                return False
            if normalize_turkish("istanbul") in normalized:
                return True
        return None
    except Exception:
        return None


def load_checkpoint():
    if not os.path.exists(CHECKPOINT_FILE):
        return {"page_num": 1, "link_index": 0}
    try:
        with open(CHECKPOINT_FILE, "r", encoding="utf-8") as f:
            data = json.load(f)
        page_num = int(data.get("page_num", 1))
        link_index = int(data.get("link_index", 0))
        return {"page_num": max(1, page_num), "link_index": max(0, link_index)}
    except Exception:
        return {"page_num": 1, "link_index": 0}


def save_checkpoint(page_num, link_index):
    with open(CHECKPOINT_FILE, "w", encoding="utf-8") as f:
        json.dump({"page_num": page_num, "link_index": link_index}, f)


def load_existing_matches():
    names = set()
    if not os.path.exists(OUTPUT_FILE):
        return names
    with open(OUTPUT_FILE, "r", encoding="utf-8") as f:
        for line in f:
            clean = line.strip()
            if clean and not clean.startswith("---"):
                names.add(clean)
    return names


async def check_istanbul_presence(context, company_url):
    """Visit company page and inspect address/contact nodes only."""
    page = await context.new_page()
    await Stealth().apply_stealth_async(page)

    try:
        await page.goto(company_url, wait_until="domcontentloaded", timeout=20000)
        await asyncio.sleep(1.0)

        contact_root = page.locator(
            "div.exhibitor-contact-list, .contact-info, .address-box, .contact-information"
        ).first
        await contact_root.wait_for(state="attached", timeout=5000)

        address_candidates = page.locator(
            "div.exhibitor-contact-list span, .contact-info span, .address-box span"
        )
        parts = []
        for idx in range(await address_candidates.count()):
            chunk = (await address_candidates.nth(idx).inner_text()).strip()
            if chunk:
                parts.append(chunk)
        address_text = " ".join(parts).strip() if parts else await contact_root.inner_text()

        normalized = normalize_turkish(address_text)
        has_istanbul = normalize_turkish("istanbul") in normalized
        blocked_cities = ("ankara", "izmir", "eskişehir", "eskisehir", "gebze")
        has_blocked_city = any(normalize_turkish(city) in normalized for city in blocked_cities)

        if has_istanbul and not has_blocked_city:
            name = await page.locator("h1").first.inner_text()
            return True, name.strip(), address_text
        if address_text:
            name = await page.locator("h1").first.inner_text()
            fallback = external_verify_istanbul(name.strip(), address_text)
            if fallback is True:
                return True, name.strip(), address_text
            if fallback is False:
                return False, None, address_text
        return False, None, address_text
    except Exception:
        return False, None, ""
    finally:
        await page.close()

async def main():
    global _SHUTDOWN_REQUESTED

    # Register signal handlers for graceful shutdown
    signal.signal(signal.SIGINT, _handle_kill_signal)
    signal.signal(signal.SIGTERM, _handle_kill_signal)
    try:
        signal.signal(signal.SIGTSTP, _handle_kill_signal)
    except (OSError, AttributeError):
        pass

    print("🚀 Starting Surgical Official Scraper...", flush=True)
    print("🛑 Kill switch: Ctrl+C or Ctrl+Z to stop gracefully", flush=True)
    checkpoint = load_checkpoint()
    existing_matches = load_existing_matches()
    print(
        f"🔁 Resume from page {checkpoint['page_num']} link index {checkpoint['link_index']}",
        flush=True,
    )

    async with async_playwright() as p:
        # Using Firefox with a slower "slow_mo" to look more human
        browser = await p.firefox.launch(headless=True)
        context = await browser.new_context(user_agent="Mozilla/5.0")
        
        for page_num in range(checkpoint["page_num"], TOTAL_PAGES + 1):
            if _SHUTDOWN_REQUESTED:
                break

            list_url = f"https://sahaexpo.com/en/exhibitors?country=1&page={page_num}"
            print(f"\n📦 PAGE {page_num}/33: {list_url}", flush=True)
            
            list_page = await context.new_page()
            await list_page.goto(list_url, wait_until="networkidle")

            links = await list_page.locator("a.exhibitor-card").evaluate_all(
                "els => els.map(el => el.getAttribute('href')).filter(Boolean)"
            )
            if not links:
                links = await list_page.locator("a[href*='/en/exhibitor/']").evaluate_all(
                    "els => els.map(el => el.getAttribute('href')).filter(Boolean)"
                )

            seen = set()
            company_links = []
            for href in links:
                full_url = href if href.startswith("http") else f"https://sahaexpo.com{href}"
                if full_url not in seen:
                    seen.add(full_url)
                    company_links.append(full_url)

            print(f"  🔍 Found {len(company_links)} direct company links.", flush=True)
            start_idx = checkpoint["link_index"] if page_num == checkpoint["page_num"] else 0
            for i, company_url in enumerate(company_links[start_idx:], start=start_idx):
                if _SHUTDOWN_REQUESTED:
                    save_checkpoint(page_num, i)
                    break

                try:
                    company_slug = company_url.rstrip("/").split("/")[-1]
                    print(
                        f"    [{i+1}/{len(company_links)}] 🔎 Checking: {company_slug}...",
                        end="",
                        flush=True,
                    )
                    is_match, name, address_text = await check_istanbul_presence(context, company_url)
                    if is_match:
                        print(" ✅ MATCH", flush=True)
                        if name not in existing_matches:
                            with open(OUTPUT_FILE, "a", encoding="utf-8") as f:
                                f.write(f"{name}\n")
                            existing_matches.add(name)
                    else:
                        if address_text:
                            print(" ❌ No (Non-Istanbul Address)", flush=True)
                        else:
                            print(" ⏩ Skipped (No address node found)", flush=True)
                    save_checkpoint(page_num, i + 1)

                except Exception as e:
                    print(f"    [{i+1}/{len(company_links)}] ❌ Error: {str(e)[:30]}", flush=True)
                    save_checkpoint(page_num, i + 1)
                    continue

            await list_page.close()
            if _SHUTDOWN_REQUESTED:
                break
            await asyncio.sleep(1)
            save_checkpoint(page_num + 1, 0)

        await browser.close()

    if _SHUTDOWN_REQUESTED:
        print("🛑 Scraper stopped by kill switch. Checkpoint saved.", flush=True)
    else:
        print("✅ Scraper completed all pages. Checkpoint retained for audit.", flush=True)
    sys.exit(0)

if __name__ == "__main__":
    if not os.path.exists(OUTPUT_FILE):
        with open(OUTPUT_FILE, "w", encoding="utf-8") as f:
            f.write("--- VERIFIED ISTANBUL FIRMS ---\n")
    asyncio.run(main())
