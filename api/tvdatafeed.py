# Requirements (Python 3.10+):
#   python -m pip install --upgrade pip
#   pip install fastapi uvicorn pandas sqlalchemy
#   pip install https://github.com/rongardF/tvdatafeed/archive/refs/heads/main.zip
# (not: pip install git+https://github.com/rongardF/tvdatafeed.git)


import json
import time
import asyncio
import os
import argparse
import pandas as pd
from datetime import datetime
from typing import List, Optional, Any, Dict
from pydantic import BaseModel
from fastapi import FastAPI
import uvicorn
from tvDatafeed import TvDatafeed, Interval
from sqlalchemy import create_engine, text, inspect
import logging

logger = logging.getLogger("uvicorn")

# ==========================================
# 1. PYDANTIC MODELS
# ==========================================
class ServiceError(BaseModel):
    Property: Optional[str] = None
    Code: Optional[str] = None
    Message: Optional[str] = None

class ServiceResult(BaseModel):
    Success: bool = True
    Errors: List[ServiceError] = []
    Used: bool = False
    Result: Any = None

# ==========================================
# 2. ARGUMENTS & CONFIGURATION
# ==========================================
# Priority order: defaults < config.json < command-line arguments.
# (Previously, the presence of config.json caused the arguments to be ignored: the port passed by the
#  launcher was not applied and the health check failed.)
parser = argparse.ArgumentParser(description="TradingView API Config")
parser.add_argument("--maxbars",      type=int, default=None, help="Maximum number of candles")
parser.add_argument("--port",         type=int, default=None, help="API port")
parser.add_argument("--dbconnection", type=str, default=None, help="Database connection string")
parser.add_argument("--tvuser",       type=str, default=None, help="TradingView user name (optional)")
parser.add_argument("--tvpassword",   type=str, default=None, help="TradingView password (optional)")
parser.add_argument("--config",       type=str, default=None, help="Path to config.json")
args, unknown = parser.parse_known_args()

config = {
    "max_bars":             5000,
    "port":                 5239,
    "db_connection_string": "sqlite:///local_cache.db",
    # TradingView credentials: OPTIONAL. Without them the API runs in anonymous mode, which is enough for
    # stocks, indices, currencies, rates and economic indicators. They are only useful for some symbols
    # (CME futures, premium data) that TradingView serves in degraded form to anonymous users.
    "tv_username":          "",
    "tv_password":          "",
    # ── Security ─────────────────────────────────────────────────────────────
    # Web pages allowed to call the API from a browser ("null" = file opened from disk).
    # Add for example "https://finance-dash.pages.dev" for the online version.
    "allowed_origins":      ["null"],
    # Key required from web pages (X-Api-Key header). "" = no key: browsers are then refused.
    # Local programs that are not browsers (scripts, curl) do not need it.
    "api_key":              "",
    # Diagnostic endpoint /tvdatafeedapi/debug/raw (disabled by default).
    "enable_debug_endpoint": False,
    # Cap on TradingView calls per rolling hour (beyond it: HTTP 429), to avoid the account/IP being blocked.
    "tv_calls_per_hour":    400,
    # Cache retention, in days: a series (symbol + exchange + interval) that nobody has requested
    # during this period is deleted from the database. In memory, a series unused for 24 h
    # is released (it stays in the database and is read again on the next request). 0 = never purged.
    "cache_retention_days": 30,
}

# config.json: explicit path (--config), otherwise the working directory, otherwise the script folder.
SCRIPT_DIR = os.path.dirname(os.path.abspath(__file__))
for CONFIG_FILE in [args.config, os.path.join(os.getcwd(), "config.json"), os.path.join(SCRIPT_DIR, "config.json")]:
    if CONFIG_FILE and os.path.exists(CONFIG_FILE):
        with open(CONFIG_FILE, "r", encoding="utf-8-sig") as f:  # accepts the BOM written by PowerShell
            config.update(json.load(f))
        break

for key, value in (("max_bars", args.maxbars), ("port", args.port), ("db_connection_string", args.dbconnection),
                   ("tv_username", args.tvuser), ("tv_password", args.tvpassword)):
    if value is not None:
        config[key] = value

MAX_BARS = max(10, min(int(config.get("max_bars", 5000) or 5000), 20000))
# First load of a series: not before 1970. On Windows, tvDatafeed converts dates with
# datetime.fromtimestamp(), which fails on dates before 1970 ([Errno 22] Invalid argument):
# 5000 months go back to 1609 (US inflation since 1914), 5000 weeks to 1930.
INIT_BARS = {"MONTH_1": 600, "WEEK_1": 2500}
PORT     = config.get("port", 5239)
DB_CONN  = config.get("db_connection_string", "")
TV_USER  = config.get("tv_username", "")
TV_PASS  = config.get("tv_password", "")
ALLOWED_ORIGINS = [str(o).rstrip("/") for o in (config.get("allowed_origins") or []) if str(o).strip()]
API_KEY  = str(config.get("api_key") or "")
DEBUG_ENDPOINT = bool(config.get("enable_debug_endpoint", False))
TV_CALLS_PER_HOUR = max(10, int(config.get("tv_calls_per_hour", 400) or 400))
try:
    CACHE_RETENTION_DAYS = max(0.0, float(config.get("cache_retention_days", 30)))
except (TypeError, ValueError):
    CACHE_RETENTION_DAYS = 30.0

# ──────────────────────────────────────────────────────────────────────────────
# SYSTEM LOCAL TIME ZONE
# ──────────────────────────────────────────────────────────────────────────────
# Internally tvDatafeed uses `datetime.datetime.fromtimestamp(epoch)` WITHOUT
# a tz argument, which produces a NAIVE datetime in the machine's LOCAL TIME.
# Reference:
#   https://github.com/rongardF/tvdatafeed  →  main.py:
#       ts = datetime.datetime.fromtimestamp(float(xi[4]))
#
# To get the correct UTC time back, each naive value is converted back to an epoch with the
# operating system's rules (daylight saving time included), see _normalize_df.
# ──────────────────────────────────────────────────────────────────────────────
LOCAL_TZ = datetime.now().astimezone().tzinfo
logger.info(f"Local time zone of this machine (tvDatafeed returns local times): {LOCAL_TZ}")

