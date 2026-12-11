"""
Groww-inspired NSE + BSE F&O market dashboard.

Run locally:
    streamlit run groww_market_dashboard.py

Deploy the complete folder (including chart_component/) to Streamlit Community Cloud.
Set GROWW_API_TOKEN in Streamlit Secrets or the local environment. Never commit the token.

Historical candles are fetched from Groww's historical-candles API. Live prices are read on the
server from GrowwFeed and passed to a persistent Streamlit custom component. This design works
for remote viewers; it does not rely on a browser-side localhost URL.
"""
import io
import os
import re
import threading
import time
from pathlib import Path

import numpy as np
import pandas as pd
import requests
import streamlit as st
import streamlit.components.v1 as components

try:
    from dotenv import load_dotenv
    load_dotenv()
except ImportError:
    pass

st.set_page_config(page_title="NSE + BSE F&O Chart", page_icon="📈", layout="wide")

GREEN, RED, GREY = "#00b386", "#eb5b3c", "#9aa0a6"
OHLCV = ["open", "high", "low", "close", "volume"]   # volume is optional in the chart

# ───────────────────────── Settings ─────────────────────────
UI_REFRESH_SECONDS = 1.0       # server-side read of the already-open Groww stream
REST_FALLBACK_SECONDS = 3.0    # REST polling only when the stream has no tick
CANDLE_RELOAD_SECONDS = 60     # historical candle refresh interval
CACHE_VERSION = "v5"           # ignore caches created before 09:15-aligned hourly bars and 15:45 session cutoff
MARKET_TZ = "Asia/Kolkata"


# ───────────────────────── NSE F&O list ─────────────────────────
NSE_FO_URL = "https://nsearchives.nseindia.com/content/fo/fo_mktlots.csv"
INDEX_SYMBOLS = ["NIFTY", "BANKNIFTY", "FINNIFTY", "MIDCPNIFTY", "NIFTYNXT50"]   # NSE indices
BSE_INDEX_SYMBOLS = ["SENSEX", "BANKEX", "SENSEX50"]                              # BSE indices
ALL_INDEX_KEYS = set(INDEX_SYMBOLS) | {"BSE:" + s for s in BSE_INDEX_SYMBOLS}
INDEX_NAMES = {"NIFTY": "Nifty 50", "BANKNIFTY": "Nifty Bank", "FINNIFTY": "Nifty Financial Services",
               "MIDCPNIFTY": "Nifty Midcap Select", "NIFTYNXT50": "Nifty Next 50",
               "BSE:SENSEX": "BSE Sensex", "BSE:BANKEX": "BSE Bankex", "BSE:SENSEX50": "BSE Sensex 50"}
# If an index shows no data, put Groww's exact name here, e.g. {"BSE:SENSEX50": "BSE-SENSEX50"}
GROWW_INDEX_OVERRIDE = {}
FALLBACK_STOCKS = ["RELIANCE", "TCS", "INFY", "HDFCBANK", "ICICIBANK", "SBIN", "AXISBANK", "KOTAKBANK", "LT", "ITC",
                   "HINDUNILVR", "BHARTIARTL", "MARUTI", "M&M", "TATASTEEL", "SUNPHARMA", "BAJFINANCE", "BAJAJFINSV",
                   "ASIANPAINT", "TITAN", "ULTRACEMCO", "NTPC", "POWERGRID", "ONGC", "COALINDIA", "ADANIENT",
                   "ADANIPORTS", "WIPRO", "HCLTECH", "TECHM", "JSWSTEEL", "HINDALCO", "DRREDDY", "CIPLA", "EICHERMOT",
                   "HEROMOTOCO", "BAJAJ-AUTO", "INDUSINDBK", "BPCL", "GRASIM", "DIVISLAB", "APOLLOHOSP", "SBILIFE",
                   "HDFCLIFE", "TRENT", "VEDL", "PNB", "BANKBARODA", "DLF", "HAL", "BEL"]


def split_key(key):
    """'BSE:SENSEX' -> ('BSE', 'SENSEX');  'RELIANCE' -> ('NSE', 'RELIANCE')."""
    return ("BSE", key[4:]) if key.startswith("BSE:") else ("NSE", key)


def is_index_key(key):
    return key in ALL_INDEX_KEYS


def groww_symbol(key):
    exch, sym = split_key(key)
    return GROWW_INDEX_OVERRIDE.get(key, f"{exch}-{sym}")


def exch_const(g, key):
    return g.EXCHANGE_BSE if split_key(key)[0] == "BSE" else g.EXCHANGE_NSE


def parse_fo_csv(text):
    raw = pd.read_csv(io.StringIO(text), skipinitialspace=True)
    raw.columns = [str(c).strip() for c in raw.columns]
    cols = list(raw.columns)                       # UNDERLYING, SYMBOL, <current month lot>, ...
    df = raw[[cols[0], cols[1], cols[2]]].copy()
    df.columns = ["name", "symbol", "lot"]
    for c in ("name", "symbol"):
        df[c] = df[c].fillna("").astype(str).str.strip()
    df = df[~df["symbol"].str.upper().isin(["", "NAN", "SYMBOL"])]
    df["lot"] = pd.to_numeric(df["lot"].astype(str).str.strip(), errors="coerce")
    df["type"] = np.where(df["symbol"].isin(INDEX_SYMBOLS), "Index", "Stock")
    df["exchange"] = "NSE"
    return df.drop_duplicates("symbol").reset_index(drop=True)


