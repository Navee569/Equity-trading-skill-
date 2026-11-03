"""
Refresh the trading universe from the official Nifty 200 constituent list.

Writes backend/universe_symbols.txt, which takes precedence over the static
list bundled in backend/universe.py.

Usage:
    python scripts/update_universe.py
"""

import os
import sys

import pandas as pd
import requests

URL = "https://niftyindices.com/IndexConstituent/ind_nifty200list.csv"
HEADERS = {"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64)"}

OUT = os.path.join(os.path.dirname(os.path.abspath(__file__)),
                   "..", "backend", "universe_symbols.txt")


def main() -> None:
    print(f"Downloading {URL} ...")
    r = requests.get(URL, headers=HEADERS, timeout=30)
    r.raise_for_status()
    from io import StringIO
    df = pd.read_csv(StringIO(r.text))
    col = "Symbol" if "Symbol" in df.columns else df.columns[2]
    symbols = sorted(df[col].astype(str).str.strip().str.upper().unique())
    if len(symbols) < 150:
        sys.exit(f"Sanity check failed: only {len(symbols)} symbols parsed.")
    with open(os.path.abspath(OUT), "w") as f:
        f.write("# Nifty 200 constituents (auto-generated)\n")
        f.write("\n".join(symbols) + "\n")
    print(f"Wrote {len(symbols)} symbols to backend/universe_symbols.txt")


if __name__ == "__main__":
    main()