engine = None
if DB_CONN:
    try:
        connect_args = {"check_same_thread": False, "timeout": 30} if DB_CONN.startswith("sqlite") else {}
        engine = create_engine(DB_CONN, connect_args=connect_args)
        logger.info("Database connected.")
    except Exception as e:
        logger.error(f"Database connection error. Memory-only mode enabled. ({e})")

try:
    if TV_USER and TV_PASS:
        tv = TvDatafeed(TV_USER, TV_PASS)
        logger.info("tvDatafeed initialised in AUTHENTICATED mode.")
    else:
        tv = TvDatafeed()
        logger.warning(
            "tvDatafeed initialised in ANONYMOUS mode (nologin). "
            "This is enough for stocks, indices, currencies, rates and indicators. "
            "Some symbols (CME futures such as NQ1!/ES1!, premium data) are served by TradingView "
            "as a DEGRADED feed: typically long runs of flat candles, without any error. "
            "To fix it, set tv_username / tv_password in config.json "
            "(a free TradingView account is enough in most cases)."
        )
except Exception as e:
    logger.error(f"TradingView initialisation error: {e}")
    tv = TvDatafeed()

INTERVAL_MAP = {
    "MINUTE_1":  Interval.in_1_minute,  "MINUTE_3":  Interval.in_3_minute,
    "MINUTE_5":  Interval.in_5_minute,  "MINUTE_15": Interval.in_15_minute,
    "MINUTE_30": Interval.in_30_minute, "MINUTE_45": Interval.in_45_minute,
    "HOUR_1":    Interval.in_1_hour,    "HOUR_2":    Interval.in_2_hour,
    "HOUR_3":    Interval.in_3_hour,    "HOUR_4":    Interval.in_4_hour,
    "DAY_1":     Interval.in_daily,     "WEEK_1":    Interval.in_weekly,
    "MONTH_1":   Interval.in_monthly,
}

INTERVAL_SECONDS = {
    "MINUTE_1":  60,    "MINUTE_3":  180,   "MINUTE_5":  300,
    "MINUTE_15": 900,   "MINUTE_30": 1800,  "MINUTE_45": 2700,
    "HOUR_1":    3600,  "HOUR_2":    7200,  "HOUR_3":   10800, "HOUR_4": 14400,
    "DAY_1":    86400,  "WEEK_1":  604800,  "MONTH_1": 2592000,
}

# Maximum number of consecutive missing candles we agree to fill
# with flat synthetic candles. Beyond that, it is considered a
# real gap (weekend, holiday, futures/stock session, data outage...)
# and the gap is kept as is.
MAX_FILLABLE_GAP_BARS = 3

# Interactive documentation (/docs, /openapi.json) disabled: useless in production and it exposes the API surface.
app = FastAPI(title="TVDatafeed C# Gateway", docs_url=None, redoc_url=None, openapi_url=None)

# ── SECURITY ────────────────────────────────────────────────────────────────────
import re
import secrets
from fastapi.responses import JSONResponse
from fastapi.middleware.cors import CORSMiddleware
from starlette.middleware.trustedhost import TrustedHostMiddleware

SYMBOL_RE   = re.compile(r"^[A-Za-z0-9._!&-]{1,40}$")
EXCHANGE_RE = re.compile(r"^[A-Za-z0-9_]{1,30}$")

def _deny(status: int, code: str, message: str) -> JSONResponse:
    return JSONResponse(status_code=status, content={"Success": False, "Used": False, "Result": None,
                                                     "Errors": [{"Code": code, "Message": message}]})

@app.middleware("http")
async def security_gate(request, call_next):
    """
    - Browsers: origin in allowed_origins, and the X-Api-Key header (api_key must be set).
      (Otherwise any website could make the browser call a local API.)
    - Local programs that are not browsers: allowed, the API only listens on 127.0.0.1.
    - /isalive stays open (service health check), no sensitive data.
    """
    origin = request.headers.get("origin")
    if origin is not None and origin.rstrip("/") not in ALLOWED_ORIGINS:
        return _deny(403, "ORIGIN_DENIED", "Origin not allowed.")
    # Request coming from a browser: Origin header, or Sec-Fetch-* / Referer headers. A malicious site
    # can call the API WITHOUT an Origin header (<img> tag, no-cors fetch): it cannot read the response,
    # but the TradingView call still happens. Every browser request must therefore present the key.
    from_browser = (origin is not None or request.headers.get("sec-fetch-site") is not None
                    or request.headers.get("sec-fetch-mode") is not None or request.headers.get("referer") is not None)
    if (from_browser and request.method != "OPTIONS" and not request.url.path.endswith("/isalive")
            and (not API_KEY or not secrets.compare_digest(request.headers.get("x-api-key", ""), API_KEY))):
        return _deny(401, "BAD_KEY", "Missing or wrong access key (X-Api-Key header)."
                     + ("" if API_KEY else " Set api_key in config.json."))
    response = await call_next(request)
    response.headers["X-Content-Type-Options"] = "nosniff"
    response.headers["Cache-Control"] = "no-store"
    return response

# Read-only, from allowed pages only
app.add_middleware(CORSMiddleware, allow_origins=ALLOWED_ORIGINS, allow_methods=["GET"],
                   allow_headers=["X-Api-Key"], allow_credentials=False, max_age=600)

@app.middleware("http")
async def allow_private_network(request, call_next):
    # Chrome/Edge: a page published on the internet must be allowed to call a local API.
    # Placed around CORS so that preflight (OPTIONS) responses are completed too.
    response = await call_next(request)
    origin = request.headers.get("origin")
    if (origin is not None and origin.rstrip("/") in ALLOWED_ORIGINS
            and request.headers.get("access-control-request-private-network")):
        response.headers["Access-Control-Allow-Private-Network"] = "true"
    return response