@st.cache_data(ttl=6 * 3600, show_spinner="Loading NSE F&O list…")
def fno_universe(uploaded_text=""):
    os.makedirs("data_cache", exist_ok=True)
    cache = os.path.join("data_cache", "fo_mktlots.csv")
    if uploaded_text:
        try:
            return parse_fo_csv(uploaded_text), "your uploaded file"
        except Exception:
            pass
    try:
        r = requests.get(NSE_FO_URL, timeout=15, headers={
            "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 Chrome/120 Safari/537.36",
            "Accept": "text/csv,*/*", "Referer": "https://www.nseindia.com/"})
        r.raise_for_status()
        df = parse_fo_csv(r.text)
        if len(df) < 20:
            raise ValueError("unexpected file content")
        with open(cache, "w", encoding="utf-8") as f:
            f.write(r.text)
        return df, "NSE (live)"
    except Exception:
        if os.path.exists(cache):
            try:
                with open(cache, encoding="utf-8") as f:
                    return parse_fo_csv(f.read()), "NSE (saved copy)"
            except Exception:
                pass
    fb = pd.DataFrame({"symbol": INDEX_SYMBOLS + FALLBACK_STOCKS})
    fb["name"] = fb["symbol"].map(INDEX_NAMES).fillna(fb["symbol"])
    fb["lot"] = np.nan
    fb["type"] = np.where(fb["symbol"].isin(INDEX_SYMBOLS), "Index", "Stock")
    fb["exchange"] = "NSE"
    return fb, "built-in list (NSE download failed — upload fo_mktlots.csv in the sidebar)"


# ───────────────────────── BSE F&O list ─────────────────────────
INSTRUMENTS_URL = "https://growwapi-assets.groww.in/instruments/instrument.csv"
INSTR_COLS = {"exchange", "segment", "trading_symbol", "name", "instrument_type", "isin",
              "underlying_symbol", "lot_size"}


def build_bse_list(ins, nse_symbols):
    """BSE F&O underlyings from Groww's instrument master, minus anything that is also NSE F&O."""
    for c in INSTR_COLS:
        if c not in ins:
            ins[c] = np.nan
    for c in ("exchange", "segment", "trading_symbol", "underlying_symbol", "instrument_type"):
        ins[c] = ins[c].astype(str).str.strip()
    nse_cash = ins[(ins.exchange == "NSE") & (ins.segment == "CASH")]
    nse_isins = set(nse_cash.loc[nse_cash.trading_symbol.isin(nse_symbols), "isin"].dropna())
    bse_cash = (ins[(ins.exchange == "BSE") & (ins.segment == "CASH")]
                .drop_duplicates("trading_symbol").set_index("trading_symbol"))
    fo = ins[(ins.exchange == "BSE") & (ins.segment == "FNO") & (ins.underlying_symbol != "nan")]
    futs = fo[fo.instrument_type == "FUT"].groupby("underlying_symbol")["lot_size"].first()

    rows, dropped = [], 0
    for u in sorted(fo.underlying_symbol.unique()):
        if u in BSE_INDEX_SYMBOLS:
            continue
        isin = bse_cash["isin"].get(u) if u in bse_cash.index else None
        if u in nse_symbols or (isin and isin in nse_isins):      # overlap -> NSE wins
            dropped += 1
            continue
        name = bse_cash["name"].get(u, u) if u in bse_cash.index else u
        rows.append({"name": name, "symbol": "BSE:" + u, "lot": futs.get(u, np.nan), "type": "Stock"})
    for s in BSE_INDEX_SYMBOLS:                                    # indices are always listed
        rows.append({"name": INDEX_NAMES["BSE:" + s], "symbol": "BSE:" + s,
                     "lot": futs.get(s, np.nan), "type": "Index"})
    df = pd.DataFrame(rows)
    df["lot"] = pd.to_numeric(df["lot"], errors="coerce")
    df["exchange"] = "BSE"
    return df, dropped


@st.cache_data(ttl=6 * 3600, show_spinner="Loading BSE F&O list…")
def bse_universe(nse_symbols, uploaded_text=""):
    os.makedirs("data_cache", exist_ok=True)
    cache = os.path.join("data_cache", "bse_fo_list.csv")
    try:
        if uploaded_text:
            text, src = uploaded_text, "your uploaded file"
        else:
            r = requests.get(INSTRUMENTS_URL, timeout=90)
            r.raise_for_status()
            text, src = r.text, "Groww instruments (live)"
        ins = pd.read_csv(io.StringIO(text), usecols=lambda c: c in INSTR_COLS, low_memory=False)
        df, dropped = build_bse_list(ins, set(nse_symbols))
        if len(df) <= len(BSE_INDEX_SYMBOLS):
            raise ValueError("no BSE stock derivatives found in the file")
        df.to_csv(cache, index=False)
        return df, f"{src} · {dropped} NSE-overlap stocks skipped"
    except Exception:
        if os.path.exists(cache):
            return pd.read_csv(cache), "saved copy"
    idx = pd.DataFrame({"symbol": ["BSE:" + s for s in BSE_INDEX_SYMBOLS]})
    idx["name"] = idx["symbol"].map(INDEX_NAMES)
    idx["lot"], idx["type"], idx["exchange"] = np.nan, "Index", "BSE"
    return idx, "BSE indices only (instrument download failed)"


