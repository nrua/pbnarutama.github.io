#!/usr/bin/env python3
"""
Fuel Price Scraper — updates assets/data/fuel-prices.json
Data source: GlobalPetrolPrices.com
Run: python .github/scripts/scrape_fuel_prices.py
Schedule: Every Monday via .github/workflows/update-fuel-prices.yml
"""

import json
import os
import re
import sys
import time
from datetime import datetime, timezone
from statistics import mean

try:
    import requests
    from bs4 import BeautifulSoup
except ImportError:
    print("ERROR: Missing dependencies. Run: pip install requests beautifulsoup4 lxml")
    sys.exit(1)

# ---------------------------------------------------------------------------
# Configuration
# ---------------------------------------------------------------------------

REPO_ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
OUTPUT_PATH = os.path.join(REPO_ROOT, "assets", "data", "fuel-prices.json")

BASE_URL = "https://www.globalpetrolprices.com"

# Maps our country id → GlobalPetrolPrices URL slug
COUNTRY_SLUGS = {
    # SEA
    "indonesia":     "indonesia",
    "philippines":   "Philippines",
    "thailand":      "thailand",
    "vietnam":       "Vietnam",
    "malaysia":      "Malaysia",
    "singapore":     "Singapore",
    "myanmar":       "Myanmar",
    "cambodia":      "Cambodia",
    "laos":          "laos",
    "brunei":        "Brunei_Darussalam",
    "timor-leste":   "Timor-Leste",
    # East Asia
    "china":         "China",
    "japan":         "Japan",
    "south-korea":   "South_Korea",
    "taiwan":        "Taiwan",
    "hong-kong":     "Hong_Kong",
    "mongolia":      "Mongolia",
    # Benchmarks
    "united-states": "USA",
    "australia":     "Australia",
    "canada":        "Canada",
    "new-zealand":   "New_Zealand",
    "brazil":        "Brazil",
    "kazakhstan":    "Kazakhstan",
    "egypt":         "Egypt",
    "south-africa":  "South_Africa",
}

HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
        "AppleWebKit/537.36 (KHTML, like Gecko) "
        "Chrome/124.0.0.0 Safari/537.36"
    ),
    "Accept-Language": "en-US,en;q=0.9",
    "Accept": "text/html,application/xhtml+xml,application/xhtml;q=0.9,*/*;q=0.8",
}

REQUEST_DELAY = 2.5   # seconds between requests (be polite)
MAX_HISTORY   = 12    # weeks of history to keep
RETRY_LIMIT   = 2


# ---------------------------------------------------------------------------
# Scraping helpers
# ---------------------------------------------------------------------------

def fetch_page(url: str) -> BeautifulSoup | None:
    """Fetch a page with retries. Returns None on failure."""
    for attempt in range(RETRY_LIMIT + 1):
        try:
            resp = requests.get(url, headers=HEADERS, timeout=20)
            if resp.status_code == 200:
                return BeautifulSoup(resp.text, "lxml")
            print(f"  HTTP {resp.status_code} for {url}", flush=True)
        except requests.RequestException as exc:
            print(f"  Request error ({url}): {exc}", flush=True)
        if attempt < RETRY_LIMIT:
            time.sleep(REQUEST_DELAY * (attempt + 1))
    return None


def parse_price_table(soup: BeautifulSoup) -> list[dict]:
    """
    Parse the historical price table on a GlobalPetrolPrices country page.
    Returns a list of {"date": "YYYY-MM-DD", "price_usd": float} dicts,
    ordered most-recent first.  Returns [] if parsing fails.
    """
    prices = []
    # The site uses a <table> with id or class containing 'large'
    table = soup.find("table", {"id": re.compile(r"(graph_table|large)", re.I)})
    if table is None:
        table = soup.find("table", class_=re.compile(r"large", re.I))
    if table is None:
        return prices

    for row in table.find_all("tr")[1:]:  # skip header row
        cells = row.find_all("td")
        if len(cells) < 2:
            continue
        try:
            date_text  = cells[0].get_text(strip=True)   # e.g. "2026-03-31"
            price_text = cells[1].get_text(strip=True)   # price in USD
            # Remove commas used as thousand separators
            price_val  = float(re.sub(r"[^\d.]", "", price_text))
            # Parse flexible date formats
            for fmt in ("%Y-%m-%d", "%d/%m/%Y", "%m/%d/%Y", "%b %d, %Y"):
                try:
                    dt = datetime.strptime(date_text, fmt)
                    break
                except ValueError:
                    continue
            else:
                continue  # unrecognised date format

            prices.append({"date": dt.strftime("%Y-%m-%d"), "price_usd": round(price_val, 3)})
        except (ValueError, AttributeError):
            continue

    return prices  # already ordered newest-first from the site