# Rejects foreign host names: protects against "DNS rebinding"
# (a site pointing its own domain name to 127.0.0.1)
app.add_middleware(TrustedHostMiddleware, allowed_hosts=["localhost", "127.0.0.1"])

# The in-memory cache ALWAYS holds tz-aware UTC Timestamps
cache_dict: Dict[str, pd.DataFrame] = {}
last_update_attempt: Dict[str, float] = {}
live_cache: Dict[str, tuple] = {}  # current candle per series: (time, candles), reused for 60 s
last_access: Dict[str, float] = {}     # last request of each series (cache purge)
last_db_touch: Dict[str, float] = {}   # last time this date was written to the database (at most once an hour)
MEM_IDLE_SECONDS = 24 * 3600 if CACHE_RETENTION_DAYS == 0 else min(24 * 3600, CACHE_RETENTION_DAYS * 86400)
PURGE_EVERY_SECONDS = 6 * 3600
tv_lock = asyncio.Lock()
series_locks: Dict[str, asyncio.Lock] = {}  # one cache initialisation / update per series at a time
last_api_call = 0.0
tv_call_times: List[float] = []  # times of the TradingView calls of the last hour (TV_CALLS_PER_HOUR cap)

class TvBudgetExceeded(Exception):
    pass

def _tv_budget_take():
    now = time.time()
    while tv_call_times and now - tv_call_times[0] > 3600:
        tv_call_times.pop(0)
    if len(tv_call_times) >= TV_CALLS_PER_HOUR:
        raise TvBudgetExceeded(f"Cap of {TV_CALLS_PER_HOUR} TradingView calls per hour reached: try again later.")
    tv_call_times.append(now)

# ==========================================
# 3. DATE HELPERS
# ==========================================

def format_to_csharp(dt_series: pd.Series) -> pd.Series:
    """
    Serialises a series of tz-aware UTC Timestamps to the C# format
    "yyyy-MM-dd HH:mm:ss.fff zzz"  →  e.g. "2026-04-21 09:00:00.000 +00:00"
    (the C# `zzz` specifier produces "+HH:mm", hence "+00:00" for UTC).
    """
    if dt_series.dt.tz is None:
        # Safety: if a naive value is ever received, assume it is already UTC
        utc = dt_series.dt.tz_localize('UTC')
    else:
        utc = dt_series.dt.tz_convert('UTC')

    # Back to naive UTC only for strftime (avoids any local interference)
    naive_utc = utc.dt.tz_localize(None)
    return naive_utc.dt.strftime('%Y-%m-%d %H:%M:%S.%f').str[:-3] + ' +00:00'


def parse_csharp_date(date_str: str) -> pd.Timestamp:
    """
    Parses a date in the C# format "yyyy-MM-dd HH:mm:ss.fff zzz"
    (e.g. "2026-04-21 09:00:00.000 +00:00" or "2026-04-21 11:00:00.000 +02:00")
    into a tz-aware UTC Timestamp.
    """
    ts = pd.to_datetime(date_str, utc=True)
    if ts.tzinfo is None:
        # Should never happen with utc=True, but just in case
        raise ValueError("Date without a time zone offset")
    return ts


def _normalize_df(df: pd.DataFrame) -> pd.DataFrame:
    """
    Converts the DataFrame returned by tvDatafeed to tz-aware UTC Timestamps.

    ── WHY IT IS NEEDED ─────────────────────────────────────────────────────
    The tvDatafeed library builds its timestamps with:
        ts = datetime.datetime.fromtimestamp(epoch)    # NO tz
    The result is a NAIVE datetime expressed in the machine's LOCAL TIME.
    E.g. for a candle closing at 09:00 UTC on a UTC+2 machine,
        tvDatafeed returns the naive 11:00 (not 09:00).

    ── PITFALL TO AVOID ─────────────────────────────────────────────────────
    `pd.Timestamp.timestamp()` treats a naive value as UTC (unlike the
    stdlib `datetime.timestamp()`, which treats it as LOCAL).
    So do NOT use `series.apply(lambda x: x.timestamp())`.

    ── THE RIGHT APPROACH ───────────────────────────────────────────────────
    Convert each naive value back to an epoch with datetime.timestamp(), which uses the
    operating system's time-zone rules (DST included), then build UTC timestamps from it.
    """
    df = df.reset_index()
    if 'symbol' in df.columns:
        df = df.drop(columns=['symbol'])

    dt = pd.to_datetime(df['datetime'])

    if dt.dt.tz is None:
        # Normal case: tvDatafeed returns naive local-time values built with fromtimestamp().
        # datetime.timestamp() on a naive value applies the OS time-zone rules, daylight saving
        # included: it is the exact inverse. (A fixed offset taken at startup was wrong for every
        # candle on the other side of a DST change, enough to move a daily candle to the previous day.)
        def _to_epoch(x):
            try:
                return x.to_pydatetime().timestamp() if pd.notna(x) else float('nan')
            except (OSError, OverflowError, ValueError):
                return float('nan')
        dt_utc = pd.to_datetime(dt.map(_to_epoch), unit='s', utc=True)
    else:
        # In case tvDatafeed ever starts returning tz-aware values
        dt_utc = dt.dt.tz_convert('UTC')

    df['datetime'] = dt_utc
    # Drop any NaT coming from ambiguous/non-existent hours
    df = df.dropna(subset=['datetime']).reset_index(drop=True)

    # Filter "phantom" candles (see _filter_phantom_bars)
    df = _filter_phantom_bars(df, context="tvDatafeed")
    return df