# ───────────────────────── Data ─────────────────────────
# Display interval -> (native Groww interval, resampling rule).
# Groww native candles are reused to build intervals not directly offered by the API.
BASE = {
    "1m": ("1m", None),
    "3m": ("1m", "3min"),
    "5m": ("5m", None),
    "15m": ("15m", None),
    "30m": ("15m", "30min"),
    "45m": ("15m", "45min"),
    # Build every hour-based candle from 15-minute bars. This anchors the first
    # candle at 09:15 instead of inheriting Groww's top-of-hour 09:00 label.
    "1h": ("15m", "60min"),
    "2h": ("15m", "120min"),
    "3h": ("15m", "180min"),
    "4h": ("15m", "240min"),
    # Optional higher timeframes
    "1d": ("1d", None),
    # Groww exposes a native weekly candle interval. Use it instead of rebuilding
    # weekly bars from possibly incomplete daily candles.
    "1w": ("1w", None),
}
INTERVALS = list(BASE)
GROWW_CHUNK_DAYS = {"1m": 30, "5m": 30, "15m": 90, "1h": 180, "1d": 180, "1w": 180}
GROWW_INTERVALS = {"1m": "CANDLE_INTERVAL_MIN_1", "5m": "CANDLE_INTERVAL_MIN_5", "15m": "CANDLE_INTERVAL_MIN_15",
                   "1h": "CANDLE_INTERVAL_HOUR_1", "1d": "CANDLE_INTERVAL_DAY",
                   "1w": "CANDLE_INTERVAL_WEEK"}
# range -> (days shown, days loaded, default candle size)
RANGES = {"1D": (1, 6, "1m"), "1W": (7, 14, "5m"), "1M": (30, 60, "15m"), "3M": (91, 150, "1h"),
          "6M": (182, 300, "1d"), "1Y": (365, 600, "1d"), "3Y": (1095, 1500, "1d"), "5Y": (1825, 2300, "1d"),
          "ALL": (None, None, "1w")}

# Requested intraday chart window in IST. End is exclusive: a candle stamped 15:30
# is retained and represents the final 15-minute segment up to 15:45.
# Note: the app currently fetches SEGMENT_CASH. Cash-equity trades normally stop at
# 15:30; 15:30-15:45 data will appear only if Groww supplies it for that instrument.
SESSION_START, SESSION_END = 9 * 60 + 15, 15 * 60 + 45


def resample_ohlc(df, rule):
    """Build custom candles aligned to the session open (09:15 IST)."""
    aggregation = {
        "open": "first", "high": "max", "low": "min",
        "close": "last", "volume": "sum",
    }
    if rule == "W-FRI":
        out = df.resample(rule, closed="right", label="right").agg(aggregation)
    else:
        # Align intraday buckets to 09:15 rather than midnight.
        out = df.resample(
            rule, origin="start_day", offset="9h15min",
            closed="left", label="left"
        ).agg(aggregation)
    return out.dropna(subset=["close"])


def align_to_session(df, base, label=""):
    """Normalize and filter Groww intraday candles to 09:15-15:45 IST (end-exclusive).

    Groww historical candle timestamps can arrive as epoch seconds (UTC instant) or as
    timezone-naive ISO strings representing Indian market wall time. rows_to_df() normalizes
    both forms to timezone-naive IST before this function is called. We deliberately do not
    guess-shift timestamps by +/-330 minutes: that can turn incorrect timestamps into false
    in-session candles.
    """
    if df.empty:
        return df
    df = df.copy()
    if base in ("1d", "1w"):
        idx = pd.DatetimeIndex(df.index).normalize()
        if base == "1w":
            # Normalize weekly labels to Friday so they match the live-tick bucket
            # convention used in the chart. Already-Friday labels stay unchanged.
            days_to_friday = (4 - idx.weekday) % 7
            idx = idx + pd.to_timedelta(days_to_friday, unit="D")
        df.index = idx
        return df[~df.index.duplicated(keep="last")].sort_index()

    df.index = pd.DatetimeIndex(df.index).floor("min")
    minutes = df.index.hour * 60 + df.index.minute
    keep = (minutes >= SESSION_START) & (minutes < SESSION_END)
    dropped = int((~keep).sum())
    if dropped:
        print(f"[data] {label} {base}: dropped {dropped} candles outside 09:15-15:45 IST")
    df = df.loc[keep]
    return df[~df.index.duplicated(keep="last")].sort_index()


@st.cache_resource(show_spinner=False)
def groww_client():
    """Create a Groww client. A manually generated access token takes priority."""
    try:
        from growwapi import GrowwAPI
    except ImportError as e:
        raise RuntimeError("Groww SDK is missing. Install it with: pip install growwapi") from e

    def clean(value):
        return (value or "").strip().strip('"\'').replace(" ", "")

    def get_setting(name):
        value = os.getenv(name, "")
        if value:
            return value
        try:
            return str(st.secrets.get(name, ""))
        except Exception:
            return ""

    # Streamlit Cloud secrets take priority after environment variables. Never put
    # the token in this source file or in a public GitHub repository.
    access_token = clean(get_setting("GROWW_API_TOKEN"))

    # Optional TOTP fallback when a manually generated access token is not configured.
    if not access_token:
        api_key = clean(get_setting("GROWW_TOTP_TOKEN"))
        totp_secret = clean(get_setting("GROWW_TOTP_SECRET")).upper()
        if api_key and totp_secret:
            try:
                import pyotp
                totp_code = pyotp.TOTP(totp_secret).now()
                access_token = GrowwAPI.get_access_token(api_key=api_key, totp=totp_code)
            except Exception as e:
                raise RuntimeError(f"Could not generate Groww access token using TOTP: {e}") from e

    if not access_token:
        raise RuntimeError(
            "Groww access token not found. Add GROWW_API_TOKEN to .env or Streamlit Secrets; "
            "or configure GROWW_TOTP_TOKEN and GROWW_TOTP_SECRET."
        )

    return GrowwAPI(access_token)


