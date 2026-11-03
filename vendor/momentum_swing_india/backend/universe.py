"""
Trading universe: liquid, large/mid-cap NSE names (Nifty 200-style).

A curated static list is bundled so the app works out of the box. To refresh
it against the live Nifty 200 constituents, run:

    python scripts/update_universe.py

which pulls the official constituent CSV from NSE Indices and rewrites
backend/universe_symbols.txt. If that file exists it takes precedence over
the static list below.
"""

from __future__ import annotations

import os

_HERE = os.path.dirname(os.path.abspath(__file__))
_OVERRIDE = os.path.join(_HERE, "universe_symbols.txt")

# Curated liquid universe (Nifty 100 + prominent liquid midcaps).
# Symbols are NSE tickers; ".NS" is appended for Yahoo Finance.
STATIC_UNIVERSE = [
    # Nifty 50 core
    "RELIANCE", "TCS", "HDFCBANK", "ICICIBANK", "INFY", "BHARTIARTL", "SBIN",
    "LICI", "ITC", "HINDUNILVR", "LT", "BAJFINANCE", "HCLTECH", "MARUTI",
    "SUNPHARMA", "KOTAKBANK", "AXISBANK", "ULTRACEMCO", "NTPC", "TITAN",
    "ADANIENT", "ADANIPORTS", "ONGC", "WIPRO", "M&M", "POWERGRID", "TATAMOTORS",
    "JSWSTEEL", "TATASTEEL", "COALINDIA", "BAJAJFINSV", "NESTLEIND", "ASIANPAINT",
    "GRASIM", "HINDALCO", "TECHM", "EICHERMOT", "DRREDDY", "CIPLA", "SBILIFE",
    "HDFCLIFE", "DIVISLAB", "BRITANNIA", "INDUSINDBK", "APOLLOHOSP", "TATACONSUM",
    "BAJAJ-AUTO", "HEROMOTOCO", "BPCL", "SHRIRAMFIN",
    # Next 50 / liquid midcaps
    "DMART", "ZOMATO", "PIDILITIND", "SIEMENS", "ABB", "IOC", "DLF", "VBL",
    "TRENT", "HAL", "BEL", "VEDL", "GAIL", "GODREJCP", "AMBUJACEM", "DABUR",
    "HAVELLS", "BOSCHLTD", "CHOLAFIN", "TVSMOTOR", "SHREECEM", "ICICIPRULI",
    "ICICIGI", "BANKBARODA", "PNB", "CANBK", "UNIONBANK", "IDFCFIRSTB",
    "BERGEPAINT", "MARICO", "COLPAL", "MCDOWELL-N", "PGHH", "TORNTPHARM",
    "LUPIN", "AUROPHARMA", "ALKEM", "ZYDUSLIFE", "BIOCON", "GLENMARK",
    "MAXHEALTH", "FORTIS", "LALPATHLAB", "PERSISTENT", "COFORGE", "MPHASIS",
    "LTIM", "OFSS", "TATAELXSI", "KPITTECH", "POLYCAB", "DIXON", "VOLTAS",
    "BLUESTARCO", "CROMPTON", "ASTRAL", "SUPREMEIND", "CUMMINSIND", "THERMAX",
    "BHEL", "IRCTC", "CONCOR", "INDIGO", "PIIND", "SRF", "UPL", "DEEPAKNTR",
    "TATACHEM", "TATAPOWER", "ADANIGREEN", "ADANIPOWER", "JSWENERGY", "NHPC",
    "SJVN", "RECLTD", "PFC", "IRFC", "HUDCO", "LICHSGFIN", "MUTHOOTFIN",
    "BAJAJHLDNG", "SBICARD", "PAYTM", "POLICYBZR", "NAUKRI", "INDHOTEL",
    "OBEROIRLTY", "GODREJPROP", "PRESTIGE", "PHOENIXLTD", "LODHA",
    "JINDALSTEL", "SAIL", "NMDC", "NATIONALUM", "HINDZINC", "APLAPOLLO",
    "MOTHERSON", "BHARATFORG", "BALKRISIND", "MRF", "APOLLOTYRE", "EXIDEIND",
    "ASHOKLEY", "ESCORTS", "M&MFIN", "MANAPPURAM", "FEDERALBNK", "AUBANK",
    "IDBI", "YESBANK", "BANDHANBNK", "RBLBANK", "PAGEIND", "ABFRL", "BATAINDIA",
    "JUBLFOOD", "DEVYANI", "UNITDSPR", "RADICO", "EMAMILTD", "PATANJALI",
    "PETRONET", "IGL", "MGL", "GUJGASLTD", "OIL", "HINDPETRO", "CGPOWER",
    "SUZLON", "INOXWIND", "BSE", "MCX", "CDSL", "CAMS", "ANGELONE", "KFINTECH",
    "IEX", "NYKAA", "DELHIVERY", "SONACOMS", "UNOMINDA", "TIINDIA", "ZFCVINDIA",
    "SOLARINDS", "BDL", "MAZDOCK", "COCHINSHIP", "GRSE", "RVNL", "IRCON",
    "NBCC", "KEC", "KALYANKJIL", "TITAGARH", "JYOTICNC",
]


def load_universe() -> list[str]:
    """Return NSE symbols; user override file wins over the static list."""
    if os.path.exists(_OVERRIDE):
        with open(_OVERRIDE) as f:
            syms = [ln.strip().upper() for ln in f if ln.strip() and not ln.startswith("#")]
        if syms:
            return syms
    return STATIC_UNIVERSE


def to_yahoo(symbol: str) -> str:
    return f"{symbol}.NS"