def _filter_phantom_bars(df: pd.DataFrame, context: str = "") -> pd.DataFrame:
    """
    Removes "phantom" candles = identical OHLC AND volume == 0.

    ── WHY ──────────────────────────────────────────────────────────────────
    tvDatafeed regularly returns such candles to mark periods when the
    market is closed:
      • Weekends / nights on CME futures (NQ1!, ES1!, CL1!…)
      • Holidays / circuit breakers on stocks
      • Daily CME maintenance break 16:00-17:00 CT
    These candles represent no real activity and, shown end to end,
    form the infamous "flat line" on the chart.

    ── WHY IT IS SAFE ───────────────────────────────────────────────────────
    The filter only applies to series that have volume: an economic indicator or
    a rate never has volume, and each of its candles has identical OHLC by nature.

    On a liquid market (NQ1!, major spot cryptos, forex), a REAL candle
    always has volume > 0: even a tight consolidation candle (identical
    OHLC by coincidence) has at least one trade, hence non-zero volume.
    The joint condition "identical OHLC AND volume==0" is therefore a
    robust marker of a synthetic / market-closed candle.
    """
    if df.empty:
        return df
    # Series with no volume at all (TVC: rates, ECONOMICS: indicators, FRED: series…): one value per
    # period, hence identical OHLC and zero volume on ALL candles. These are not phantom
    # candles; filtering them would empty the series ("No data").
    if 'volume' not in df.columns or not (pd.to_numeric(df['volume'], errors='coerce').fillna(0) > 0).any():
        return df
    phantom = (
        (df['open']  == df['high']) &
        (df['high']  == df['low'])  &
        (df['low']   == df['close']) &
        (df['volume'] == 0)
    )
    n = int(phantom.sum())
    if n:
        ctx = f" [{context}]" if context else ""
        logger.info(f"Filtered {n} phantom candle(s) (identical OHLC + volume=0){ctx}")
        df = df[~phantom].reset_index(drop=True)
    return df


def _split_last(df: pd.DataFrame):
    """Splits off the last (possibly incomplete) candle from the rest."""
    if df.empty:
        return df, pd.DataFrame(columns=df.columns)
    return df.iloc[:-1].copy(), df.iloc[-1:].copy()


def _fill_gaps(df: pd.DataFrame, interval: str) -> pd.DataFrame:
    """
    Fills ONLY small gaps (≤ MAX_FILLABLE_GAP_BARS missing candles
    between two consecutive real candles) with flat synthetic candles.

    Large gaps (weekends, futures/stock sessions, holidays, DST, data outages)
    are KEPT as is, without synthetic candles.

    ── WHY NOT pd.date_range AS BEFORE ───────────────────────────────────────
    The old approach generated a regular UTC grid (freq='4h', etc.) and
    reindexed onto it. That works for 24/7 crypto but breaks as soon as
    candles do not align to a fixed UTC grid, in particular:
      • NQ1!/ES1! and other CME futures: candles aligned on the 17:00 CT
        session. When daylight saving time changes, UTC timestamps shift
        by 1 h → every post-DST candle is dropped by the reindex and
        replaced with forward-filled flat candles.
      • Non-24/7 markets in general: weekends/holidays created long runs
        of absurd synthetic candles.

    ── NEW APPROACH ──────────────────────────────────────────────────────────
    Compute the gap between each pair of consecutive candles. If the gap
    matches 1-N missing candles (small data glitch), interpolate with flat
    candles at the previous close. Otherwise keep the gap.
    """
    if df.empty or len(df) < 2:
        return df

    interval_sec = INTERVAL_SECONDS.get(interval)
    # Daily, weekly and monthly series: a 1-3 candle gap is a weekend or a holiday, not a data glitch.
    # Filling it created flat Saturday/Sunday candles (deleted again as "phantoms" at the next load).
    if not interval_sec or interval_sec >= 86400:
        return df

    df = df.sort_values('datetime').reset_index(drop=True)

    # n_missing[i] = number of missing candles between candle i-1 and candle i
    gaps_sec = df['datetime'].diff().dt.total_seconds()
    n_missing = (gaps_sec / interval_sec).round().fillna(1).astype(int) - 1

    fillable_mask = (n_missing >= 1) & (n_missing <= MAX_FILLABLE_GAP_BARS)
    if not fillable_mask.any():
        return df

    rows_to_insert = []
    for i in df.index[fillable_mask]:
        prev_dt    = df.loc[i - 1, 'datetime']
        prev_close = df.loc[i - 1, 'close']
        n = int(n_missing.loc[i])
        for k in range(1, n + 1):
            rows_to_insert.append({
                'datetime': prev_dt + pd.Timedelta(seconds=interval_sec * k),
                'open':   prev_close,
                'high':   prev_close,
                'low':    prev_close,
                'close':  prev_close,
                'volume': 0.0,
            })

    if rows_to_insert:
        df_synth = pd.DataFrame(rows_to_insert)
        df = (pd.concat([df, df_synth], ignore_index=True)
                .sort_values('datetime')
                .reset_index(drop=True))

    return df


# ==========================================
# 4. TV CALL (with rate limiting)
# ==========================================
async def fetch_tv_data(symbol: str, exchange: str, interval: Interval, n_bars: int) -> pd.DataFrame:
    global last_api_call
    async with tv_lock:
        _tv_budget_take()  # hourly cap: raises TvBudgetExceeded without calling TradingView
        elapsed = time.time() - last_api_call
        if elapsed < 2:
            await asyncio.sleep(2 - elapsed)
        try:
            logger.info(f"fetch_tv_data → Exchange={exchange} Symbol={symbol} Interval={interval} Nbars={n_bars}")
            df = await asyncio.to_thread(
                tv.get_hist, symbol=symbol, exchange=exchange, interval=interval, n_bars=n_bars
            )
            if df is None:
                logger.warning(f"tvDatafeed returned None for {symbol}/{exchange}/{interval}")
            else:
                logger.info(f"tvDatafeed returned {len(df)} row(s) for {symbol}/{exchange}/{interval}")
        except Exception as e:
            last_api_call = time.time()
            raise Exception(f"TradingView error: {str(e)}")
        last_api_call = time.time()
        return df