def quote_with_client(g, key):
    """Fetch the latest Groww quote, falling back to the LTP endpoint."""
    exch, sym = split_key(key)
    quote_error = None

    try:
        response = g.get_quote(
            exchange=exch_const(g, key),
            segment=g.SEGMENT_CASH,
            trading_symbol=sym,
        )
        payload = response.get("payload", response) if isinstance(response, dict) else {}
        if isinstance(payload, dict):
            last_price = payload.get("last_price", payload.get("ltp"))
            if last_price is not None:
                payload = dict(payload)
                payload["last_price"] = float(last_price)
                return payload
        quote_error = RuntimeError(f"Groww get_quote returned no last_price: {response}")
    except Exception as exc:
        quote_error = exc

    # LTP is a simpler live-price endpoint and is a useful fallback if quote
    # is unavailable in the installed SDK version.
    try:
        ek = f"{exch}_{sym}"
        response = g.get_ltp(
            segment=g.SEGMENT_CASH,
            exchange_trading_symbols=ek,
        )
        payload = response.get("payload", response) if isinstance(response, dict) else {}
        if isinstance(payload, dict):
            value = payload.get(ek)
            if value is None and len(payload) == 1:
                value = next(iter(payload.values()))
            if isinstance(value, dict):
                value = value.get("ltp", value.get("last_price"))
            if value is not None:
                return {"last_price": float(value)}
        raise RuntimeError(f"Groww get_ltp returned an unexpected response: {response}")
    except Exception as ltp_error:
        raise RuntimeError(
            "Could not retrieve a live Groww quote. "
            f"Quote API error: {quote_error}. LTP API error: {ltp_error}"
        ) from ltp_error


# ───────────────────────── Live price feed (server-side) ─────────────────────────
def _find_token(obj, token):
    """Find the matching token record anywhere in a Groww feed payload."""
    if isinstance(obj, dict):
        for key, value in obj.items():
            if str(key) == token and isinstance(value, dict) and ("ltp" in value or "value" in value):
                return value
        for value in obj.values():
            found = _find_token(value, token)
            if found is not None:
                return found
    return None


class LiveFeed:
    """One server-side GrowwFeed connection shared by Streamlit sessions.

    The browser never connects to localhost. Streamlit periodically reads this shared
    object and sends the latest quote to the persistent chart component.
    """

    def __init__(self, client):
        self.client = client
        self.feed = None
        self.subs = {}             # symbol -> (kind, exchange_token, instrument list)
        self.failed = {}           # symbol -> last subscription error
        self.last_attempt = {}
        self.rest = {}
        self.rest_error = {}
        self.prev_close = {}
        self.requested = {}
        self.lock = threading.Lock()
        self.sdk_lock = threading.Lock()
        self.last_rest_poll = {}
        threading.Thread(target=self._run, daemon=True, name="groww-feed-poller").start()

    def get(self, symbol):
        with self.lock:
            self.requested[symbol] = time.monotonic()
        rec = self._read_stream(symbol) or self.rest.get(symbol)
        if rec is None:
            return {"pending": True, "info": self.failed.get(symbol) or self.rest_error.get(symbol)}
        prev = self.prev_close.get(symbol)
        return {**rec, "prev_close": prev} if prev else rec

    def _read_stream(self, symbol):
        sub = self.subs.get(symbol)
        if not sub or self.feed is None:
            return None
        kind, token, _ = sub
        try:
            with self.sdk_lock:
                data = self.feed.get_index_value() if kind == "index" else self.feed.get_ltp()
        except Exception:
            return None
        node = _find_token(data, token)
        if not node:
            return None
        price = node.get("value") if kind == "index" else node.get("ltp")
        if price is None:
            return None
        return {
            "ok": True,
            "price": float(price),
            "last_trade_time": node.get("tsInMillis"),  # Groww documents epoch milliseconds
            "source": "stream",
        }

    def _subscribe(self, symbol):
        try:
            if self.feed is None:
                from growwapi import GrowwFeed
                self.feed = GrowwFeed(self.client)
            exch, sym = split_key(symbol)
            kind = "index" if is_index_key(symbol) else "ltp"
            if kind == "index" and exch == "NSE":
                token = sym
            else:
                try:
                    instrument = self.client.get_instrument_by_groww_symbol(groww_symbol(symbol))
                    token = str(instrument["exchange_token"])
                except Exception:
                    if kind != "index":
                        raise
                    token = sym
            instruments = [{"exchange": exch, "segment": "CASH", "exchange_token": token}]
            with self.sdk_lock:
                if kind == "index":
                    self.feed.subscribe_index_value(instruments)
                else:
                    self.feed.subscribe_ltp(instruments)
            self.subs[symbol] = (kind, token, instruments)
            self.failed.pop(symbol, None)
        except Exception as exc:
            self.failed[symbol] = f"Groww stream subscription failed: {str(exc)[:200]}"

    def _rest_poll(self, symbol):
        try:
            quote = quote_with_client(self.client, symbol)
            price = float(quote["last_price"])
            day_change = quote.get("day_change")
            close = quote.get("close")
            if close is not None:
                self.prev_close[symbol] = float(close)
            elif day_change is not None:
                self.prev_close[symbol] = price - float(day_change)
            self.rest[symbol] = {
                "ok": True,
                "price": price,
                "last_trade_time": quote.get("last_trade_time"),
                "source": "rest",
            }
            self.rest_error.pop(symbol, None)
        except Exception as exc:
            self.rest_error[symbol] = str(exc)[:250]

    def _drop_idle(self, now):
        for symbol, (kind, _token, instruments) in list(self.subs.items()):
            with self.lock:
                last_requested = self.requested.get(symbol, 0)
            if now - last_requested > 90:
                try:
                    with self.sdk_lock:
                        if kind == "index":
                            self.feed.unsubscribe_index_value(instruments)
                        else:
                            self.feed.unsubscribe_ltp(instruments)
                except Exception:
                    pass
                self.subs.pop(symbol, None)
                self.rest.pop(symbol, None)

    def _run(self):
        while True:
            now = time.monotonic()
            with self.lock:
                active = [sym for sym, ts in self.requested.items() if now - ts < 15]
            for symbol in active:
                if symbol not in self.subs and now - self.last_attempt.get(symbol, 0) >= 15:
                    self.last_attempt[symbol] = now
                    self._subscribe(symbol)
                # Fetch a quote periodically for the previous close and as a fallback
                # when the WebSocket stream has not started delivering ticks.
                stream_value = self._read_stream(symbol)
                if (stream_value is None and
                        now - self.last_rest_poll.get(symbol, 0) >= REST_FALLBACK_SECONDS):
                    self.last_rest_poll[symbol] = now
                    self._rest_poll(symbol)
                elif symbol not in self.prev_close and now - self.last_rest_poll.get(symbol, 0) >= 5:
                    self.last_rest_poll[symbol] = now
                    self._rest_poll(symbol)
            self._drop_idle(now)
            time.sleep(0.2)