def scrape_gasoline(country_id: str) -> list[float] | None:
    """Return last MAX_HISTORY USD/L prices (oldest→newest), or None on failure."""
    slug = COUNTRY_SLUGS.get(country_id)
    if not slug:
        print(f"  No slug mapping for {country_id}", flush=True)
        return None

    url  = f"{BASE_URL}/{slug}/gasoline_prices/"
    soup = fetch_page(url)
    if soup is None:
        return None

    rows = parse_price_table(soup)
    if not rows:
        print(f"  No price rows parsed for {country_id} ({url})", flush=True)
        return None

    # rows are newest-first; take latest MAX_HISTORY, reverse to oldest-first
    history = [r["price_usd"] for r in rows[:MAX_HISTORY]]
    history.reverse()
    return history


def scrape_jet_fuel(country_id: str) -> list[float] | None:
    """
    Jet fuel history for a country.
    GlobalPetrolPrices hosts jet fuel by country at /{slug}/jet_fuel_prices/
    """
    slug = COUNTRY_SLUGS.get(country_id)
    if not slug:
        return None

    url  = f"{BASE_URL}/{slug}/jet_fuel_prices/"
    soup = fetch_page(url)
    if soup is None:
        return None

    rows = parse_price_table(soup)
    if not rows:
        print(f"  No jet fuel rows for {country_id}", flush=True)
        return None

    history = [r["price_usd"] for r in rows[:MAX_HISTORY]]
    history.reverse()
    return history


# ---------------------------------------------------------------------------
# Metric computation
# ---------------------------------------------------------------------------

def compute_metrics(history: list[float]) -> dict:
    """Given history (oldest→newest), return the full metrics dict."""
    # Pad to MAX_HISTORY if we have fewer entries
    while len(history) < MAX_HISTORY:
        history.insert(0, history[0] if history else 0)
    history = history[-MAX_HISTORY:]  # trim if too long

    latest  = history[-1]
    w1_ago  = history[-2]
    m1_ago  = history[-5]  # ~4 weeks back
    avg_3m  = round(mean(history), 3)

    w_chg = round((latest - w1_ago) / w1_ago * 100, 2) if w1_ago else 0.0
    m_chg = round((latest - m1_ago) / m1_ago * 100, 2) if m1_ago else 0.0

    return {
        "latest_price_usd":    round(latest, 3),
        "price_1w_ago_usd":    round(w1_ago, 3),
        "price_1m_ago_usd":    round(m1_ago, 3),
        "avg_3m_usd":          avg_3m,
        "weekly_change_pct":   w_chg,
        "monthly_change_pct":  m_chg,
        "history_12w":         [round(p, 3) for p in history],
    }


# ---------------------------------------------------------------------------
# Main
# ---------------------------------------------------------------------------

def main():
    today = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")

    # Load existing data (fallback if a country fails to scrape)
    existing = {}
    if os.path.exists(OUTPUT_PATH):
        with open(OUTPUT_PATH, "r", encoding="utf-8") as f:
            try:
                old_data = json.load(f)
                for c in old_data.get("countries", []):
                    existing[c["id"]] = c
            except json.JSONDecodeError:
                print("Warning: could not parse existing JSON, starting fresh.")

    countries_out = []
    country_ids   = list(COUNTRY_SLUGS.keys())

    for idx, cid in enumerate(country_ids, 1):
        print(f"[{idx:2d}/{len(country_ids)}] {cid} …", flush=True)

        prev = existing.get(cid, {})

        # ── Gasoline ──
        gas_history = scrape_gasoline(cid)
        if gas_history:
            gas_metrics = compute_metrics(gas_history)
        else:
            print(f"  ⚠ Using cached gasoline data for {cid}", flush=True)
            gas_metrics = prev.get("gasoline") or compute_metrics([0.0] * MAX_HISTORY)

        time.sleep(REQUEST_DELAY)

        # ── Jet fuel ──
        jet_history = scrape_jet_fuel(cid)
        if jet_history:
            jet_metrics = compute_metrics(jet_history)
        else:
            print(f"  ⚠ Using cached jet fuel data for {cid}", flush=True)
            jet_metrics = prev.get("jet_fuel") or compute_metrics([0.0] * MAX_HISTORY)

        countries_out.append({
            "id":       prev.get("id",     cid),
            "name":     prev.get("name",   cid),
            "flag":     prev.get("flag",   ""),
            "region":   prev.get("region", ""),
            "gasoline": gas_metrics,
            "jet_fuel": jet_metrics,
        })

        time.sleep(REQUEST_DELAY)

    output = {
        "last_updated": today,
        "source":       "GlobalPetrolPrices.com",
        "note":         "Prices in USD per liter. Updated weekly via GitHub Actions.",
        "countries":    countries_out,
    }

    os.makedirs(os.path.dirname(OUTPUT_PATH), exist_ok=True)
    with open(OUTPUT_PATH, "w", encoding="utf-8") as f:
        json.dump(output, f, indent=2, ensure_ascii=False)

    print(f"\n✓ Wrote {len(countries_out)} countries → {OUTPUT_PATH}")


if __name__ == "__main__":
    main()