# ==========================================
# 5. DATABASE
# ==========================================
def load_from_db(symbol: str, exchange: str, interval: str) -> Optional[pd.DataFrame]:
    """
    Reads candles from the database. Dates are stored there in the C# format
    "yyyy-MM-dd HH:mm:ss.fff +00:00" and converted back to tz-aware UTC
    Timestamps in memory.
    """
    if engine is None:
        return None
    try:
        if not inspect(engine).has_table('historical_bars'):
            return None

        query = text("""
            SELECT * FROM historical_bars
            WHERE symbol = :symbol AND exchange = :exchange AND interval = :interval
        """)
        df = pd.read_sql(query, engine, params={"symbol": symbol, "exchange": exchange, "interval": interval})

        if not df.empty:
            # The stored format includes the offset (+00:00); utc=True guarantees a correct conversion
            df['datetime'] = pd.to_datetime(df['datetime'], utc=True)
            df = df.drop(columns=['symbol', 'exchange', 'interval'])
            df = (df.drop_duplicates(subset=['datetime'])
                    .sort_values('datetime')
                    .reset_index(drop=True))

            # Self-cleaning: removes IN MEMORY the phantoms already present in the database
            # (leftovers of a broken _fill_gaps in earlier versions, or tvDatafeed
            # phantom candles persisted before the filter was added).
            df_clean = _filter_phantom_bars(df, context=f"DB cache {symbol}/{exchange}/{interval}")

            # If something was actually cleaned, apply it IN THE DATABASE too
            # so the cleanup is not redone on every load.
            if len(df_clean) < len(df):
                try:
                    with engine.begin() as conn:
                        result = conn.execute(text("""
                            DELETE FROM historical_bars
                            WHERE symbol   = :symbol
                              AND exchange = :exchange
                              AND interval = :interval
                              AND open  = high
                              AND high  = low
                              AND low   = close
                              AND volume = 0
                        """), {"symbol": symbol, "exchange": exchange, "interval": interval})
                        logger.info(
                            f"Database cleanup: {result.rowcount} phantom candle(s) deleted "
                            f"for {symbol}/{exchange}/{interval}"
                        )
                except Exception as e:
                    logger.error(f"Error deleting phantom candles from the database: {e}")
            return df_clean

    except Exception as e:
        logger.error(f"Database read error: {e}")
    return None


def save_new_bars_to_db(df: pd.DataFrame, symbol: str, exchange: str, interval: str):
    """
    Persists new candles to the database. Dates are serialised in the
    C# format "yyyy-MM-dd HH:mm:ss.fff +00:00" (UTC only).
    """
    if engine is None or df.empty:
        return
    try:
        existing_dts: set = set()

        if inspect(engine).has_table('historical_bars'):
            existing_query = text("""
                SELECT datetime FROM historical_bars
                WHERE symbol = :symbol AND exchange = :exchange AND interval = :interval
            """)
            try:
                existing_df = pd.read_sql(
                    existing_query, engine,
                    params={"symbol": symbol, "exchange": exchange, "interval": interval}
                )
                existing_dts = set(existing_df['datetime'].values)
            except Exception:
                pass

        df_db = df.copy()
        # Serialisation to the C# format for storage (UTC dates guaranteed)
        df_db['datetime'] = format_to_csharp(df_db['datetime'])

        # Duplicate filtering on the serialised string
        df_db = df_db[~df_db['datetime'].isin(existing_dts)]
        if df_db.empty:
            return

        df_db['symbol']   = symbol
        df_db['exchange'] = exchange
        df_db['interval'] = interval

        df_db.to_sql('historical_bars', engine, if_exists='append', index=False)

    except Exception as e:
        logger.error(f"Database write error: {e}")


def replace_series_in_db(df: pd.DataFrame, symbol: str, exchange: str, interval: str):
    """Replaces every stored candle of a series (history rewritten by TradingView, see _history_rewritten)."""
    if engine is None or df.empty:
        return
    try:
        if inspect(engine).has_table('historical_bars'):
            with engine.begin() as conn:
                conn.execute(text("DELETE FROM historical_bars WHERE symbol = :s AND exchange = :e AND interval = :i"),
                             {"s": symbol, "e": exchange, "i": interval})
    except Exception as e:
        logger.error(f"Database write error: {e}")
        return
    save_new_bars_to_db(df, symbol, exchange, interval)


def _history_rewritten(df_cached: pd.DataFrame, df_new: pd.DataFrame) -> bool:
    """
    True when TradingView no longer gives the same closes as the cache for the same candles (gap above 1 %).
    Main case: a stock split. TradingView then divides all past prices, while the cache kept the old ones:
    the day of the split showed as a fall of 50 % or 90 %, and every past performance was wrong.
    The last received candle is ignored: it may still be moving.
    """
    old = df_cached[['datetime', 'close']].tail(len(df_new) + 5)
    both = old.merge(df_new[['datetime', 'close']].iloc[:-1], on='datetime', suffixes=('_old', '_new'))
    both = both[both['close_old'] != 0]
    return bool((((both['close_new'] - both['close_old']) / both['close_old']).abs() > 0.01).any())


# ==========================================
# 5b. CACHE PURGE (cache_retention_days)
# ==========================================
# series_access table: date of the last request of each series, so that the purge survives
# restarts. Series already in the database with no known date (earlier versions) get the date
# of the first purge: they are therefore entitled to the full period before being deleted.
def _ensure_access_table():
    with engine.begin() as conn:
        if inspect(conn).has_table('historical_bars'):
            try:
                with conn.begin_nested():
                    conn.execute(text("CREATE INDEX IF NOT EXISTS ix_historical_bars_series "
                                      "ON historical_bars (symbol, exchange, interval)"))
            except Exception:
                pass  # database without CREATE INDEX IF NOT EXISTS: works without the index
        conn.execute(text("""
            CREATE TABLE IF NOT EXISTS series_access (
                symbol TEXT NOT NULL, exchange TEXT NOT NULL, interval TEXT NOT NULL,
                last_access REAL NOT NULL, PRIMARY KEY (symbol, exchange, interval))
        """))