@st.cache_resource(show_spinner=False)
def live_feed():
    return LiveFeed(groww_client())


# ───────────────────────── Historical candles ─────────────────────────
@st.cache_resource(show_spinner=False)
def groww_state():
    return {"legacy": False}          # becomes True if your plan only allows Groww's older historical-data API


# older Groww historical API: candle size -> (interval_in_minutes, max days per request)
LEGACY_INTERVALS = {"1m": (1, 7), "5m": (5, 15), "15m": (5, 15), "1h": (60, 150), "1d": (1440, 1080)}


def is_forbidden(e):
    m = str(e).lower()
    return "forbidden" in m or "403" in m


def rows_to_df(rows):
    """Convert Groww candle rows to a timezone-naive IST index.

    The current historical-candles API commonly returns ISO timestamp strings;
    some SDK/API responses use epoch seconds. Mixed rows are parsed individually
    so one timestamp representation cannot corrupt the entire batch.
    """
    if not rows:
        return pd.DataFrame(columns=OHLCV, index=pd.DatetimeIndex([]), dtype=float)

    df = pd.DataFrame([list(r[:6]) for r in rows], columns=["ts"] + OHLCV)
    raw_ts = df["ts"]
    numeric_ts = pd.to_numeric(raw_ts, errors="coerce")

    idx_values = [pd.NaT] * len(df)
    numeric_mask = numeric_ts.notna()
    for unit, mask in (("ms", numeric_mask & (numeric_ts.abs() >= 1_000_000_000_000)),
                       ("s", numeric_mask & (numeric_ts.abs() < 1_000_000_000_000))):
        if mask.any():
            parsed = pd.to_datetime(numeric_ts.loc[mask], unit=unit, utc=True, errors="coerce")
            parsed = parsed.dt.tz_convert(MARKET_TZ).dt.tz_localize(None)
            for pos, value in zip(parsed.index, parsed):
                idx_values[int(pos)] = value

    # Parse non-numeric timestamps individually. Naive timestamps are Groww's
    # India-market wall time; offset-aware timestamps are converted to IST.
    for pos in range(len(df)):
        if numeric_mask.iloc[pos]:
            continue
        value = raw_ts.iloc[pos]
        try:
            ts = pd.Timestamp(value)
            if ts.tzinfo is not None:
                ts = ts.tz_convert(MARKET_TZ).tz_localize(None)
            idx_values[pos] = ts
        except (TypeError, ValueError, OverflowError):
            idx_values[pos] = pd.NaT

    df = df.drop(columns=["ts"])
    df.index = pd.DatetimeIndex(idx_values)
    df = df.loc[~df.index.isna()].sort_index()
    for col in OHLCV:
        df[col] = pd.to_numeric(df[col], errors="coerce")
    df["volume"] = df["volume"].fillna(0)
    return df[~df.index.duplicated(keep="last")].dropna(subset=["close"])


def fetch_new(symbol, base, start, end, is_index):
    """Groww 'Backtesting' historical candles API (history since 2020)."""
    g = groww_client()
    const = getattr(g, GROWW_INTERVALS[base], None)
    if const is None:
        avail = ", ".join(a for a in dir(g) if a.startswith("CANDLE_INTERVAL"))
        raise RuntimeError(f"Candle-interval constant not found in your growwapi version. Available: {avail}")
    gsym = groww_symbol(symbol)
    fmt, cur = "%Y-%m-%d %H:%M:%S", start
    step = pd.Timedelta(days=GROWW_CHUNK_DAYS[base] - 1)
    parts = []
    while cur < end:
        nxt = min(cur + step, end)
        resp = g.get_historical_candles(exchange=exch_const(g, symbol), segment=g.SEGMENT_CASH, groww_symbol=gsym,
                                        start_time=cur.strftime(fmt), end_time=nxt.strftime(fmt), candle_interval=const)
        # Each response is cleaned on its own, so one odd batch cannot contaminate the others.
        parts.append(align_to_session(rows_to_df((resp or {}).get("candles") or []), base, symbol))
        cur = nxt + pd.Timedelta(seconds=1)
        time.sleep(0.25)
    parts = [p for p in parts if len(p)]
    if not parts:
        return rows_to_df([])
    df = pd.concat(parts)
    return df[~df.index.duplicated(keep="last")].sort_index()


