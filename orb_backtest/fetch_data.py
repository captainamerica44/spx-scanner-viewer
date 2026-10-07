"""
Step 1 of the SPX 0DTE ORB backtest: download 1-minute bars from the Massive API.

What it does
  1. Tries SPX itself (Massive ticker "I:SPX"). That needs an Indices plan.
  2. If SPX is not allowed on your plan, it falls back to SPY. The backtest
     later multiplies SPY prices by SPY_TO_SPX (about 10) to get SPX points.
  3. Saves everything to data/bars_1min.csv so the backtest never has to
     download again. Delete that file if you want a fresh pull.

How to run
  python fetch_data.py

Your API key is read from the MASSIVE_API_KEY environment variable. If it is
not set, the script asks you to paste it in.
"""

import os
import sys
import time
from datetime import date, timedelta

import pandas as pd
import requests

BASE_URL = "https://api.massive.com"
DATA_FILE = os.path.join(os.path.dirname(os.path.abspath(__file__)), "data", "bars_1min.csv")
DAYS_BACK = 365  # one year of history


def get_api_key():
    """Read the key from the environment, or ask for it."""
    key = os.environ.get("MASSIVE_API_KEY", "").strip()
    if not key:
        key = input("Paste your Massive API key and press Enter: ").strip()
    if not key:
        sys.exit("No API key given, stopping.")
    return key


def get_json(url, params):
    """GET a URL and return the JSON. Waits and retries if we hit the rate limit."""
    for attempt in range(6):
        resp = requests.get(url, params=params, timeout=60)
        if resp.status_code == 429:  # too many requests: free plans allow ~5 per minute
            print("    rate limited, waiting 65 seconds...")
            time.sleep(65)
            continue
        return resp
    return resp


def fetch_month(ticker, start, end, api_key):
    """Download all 1-minute bars for one ticker between two dates (inclusive)."""
    url = f"{BASE_URL}/v2/aggs/ticker/{ticker}/range/1/minute/{start}/{end}"
    params = {"adjusted": "true", "sort": "asc", "limit": 50000, "apiKey": api_key}
    rows = []
    while url:
        resp = get_json(url, params)
        if resp.status_code != 200:
            # Return the error so the caller can decide (e.g. fall back to SPY)
            return None, f"HTTP {resp.status_code}: {resp.text[:300]}"
        payload = resp.json()
        rows.extend(payload.get("results", []))
        # Massive splits big answers into pages; next_url points at the next page
        url = payload.get("next_url")
        params = {"apiKey": api_key}  # next_url already carries the other settings
    return rows, None


def fetch_ticker(ticker, api_key):
    """Download one year for a ticker, a month at a time. Returns a DataFrame or None."""
    end = date.today() - timedelta(days=1)
    start = end - timedelta(days=DAYS_BACK)
    all_rows = []
    chunk_start = start
    while chunk_start <= end:
        chunk_end = min(chunk_start + timedelta(days=30), end)
        print(f"  {ticker}: {chunk_start} to {chunk_end}")
        rows, error = fetch_month(ticker, chunk_start, chunk_end, api_key)
        if error:
            print(f"  could not download {ticker}: {error}")
            return None
        all_rows.extend(rows)
        chunk_start = chunk_end + timedelta(days=1)

    if not all_rows:
        print(f"  {ticker}: the API answered but returned no bars")
        return None

    df = pd.DataFrame(all_rows)
    # t = bar start time in milliseconds since 1970 (UTC). o/h/l/c = prices.
    df = df.rename(columns={"t": "ts_ms", "o": "open", "h": "high", "l": "low", "c": "close", "v": "volume"})
    if "volume" not in df:
        df["volume"] = 0  # index bars have no volume
    df = df[["ts_ms", "open", "high", "low", "close", "volume"]]
    df = df.drop_duplicates("ts_ms").sort_values("ts_ms")
    df["symbol"] = ticker
    return df


def main():
    if os.path.exists(DATA_FILE):
        print(f"{DATA_FILE} already exists. Delete it first if you want a fresh download.")
        return

    api_key = get_api_key()

    print("Trying SPX (I:SPX)...")
    df = fetch_ticker("I:SPX", api_key)
    if df is None:
        print("\nSPX not available, falling back to SPY (will be scaled to SPX points)...")
        df = fetch_ticker("SPY", api_key)
    if df is None:
        sys.exit("Could not download SPX or SPY. Check your API key and plan.")

    os.makedirs(os.path.dirname(DATA_FILE), exist_ok=True)
    df.to_csv(DATA_FILE, index=False)
    print(f"\nSaved {len(df):,} bars of {df['symbol'].iloc[0]} to {DATA_FILE}")


if __name__ == "__main__":
    main()