def _db_touch(symbol: str, exchange: str, interval: str, now: float):
    if engine is None:
        return
    try:
        _ensure_access_table()
        with engine.begin() as conn:
            r = conn.execute(text("""UPDATE series_access SET last_access = :t
                                     WHERE symbol = :s AND exchange = :e AND interval = :i"""),
                             {"t": now, "s": symbol, "e": exchange, "i": interval})
            if r.rowcount == 0:
                conn.execute(text("INSERT INTO series_access (symbol, exchange, interval, last_access) VALUES (:s, :e, :i, :t)"),
                             {"t": now, "s": symbol, "e": exchange, "i": interval})
    except Exception as e:
        logger.error(f"series_access update error: {e}")

def touch_series(cache_key: str, symbol: str, exchange: str, interval: str):
    now = time.time()
    last_access[cache_key] = now
    if now - last_db_touch.get(cache_key, 0) > 3600:
        last_db_touch[cache_key] = now
        _db_touch(symbol, exchange, interval, now)

def purge_memory():
    """Releases from memory the series unused for MEM_IDLE_SECONDS (they stay in the database)."""
    now = time.time()
    stale = [k for k in list(cache_dict) if now - last_access.get(k, 0) > MEM_IDLE_SECONDS]
    for k in stale:
        cache_dict.pop(k, None); live_cache.pop(k, None); last_update_attempt.pop(k, None)
        last_access.pop(k, None); last_db_touch.pop(k, None)
        lk = series_locks.get(k)
        if lk is not None and not lk.locked():
            series_locks.pop(k, None)
    for k in [k for k, (t, _) in list(live_cache.items()) if now - t > 3600]:
        live_cache.pop(k, None)
    if stale:
        logger.info(f"Memory purge: {len(stale)} series unused for more than {MEM_IDLE_SECONDS // 3600} h released.")

def purge_db():
    """Deletes from the database the series not requested for CACHE_RETENTION_DAYS days."""
    if engine is None or CACHE_RETENTION_DAYS <= 0:
        return
    try:
        if not inspect(engine).has_table('historical_bars'):
            return
        _ensure_access_table()
        now = time.time(); limit = now - CACHE_RETENTION_DAYS * 86400
        with engine.begin() as conn:
            conn.execute(text("""
                INSERT INTO series_access (symbol, exchange, interval, last_access)
                SELECT DISTINCT h.symbol, h.exchange, h.interval, :t FROM historical_bars h
                WHERE NOT EXISTS (SELECT 1 FROM series_access a
                                  WHERE a.symbol = h.symbol AND a.exchange = h.exchange AND a.interval = h.interval)
            """), {"t": now})
            stale = conn.execute(text("SELECT symbol, exchange, interval FROM series_access WHERE last_access < :l"),
                                 {"l": limit}).fetchall()
            rows = 0
            for sym, ex, iv in stale:
                rows += conn.execute(text("DELETE FROM historical_bars WHERE symbol = :s AND exchange = :e AND interval = :i"),
                                     {"s": sym, "e": ex, "i": iv}).rowcount or 0
                cache_dict.pop(f"{sym}_{ex}_{iv}", None)
            conn.execute(text("DELETE FROM series_access WHERE last_access < :l"), {"l": limit})
        if stale:
            logger.info(f"Database purge: {len(stale)} series not requested for {CACHE_RETENTION_DAYS:g} day(s), {rows} candle(s) deleted.")
        if DB_CONN.startswith("sqlite") and stale:
            with engine.connect() as conn:   # gives the freed space back to the disk
                conn.execution_options(isolation_level="AUTOCOMMIT").execute(text("VACUUM"))
    except Exception as e:
        logger.error(f"Database purge error: {e}")

async def purge_loop():
    while True:
        try:
            purge_memory()
            await asyncio.to_thread(purge_db)
        except Exception as e:
            logger.error(f"Cache purge error: {e}")
        await asyncio.sleep(PURGE_EVERY_SECONDS)

@app.on_event("startup")
async def start_purge():
    logger.info(f"Cache: kept {CACHE_RETENTION_DAYS:g} day(s) in the database (0 = unlimited), "
                f"released from memory after {MEM_IDLE_SECONDS // 3600} h without requests, purge every {PURGE_EVERY_SECONDS // 3600} h.")
    asyncio.create_task(purge_loop())


# ==========================================
# 6. ENDPOINTS
# ==========================================
@app.get("/tvdatafeedapi/isalive", response_model=ServiceResult)
async def is_alive():
    return ServiceResult(Success=True, Result=True)