def fetch_legacy(symbol, base, start, end):
    """Groww's older historical-data API: intraday = last ~3 months, daily/weekly = full history."""
    g = groww_client()
    minutes, chunk_days = LEGACY_INTERVALS[base]
    if base != "1d":
        start = max(start, end - pd.Timedelta(days=89))
    fmt, rows, cur = "%Y-%m-%d %H:%M:%S", [], start
    step = pd.Timedelta(days=chunk_days - 1)
    while cur < end:
        nxt = min(cur + step, end)
        resp = g.get_historical_candle_data(trading_symbol=split_key(symbol)[1], exchange=exch_const(g, symbol),
                                            segment=g.SEGMENT_CASH,
                                            start_time=cur.strftime(fmt), end_time=nxt.strftime(fmt),
                                            interval_in_minutes=minutes)
        rows += (resp or {}).get("candles") or []
        cur = nxt + pd.Timedelta(seconds=1)
        time.sleep(0.25)
    df = align_to_session(rows_to_df(rows), base, symbol)
    if base == "15m" and len(df):                  # this API has no 15-minute candles: build them from 5-minute ones
        df = resample_ohlc(df, "15min")
    return df


def fetch_groww(symbol, base, start, end, is_index):
    """Fetch candles from Groww's current historical-candles API."""
    try:
        return fetch_new(symbol, base, start, end, is_index)
    except Exception as e:
        message = str(e).lower()
        if "401" in message or "unauthorized" in message:
            raise RuntimeError(
                "Groww rejected the access token (HTTP 401). Generate a fresh access token, "
                "update GROWW_API_TOKEN in .env, and restart Streamlit."
            ) from e
        if is_forbidden(e):
            raise RuntimeError(
                "Groww returned HTTP 403 for historical candles. Confirm that your paid API plan "
                "is active and includes Backtesting/Historical Data access (for BSE symbols, also "
                "BSE coverage), and that the token was generated under the same Groww account. "
                "If the plan is active, contact Groww API support with the endpoint, timestamp, "
                "and HTTP 403 response. A new token alone does not grant historical-data entitlement."
            ) from e
        raise RuntimeError(f"Groww historical candle request failed: {e}") from e


def load_groww(symbol, base, days, is_index):
    """Downloads once into ./data_cache, afterwards only fetches the missing recent candles."""
    now = pd.Timestamp.now(tz="Asia/Kolkata").tz_localize(None)
    start = pd.Timestamp("2020-01-01") if days is None else (now - pd.Timedelta(days=days)).normalize()
    if groww_state()["legacy"] and base != "1d":
        start = max(start, now - pd.Timedelta(days=89))
    os.makedirs("data_cache", exist_ok=True)
    exch, sym = split_key(symbol)
    safe = re.sub(r"[^A-Za-z0-9_-]", "_", sym)
    # CACHE_VERSION in the name means older (possibly mixed-up) cache files are simply ignored.
    # NSE files keep their old names (NSE_<symbol>_...), BSE files are BSE_<symbol>_...
    path = os.path.join("data_cache", f"{exch}_{safe}_{base}_{CACHE_VERSION}.csv")
    cached = pd.read_csv(path, index_col=0, parse_dates=True) if os.path.exists(path) else pd.DataFrame()
    if len(cached):
        cached.index = pd.DatetimeIndex(pd.to_datetime(cached.index, errors="coerce"))
        cached = cached.loc[~cached.index.isna()]
        # Re-apply the session filter even to cached values.
        cached = align_to_session(cached, base, f"cache:{symbol}")
    fetch_from = start
    if len(cached) and cached.index.min() <= start + pd.Timedelta(days=5):
        fetch_from = cached.index.max()
    new = fetch_groww(symbol, base, fetch_from, now, is_index)
    df = pd.concat([cached, new]) if len(cached) else new
    df = df[~df.index.duplicated(keep="last")].sort_index()
    if len(df):
        df.to_csv(path)
    return df[df.index >= start]


def daily_ohlc_from_intraday(intraday):
    """Build one regular-session OHLC candle per trading date from 15-minute bars."""
    if intraday is None or intraday.empty:
        return pd.DataFrame(columns=OHLCV, index=pd.DatetimeIndex([]), dtype=float)
    frame = intraday.dropna(subset=["open", "high", "low", "close"]).copy()
    if frame.empty:
        return pd.DataFrame(columns=OHLCV, index=pd.DatetimeIndex([]), dtype=float)
    frame["_session_date"] = frame.index.normalize()
    out = frame.groupby("_session_date", sort=True).agg(
        open=("open", "first"),
        high=("high", "max"),
        low=("low", "min"),
        close=("close", "last"),
        volume=("volume", "sum"),
    )
    out.index = pd.DatetimeIndex(out.index)
    return out.dropna(subset=["open", "high", "low", "close"]).sort_index()


@st.cache_data(ttl=60, show_spinner="Fetching data from Groww (the first download can take a while)…")
def load_data(symbol, interval, days, is_index):
    base, rule = BASE[interval]
    df = load_groww(symbol, base, days, is_index)

    # Groww's daily response can contain incomplete OHLC rows for some instruments.
    # The chart correctly refuses to plot incomplete OHLC, but that can leave only
    # today's candle. For ranges within the 15-minute API's 90-day history window,
    # rebuild daily OHLC from actual 15-minute trades when the daily result is sparse.
    if base == "1d" and days is not None and days <= 89:
        valid_daily = df.dropna(subset=["open", "high", "low", "close"]) if len(df) else df
        min_expected = max(2, int(days * 0.45))
        if len(valid_daily) < min_expected:
            intraday = load_groww(symbol, "15m", max(1, min(int(days), 89)), is_index)
            derived_daily = daily_ohlc_from_intraday(intraday)
            if len(derived_daily) > len(valid_daily):
                df = derived_daily

    if rule and len(df):
        df = resample_ohlc(df, rule)
    return df