@app.get("/tvdatafeedapi/debug/raw", response_model=ServiceResult)
async def debug_raw(
    symbol: str,
    exchange: str,
    interval: str,
    n_bars: int = 50,
    fut_contract: Optional[int] = None,
    extended_session: bool = False,
):
    """
    Diagnostic endpoint: returns the RAW output of tvDatafeed without ANY
    processing (no tz normalisation, no phantom filter, no cache,
    no database). Shows exactly what the library returns.

    Disabled unless "enable_debug_endpoint": true in config.json.

    Try for example with NQ1!:
      • /tvdatafeedapi/debug/raw?symbol=NQ1!&exchange=CME_MINI&interval=HOUR_4
      • /tvdatafeedapi/debug/raw?symbol=NQ&exchange=CME_MINI&interval=HOUR_4&fut_contract=1
      • /tvdatafeedapi/debug/raw?symbol=NQ1!&exchange=CME_MINI&interval=HOUR_1   (to compare)
    """
    if not DEBUG_ENDPOINT:
        return _deny(404, "DISABLED", "Diagnostic endpoint disabled (enable_debug_endpoint in config.json).")
    if not SYMBOL_RE.match(symbol or "") or not EXCHANGE_RE.match(exchange or ""):
        return _deny(400, "INVALID_SYMBOL", "Invalid symbol or exchange.")
    n_bars = max(1, min(int(n_bars), 5000))
    if interval not in INTERVAL_MAP:
        return ServiceResult(Success=False, Errors=[ServiceError(
            Property="interval", Code="INVALID_INTERVAL",
            Message=f"Valid intervals: {list(INTERVAL_MAP.keys())}"
        )])

    try:
        global last_api_call
        async with tv_lock:
            _tv_budget_take()
            elapsed = time.time() - last_api_call
            if elapsed < 2:
                await asyncio.sleep(2 - elapsed)
            df = await asyncio.to_thread(
                tv.get_hist,
                symbol=symbol, exchange=exchange, interval=INTERVAL_MAP[interval],
                n_bars=n_bars, fut_contract=fut_contract, extended_session=extended_session,
            )
            last_api_call = time.time()

        if df is None:
            return ServiceResult(Success=True, Result={
                "row_count": 0,
                "columns": [],
                "sample_rows": [],
                "note": "tvDatafeed returned None",
            })

        df_reset = df.reset_index()
        # Serialise datetimes to strings so the JSON is unambiguous
        for col in df_reset.columns:
            if pd.api.types.is_datetime64_any_dtype(df_reset[col]):
                df_reset[col] = df_reset[col].astype(str)

        # Count suspicious candles
        flat_ohlc = int((
            (df['open'] == df['high']) &
            (df['high'] == df['low']) &
            (df['low'] == df['close'])
        ).sum()) if all(c in df.columns for c in ['open','high','low','close']) else 0
        zero_volume = int((df['volume'] == 0).sum()) if 'volume' in df.columns else 0
        flat_and_zero = int((
            (df['open'] == df['high']) &
            (df['high'] == df['low']) &
            (df['low'] == df['close']) &
            (df['volume'] == 0)
        ).sum()) if all(c in df.columns for c in ['open','high','low','close','volume']) else 0

        return ServiceResult(Success=True, Result={
            "row_count": len(df_reset),
            "columns": df_reset.columns.tolist(),
            "dtypes": {c: str(df[c].dtype) for c in df.columns},
            "first_5_rows": df_reset.head(5).to_dict(orient="records"),
            "last_5_rows":  df_reset.tail(5).to_dict(orient="records"),
            "stats": {
                "flat_OHLC_count":  flat_ohlc,
                "zero_volume_count": zero_volume,
                "flat_OHLC_AND_zero_volume_count": flat_and_zero,
            },
            "query_echo": {
                "symbol": symbol, "exchange": exchange, "interval": interval,
                "n_bars": n_bars, "fut_contract": fut_contract,
                "extended_session": extended_session,
            },
        })
    except Exception as e:
        return ServiceResult(Success=False, Errors=[ServiceError(
            Code="API_ERROR", Message=str(e)
        )])


@app.get("/tvdatafeedapi/history", response_model=ServiceResult)
async def get_history(symbol: str, exchange: str, interval: str, start: str, end: str):
    """
    Returns OHLCV candles.
    start / end: UTC dates in the C# format "yyyy-MM-dd HH:mm:ss.fff zzz"
    (e.g. "2026-04-21 09:00:00.000 +00:00").
    """
    if not SYMBOL_RE.match(symbol or "") or not EXCHANGE_RE.match(exchange or ""):
        return ServiceResult(Success=False, Errors=[ServiceError(
            Property="symbol/exchange", Code="INVALID_SYMBOL",
            Message="Invalid symbol or exchange (letters, digits and . _ ! & - only)."
        )])
    if interval not in INTERVAL_MAP:
        return ServiceResult(Success=False, Errors=[ServiceError(
            Property="interval", Code="INVALID_INTERVAL",
            Message=f"Valid intervals: {list(INTERVAL_MAP.keys())}"
        )])

    try:
        start_dt = parse_csharp_date(start)
        end_dt   = parse_csharp_date(end)
    except Exception:
        return ServiceResult(Success=False, Errors=[ServiceError(
            Property="start/end", Code="INVALID_DATE",
            Message="Expected format: yyyy-MM-dd HH:mm:ss.fff zzz (e.g. 2026-04-21 09:00:00.000 +00:00)"
        )])

    if start_dt >= end_dt:
        return ServiceResult(Success=False, Errors=[ServiceError(
            Property="start/end", Code="INVALID_RANGE",
            Message="The start date must be strictly before the end date."
        )])

    now_utc = pd.Timestamp.now(tz='UTC')
    if end_dt > now_utc:
        return ServiceResult(Success=False, Errors=[ServiceError(
            Property="end", Code="FUTURE_DATE",
            Message="The end date cannot be in the future."
        )])

    cache_key   = f"{symbol}_{exchange}_{interval}"
    tv_interval = INTERVAL_MAP[interval]
    await asyncio.to_thread(touch_series, cache_key, symbol, exchange, interval)

    lock = series_locks.setdefault(cache_key, asyncio.Lock())
    async with lock:
        return await _history_locked(symbol, exchange, interval, start_dt, end_dt, cache_key, tv_interval)


async def _history_locked(symbol, exchange, interval, start_dt, end_dt, cache_key, tv_interval):
    df_live_src = None  # last candles already received during this request: avoids a 2nd TradingView call

    # ── CACHE INITIALISATION ───────────────────────────────────────────────────
    # (an empty series, i.e. a listing with a single candle so far, is loaded again: it could not be updated otherwise)
    if cache_key not in cache_dict or cache_dict[cache_key].empty:
        df_db = load_from_db(symbol, exchange, interval)
        if df_db is not None and not df_db.empty:
            cache_dict[cache_key] = df_db
        else:
            try:
                df = await fetch_tv_data(symbol, exchange, tv_interval, min(MAX_BARS, INIT_BARS.get(interval, MAX_BARS)))
                if df is None or df.empty:
                    return ServiceResult(Success=False, Errors=[ServiceError(
                        Code="NO_DATA", Message="No data found on TradingView."
                    )])
                df = _normalize_df(df)
                df_live_src = df
                df_stable, _ = _split_last(df)
                df_stable = _fill_gaps(df_stable, interval)
                cache_dict[cache_key] = df_stable
                last_update_attempt[cache_key] = time.time()  # just loaded: no second call for the update below
                save_new_bars_to_db(df_stable, symbol, exchange, interval)
            except Exception as e:
                return ServiceResult(Success=False, Errors=[ServiceError(
                    Code="API_ERROR", Message=str(e)
                )])

    df_cached = cache_dict[cache_key]
    latest_dt = df_cached['datetime'].max()  # UTC tz-aware

    # ── CACHE UPDATE ───────────────────────────────────────────────────────────
    n_missing = 2
    if end_dt > latest_dt:
        gap_sec   = (end_dt - latest_dt).total_seconds()
        n_missing = min(int(gap_sec / INTERVAL_SECONDS[interval]) + 5, MAX_BARS)
        now_ts = time.time()
        debounce_delay = min(60, INTERVAL_SECONDS[interval] / 2)

        if now_ts - last_update_attempt.get(cache_key, 0) > debounce_delay:
            last_update_attempt[cache_key] = now_ts
            try:
                df_new = await fetch_tv_data(symbol, exchange, tv_interval, n_missing)
                if df_new is not None and not df_new.empty:
                    df_new = _normalize_df(df_new)
                    if not df_new.empty and _history_rewritten(df_cached, df_new):
                        logger.info(f"{symbol}/{exchange}/{interval}: past prices changed on TradingView (split?), history loaded again.")
                        try:
                            df_all = await fetch_tv_data(symbol, exchange, tv_interval, min(MAX_BARS, INIT_BARS.get(interval, MAX_BARS)))
                        except Exception as e:
                            df_all = None
                            logger.error(f"History reload error: {e}")
                        if df_all is None or df_all.empty:
                            # Old and new prices must not be mixed: an error is better than a false fall
                            last_update_attempt.pop(cache_key, None)
                            return ServiceResult(Success=False, Errors=[ServiceError(
                                Code="API_ERROR", Message="Past prices changed on TradingView and the new history was not received: try again."
                            )])
                        df_new = _normalize_df(df_all)
                        df_cached = _fill_gaps(_split_last(df_new)[0], interval)
                        latest_dt = df_cached['datetime'].max()
                        cache_dict[cache_key] = df_cached
                        replace_series_in_db(df_cached, symbol, exchange, interval)
                    df_live_src = df_new
                    df_strictly_new = df_new[df_new['datetime'] > latest_dt]
                    if not df_strictly_new.empty:
                        df_strictly_new_stable, _ = _split_last(df_strictly_new)
                        if not df_strictly_new_stable.empty:
                            combined = (
                                pd.concat([df_cached, df_strictly_new_stable])
                                .drop_duplicates(subset=['datetime'])
                                .sort_values('datetime')
                                .reset_index(drop=True)
                            )
                            combined = _fill_gaps(combined, interval)
                            cache_dict[cache_key] = combined
                            df_cached = combined
                            save_new_bars_to_db(combined, symbol, exchange, interval)
                else:
                    last_update_attempt.pop(cache_key, None)  # nothing received: the next request tries again
            except Exception as e:
                last_update_attempt.pop(cache_key, None)
                logger.error(f"Cache update error: {e}")

    if df_live_src is not None:
        live_cache[cache_key] = (time.time(), df_live_src)  # also useful to the retry that follows OUT_OF_BOUNDS

    # ── COVERAGE CHECK ─────────────────────────────────────────────────────────
    oldest_dt = cache_dict[cache_key]['datetime'].min()
    if start_dt < oldest_dt:
        return ServiceResult(Success=False, Errors=[ServiceError(
            Property="start", Code="OUT_OF_BOUNDS",
            Message=f"Period not covered. First available date: {format_to_csharp(pd.Series([oldest_dt])).iloc[0]}"
        )])

    # ── SLICING ────────────────────────────────────────────────────────────────
    mask = (df_cached['datetime'] >= start_dt) & (df_cached['datetime'] <= end_dt)
    df_result = df_cached.loc[mask].copy()

    # ── CURRENT CANDLE ─────────────────────────────────────────────────────────
    try:
        # Current candle: reuse the update just made, or a call less than 60 s old
        # for the same symbol; otherwise a single small call, long enough to cover every candle missing from the cache
        # (with 2 candles only, a failed update left a hole of several days before the last price).
        # Fewer calls = less risk of being blocked.
        now_live = time.time()
        if df_live_src is not None:
            df_live = df_live_src
        elif cache_key in live_cache and now_live - live_cache[cache_key][0] < 60:
            df_live = live_cache[cache_key][1]
        else:
            df_live = await fetch_tv_data(symbol, exchange, tv_interval, max(2, n_missing))
            if df_live is not None and not df_live.empty:
                df_live = _normalize_df(df_live)
                live_cache[cache_key] = (now_live, df_live)
        if df_live is not None and not df_live.empty:
            # Every candle at or after the end of the cache, not only the last one
            newer = df_live[(df_live['datetime'] >= latest_dt) & (df_live['datetime'] >= start_dt) & (df_live['datetime'] <= end_dt)] \
                if pd.notna(latest_dt) else df_live[(df_live['datetime'] >= start_dt) & (df_live['datetime'] <= end_dt)]
            if not newer.empty:
                df_result = (
                    pd.concat([df_result, newer])
                    .drop_duplicates(subset=['datetime'], keep='last')
                    .sort_values('datetime')
                    .reset_index(drop=True)
                )
    except Exception as e:
        logger.error(f"Current candle fetch error: {e}")

    # ── FINAL SERIALISATION ────────────────────────────────────────────────────
    df_result['datetime'] = format_to_csharp(df_result['datetime'])
    result_list = df_result.to_dict(orient="records")

    return ServiceResult(Success=True, Result=result_list)


if __name__ == "__main__":
    uvicorn.run(app, host="127.0.0.1", port=PORT)  # local only: never expose on 0.0.0.0