# ───────────────────────── Chart ─────────────────────────
def bar_kind(interval):
    """How the browser should bucket live ticks into candles for this timeframe."""
    if interval == "1d":
        return "day", None
    if interval == "1w":
        return "week", None
    number, unit = int(interval[:-1]), interval[-1]
    return "intraday", number * (60 if unit == "h" else 1)


def bars_payload(view):
    """Serialize candles for Lightweight Charts; timestamps encode IST wall time as UTC."""
    v = view[["open", "high", "low", "close", "volume"]].dropna(subset=["open", "high", "low", "close"])
    v = v[~v.index.duplicated(keep="last")].sort_index()
    secs = ((v.index - pd.Timestamp("1970-01-01")) // pd.Timedelta(seconds=1)).astype("int64")
    return [
        {"time": int(t), "open": round(float(o), 2), "high": round(float(h), 2),
         "low": round(float(lo), 2), "close": round(float(c), 2), "volume": int(max(0, vol or 0))}
        for t, o, h, lo, c, vol in zip(secs, v["open"], v["high"], v["low"], v["close"], v["volume"])
    ]


# Keep this component's key stable across fragment refreshes. That lets its JavaScript
# chart remain mounted, preserving zoom/pan while Python sends updated quotes.
CHART_COMPONENT = components.declare_component(
    "groww_style_market_chart",
    path=str(Path(__file__).parent / "chart_component"),
)


# ───────────────────────── Sidebar: symbol list ─────────────────────────
st.markdown("""
<style>
  .block-container {max-width: 1440px; padding-top: 1.15rem; padding-bottom: 2rem;}
  [data-testid="stSidebar"] {border-right: 1px solid rgba(128,128,128,.16);}
  [data-testid="stRadio"] > label {display:none;}
  div[role="radiogroup"] {gap:.35rem; flex-wrap:wrap;}
  div[role="radiogroup"] label {border:1px solid rgba(128,128,128,.22); border-radius:9px; padding:5px 12px;}
  div[role="radiogroup"] label:has(input:checked) {border-color:#00b386; background:rgba(0,179,134,.10);}
  .groww-page-title {font-size:1.55rem;font-weight:750;letter-spacing:-.035em;margin:0;}
  .groww-page-subtitle {font-size:.88rem;color:#8b9299;margin-top:3px;}
  .groww-soft-rule {height:1px;background:rgba(128,128,128,.18);margin:12px 0 18px 0;}
</style>
<div class="groww-page-title">📈 Market charts</div>
<div class="groww-page-subtitle">NSE and BSE · Live prices and historical candles powered by Groww API</div>
<div class="groww-soft-rule"></div>
""", unsafe_allow_html=True)

st.sidebar.title("📈 Market watch")
st.sidebar.caption("NSE + BSE F&O universe")
with st.sidebar.expander("F&O lists (optional uploads)"):
    up_file = st.file_uploader("NSE: upload fo_mktlots.csv", type="csv")
    up_ins = st.file_uploader("BSE: upload Groww instrument.csv", type="csv")

nse_df, nse_src = fno_universe(up_file.getvalue().decode("utf-8", "ignore") if up_file else "")
bse_df, bse_src = bse_universe(tuple(nse_df["symbol"]), up_ins.getvalue().decode("utf-8", "ignore") if up_ins else "")
# Safety net (also covers the saved copy): a stock that is on NSE F&O is never shown from BSE.
bse_df = bse_df[(bse_df["type"] == "Index") | ~bse_df["symbol"].str[4:].isin(set(nse_df["symbol"]))]
uni = pd.concat([nse_df, bse_df], ignore_index=True)
st.sidebar.caption(f"NSE: {len(nse_df)} · {nse_src}")
st.sidebar.caption(f"BSE: {len(bse_df)} · {bse_src}")

exch_pick = st.sidebar.radio("Exchange", ["Both", "NSE", "BSE"], horizontal=True)
kind = st.sidebar.radio("Show", ["All F&O", "Indices", "Stocks"], horizontal=True)
pool = uni if exch_pick == "Both" else uni[uni["exchange"] == exch_pick]
pool = pool if kind == "All F&O" else pool[pool["type"] == ("Index" if kind == "Indices" else "Stock")]
# Sort by the underlying ticker, not by the order returned by the NSE/BSE files.
pool = pool.copy()
pool["_sort_symbol"] = pool["symbol"].map(lambda value: split_key(value)[1].casefold())
pool = pool.sort_values(["_sort_symbol", "exchange"], kind="stable").drop(columns=["_sort_symbol"])


def _label(r):
    exch, sym = split_key(r.symbol)
    return (f"{sym}{' · BSE' if exch == 'BSE' else ''} — {r.name}"
            + (f" · lot {int(r.lot)}" if pd.notna(r.lot) else ""))


labels = {r.symbol: _label(r) for r in pool.itertuples()}
opts = list(labels)
symbol = st.sidebar.selectbox(
    "Symbol (type to search)", opts,
    index=opts.index("NIFTY") if "NIFTY" in opts else 0,
    format_func=lambda s: labels[s],
    key="symbol_sel",
)
is_index = is_index_key(symbol)
meta = uni[uni["symbol"] == symbol]
disp_name = meta["name"].iloc[0] if len(meta) else symbol

# ───────────────────────── Main ─────────────────────────
st.markdown("**Chart range**")
rng = st.radio(
    "Chart range", list(RANGES), index=list(RANGES).index("1D"), horizontal=True,
    label_visibility="collapsed", key="rng",
)

# Match Groww's common default candle size for each selected range. The user can
# still override it with the interval tabs; changing the range selects its default again.
previous_range = st.session_state.get("_groww_previous_range")
if previous_range != rng:
    st.session_state["candle_timeframe"] = RANGES[rng][2]
    st.session_state["_groww_previous_range"] = rng

st.markdown("**Candle interval**")
interval = st.radio(
    "Candle interval", INTERVALS, index=INTERVALS.index("5m"), horizontal=True,
    label_visibility="collapsed", key="candle_timeframe",
    help="Choose the candle size. The selected range controls how much history is displayed.",
)
show_volume = st.checkbox("Show volume", value=False, help="Volume is hidden by default; turn this on to display volume bars.")
rdays, ldays, _default_iv = RANGES[rng]
load_days = None if rdays is None else max(ldays, rdays)


def render_market_view(symbol, interval, rng, rdays, load_days, is_index, disp_name, show_volume):
    """Render historical chart and server-side live quote into one persistent component."""
    exch, sym = split_key(symbol)
    try:
        df = load_data(symbol, interval, load_days, is_index)
        if df.empty:
            raise ValueError("Groww returned no historical candles for this symbol / timeframe.")
    except Exception as exc:
        st.error(f"Could not load historical candles for {exch}:{sym} — {exc}")
        st.stop()

    last_ts = df.index[-1]
    if rng == "1D":
        view = df[df.index.normalize() == last_ts.normalize()]
    elif rdays:
        view = df[df.index >= last_ts - pd.Timedelta(days=rdays)]
    else:
        view = df
    if view.empty:
        st.error("No candles are available in the selected date range. Try another range or candle size.")
        st.stop()
    if len(view) > 6000:
        view = view.tail(6000)
        st.caption("Showing the latest 6,000 candles. Choose a larger candle interval for longer ranges.")

    dates = df.index.normalize()
    latest_date = dates[-1]
    latest_day_rows = df[dates == latest_date]
    previous_day_rows = df[dates < latest_date]
    prev_close = (float(previous_day_rows["close"].iloc[-1]) if len(previous_day_rows)
                  else float(latest_day_rows["open"].iloc[0]))
    hist_last = float(df["close"].iloc[-1])
    range_open = float(view["open"].dropna().iloc[0])

    try:
        feed = live_feed()
        quote = feed.get(symbol)
    except Exception as exc:
        quote = {"pending": True, "info": str(exc)[:200]}

    # Prefer the quote's previous close when Groww supplies it; otherwise use history.
    quote_prev = quote.get("prev_close") if isinstance(quote, dict) else None
    if quote_prev:
        prev_close = float(quote_prev)

    chart_config = {
        "symbol": symbol,
        "interval": interval,
        "range": rng,
        "kind": bar_kind(interval)[0],
        "bucket_min": bar_kind(interval)[1],
        "session_start_min": SESSION_START,
        "session_end_min": SESSION_END,
        "hist_last": hist_last,
        "prev_close": prev_close,
        "range_open": range_open,
        "name": f"{disp_name} · {exch}:{sym}",
        "range_label": rng,
        "show_volume": bool(show_volume),
    }
    component_key = f"groww-chart-{symbol}-{interval}-{rng}"
    payload_signature = (
        len(view), str(view.index[0]), str(view.index[-1]),
        tuple(float(view.iloc[-1][c]) if pd.notna(view.iloc[-1][c]) else None
              for c in ("open", "high", "low", "close", "volume")),
    )
    # A new component or changed candle set gets a stable acknowledgement token.
    # Keep resending the history on fragment refreshes until the iframe confirms
    # setData() completed. This avoids a first-selection race that could otherwise
    # consume the one full-history payload before the chart iframe is ready.
    chart_token = repr((component_key, payload_signature))
    chart_config["chart_token"] = chart_token
    if st.session_state.get("_groww_chart_ack") != chart_token:
        candle_payload = bars_payload(view)
    else:
        candle_payload = None

    component_ack = CHART_COMPONENT(
        bars=candle_payload,
        config=chart_config,
        quote=quote,
        height=660,
        key=component_key,
        default=None,
    )
    if isinstance(component_ack, dict) and component_ack.get("chart_token") == chart_token:
        st.session_state["_groww_chart_ack"] = chart_token
    st.caption(
        f"{len(view):,} candles · {view.index[0]:%d %b %Y %H:%M} → "
        f"{view.index[-1]:%d %b %Y %H:%M} IST · Drag to pan · scroll to zoom · hover for OHLC."
    )


# The fragment runs on the Streamlit server. It passes fresh quotes to the already-mounted
# chart component; there is no browser-to-localhost request and no API token in the browser.
if hasattr(st, "fragment"):
    @st.fragment(run_every=UI_REFRESH_SECONDS)
    def market_fragment(symbol, interval, rng, rdays, load_days, is_index, disp_name, show_volume):
        render_market_view(symbol, interval, rng, rdays, load_days, is_index, disp_name, show_volume)

    market_fragment(symbol, interval, rng, rdays, load_days, is_index, disp_name, show_volume)
else:
    render_market_view(symbol, interval, rng, rdays, load_days, is_index, disp_name, show_volume)
