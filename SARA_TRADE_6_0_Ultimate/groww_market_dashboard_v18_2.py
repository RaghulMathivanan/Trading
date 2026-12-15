"""
Groww-inspired multi-user trading terminal for NSE/BSE CASH and FNO (v18.2.1).

Run locally:
    streamlit run groww_market_dashboard_v18_2.py

Deploy the complete folder (including chart_component/) to Streamlit Community Cloud. Email/password login uses native Streamlit forms.
Each visitor creates/signs into a dashboard account with email/password, then connects their own Groww account with a personal access token. Groww tokens are session-only; never commit credentials.

Historical candles are fetched from Groww's historical-candles API. Live prices are read on the
server from GrowwFeed and passed to a persistent Streamlit custom component. This design works
for remote viewers; it does not rely on a browser-side localhost URL.
"""
import io
import os
import re
import threading
import time
import uuid
import hashlib
from datetime import date
from pathlib import Path
from urllib.parse import quote

import numpy as np
import pandas as pd
import requests
import streamlit as st
import streamlit.components.v1 as components

from turbo53 import ReadCache, preview
_RUN_START = time.perf_counter()

st.set_page_config(page_title="SARA TRADE 6.0 Ultimate", page_icon="📈", layout="wide", initial_sidebar_state="collapsed")

GREEN, RED, GREY = "#00b386", "#eb5b3c", "#9aa0a6"
OHLCV = ["open", "high", "low", "close", "volume"]   # volume is optional in the chart

# ───────────────────────── Settings ─────────────────────────
UI_REFRESH_SECONDS = 0.5       # server-side read of the already-open Groww stream
REST_FALLBACK_SECONDS = 3.0    # REST polling only when the stream has no tick
CANDLE_RELOAD_SECONDS = 60     # historical candle refresh interval
CACHE_VERSION = "v10"           # v18: separate email-auth user namespaces from broker-account cache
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
    session_indices = st.session_state.get("_groww_index_keys", set())
    return key in ALL_INDEX_KEYS or key in session_indices


def groww_symbol(key):
    exch, sym = split_key(key)
    # Prefer the exact Groww symbol from the current instrument master. This is
    # important for BSE names and index aliases that are not simple EXCHANGE-SYMBOL.
    session_map = st.session_state.get("_groww_symbol_overrides", {})
    return session_map.get(key, GROWW_INDEX_OVERRIDE.get(key, f"{exch}-{sym}"))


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
    # Build weekly bars from the documented daily-candle interval. This avoids
    # relying on an SDK weekly interval constant that is not listed in the API docs.
    "1w": ("1d", "W-FRI"),
}
INTERVALS = list(BASE)
GROWW_CHUNK_DAYS = {"1m": 30, "5m": 30, "15m": 90, "1h": 180, "1d": 180}
GROWW_INTERVALS = {"1m": "CANDLE_INTERVAL_MIN_1", "5m": "CANDLE_INTERVAL_MIN_5", "15m": "CANDLE_INTERVAL_MIN_15",
                   "1h": "CANDLE_INTERVAL_HOUR_1", "1d": "CANDLE_INTERVAL_DAY"}
# range -> (days shown, days loaded, default candle size)
RANGES = {"1D": (1, 6, "1m"), "1W": (7, 14, "5m"), "1M": (30, 60, "15m"), "3M": (91, 150, "1h"),
          "6M": (182, 300, "1d"), "1Y": (365, 600, "1d"), "3Y": (1095, 1500, "1d"), "5Y": (1825, 2300, "1d"),
          "ALL": (None, None, "1w")}

# Requested intraday chart window in IST. End is exclusive: a candle stamped 15:30
# is retained and represents the final 15-minute segment up to 15:45.
# Note: the app currently fetches SEGMENT_CASH. Cash-equity trades normally stop at
# 15:30; 15:30-15:45 data will appear only if Groww supplies it for that instrument.
SESSION_START, SESSION_END = 9 * 60 + 15, 15 * 60 + 30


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


def groww_client():
    """Return only the authenticated Groww client attached to this Streamlit session."""
    client = st.session_state.get("_groww_client")
    if client is None:
        raise RuntimeError("Connect your own Groww account from the sidebar first.")
    return client


def quote_with_client(g, key, segment="CASH"):
    """Fetch the latest Groww quote for CASH or FNO, falling back to LTP."""
    exch, sym = split_key(key)
    quote_error = None

    try:
        response = g.get_quote(
            exchange=exch_const(g, key),
            segment=getattr(g, "SEGMENT_FNO" if segment == "FNO" else "SEGMENT_CASH", segment),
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
            segment=getattr(g, "SEGMENT_FNO" if segment == "FNO" else "SEGMENT_CASH", segment),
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
    """A GrowwFeed instance owned by exactly one Streamlit browser session.

    Every subscription is keyed by (segment, symbol), so CASH and FNO symbols
    cannot collide. No global cache shares this object between viewers.
    """

    def __init__(self, client):
        self.client = client
        self.feed = None
        self.subs = {}             # (segment, symbol) -> (kind, exchange_token, instruments)
        self.failed = {}
        self.last_attempt = {}
        self.rest = {}
        self.stream = {}
        self.last_rest_ms = None
        self.rest_error = {}
        self.prev_close = {}
        self.requested = {}
        self.lock = threading.Lock()
        self.sdk_lock = threading.Lock()
        self.last_rest_poll = {}
        self._stop_event = threading.Event()
        self._thread = threading.Thread(target=self._run, daemon=True, name="groww-feed-poller")
        self._thread.start()

    def stop(self):
        self._stop_event.set()

    def get(self, symbol, segment="CASH"):
        key = (segment, symbol)
        with self.lock:
            self.requested[key] = time.monotonic()
        from freshness import age_seconds
        candidates = [r for r in (self.stream.get(key), self.rest.get(key)) if r is not None]
        def freshness(r):
            age = age_seconds(r.get("last_trade_time"))
            return age if age is not None else float("inf")
        rec = min(candidates, key=freshness) if candidates else None
        if rec is None:
            return {"pending": True, "info": self.failed.get(key) or self.rest_error.get(key)}
        prev = self.prev_close.get(key)
        return {**rec, "prev_close": prev} if prev else rec

    def _read_stream(self, key):
        sub = self.subs.get(key)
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
        return {"ok": True, "price": float(price),
                "last_trade_time": node.get("tsInMillis"), "source": "stream"}

    def _subscribe(self, key):
        segment, symbol = key
        try:
            if self.feed is None:
                from growwapi import GrowwFeed
                self.feed = GrowwFeed(self.client)
            exch, sym = split_key(symbol)
            kind = "index" if segment == "CASH" and is_index_key(symbol) else "ltp"
            if kind == "index" and exch == "NSE":
                token = sym
            else:
                instrument = self.client.get_instrument_by_groww_symbol(groww_symbol(symbol))
                token = str(instrument["exchange_token"])
            instruments = [{"exchange": exch, "segment": segment, "exchange_token": token}]
            with self.sdk_lock:
                if kind == "index":
                    self.feed.subscribe_index_value(instruments)
                else:
                    self.feed.subscribe_ltp(instruments)
            self.subs[key] = (kind, token, instruments)
            self.failed.pop(key, None)
        except Exception as exc:
            self.failed[key] = f"Groww {segment} stream subscription failed: {str(exc)[:200]}"

    def _rest_poll(self, key):
        segment, symbol = key
        started = time.perf_counter()
        try:
            quote = quote_with_client(self.client, symbol, segment)
            price = float(quote["last_price"])
            day_change = quote.get("day_change")
            ohlc = quote.get("ohlc") if isinstance(quote.get("ohlc"), dict) else {}
            close = quote.get("close", ohlc.get("close"))
            if close is not None:
                self.prev_close[key] = float(close)
            elif day_change is not None:
                self.prev_close[key] = price - float(day_change)
            self.rest[key] = {"ok": True, "price": price,
                              "last_trade_time": quote.get("last_trade_time"), "source": "rest"}
            self.rest_error.pop(key, None)
        except Exception as exc:
            self.rest_error[key] = str(exc)[:250]
        finally:
            self.last_rest_ms = (time.perf_counter()-started)*1000

    def _drop_idle(self, now):
        for key, (kind, _token, instruments) in list(self.subs.items()):
            with self.lock:
                last_requested = self.requested.get(key, 0)
            if now - last_requested > 90:
                try:
                    with self.sdk_lock:
                        if kind == "index":
                            self.feed.unsubscribe_index_value(instruments)
                        else:
                            self.feed.unsubscribe_ltp(instruments)
                except Exception:
                    pass
                self.subs.pop(key, None)
                self.rest.pop(key, None)
                self.stream.pop(key, None)

    def _run(self):
        while not self._stop_event.is_set():
            now = time.monotonic()
            with self.lock:
                active = [key for key, ts in self.requested.items() if now - ts < 30]
            for key in active:
                if key not in self.subs and now - self.last_attempt.get(key, 0) >= 15:
                    self.last_attempt[key] = now
                    self._subscribe(key)
                stream_value = self._read_stream(key)
                if stream_value is not None: self.stream[key] = stream_value
                from freshness import age_seconds
                stream_age = age_seconds(stream_value.get("last_trade_time")) if stream_value else None
                if (stream_age is None or stream_age > 10) and now - self.last_rest_poll.get(key, 0) >= REST_FALLBACK_SECONDS:
                    self.last_rest_poll[key] = now
                    self._rest_poll(key)
                elif key not in self.prev_close and now - self.last_rest_poll.get(key, 0) >= 5:
                    self.last_rest_poll[key] = now
                    self._rest_poll(key)
            self._drop_idle(now)
            self._stop_event.wait(0.2)


def live_feed():
    """Each browser session receives its own GrowwFeed and broker client."""
    feed = st.session_state.get("_groww_live_feed")
    client = groww_client()
    if feed is None or feed.client is not client:
        if feed is not None:
            feed.stop()
        feed = LiveFeed(client)
        st.session_state["_groww_live_feed"] = feed
    return feed


# ───────────────────────── Historical candles ─────────────────────────
def groww_state():
    """Historical API fallback state is private to the current user session."""
    return st.session_state.setdefault("_groww_history_state", {"legacy": False})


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

    df = pd.DataFrame([(list(r[:6])+[None]*6)[:6] for r in rows if len(r)>=5], columns=["ts"] + OHLCV)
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


def fetch_new(symbol, base, start, end, is_index, segment="CASH"):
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
        seg_const = getattr(g, "SEGMENT_FNO" if segment == "FNO" else "SEGMENT_CASH", segment)
        resp = g.get_historical_candles(exchange=exch_const(g, symbol), segment=seg_const, groww_symbol=gsym,
                                        start_time=cur.strftime(fmt), end_time=nxt.strftime(fmt), candle_interval=const)
        # Each response is cleaned on its own, so one odd batch cannot contaminate the others.
        parts.append(align_to_session(rows_to_df((_payload(resp) or {}).get("candles") or []), base, symbol))
        cur = nxt + pd.Timedelta(seconds=1)
        if cur < end: time.sleep(0.25)
    parts = [p for p in parts if len(p)]
    if not parts:
        return rows_to_df([])
    df = pd.concat(parts)
    return df[~df.index.duplicated(keep="last")].sort_index()


def fetch_legacy(symbol, base, start, end, segment="CASH"):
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
                                            segment=getattr(g, "SEGMENT_FNO" if segment == "FNO" else "SEGMENT_CASH", segment),
                                            start_time=cur.strftime(fmt), end_time=nxt.strftime(fmt),
                                            interval_in_minutes=minutes)
        rows += (_payload(resp) or {}).get("candles") or []
        cur = nxt + pd.Timedelta(seconds=1)
        if cur < end: time.sleep(0.25)
    df = align_to_session(rows_to_df(rows), base, symbol)
    if base == "15m" and len(df):                  # this API has no 15-minute candles: build them from 5-minute ones
        df = resample_ohlc(df, "15min")
    return df


def fetch_groww(symbol, base, start, end, is_index, segment="CASH"):
    """Fetch candles from Groww's current historical-candles API."""
    try:
        return fetch_new(symbol, base, start, end, is_index, segment)
    except Exception as e:
        message = str(e).lower()
        if "401" in message or "unauthorized" in message:
            raise RuntimeError(
                "Groww rejected the access token (HTTP 401). Generate a fresh access token, "
                "disconnect this session and connect again with a fresh personal Groww access token."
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


def load_groww(symbol, base, days, is_index, account_scope, segment="CASH"):
    """Downloads once into ./data_cache, afterwards only fetches the missing recent candles."""
    now = pd.Timestamp.now(tz="Asia/Kolkata").tz_localize(None)
    start = pd.Timestamp("2020-01-01") if days is None else (now - pd.Timedelta(days=days)).normalize()
    if groww_state()["legacy"] and base != "1d":
        start = max(start, now - pd.Timedelta(days=89))
    # Historical cache folders are account-scoped (hash only, never UCC/token).
    safe_scope = re.sub(r"[^A-Za-z0-9_-]", "_", account_scope)[:40]
    cache_dir = os.path.join("data_cache", safe_scope)
    os.makedirs(cache_dir, exist_ok=True)
    exch, sym = split_key(symbol)
    safe = re.sub(r"[^A-Za-z0-9_-]", "_", sym)
    path = os.path.join(cache_dir, f"{segment}_{exch}_{safe}_{base}_{CACHE_VERSION}.csv")
    cached = pd.read_csv(path, index_col=0, parse_dates=True) if os.path.exists(path) else pd.DataFrame()
    if len(cached):
        cached.index = pd.DatetimeIndex(pd.to_datetime(cached.index, errors="coerce"))
        cached = cached.loc[~cached.index.isna()]
        # Re-apply the session filter even to cached values.
        cached = align_to_session(cached, base, f"cache:{symbol}")
    fetch_from = start
    if len(cached) and cached.index.min() <= start + pd.Timedelta(days=5):
        fetch_from = cached.index.max()
    new = fetch_groww(symbol, base, fetch_from, now, is_index, segment)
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


@st.cache_data(ttl=60, max_entries=64, show_spinner="Fetching data from Groww (the first download can take a while)…")
def load_data(symbol, interval, days, is_index, account_scope, segment="CASH"):
    base, rule = BASE[interval]
    df = load_groww(symbol, base, days, is_index, account_scope, segment)

    # Groww's daily response can contain incomplete OHLC rows for some instruments.
    # The chart correctly refuses to plot incomplete OHLC, but that can leave only
    # today's candle. For ranges within the 15-minute API's 90-day history window,
    # rebuild daily OHLC from actual 15-minute trades when the daily result is sparse.
    if base == "1d" and days is not None and days <= 89:
        valid_daily = df.dropna(subset=["open", "high", "low", "close"]) if len(df) else df
        min_expected = max(2, int(days * 0.45))
        if len(valid_daily) < min_expected:
            intraday = load_groww(symbol, "15m", max(1, min(int(days), 89)), is_index, account_scope, segment)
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


# Resolve component assets relative to this script, not the process working directory.
# Streamlit Community Cloud runs on Linux, where directory-name case matters.
APP_DIR = Path(__file__).resolve().parent


def _component_asset_dir(folder_name):
    """Return an absolute custom-component directory or show a deployment hint."""
    component_dir = (APP_DIR / folder_name).resolve()
    index_file = component_dir / "index.html"
    if not component_dir.is_dir() or not index_file.is_file():
        st.error(
            f"Required Streamlit chart component files are missing: {index_file}. "
            "Upload the complete application package to GitHub. The component folder "
            f"must sit beside {Path(__file__).name} and contain index.html. "
            "Folder names are case-sensitive on Streamlit Cloud."
        )
        st.code(
            "repository-root/\n"
            f"├── {Path(__file__).name}\n"
            "└── chart_component/index.html"
        )
        st.stop()
    return str(component_dir)


# Keep this component's key stable across fragment refreshes. That lets its JavaScript
# chart remain mounted, preserving zoom/pan while Python sends updated quotes.
CHART_COMPONENT = components.declare_component(
    "groww_style_market_chart",
    path=_component_asset_dir("chart_component"),
)

# Email/password dashboard authentication is handled with native Streamlit forms.
# This avoids the custom-component message bridge that could leave the Sign in button
# apparently unresponsive on some Streamlit Cloud browsers.



def _supabase_auth_config():
    """Read Supabase Auth settings safely from Streamlit Secrets or environment.

    Preferred Streamlit Secrets format:
        [auth]
        supabase_url = "https://PROJECT.supabase.co"
        supabase_anon_key = "PUBLIC_ANON_OR_PUBLISHABLE_KEY"
        redirect_url = "https://APP.streamlit.app"

    Only a public anon/publishable key is accepted here. Never configure a
    Supabase service-role or secret key in this application.
    """
    secrets_obj = None
    auth_section = {}
    root_url = ""
    root_key = ""
    root_redirect = ""

    # Access all Streamlit Secrets inside one guard: deployments with no secrets
    # file should show the normal setup screen instead of raising an exception.
    try:
        secrets_obj = st.secrets
        auth_section = secrets_obj.get("auth", {})
        root_url = secrets_obj.get("SUPABASE_URL", "")
        root_key = secrets_obj.get("SUPABASE_ANON_KEY", "")
        root_redirect = secrets_obj.get("SUPABASE_REDIRECT_URL", "")
    except Exception:
        auth_section = {}
        root_url = root_key = root_redirect = ""

    if not hasattr(auth_section, "get"):
        auth_section = {}

    url = (
        auth_section.get("supabase_url")
        or root_url
        or os.getenv("SUPABASE_URL", "")
    )
    anon_key = (
        auth_section.get("supabase_anon_key")
        or root_key
        or os.getenv("SUPABASE_ANON_KEY", "")
    )
    redirect_url = (
        auth_section.get("redirect_url")
        or root_redirect
        or os.getenv("SUPABASE_REDIRECT_URL", "")
    )

    url = str(url or "").strip().strip('"\'').rstrip("/")
    anon_key = str(anon_key or "").strip().strip('"')
    redirect_url = str(redirect_url or "").strip().strip('"')

    if anon_key.startswith("sb_secret_") or "service_role" in anon_key.lower():
        raise RuntimeError(
            "The configured Supabase key is a secret/service-role key. "
            "Use the project's public anon or publishable key instead."
        )

    return url, anon_key, redirect_url


def _supabase_auth_request(endpoint, supabase_url, anon_key, payload=None, access_token=None):
    """Call the Supabase Auth REST API. Passwords are never persisted in session state."""
    headers = {
        "apikey": anon_key,
        "Content-Type": "application/json",
    }
    if access_token:
        headers["Authorization"] = f"Bearer {access_token}"
    try:
        response = requests.post(
            f"{supabase_url}/auth/v1/{endpoint}",
            headers=headers,
            json=payload if payload is not None else {},
            timeout=20,
        )
    except requests.RequestException as exc:
        raise RuntimeError(f"Could not reach Supabase Auth: {exc}") from exc

    try:
        data = response.json()
    except ValueError:
        data = {}
    if not response.ok:
        message = (
            data.get("msg") or data.get("message") or data.get("error_description")
            or data.get("error") or f"Supabase returned HTTP {response.status_code}."
        )
        raise RuntimeError(str(message)[:300])
    return data if isinstance(data, dict) else {}


def _verify_supabase_user(access_token, supabase_url, anon_key):
    """Validate the Supabase-issued access token before accepting its user identity."""
    try:
        response = requests.get(
            f"{supabase_url}/auth/v1/user",
            headers={"apikey": anon_key, "Authorization": f"Bearer {access_token}"},
            timeout=12,
        )
    except requests.RequestException as exc:
        raise RuntimeError(f"Could not verify your dashboard login with Supabase: {exc}") from exc
    if response.status_code != 200:
        raise RuntimeError("Supabase could not verify this login. Please sign in again.")
    user = response.json()
    user_id = str(user.get("id", "")).strip()
    email = str(user.get("email", "")).strip().lower()
    if not user_id or not email:
        raise RuntimeError("Supabase Auth did not return a valid user identity.")
    return user_id, email


def _store_app_session(auth_result, supabase_url, anon_key):
    """Verify and save only the short-lived Supabase session in this Streamlit session."""
    access_token = str(auth_result.get("access_token", "")).strip()
    if not access_token:
        raise RuntimeError("Supabase did not return a signed-in session. Check email confirmation settings.")
    user_id, email = _verify_supabase_user(access_token, supabase_url, anon_key)
    old_user_id = st.session_state.get("_app_user_id")
    if old_user_id and old_user_id != user_id:
        _disconnect_groww_callback()
    now = int(time.time())
    st.session_state["_app_user_id"] = user_id
    st.session_state["_app_user_email"] = email
    st.session_state["_app_access_token"] = access_token
    st.session_state["_app_refresh_token"] = str(auth_result.get("refresh_token", ""))
    st.session_state["_app_expires_at"] = now + int(auth_result.get("expires_in", 3600) or 3600)
    st.session_state.pop("_app_auth_error", None)


def _clear_app_login():
    for key in list(st.session_state.keys()):
        st.session_state.pop(key, None)


def _refresh_app_session_if_needed(supabase_url, anon_key):
    """Refresh expiring Supabase access tokens before continuing into broker features."""
    access_token = st.session_state.get("_app_access_token")
    if not access_token or not st.session_state.get("_app_user_id"):
        return False
    expires_at = int(st.session_state.get("_app_expires_at", 0) or 0)
    if expires_at > int(time.time()) + 120:
        return True
    refresh_token = str(st.session_state.get("_app_refresh_token", ""))
    if not refresh_token:
        _disconnect_groww_callback()
        _clear_app_login()
        st.session_state["_app_auth_error"] = "Your dashboard session expired. Please sign in again."
        return False
    try:
        result = _supabase_auth_request(
            "token?grant_type=refresh_token", supabase_url, anon_key,
            {"refresh_token": refresh_token},
        )
        _store_app_session(result, supabase_url, anon_key)
        return True
    except Exception as exc:
        _disconnect_groww_callback()
        _clear_app_login()
        st.session_state["_app_auth_error"] = f"Your dashboard session expired: {str(exc)[:180]}"
        return False


def _test_supabase_connection(supabase_url, anon_key):
    """Check that the configured Supabase Auth endpoint is reachable without exposing the key."""
    try:
        response = requests.get(
            f"{supabase_url}/auth/v1/settings",
            headers={"apikey": anon_key},
            timeout=12,
        )
    except requests.RequestException as exc:
        raise RuntimeError(f"Could not reach the Supabase project: {exc}") from exc
    if response.status_code != 200:
        try:
            payload = response.json()
        except ValueError:
            payload = {}
        message = payload.get("msg") or payload.get("message") or payload.get("error")
        raise RuntimeError(str(message or f"Supabase returned HTTP {response.status_code}.")[:250])
    return True


def _render_dashboard_login(supabase_url, anon_key, redirect_url):
    """Render email/password auth plus an in-app email OTP confirmation flow.

    The OTP flow avoids relying on Supabase's browser redirect landing on Streamlit.
    Supabase verifies the email code server-to-server and returns a session directly.
    """
    st.title("◈ Sara Trade")
    st.caption("Dashboard email/password login · Personal Groww account connection")
    st.info("Sign in to your dashboard account first. You will connect your personal Groww account separately.")

    pending_email = str(st.session_state.get("_pending_email_confirmation_email", ""))
    modes = ["Sign in", "Create account", "Verify email", "Forgot password"]
    if st.session_state.get("_native_auth_mode") not in modes:
        st.session_state["_native_auth_mode"] = "Sign in"
    mode = st.radio(
        "Dashboard account", modes, horizontal=True,
        label_visibility="collapsed", key="_native_auth_mode",
    )

    with st.container(border=True):
        if mode == "Sign in":
            with st.form("native_dashboard_signin_v3", clear_on_submit=True):
                email = st.text_input("Email address", key="_signin_email_v3", placeholder="you@example.com")
                password = st.text_input("Password", type="password", key="_signin_password_v3")
                submitted = st.form_submit_button("Sign in", type="primary", use_container_width=True)
            if submitted:
                if not email.strip() or not password:
                    st.error("Enter both your email address and password.")
                else:
                    try:
                        with st.spinner("Verifying your dashboard account with Supabase…"):
                            result = _supabase_auth_request(
                                "token?grant_type=password", supabase_url, anon_key,
                                {"email": email.strip().lower(), "password": password},
                            )
                            _store_app_session(result, supabase_url, anon_key)
                        st.success("Sign-in successful. Opening your dashboard…")
                        st.rerun()
                    except Exception as exc:
                        message = str(exc)[:250]
                        if "email not confirmed" in message.lower():
                            st.error("Your email is not confirmed yet. Choose Verify email and enter the code from your Supabase confirmation email.")
                            st.session_state["_pending_email_confirmation_email"] = email.strip().lower()
                        elif "invalid login credentials" in message.lower():
                            st.error("Email or password is incorrect. Confirm that this account belongs to the Supabase project configured for this app.")
                        else:
                            st.error(f"Sign-in failed: {message}")

        elif mode == "Create account":
            with st.form("native_dashboard_signup_v3", clear_on_submit=True):
                email = st.text_input("Email address", key="_signup_email_v3", placeholder="you@example.com")
                password = st.text_input("Create password", type="password", key="_signup_password_v3")
                confirm = st.text_input("Confirm password", type="password", key="_signup_confirm_v3")
                submitted = st.form_submit_button("Create account", type="primary", use_container_width=True)
            if submitted:
                if not email.strip() or not password:
                    st.error("Enter an email address and password.")
                elif len(password) < 8:
                    st.error("Use a password with at least 8 characters.")
                elif password != confirm:
                    st.error("The passwords do not match.")
                else:
                    normalized_email = email.strip().lower()
                    try:
                        endpoint = "signup"
                        if redirect_url:
                            endpoint += "?redirect_to=" + quote(redirect_url, safe="")
                        with st.spinner("Creating your dashboard account…"):
                            result = _supabase_auth_request(
                                endpoint, supabase_url, anon_key,
                                {"email": normalized_email, "password": password,
                                 "data": {"app": "groww-trading-terminal"}},
                            )
                        if result.get("access_token"):
                            _store_app_session(result, supabase_url, anon_key)
                            st.success("Account created and signed in.")
                            st.rerun()
                        st.session_state["_pending_email_confirmation_email"] = normalized_email
                        st.success("Account created. Supabase has sent a confirmation email. Enter the one-time code from that email in the Verify email tab.")
                        st.rerun()
                    except Exception as exc:
                        st.error(f"Account creation failed: {str(exc)[:250]}")

        elif mode == "Verify email":
            st.write("Enter the one-time code from your Supabase confirmation email. This avoids relying on the email link redirect, which can fail to reopen a Streamlit app correctly.")
            with st.form("native_dashboard_verify_email_v3", clear_on_submit=False):
                verify_email = st.text_input(
                    "Email address", value=pending_email,
                    key="_verify_email_v3", placeholder="you@example.com",
                )
                otp = st.text_input("Email confirmation code", key="_verify_otp_v3", max_chars=12, placeholder="Enter the code from your email")
                verify_submitted = st.form_submit_button("Confirm email", type="primary", use_container_width=True)
            if verify_submitted:
                if not verify_email.strip() or not otp.strip():
                    st.error("Enter your email address and the confirmation code.")
                else:
                    try:
                        with st.spinner("Confirming your email with Supabase…"):
                            result = _supabase_auth_request(
                                "verify", supabase_url, anon_key,
                                {"type": "signup", "email": verify_email.strip().lower(), "token": otp.strip()},
                            )
                            if result.get("access_token"):
                                _store_app_session(result, supabase_url, anon_key)
                                st.session_state.pop("_pending_email_confirmation_email", None)
                                st.success("Email confirmed. Your dashboard account is now signed in.")
                                st.rerun()
                            st.success("Email confirmation was accepted. Return to Sign in and log in with your email and password.")
                    except Exception as exc:
                        st.error(f"Email confirmation failed: {str(exc)[:250]}")

            resend_email = str(st.session_state.get("_verify_email_v3", pending_email)).strip().lower()
            if st.button("Resend confirmation email", key="resend_signup_confirmation_v3", use_container_width=True):
                if not resend_email:
                    st.error("Enter your email address first.")
                else:
                    try:
                        endpoint = "resend"
                        if redirect_url:
                            endpoint += "?redirect_to=" + quote(redirect_url, safe="")
                        with st.spinner("Requesting a new confirmation email…"):
                            _supabase_auth_request(endpoint, supabase_url, anon_key,
                                                   {"type": "signup", "email": resend_email})
                        st.success("If this account is awaiting confirmation, Supabase has sent a new confirmation email. Use the code in that email.")
                    except Exception as exc:
                        st.error(f"Could not resend confirmation email: {str(exc)[:250]}")

        else:
            with st.form("native_dashboard_recovery_v3", clear_on_submit=True):
                email = st.text_input("Email address", key="_recovery_email_v3", placeholder="you@example.com")
                submitted = st.form_submit_button("Send password reset email", type="primary", use_container_width=True)
            if submitted:
                if not email.strip():
                    st.error("Enter the email address for your dashboard account.")
                else:
                    try:
                        endpoint = "recover"
                        if redirect_url:
                            endpoint += "?redirect_to=" + quote(redirect_url, safe="")
                        with st.spinner("Requesting a password reset email…"):
                            _supabase_auth_request(endpoint, supabase_url, anon_key,
                                                   {"email": email.strip().lower()})
                        st.success("If an account exists for this address, Supabase has sent a password recovery email.")
                    except Exception as exc:
                        st.error(f"Could not request password reset: {str(exc)[:250]}")

    with st.expander("Troubleshoot Supabase connection"):
        st.write("This test checks that the dashboard can reach the configured Supabase Auth service. It does not sign in or expose your API key.")
        if st.button("Test Supabase connection", key="test_supabase_connection_v3"):
            with st.spinner("Checking Supabase Auth endpoint…"):
                try:
                    _test_supabase_connection(supabase_url, anon_key)
                    st.success("Supabase Auth is reachable and the configured public key was accepted.")
                except Exception as exc:
                    st.error(f"Supabase connection test failed: {str(exc)[:250]}")
        try:
            project_host = requests.utils.urlparse(supabase_url).netloc
        except Exception:
            project_host = "Invalid Supabase URL"
        key_kind = "publishable key" if anon_key.startswith("sb_publishable_") else "legacy anon/public key" if anon_key.count(".") == 2 else "configured public key (format not identified)"
        st.caption(f"Configured Supabase project: {project_host} · Key type: {key_kind}")

    st.caption("Your dashboard password is sent over HTTPS to Supabase Auth for verification. It is not stored in Streamlit session state or files. The application server processes the submitted password, so only use this app if you trust its operator. Never reuse your Groww password here.")


# ───────────────────────── Per-user account connection ─────────────────────────
def _connect_groww_callback():
    """Validate this visitor's own Groww token and attach client to this session only."""
    token = str(st.session_state.get("_groww_token_entry", "")).strip()
    st.session_state["_groww_connect_error"] = None
    try:
        if not token:
            raise ValueError("Enter your personal Groww access token.")
        from growwapi import GrowwAPI
        client = GrowwAPI(token)
        profile = client.get_user_profile()
        if isinstance(profile, dict) and isinstance(profile.get("payload"), dict):
            profile = profile["payload"]
        vendor_id = str((profile or {}).get("vendor_user_id", "")).strip()
        if not vendor_id:
            raise RuntimeError("Groww did not return a user profile. Check the token and API entitlement.")
        # Namespace market-history cache files by both the signed-in dashboard user and broker account.
        app_user_id = str(st.session_state.get("_app_user_id", "")).strip()
        if not app_user_id:
            raise RuntimeError("Sign in to your dashboard account before connecting Groww.")
        account_scope = hashlib.sha256(f"{app_user_id}:{vendor_id}".encode("utf-8")).hexdigest()[:24]
        old_feed = st.session_state.get("_groww_live_feed")
        if old_feed is not None:
            try:
                old_feed.stop()
            except Exception:
                pass
        st.session_state["_groww_client"] = client
        st.session_state["_groww_profile"] = profile
        st.session_state["_groww_account_scope"] = account_scope
        st.session_state["_groww_connected"] = True
        st.session_state["_groww_connected_message"] = "Groww account connected. This session is isolated from other users."
        st.session_state.pop("_groww_live_feed", None)
        st.session_state.pop("_groww_turbo_cache", None)
    except Exception as exc:
        st.session_state["_groww_connect_error"] = f"Could not connect to Groww: {str(exc)[:300]}"
    finally:
        # Do not leave the pasted token in the password widget's session-state value.
        st.session_state.pop("_groww_token_entry", None)


def _disconnect_groww_callback():
    feed = st.session_state.get("_groww_live_feed")
    if feed is not None:
        try:
            feed.stop()
        except Exception:
            pass
    for key in list(st.session_state.keys()):
        if key.startswith("_groww_") or key in {
            "_sara_snapshot", "_sara_selected", "pending_live_order", "last_live_order_result", "prefill_order", "_prefill_order_applied",
            "_user_watchlist", "_active_option_chain", "_oco_position", "_offline_mode",
        }:
            st.session_state.pop(key, None)


def _payload(response):
    if isinstance(response, dict) and isinstance(response.get("payload"), dict):
        return response["payload"]
    return response if isinstance(response, dict) else {}


@st.cache_data(ttl=6 * 3600, show_spinner="Loading Groww instrument master…")
def load_instrument_master():
    """Public instrument metadata; no user credentials or account data are cached here."""
    response = requests.get(INSTRUMENTS_URL, timeout=60)
    response.raise_for_status()
    frame = pd.read_csv(io.StringIO(response.text), low_memory=False)
    required = {"exchange", "segment", "trading_symbol", "groww_symbol", "name", "instrument_type"}
    missing = required - set(frame.columns)
    if missing:
        raise ValueError(f"Groww instrument master is missing columns: {', '.join(sorted(missing))}")
    for col in ("exchange", "segment", "trading_symbol", "groww_symbol", "name", "instrument_type"):
        frame[col] = frame[col].fillna("").astype(str).str.strip()
    frame = frame[(frame.exchange.isin(["NSE", "BSE"])) & frame.segment.isin(["CASH", "FNO"])]
    frame = frame[frame.trading_symbol.ne("")].copy()
    frame["expiry_date"] = pd.to_datetime(frame.get("expiry_date"), errors="coerce")
    for col in ("lot_size", "strike_price", "tick_size", "freeze_quantity"):
        if col in frame:
            frame[col] = pd.to_numeric(frame[col], errors="coerce")
    return frame.reset_index(drop=True)


from instruments import cash_pool

@st.cache_data(ttl=21600, max_entries=4, show_spinner=False)
def _market_cash_universe(master):
    frame = cash_pool(master)
    if frame.empty:
        return frame
    # Prefer EQ series where the same trading symbol is represented more than once.
    if "series" in frame.columns:
        frame["_series_rank"] = np.where(frame.series.astype(str).str.upper().eq("EQ"), 0, 1)
        frame = frame.sort_values(["_series_rank", "name", "trading_symbol"], kind="stable")
    frame = frame.drop_duplicates(["exchange", "trading_symbol"], keep="first")
    frame["key"] = np.where(frame.exchange.eq("BSE"), "BSE:" + frame.trading_symbol, frame.trading_symbol)
    frame["display_name"] = frame.name.where(frame.name.ne(""), frame.trading_symbol)
    frame["_type"] = frame.instrument_type.astype(str).str.upper()
    frame = frame.sort_values(["trading_symbol", "exchange"], key=lambda s: s.str.casefold(), kind="stable")
    return frame.drop(columns=[c for c in ["_series_rank"] if c in frame.columns]).reset_index(drop=True)


def _fmt_account(profile):
    ucc = str(profile.get("ucc", ""))
    masked = f"••••{ucc[-4:]}" if ucc else "Groww account"
    segments = ", ".join(profile.get("active_segments", []) or []) or "No active segments reported"
    return masked, segments


st.markdown("""<style>
.stApp {background:#ffffff;}
[data-testid="stSidebar"] {background:#f4f2fa;border-right:1px solid #dedbea;}
[data-testid="stHeader"] {background:transparent;}
.block-container {max-width:100%;padding:2.5rem 1.5rem .7rem;}
[data-testid="stVerticalBlock"] {gap:.55rem;}
.sara-brand {font-size:1.3rem;font-weight:850;color:#30216a;letter-spacing:.08em;}
.sara-kicker,.workspace-kicker {font-size:.68rem;color:#7262a8;letter-spacing:.12em;font-weight:700;}
.sara-top {font-weight:800;color:#30216a;font-size:1.15rem;} .sara-top small {font-size:.65rem;color:#7665ac;}
.workspace-hero {padding:8px 0;} .workspace-hero h1 {font-size:24px;margin:0;color:#201b36;} .workspace-hero p {font-size:12px;color:#655f78;margin:0;}
[data-testid="stMetric"],[data-testid="stForm"],[data-testid="stVerticalBlockBorderWrapper"] {background:#ffffffdb;border:1px solid #e3dfee;border-radius:14px;padding:10px;box-shadow:0 4px 16px #38266a09;}
[data-testid="stMetricValue"] {font-size:1.35rem;}
[data-testid="stSidebar"] [role="radiogroup"] label {padding:3px 8px;border-radius:7px;}
[data-testid="stSidebar"] [role="radiogroup"] label:has(input:checked) {background:#e4def8;}
.stButton button,.stFormSubmitButton button {border-radius:9px;min-height:2rem;}
.stButton button[kind="primary"],.stFormSubmitButton button[kind="primary"] {background:linear-gradient(110deg,#6636cf,#2766c7);color:white;border:0;}
iframe[title*="chart_component"] {height:clamp(300px,calc(100dvh - 340px),700px)!important;}
</style>""",unsafe_allow_html=True)

# ───────────────────────── Dashboard email/password login ─────────────────────────
supabase_url, supabase_anon_key, auth_redirect_url = _supabase_auth_config()
st.sidebar.markdown('<div class="sara-brand">◈ SARA TRADE</div><div class="sara-kicker">6.0 · PRO TERMINAL</div>', unsafe_allow_html=True)
st.sidebar.caption("Personal trading workspace")
if not supabase_url or not supabase_anon_key:
    st.title("Configure dashboard login")
    st.error("Email/password login is not configured. Add the Supabase project URL and public anon/publishable key to Streamlit Secrets.")
    st.code(
        '[auth]\nsupabase_url = "https://YOUR_PROJECT.supabase.co"\n'
        'supabase_anon_key = "YOUR_PUBLIC_ANON_OR_PUBLISHABLE_KEY"\n'
        'redirect_url = "https://YOUR_APP.streamlit.app"',
        language="toml",
    )
    st.stop()

if st.session_state.get("_app_user_id"):
    _refresh_app_session_if_needed(supabase_url, supabase_anon_key)

if not st.session_state.get("_app_user_id"):
    if st.session_state.get("_app_auth_error"):
        st.error(st.session_state.pop("_app_auth_error"))
    intro, auth_panel = st.columns([1, 1], gap="large")
    with intro:
        st.markdown('<div class="workspace-hero auth-hero"><div class="workspace-kicker">SARA TRADE / PRIVATE WORKSPACE</div><h1>Trade with clarity.</h1><p>Markets, derivatives, portfolio and execution in one workspace.</p></div>', unsafe_allow_html=True)
        st.markdown("### Your account. Your connection.")
        st.write("Sign in with your dashboard account, then connect your own Groww API credentials.")
    with auth_panel:
        _render_dashboard_login(supabase_url, supabase_anon_key, auth_redirect_url)
    st.stop()

st.sidebar.success(f"Signed in · {st.session_state.get('_app_user_email', 'Dashboard user')}")
if st.sidebar.button("Sign out", use_container_width=True):
    try:
        token = st.session_state.get("_app_access_token")
        if token:
            _supabase_auth_request("logout", supabase_url, supabase_anon_key, {}, token)
    except Exception:
        pass
    _disconnect_groww_callback()
    _clear_app_login()
    st.session_state.clear()
    st.rerun()

if not st.session_state.get("_groww_client"):
    st.sidebar.markdown("**Connect Groww**")
    st.sidebar.write("Your dashboard login is active. Now connect your own Groww Trading API account. These are two separate credentials.")
    st.sidebar.warning(
        "Your Groww API token is processed by this app's server and held only in this browser session's server-side state. "
        "It is not stored in Supabase, a database, a file, GitHub, or shared Streamlit Secrets. The server operator can technically access data handled by the server; only connect if you trust the operator."
    )
    with st.sidebar.form("groww_connect_form", clear_on_submit=True):
        st.text_input("Your personal Groww API access token", type="password", key="_groww_token_entry",
                      help="Generate this from your own Groww account → Settings → Trading APIs → Access Token.")
        st.form_submit_button("Connect my Groww account", type="primary", on_click=_connect_groww_callback)
    if st.session_state.get("_groww_connect_error"):
        st.sidebar.error(st.session_state["_groww_connect_error"])
    st.sidebar.markdown("**Before connecting:** each user needs their own Groww account and active Trading API subscription. Groww's documented access-token flow expires daily at 06:00 IST; reconnect with a fresh token when it expires.")
    st.sidebar.markdown("[Groww Trading API documentation](https://groww.in/trade-api/docs/python-sdk)")
    if not st.sidebar.button("Continue to research without Groww", key="offline_enter") and not st.session_state.get("_offline_mode"):
        st.stop()
    st.session_state["_offline_mode"] = True

profile = st.session_state.get("_groww_profile", {})
account_label, active_segments_label = _fmt_account(profile)
connected = bool(st.session_state.get("_groww_client"))
if connected: st.sidebar.success(f"Groww connected · {account_label}")
else: st.sidebar.info("Offline research · broker not connected")
st.sidebar.caption(f"Enabled segments: {active_segments_label}")
if connected: st.sidebar.button("Disconnect Groww account", on_click=_disconnect_groww_callback, use_container_width=True)

try:
    if connected and ("_groww_master" not in st.session_state or time.monotonic()-st.session_state.get("_groww_master_at",0)>21600):
        st.session_state["_groww_master"] = load_instrument_master()
        st.session_state["_groww_master_at"] = time.monotonic()
    master = st.session_state.get("_groww_master", pd.DataFrame()) if connected else pd.DataFrame()
except Exception as exc:
    master = pd.DataFrame()
    st.sidebar.error(f"Instrument master unavailable: {str(exc)[:180]}")

if not master.empty and st.session_state.get("_groww_index_at") != st.session_state.get("_groww_master_at"):
    cash_for_index = master[master.segment.eq("CASH")].copy()
    idx_rows = cash_for_index[cash_for_index.instrument_type.str.upper().str.contains("INDEX|IDX", regex=True, na=False)]
    dynamic_indices = set(idx_rows.apply(lambda r: ("BSE:" if r.exchange == "BSE" else "") + r.trading_symbol, axis=1))
    st.session_state["_groww_index_keys"] = set(ALL_INDEX_KEYS) | dynamic_indices
    st.session_state["_groww_symbol_overrides"] = {
        ("BSE:" if row.exchange == "BSE" else "") + row.trading_symbol: row.groww_symbol
        for row in master.itertuples() if row.groww_symbol
    }

    st.session_state["_groww_index_at"] = st.session_state.get("_groww_master_at")

from sara_features import render as render_sara3
mode = "Pro"
lang = st.sidebar.selectbox("Language / மொழி", ["English", "தமிழ்"], key="_s3_lang")
translations = {"Home":"முகப்பு", "Explore":"சந்தை", "Stock details":"பங்கு விவரம்", "Portfolio":"முதலீடுகள்", "Watchlists":"கண்காணிப்பு", "Academy":"கற்றல்", "Paper trading":"பயிற்சி வர்த்தகம்", "Orders":"ஆணைகள்", "Place order":"வர்த்தகம்", "Instrument":"பங்கு", "Journal":"குறிப்பேடு", "Assistant":"உதவி", "Strategy Studio":"உத்தி சோதனை"}
def tr(x):
    return translations.get(x,x) if lang == "தமிழ்" else x
base_pages = ["Home", "Explore", "Stock details", "Watchlists", "Academy", "Assistant"]
advanced = ["Historical data", "Backtest Lab", "Time Machine", "Calculators", "Open interest", "Market charts", "F&O charts", "Option chain", "Payoff", "Multi-chart", "Commodities", "Strategy Studio"]
groups = {"Stocks":["Home","Explore","Stock details","Watchlists","Market charts","Multi-chart"],"F&O":["F&O charts","Option chain","Open interest","Payoff"],"Commodities":["Commodities"],"Mutual Funds":["Mutual fund research"],"Strategies":["Strategy Studio","Auto paper strategy","Historical data","Backtest Lab"],"Practice":["Paper trading","Practice a day","Time Machine","Journal","Weekly review"],"Academy":["Academy","Assistant","Calculators"],"Live trading":["Place order","Portfolio","Orders","Market charts","F&O charts","Option chain"]}
st.markdown("### ◈ SARA TRADE · Ultimate")
work = st.radio("Workspace",list(groups),horizontal=True,key="_sara_workspace60",label_visibility="collapsed")
if work != "Live trading":
    for k in ("pending_live_order", "prefill_order", "_prefill_order_applied", "_live_ack"):
        st.session_state.pop(k,None)
pages=groups[work]
if not connected:
    pages = [p for p in pages if p in ("Historical data", "Backtest Lab", "Time Machine", "Practice a day", "Journal", "Weekly review", "Calculators", "Academy", "Assistant", "Mutual fund research", "Auto paper strategy")]
    if not pages:
        pages = ["Historical data", "Backtest Lab", "Practice a day", "Academy"]
next_page = st.session_state.pop("_terminal_next_page", None)
if next_page in pages: st.session_state["_terminal_page"] = next_page
if st.session_state.get("_terminal_page") not in pages: st.session_state["_terminal_page"] = pages[0]
st.markdown(f'<div class="sara-top">◈ <b>SARA TRADE</b><small> / {work.upper()}</small></div>', unsafe_allow_html=True)
if work == "Live trading":
    st.warning("LIVE ACCOUNT · Orders may use real money. Research and practice never submit orders.")
    if not st.checkbox("Enable live account workspace", key="_live_ack"):
        st.session_state.pop("pending_live_order", None)
        st.info("Enable the live workspace explicitly to access broker orders and holdings.")
        st.stop()
else:
    st.caption("PRACTICE · Virtual money only" if work == "Practice" else "ANALYSIS & LEARNING · No live orders")
st.sidebar.checkbox("Use Plotly fallback chart",key="_chart60_native")
page = st.radio("Navigation", pages, key="_terminal_page", format_func=tr, horizontal=True, label_visibility="collapsed")
def sara_go(target, symbol=None):
    if target not in pages:
        st.info("Switch workspace using the top navigation to access this page.")
        return
    if symbol:
        ex, sym = split_key(symbol)
        st.session_state["prefill_order"] = {"segment":"CASH", "exchange":ex, "trading_symbol":sym}
        st.session_state.pop("_prefill_order_applied", None)
    st.session_state["_terminal_next_page"] = target
    st.rerun()
def sara_history(symbol, interval):
    return load_data(symbol, interval, 365 if interval == "1d" else 14, is_index_key(symbol), st.session_state["_groww_account_scope"], "CASH")


def workspace_header(kicker, title, subtitle):
    st.markdown(f'<div class="workspace-hero"><div class="workspace-kicker">{kicker}</div><h1>{title}</h1><p>{subtitle}</p></div>', unsafe_allow_html=True)

def render_market_charts_page():
    workspace_header('01 / MARKET WORKSPACE', 'Market overview', 'Explore instruments, monitor prices and analyse candles.')
    if master.empty:
        st.error("The Groww instrument master could not be loaded.")
        return
    uni = _market_cash_universe(master)
    if uni.empty:
        st.error("No CASH instruments were found in Groww's instrument master.")
        return
    exch_pick = st.sidebar.radio("Exchange", ["Both", "NSE", "BSE"], horizontal=True, key="chart_exchange")
    type_pick = st.sidebar.radio("Instrument type", ["All", "Stocks", "Indices", "ETFs"], horizontal=False, key="chart_type")
    pool = uni if exch_pick == "Both" else uni[uni.exchange.eq(exch_pick)]
    if type_pick != "All":
        pool = pool[pool.asset_category.eq(type_pick)]
    pool = pool.sort_values(["trading_symbol", "exchange"], key=lambda s: s.str.casefold(), kind="stable")
    labels = {}
    for row in pool.itertuples():
        exch = row.exchange
        suffix = f" · {exch}" if exch == "BSE" else " · NSE"
        labels[row.key] = f"{row.trading_symbol}{suffix} — {row.display_name}"
    options = list(labels)
    if not options:
        st.warning("No instruments match this filter.")
        return
    default_key = "NIFTY" if "NIFTY" in options else options[0]
    selected = st.session_state.pop("_sara_selected", None)
    if selected in options:
        st.session_state["symbol_sel"] = selected
    symbol = st.selectbox("Symbol (type to search)", options, index=options.index(default_key), format_func=lambda k: labels[k], key="symbol_sel")
    meta = pool[pool.key.eq(symbol)]
    disp_name = meta.display_name.iloc[0] if len(meta) else symbol
    is_index = is_index_key(symbol)

    # Overview quotes are fetched only on demand, never on the one-second chart refresh.
    if st.button("Refresh market snapshot", key="sara_refresh_snapshot") or "_sara_snapshot" not in st.session_state:
        keys = ["NIFTY", "BSE:SENSEX", "BANKNIFTY", "INDIAVIX"]
        snapshot = {}
        for k in keys:
            try:
                snapshot[k] = quote_with_client(groww_client(), k)
            except Exception:
                snapshot[k] = {}
        st.session_state["_sara_snapshot"] = snapshot
    for col, (k, label) in zip(st.columns(4), [("NIFTY","NIFTY 50"),("BSE:SENSEX","SENSEX"),("BANKNIFTY","BANK NIFTY"),("INDIAVIX","INDIA VIX")]):
        q = st.session_state["_sara_snapshot"].get(k, {})
        value = q.get("last_price")
        change = q.get("day_change_perc")
        col.metric(label, f"{float(value):,.2f}" if value is not None else "Unavailable", f"{float(change):+.2f}%" if change is not None else None)
    
    left, center, right = st.columns([1.05, 4.5, 1.15], gap="small")
    with left:
        with st.container(height=320, border=True):
            st.markdown("**☆ Watchlist**")
            items = st.session_state.get("_user_watchlist", [])
            watch_keys = [("BSE:" if i["exchange"] == "BSE" else "") + i["trading_symbol"] for i in items] or ["NIFTY", "BANKNIFTY", "RELIANCE", "TCS", "INFY", "HDFCBANK", "SBIN"]
            for k in watch_keys[:15]:
                if k in options and st.button(k, key="sara_watch_"+k, use_container_width=True):
                    st.session_state["_sara_selected"] = k
                    st.rerun()
            if st.button("Manage watchlist", key="sara_manage_watch"):
                st.session_state["_terminal_next_page"] = "Watchlists"
                st.rerun()
    with right:
        with st.container(border=True):
            st.markdown("**⚡ Trade ticket**")
            st.write(disp_name)
            if is_index:
                st.info("Index is chart-only. Select a tradable stock or F&O contract to place orders.")
            else:
                st.caption("Open the existing order ticket to choose Buy/Sell, quantity and review margin.")
                if work == "Live trading" and st.button("Review order", type="primary", use_container_width=True):
                    ex, sym = split_key(symbol)
                    st.session_state["prefill_order"] = {"segment":"CASH", "exchange":ex, "trading_symbol":sym}
                    st.session_state["_terminal_next_page"] = "Place order"
                    st.rerun()
            if st.button("F&O workspace", use_container_width=True):
                st.session_state["_terminal_next_page"] = "F&O charts"
                st.rerun()
    with center:
        
        rng = st.radio("Chart range", list(RANGES), index=list(RANGES).index("1D"), horizontal=True, label_visibility="collapsed", key="rng")
        previous_range = st.session_state.get("_groww_previous_range")
        if previous_range != rng:
            st.session_state["candle_timeframe"] = RANGES[rng][2]
            st.session_state["_groww_previous_range"] = rng
        
        interval = st.radio("Candle interval", INTERVALS, index=INTERVALS.index("5m"), horizontal=True, label_visibility="collapsed", key="candle_timeframe")
        show_volume = st.checkbox("Show volume", value=False, help="Volume is hidden by default; turn this on to display volume bars.")
        rdays, ldays, _default_iv = RANGES[rng]
        load_days = None if rdays is None else max(ldays, rdays)
        _market_chart_refresh(symbol, interval, rng, rdays, load_days, is_index, disp_name, show_volume)
        with st.expander("Market quote and depth"):
            if st.button("Load full Groww quote and market depth", key="load_depth"):
                try:
                    exch, sym = split_key(symbol)
                    g = groww_client()
                    q = g.get_quote(exchange=exch_const(g, symbol), segment=g.SEGMENT_CASH, trading_symbol=sym)
                    st.json(_payload(q))
                except Exception as exc:
                    st.error(f"Could not load quote/depth: {str(exc)[:300]}")


def render_market_view(symbol, interval, rng, rdays, load_days, is_index, disp_name, show_volume, segment="CASH"):
    """Load account-scoped CASH/FNO candles and this user's segment-specific live quote."""
    exch, sym = split_key(symbol)
    try:
        cache = st.session_state.setdefault("_groww_chart_cache60", ReadCache(limit=12))
        df = cache.get((symbol,interval,load_days,segment), lambda: load_data(symbol, interval, load_days, is_index, st.session_state["_groww_account_scope"], segment), ttl=30)
        if df.empty:
            raise ValueError("Groww returned no historical candles for this symbol/timeframe.")
    except Exception as exc:
        st.error(f"Could not load historical candles for {exch}:{sym} — {str(exc)[:300]}")
        return
    last_ts = df.index[-1]
    if rng == "1D":
        view = df[df.index.normalize() == last_ts.normalize()]
    elif rdays:
        view = df[df.index >= last_ts - pd.Timedelta(days=rdays)]
    else:
        view = df
    if view.empty:
        st.warning("No candles are available in this date range. Try a different interval or range.")
        return
    if len(view) > 6000:
        view = view.tail(6000)
        st.caption("Showing the latest 6,000 candles; choose a larger interval for longer history.")
    dates = df.index.normalize()
    latest_date = dates[-1]
    latest_day = df[dates == latest_date]
    prior_days = df[dates < latest_date]
    prev_close = float(prior_days.close.iloc[-1]) if len(prior_days) else float(latest_day.open.iloc[0])
    hist_last = float(df.close.iloc[-1])
    valid_open = view.open.dropna()
    range_open = float(valid_open.iloc[0]) if len(valid_open) else hist_last
    try:
        quote = live_feed().get(symbol, segment)
    except Exception as exc:
        quote = {"pending": True, "info": str(exc)[:200]}
    quote_prev = quote.get("prev_close") if isinstance(quote, dict) else None
    if quote_prev:
        prev_close = float(quote_prev)
    from chart51 import render
    if quote.get("ok"):
        st.metric(f"{disp_name} · latest quote", f"₹{float(quote['price']):,.2f}")
        st.caption(f"Source: {quote.get('source','Groww')} · trade timestamp: {quote.get('last_trade_time') or 'not supplied'}")
    else:
        st.caption("Live quote unavailable; showing historical candles only.")
    from freshness import age_seconds
    age = age_seconds(quote.get("last_trade_time"))
    st.caption(f"Quote age: {age:.2f}s" if age is not None else "Quote age: unknown")
    # Display only: historical data remains unchanged for backtests and execution.
    view = preview(view, quote, interval) if rng == "1D" else view
    if st.session_state.get("_chart60_native",False):
        render(view, key=f"market52_{segment}_{symbol}_{interval}_{rng}", volume=show_volume)
    else:
        from terminal60 import render_chart
        render_chart(view, quote, f"{segment}_{symbol}_{interval}_{rng}", disp_name, interval, show_volume)

    st.caption(f"{len(view):,} historical candles · {view.index[-1]} IST. Fresh intraday quote may update the provisional last candle; volume is historical only.")


# A fragment refresh keeps the page selectors steady while refreshing the server-side quote.
# Its stable custom-component key keeps the candlestick chart mounted between refreshes.
if hasattr(st, "fragment"):
    @st.fragment(run_every=2.0)
    def _market_chart_refresh(symbol, interval, rng, rdays, load_days, is_index, disp_name, show_volume, segment="CASH"):
        render_market_view(symbol, interval, rng, rdays, load_days, is_index, disp_name, show_volume, segment)
else:
    def _market_chart_refresh(symbol, interval, rng, rdays, load_days, is_index, disp_name, show_volume, segment="CASH"):
        render_market_view(symbol, interval, rng, rdays, load_days, is_index, disp_name, show_volume, segment)


def _records(response, preferred_key):
    data = _payload(response)
    if isinstance(data, dict):
        val = data.get(preferred_key)
        if isinstance(val, list):
            return val
    if isinstance(response, list):
        return response
    return []


def render_fno_charts_page():
    workspace_header('02 / DERIVATIVES', 'Futures & options', 'Select a contract and explore its price action.')
    if "FNO" not in (profile.get("active_segments") or []):
        st.warning("F&O is not enabled on this Groww account.")
        return
    if master.empty:
        st.error("Groww instrument master is unavailable.")
        return
    fno = master[(master.segment == "FNO") & master.expiry_date.notna()].copy()
    allowed_exchanges = [x for x, enabled in (("NSE", profile.get("nse_enabled", False)), ("BSE", profile.get("bse_enabled", False))) if enabled]
    fno = fno[fno.exchange.isin(allowed_exchanges)]
    if fno.empty:
        st.warning("No F&O contracts were returned for the exchanges enabled on this account.")
        return
    filters = st.columns(3)
    exchange = filters[0].selectbox("Exchange", sorted(fno.exchange.unique()), key="fno_chart_exchange")
    fno = fno[fno.exchange.eq(exchange)]
    underlyings = sorted(fno.underlying_symbol.fillna("").astype(str).replace("", np.nan).dropna().unique())
    if not underlyings:
        st.warning("No F&O underlyings are available in the instrument master.")
        return
    underlying = filters[1].selectbox("Underlying", underlyings, key="fno_chart_underlying")
    fno = fno[fno.underlying_symbol.eq(underlying) & (fno.expiry_date.dt.date >= pd.Timestamp.now(tz=MARKET_TZ).date())]
    expiries = sorted(fno.expiry_date.dt.date.astype(str).unique().tolist())
    if not expiries:
        st.info("No upcoming contract expiry was returned for this underlying.")
        return
    expiry = filters[2].selectbox("Expiry", expiries, key="fno_chart_expiry")
    fno = fno[fno.expiry_date.dt.date.astype(str).eq(expiry)]
    type_choice = st.radio("Contract type", ["All", "Futures", "Calls (CE)", "Puts (PE)"], horizontal=True, key="fno_chart_type")
    if type_choice == "Futures":
        fno = fno[fno.instrument_type.str.upper().eq("FUT")]
    elif type_choice == "Calls (CE)":
        fno = fno[fno.instrument_type.str.upper().eq("CE")]
    elif type_choice == "Puts (PE)":
        fno = fno[fno.instrument_type.str.upper().eq("PE")]
    if fno.empty:
        st.info("No contracts match this type/expiry.")
        return
    fno = fno.sort_values(["instrument_type", "strike_price", "trading_symbol"], na_position="first")
    label_map = {r.trading_symbol: _instrument_label(r) for r in fno.itertuples()}
    contracts = list(label_map)
    contract = st.selectbox("Contract", contracts, format_func=lambda x: label_map[x], key="fno_chart_contract")
    row = fno[fno.trading_symbol.eq(contract)].iloc[0]
    symbol_key = ("BSE:" if exchange == "BSE" else "") + contract
    
    rng = st.radio("F&O chart range", list(RANGES), index=0, horizontal=True, label_visibility="collapsed", key="fno_rng")
    previous_range = st.session_state.get("_fno_previous_range")
    if previous_range != rng:
        st.session_state["fno_candle_timeframe"] = RANGES[rng][2]
        st.session_state["_fno_previous_range"] = rng
    
    interval = st.radio("F&O candle interval", INTERVALS, index=INTERVALS.index("5m"), horizontal=True, label_visibility="collapsed", key="fno_candle_timeframe")
    show_volume = st.checkbox("Show volume", value=False, key="fno_show_volume")
    rdays, ldays, _default_iv = RANGES[rng]
    load_days = None if rdays is None else max(ldays, rdays)
    _market_chart_refresh(symbol_key, interval, rng, rdays, load_days, False,
                          f"{row.get('name') or underlying} · {contract}", show_volume, "FNO")
    if work == "Live trading" and st.button("Open this contract in Place order", key="fno_chart_to_order"):
        st.session_state["prefill_order"] = {"segment": "FNO", "exchange": exchange, "trading_symbol": contract}
        st.session_state["_terminal_next_page"] = "Place order"
        st.rerun()


def render_option_chain_page():
    workspace_header('03 / DERIVATIVES', 'Option chain', 'Compare calls, puts, open interest and Greeks.')
    g = groww_client()
    if "FNO" not in (profile.get("active_segments") or []):
        st.warning("F&O is not listed as an enabled segment on this Groww account.")
        return
    fno = master[master.segment.eq("FNO")].copy() if not master.empty else pd.DataFrame()
    if fno.empty:
        st.error("F&O contracts are not available in the instrument master.")
        return
    allowed_exchanges = [x for x, enabled in (("NSE", profile.get("nse_enabled", False)), ("BSE", profile.get("bse_enabled", False))) if enabled]
    if not allowed_exchanges:
        st.warning("No enabled exchange permission was returned for this Groww account.")
        return
    filters = st.columns(3)
    exchange = filters[0].selectbox("Exchange", allowed_exchanges, key="chain_exchange")
    underlyings = sorted(fno[fno.exchange.eq(exchange)].underlying_symbol.replace("", np.nan).dropna().unique().tolist())
    if not underlyings:
        st.warning(f"No F&O underlyings found for {exchange}.")
        return
    underlying = filters[1].selectbox("Underlying", underlyings, index=underlyings.index("NIFTY") if "NIFTY" in underlyings else 0, key="chain_underlying")
    today = pd.Timestamp.now(tz=MARKET_TZ).date()
    try:
        exconst = g.EXCHANGE_NSE if exchange == "NSE" else g.EXCHANGE_BSE
        exp_resp = g.get_expiries(exchange=exconst, underlying_symbol=underlying, year=today.year)
        expiries = _payload(exp_resp).get("expiries", []) if isinstance(_payload(exp_resp), dict) else []
        if not expiries:
            exp_resp = g.get_expiries(exchange=exconst, underlying_symbol=underlying, year=today.year + 1)
            expiries = _payload(exp_resp).get("expiries", []) if isinstance(_payload(exp_resp), dict) else []
        expiries = sorted([x for x in expiries if str(x) >= today.isoformat()])
    except Exception as exc:
        st.error(f"Could not retrieve expiries from Groww: {str(exc)[:250]}")
        return
    if not expiries:
        st.info("No upcoming expiry was returned by Groww for this underlying.")
        return
    expiry = filters[2].selectbox("Expiry date", expiries, key="chain_expiry")
    if st.button("Load option chain", type="primary", key="load_chain"):
        try:
            chain_response = g.get_option_chain(exchange=exconst, underlying=underlying, expiry_date=expiry)
            chain_payload = _payload(chain_response)
            if not isinstance(chain_payload, dict) or not isinstance(chain_payload.get("strikes"), dict):
                raise ValueError(f"Unexpected option-chain response: {chain_response}")
            st.session_state["_active_option_chain"] = {"exchange": exchange, "underlying": underlying, "expiry": expiry, "data": chain_payload}
        except Exception as exc:
            st.error(f"Groww option chain request failed: {str(exc)[:300]}")
    chain_state = st.session_state.get("_active_option_chain")
    if not chain_state or chain_state.get("exchange") != exchange or chain_state.get("underlying") != underlying or chain_state.get("expiry") != expiry:
        st.caption("Select an underlying and expiry, then load the option chain.")
        return
    chain = chain_state["data"]
    st.metric("Underlying LTP", f"₹{float(chain.get('underlying_ltp', 0)):,.2f}")
    rows = []
    for strike, sides in sorted(chain["strikes"].items(), key=lambda item: float(item[0])):
        ce = sides.get("CE") or {}
        pe = sides.get("PE") or {}
        ceg, peg = ce.get("greeks") or {}, pe.get("greeks") or {}
        rows.append({
            "CE LTP": ce.get("ltp"), "CE OI": ce.get("open_interest"), "CE Vol": ce.get("volume"),
            "CE IV": ceg.get("iv"), "CE Delta": ceg.get("delta"), "Strike": float(strike),
            "PE Delta": peg.get("delta"), "PE IV": peg.get("iv"), "PE Vol": pe.get("volume"),
            "PE OI": pe.get("open_interest"), "PE LTP": pe.get("ltp"),
            "CE Symbol": ce.get("trading_symbol", ""), "PE Symbol": pe.get("trading_symbol", ""),
        })
    chain_df = pd.DataFrame(rows)
    view_cols = ["CE LTP", "CE OI", "CE Vol", "CE IV", "CE Delta", "Strike", "PE Delta", "PE IV", "PE Vol", "PE OI", "PE LTP"]
    for col, (label, value) in zip(st.columns(3), [("Underlying", underlying), ("Expiry", str(expiry)), ("Strikes returned", len(chain_df))]):
        col.metric(label, value)
    st.markdown("**Calls (CE) · Strike ladder · Puts (PE)**")
    if not chain_df.empty:
        oi = chain_df.set_index("Strike")[["CE OI", "PE OI"]].apply(pd.to_numeric, errors="coerce")
        if oi.notna().any().any():
            st.bar_chart(oi, height=280 if page == "Open interest" else 170, color=["#6554c0", "#e28a65"])
            ce, pe = oi["CE OI"].sum(min_count=1), oi["PE OI"].sum(min_count=1)
            a,b,c = st.columns(3)
            a.metric("Call OI", f"{ce:,.0f}" if pd.notna(ce) else "—")
            b.metric("Put OI", f"{pe:,.0f}" if pd.notna(pe) else "—")
            c.metric("Put / call ratio", f"{pe/ce:.2f}" if pd.notna(ce) and ce>0 and pd.notna(pe) else "—")
        st.dataframe(chain_df[view_cols].style.set_properties(subset=["Strike"], **{"background-color": "#30215a", "color": "#ffffff"}), use_container_width=True, hide_index=True, height=245)
    st.caption("Greeks and option-chain fields are supplied by Groww; values can be delayed or unavailable for illiquid contracts.")
    st.subheader("Send a contract to the order ticket")
    available = []
    for row in rows:
        for side in ("CE", "PE"):
            sym = row.get(f"{side} Symbol")
            if sym:
                available.append((f"{row['Strike']:g} {side} · {sym}", sym, int(row["Strike"]), side))
    if available:
        selected = st.selectbox("Option contract", [a[0] for a in available], key="chain_contract_select")
        if work == "Live trading" and st.button("Open this contract in Place order", key="chain_to_order"):
            chosen = next(a for a in available if a[0] == selected)
            st.session_state["prefill_order"] = {"segment": "FNO", "exchange": exchange, "trading_symbol": chosen[1]}
            st.session_state["_terminal_next_page"] = "Place order"
            st.rerun()


def _instrument_label(row):
    parts = [str(row.trading_symbol)]
    if pd.notna(getattr(row, "underlying_symbol", None)) and getattr(row, "underlying_symbol", ""):
        parts.append(str(row.underlying_symbol))
    if pd.notna(getattr(row, "expiry_date", pd.NaT)):
        parts.append(pd.Timestamp(row.expiry_date).strftime("%d-%b-%Y"))
    if pd.notna(getattr(row, "strike_price", np.nan)):
        parts.append(f"Strike {float(row.strike_price):g}")
    if str(getattr(row, "instrument_type", "")) in {"CE", "PE", "FUT"}:
        parts.append(str(row.instrument_type))
    return " · ".join(parts)


def _order_constants(g):
    return {
        "Market": getattr(g, "ORDER_TYPE_MARKET", "MARKET"),
        "Limit": getattr(g, "ORDER_TYPE_LIMIT", "LIMIT"),
        "Stop Loss Limit": getattr(g, "ORDER_TYPE_STOP_LOSS", "SL"),
        "Stop Loss Market": getattr(g, "ORDER_TYPE_STOP_LOSS_MARKET", "SL-M"),
    }


def render_place_order_page():
    if work != "Live trading" or not st.session_state.get("_live_ack"):
        st.stop()
    workspace_header('04 / EXECUTION', 'Trade ticket', 'Build an order, review margin and explicitly confirm execution.')
    g = groww_client()
    available_segments = profile.get("active_segments") or []
    if master.empty:
        st.error("Cannot load the instrument master. Trading is disabled until symbols can be validated.")
        return
    prefill = st.session_state.get("prefill_order") or {}
    if prefill and not st.session_state.get("_prefill_order_applied"):
        st.session_state["trade_segment"] = prefill.get("segment", "FNO")
        st.session_state["trade_exchange"] = prefill.get("exchange", "NSE")
        st.session_state["trade_search"] = prefill.get("trading_symbol", "")
        st.session_state["trade_symbol"] = prefill.get("trading_symbol", "")
        st.session_state["_prefill_order_applied"] = True
    seg_options = [s for s in ["CASH", "FNO"] if s in available_segments]
    if not seg_options:
        st.warning("No supported trading segment (CASH/FNO) is enabled for this account.")
        return
    default_seg = prefill.get("segment", "CASH") if prefill.get("segment") in seg_options else seg_options[0]
    if "trade_segment" not in st.session_state:
        st.session_state["trade_segment"] = default_seg
    filters = st.columns(2)
    segment = filters[0].radio("Segment", seg_options, horizontal=True, key="trade_segment")
    inst = cash_pool(master, tradable=True) if segment == "CASH" else master[master.segment.eq(segment)].copy()
    exchange_allowed = {
        "NSE": bool(profile.get("nse_enabled", False)),
        "BSE": bool(profile.get("bse_enabled", False)),
    }
    exchange_options = [x for x in ["NSE", "BSE"] if x in set(inst.exchange) and exchange_allowed[x]]
    if not exchange_options:
        st.warning("This Groww account has no enabled exchange permission for the selected segment.")
        return
    default_ex = prefill.get("exchange") if prefill.get("exchange") in exchange_options else exchange_options[0]
    exchange = filters[1].selectbox("Exchange", exchange_options, index=exchange_options.index(default_ex), key="trade_exchange")
    inst = inst[inst.exchange.eq(exchange)].copy()
    if segment == "FNO" and "expiry_date" in inst:
        inst = inst[inst.expiry_date.isna() | (inst.expiry_date.dt.date >= pd.Timestamp.now(tz=MARKET_TZ).date())]
    query = st.text_input("Search instrument", value=str(prefill.get("trading_symbol", "")), key="trade_search").strip().casefold()
    if query:
        mask = inst.trading_symbol.str.casefold().str.contains(query, na=False) | inst.name.str.casefold().str.contains(query, na=False) | inst.underlying_symbol.str.casefold().str.contains(query, na=False)
        inst = inst[mask]
    inst = inst.sort_values("trading_symbol", key=lambda col: col.str.casefold(), kind="stable")
    if inst.empty:
        st.warning("No instruments match this search.")
        return
    # Keep the selectbox manageable and default to the option-chain contract when supplied.
    if len(inst) > 2500:
        inst = inst.head(2500)
        st.caption("Showing the first 2,500 matching contracts. Refine the search to narrow the list.")
    instrument_labels = {r.trading_symbol: _instrument_label(r) for r in inst.itertuples()}
    instrument_symbols = list(instrument_labels)
    default_symbol = prefill.get("trading_symbol") if prefill.get("trading_symbol") in instrument_symbols else instrument_symbols[0]
    trading_symbol = st.selectbox("Trading symbol", instrument_symbols, index=instrument_symbols.index(default_symbol), format_func=instrument_labels.get, key="trade_symbol")
    if prefill:
        st.session_state.pop("prefill_order", None)
        st.session_state.pop("_prefill_order_applied", None)
    chosen = inst[inst.trading_symbol.eq(trading_symbol)].iloc[0]
    lot_size = int(chosen.lot_size) if pd.notna(chosen.get("lot_size")) and int(chosen.lot_size) > 0 else 1
    buy_allowed = str(chosen.get("buy_allowed", "1")).strip().lower() not in {"0", "false", "no"}
    sell_allowed = str(chosen.get("sell_allowed", "1")).strip().lower() not in {"0", "false", "no"}
    st.caption(f"Instrument: {chosen.get('name') or trading_symbol} · Lot size: {lot_size} · Tick size: {chosen.get('tick_size', '—')}")
    chart_col, ticket_col = st.columns([7, 3])
    with chart_col:
        chart_symbol = ("BSE:" if exchange == "BSE" else "") + trading_symbol
        chart_iv = st.radio("Chart timeframe", INTERVALS, index=INTERVALS.index("5m"), horizontal=True, key="order_chart_iv")
        chart_vol = st.checkbox("Volume", key="order_chart_vol")
        _market_chart_refresh(chart_symbol, chart_iv, "1D" if chart_iv not in ("1d", "1w") else "1M", 30, 7 if chart_iv not in ("1d", "1w") else 60, False, trading_symbol, chart_vol, segment)
    with chart_col:
        with st.expander("Option chain · select contract", expanded=False):
            if st.checkbox("Show option chain here", key="terminal60_chain"): render_option_chain_page()
    with ticket_col:
        st.caption("Order ticket · selected chart instrument")
        with st.form("order_preview_form"):
            st.markdown("### 01 · Order parameters")
            ticket_left, ticket_right = st.columns(2)
            side = ticket_left.radio("Action", ["BUY", "SELL"], horizontal=True)
            quantity = ticket_right.number_input("Quantity", min_value=lot_size, value=lot_size, step=lot_size, help="F&O quantity must be in valid lot-size multiples.")
            products = ["CNC", "MIS"] if segment == "CASH" else ["NRML", "MIS"]
            product = ticket_left.selectbox("Product", products, index=0)
            type_map = _order_constants(g)
            order_type_label = ticket_right.selectbox("Order type", list(type_map.keys()), index=0)
            limit_price = ticket_left.number_input("Limit price (₹)", min_value=0.0, value=0.0, step=0.05, format="%.2f")
            trigger_price = ticket_right.number_input("Trigger price (₹)", min_value=0.0, value=0.0, step=0.05, format="%.2f")
            preview = st.form_submit_button("Calculate margin and review", type="primary")
        if preview:
            allowed = buy_allowed if side == "BUY" else sell_allowed
            if not allowed:
                st.error(f"Groww instrument master says {side} is not allowed for this contract.")
            elif int(quantity) % lot_size != 0:
                st.error(f"Quantity must be a multiple of lot size {lot_size}.")
            elif order_type_label in {"Limit", "Stop Loss Limit"} and limit_price <= 0:
                st.error("Enter a valid limit price.")
            elif order_type_label.startswith("Stop Loss") and trigger_price <= 0:
                st.error("Enter a valid trigger price.")
            else:
                order_type = type_map[order_type_label]
                order_details = {
                    "trading_symbol": trading_symbol,
                    "transaction_type": getattr(g, "TRANSACTION_TYPE_BUY" if side == "BUY" else "TRANSACTION_TYPE_SELL", side),
                    "quantity": int(quantity),
                    "order_type": order_type,
                    "product": product,
                    "exchange": getattr(g, "EXCHANGE_NSE" if exchange == "NSE" else "EXCHANGE_BSE", exchange),
                }
                if order_type_label in {"Limit", "Stop Loss Limit"}:
                    order_details["price"] = float(limit_price)
                if order_type_label.startswith("Stop Loss"):
                    order_details["trigger_price"] = float(trigger_price)
                try:
                    margin = g.get_order_margin_details(segment=getattr(g, "SEGMENT_CASH" if segment == "CASH" else "SEGMENT_FNO", segment), orders=[order_details])
                    st.session_state["pending_live_order"] = {
                        "api_args": {
                            "trading_symbol": trading_symbol,
                            "quantity": int(quantity),
                            "validity": getattr(g, "VALIDITY_DAY", "DAY"),
                            "exchange": getattr(g, "EXCHANGE_NSE" if exchange == "NSE" else "EXCHANGE_BSE", exchange),
                            "segment": getattr(g, "SEGMENT_CASH" if segment == "CASH" else "SEGMENT_FNO", segment),
                            "product": getattr(g, f"PRODUCT_{product}", product),
                            "order_type": order_type,
                            "transaction_type": getattr(g, "TRANSACTION_TYPE_BUY" if side == "BUY" else "TRANSACTION_TYPE_SELL", side),
                            **({"price": float(limit_price)} if order_type_label in {"Limit", "Stop Loss Limit"} else {}),
                            **({"trigger_price": float(trigger_price)} if order_type_label.startswith("Stop Loss") else {}),
                            "order_reference_id": "UI-" + uuid.uuid4().hex[:12],
                        },
                        "summary": {"exchange": exchange, "segment": segment, "side": side, "symbol": trading_symbol, "quantity": int(quantity), "product": product, "order_type": order_type_label},
                        "margin": margin,
                    }
                except Exception as exc:
                    st.error(f"Groww margin preview failed. No order has been placed: {str(exc)[:300]}")
    pending = st.session_state.get("pending_live_order")
    if pending and (pending["summary"]["symbol"], pending["summary"]["exchange"], pending["summary"]["segment"]) != (trading_symbol, exchange, segment):
        st.session_state.pop("pending_live_order", None)
        pending = None
    if pending:
        st.divider()
        st.subheader("Order confirmation")
        st.warning("This is a REAL order. Confirm the symbol, side, quantity, product and price before submission. Market orders can execute at a different price from the last quote.")
        summary = pending["summary"]
        for col, (label, key) in zip(st.columns(4), [("Instrument", "symbol"), ("Side", "side"), ("Quantity", "quantity"), ("Product", "product")]):
            col.metric(label, str(summary.get(key, "—")))
        with st.expander("Full order parameters and margin estimate", expanded=True):
            st.write(pending["api_args"])
            st.json(_payload(pending["margin"]))
        with st.form("live_order_confirmation"):
            confirm = st.checkbox("I understand this will submit a real order to my Groww account.")
            phrase = st.text_input('Type PLACE to enable submission')
            submit_order = st.form_submit_button("Place REAL order", type="primary")
        if submit_order:
            if not confirm or phrase.strip().upper() != "PLACE":
                st.error("Order not sent. Tick the confirmation box and type PLACE.")
            else:
                try:
                    result = g.place_order(**pending["api_args"])
                    st.session_state["last_live_order_result"] = result
                    st.session_state.pop("pending_live_order", None)
                    st.success("Order request submitted to Groww. Verify its status in Orders.")
                    st.json(result)
                except Exception as exc:
                    st.error(f"Groww rejected or did not confirm the order: {str(exc)[:350]}. Check Orders in Groww before retrying; do not blindly resubmit.")
    if st.session_state.get("last_live_order_result"):
        with st.expander("Last order response"):
            st.json(st.session_state["last_live_order_result"])

    with st.expander("Advanced: create a GTT trigger"):
        st.caption("GTT is submitted to Groww and can trigger a real order later. This is not a local alert.")
        with st.form("create_gtt_form"):
            gtt_side = st.selectbox("GTT transaction", ["BUY", "SELL"])
            gtt_trigger = st.number_input("Trigger price (₹)", min_value=0.01, value=100.0, step=0.05)
            gtt_order_type = st.selectbox("Post-trigger order", ["LIMIT", "SL"])
            gtt_price = st.number_input("Post-trigger limit price (₹)", min_value=0.01, value=100.0, step=0.05)
            gtt_direction = st.selectbox("Trigger direction", ["UP", "DOWN"])
            gtt_confirm = st.checkbox("I understand this will create a live GTT order.")
            gtt_phrase = st.text_input("Type CREATE GTT to confirm")
            create_gtt = st.form_submit_button("Create GTT", type="primary")
        if create_gtt:
            if not gtt_confirm or gtt_phrase.strip().upper() != "CREATE GTT":
                st.error("GTT not submitted. Tick the confirmation box and type CREATE GTT.")
            else:
                try:
                    method = g.create_smart_order
                    result = method(
                        smart_order_type=getattr(g, "SMART_ORDER_TYPE_GTT", "GTT"),
                        reference_id="GTT-" + uuid.uuid4().hex[:12],
                        segment=getattr(g, "SEGMENT_CASH" if segment == "CASH" else "SEGMENT_FNO", segment),
                        trading_symbol=trading_symbol,
                        quantity=int(quantity),
                        product_type=getattr(g, f"PRODUCT_{product}", product),
                        exchange=getattr(g, "EXCHANGE_NSE" if exchange == "NSE" else "EXCHANGE_BSE", exchange),
                        duration=getattr(g, "VALIDITY_DAY", "DAY"),
                        trigger_price=f"{gtt_trigger:.2f}",
                        trigger_direction=getattr(g, f"TRIGGER_DIRECTION_{gtt_direction}", gtt_direction),
                        order={"order_type": getattr(g, "ORDER_TYPE_LIMIT" if gtt_order_type == "LIMIT" else "ORDER_TYPE_STOP_LOSS", gtt_order_type),
                               "price": f"{gtt_price:.2f}",
                               "transaction_type": getattr(g, "TRANSACTION_TYPE_BUY" if gtt_side == "BUY" else "TRANSACTION_TYPE_SELL", gtt_side)},
                    )
                    st.success("GTT request submitted to Groww.")
                    st.json(result)
                except Exception as exc:
                    st.error(f"GTT creation failed: {str(exc)[:300]}")


    with st.expander("Advanced: protect an existing position with OCO"):
        st.caption("OCO creates linked target and stop-loss exits. It is only for an existing position; Groww cancels the other leg when one executes.")
        if st.button("Load my current position for this instrument", key="load_oco_position"):
            try:
                position_response = g.get_position_for_trading_symbol(
                    trading_symbol=trading_symbol,
                    segment=getattr(g, "SEGMENT_CASH" if segment == "CASH" else "SEGMENT_FNO", segment),
                )
                position_rows = _records(position_response, "positions")
                expected_oco_product = "MIS" if segment == "CASH" else "NRML"
                matching_positions = [r for r in position_rows
                                      if str(r.get("trading_symbol")) == trading_symbol
                                      and str(r.get("exchange", exchange)).upper() == exchange
                                      and str(r.get("segment", segment)).upper() == segment]
                selected_position = next(
                    (r for r in matching_positions
                     if str(r.get("product", expected_oco_product)).upper() == expected_oco_product),
                    None,
                )
                if selected_position is None:
                    st.session_state.pop("_oco_position", None)
                    st.warning(f"No {expected_oco_product} position was returned. Groww OCO supports MIS positions for CASH and NRML positions for FNO.")
                else:
                    st.session_state["_oco_position"] = {
                        "trading_symbol": trading_symbol,
                        "exchange": exchange,
                        "segment": segment,
                        "product": expected_oco_product,
                        "net_quantity": int(float(selected_position.get("quantity", 0) or 0)),
                    }
            except Exception as exc:
                st.error(f"Could not load your Groww position: {str(exc)[:250]}")
        oco_position = st.session_state.get("_oco_position")
        if oco_position and all(oco_position.get(k) == v for k, v in {
            "trading_symbol": trading_symbol, "exchange": exchange, "segment": segment
        }.items()):
            net_qty = int(oco_position.get("net_quantity", 0))
            if net_qty == 0:
                st.warning("The selected Groww position has zero net quantity. OCO is unavailable.")
            else:
                exit_side = "SELL" if net_qty > 0 else "BUY"
                max_exit_qty = abs(net_qty)
                oco_product = "MIS" if segment == "CASH" else "NRML"
                st.write({"Instrument": trading_symbol, "Net position": net_qty, "Exit side": exit_side,
                          "OCO product": oco_product, "Maximum protected quantity": max_exit_qty})
                with st.form("create_oco_form"):
                    oco_qty = st.number_input("OCO quantity", min_value=1, max_value=max_exit_qty,
                                              value=max_exit_qty, step=max(1, lot_size))
                    target_trigger = st.number_input("Target trigger price (₹)", min_value=0.01,
                                                      value=100.0, step=0.05)
                    target_limit = st.number_input("Target limit price (₹)", min_value=0.01,
                                                   value=100.0, step=0.05)
                    stop_trigger = st.number_input("Stop-loss trigger price (₹)", min_value=0.01,
                                                    value=90.0, step=0.05)
                    stop_kind = st.selectbox("Stop-loss execution", ["Stop Loss Market", "Stop Loss Limit"])
                    stop_limit = st.number_input("Stop-loss limit price (₹; used for SL Limit)",
                                                  min_value=0.0, value=0.0, step=0.05)
                    oco_confirm = st.checkbox("I understand this creates a live OCO exit against my existing position.")
                    create_oco = st.form_submit_button("Create live OCO", type="primary")
                if create_oco:
                    if not oco_confirm:
                        st.error("OCO not submitted. Confirm the live OCO order first.")
                    elif int(oco_qty) % lot_size != 0:
                        st.error(f"OCO quantity must be a multiple of lot size {lot_size}.")
                    elif target_trigger <= 0 or target_limit <= 0 or stop_trigger <= 0:
                        st.error("Target and stop-loss trigger/limit values must be positive.")
                    elif stop_kind == "Stop Loss Limit" and stop_limit <= 0:
                        st.error("Enter a valid stop-loss limit price.")
                    else:
                        try:
                            stop_order_type = getattr(
                                g, "ORDER_TYPE_STOP_LOSS_MARKET" if stop_kind == "Stop Loss Market" else "ORDER_TYPE_STOP_LOSS",
                                "SL_M" if stop_kind == "Stop Loss Market" else "SL",
                            )
                            result = g.create_smart_order(
                                smart_order_type=getattr(g, "SMART_ORDER_TYPE_OCO", "OCO"),
                                reference_id="OCO-" + uuid.uuid4().hex[:12],
                                segment=getattr(g, "SEGMENT_CASH" if segment == "CASH" else "SEGMENT_FNO", segment),
                                trading_symbol=trading_symbol,
                                quantity=int(oco_qty),
                                net_position_quantity=net_qty,
                                transaction_type=getattr(g, "TRANSACTION_TYPE_SELL" if exit_side == "SELL" else "TRANSACTION_TYPE_BUY", exit_side),
                                product_type=getattr(g, f"PRODUCT_{oco_product}", oco_product),
                                exchange=getattr(g, "EXCHANGE_NSE" if exchange == "NSE" else "EXCHANGE_BSE", exchange),
                                duration=getattr(g, "VALIDITY_DAY", "DAY"),
                                target={"trigger_price": f"{target_trigger:.2f}",
                                        "order_type": getattr(g, "ORDER_TYPE_LIMIT", "LIMIT"),
                                        "price": f"{target_limit:.2f}"},
                                stop_loss={"trigger_price": f"{stop_trigger:.2f}",
                                           "order_type": stop_order_type,
                                           "price": f"{stop_limit:.2f}" if stop_kind == "Stop Loss Limit" else None},
                            )
                            st.success("OCO request submitted to Groww. Verify its status in the Groww app.")
                            st.json(result)
                        except Exception as exc:
                            st.error(f"Groww OCO request failed: {str(exc)[:300]}")
        else:
            st.info("Load the current Groww position for this selected instrument to enable OCO.")



def render_orders_page():
    workspace_header('05 / EXECUTION', 'Order centre', 'Track and manage orders from your connected account.')
    g = groww_client()
    if st.button("Refresh orders", key="refresh_orders"):
        st.rerun()
    try:
        response = g.get_order_list(page=0, page_size=25)
        orders = _records(response, "order_list")
        if orders:
            frame = pd.DataFrame(orders)
            status = frame.get("order_status", pd.Series(["UNKNOWN"] * len(frame))).astype(str).str.upper()
            for col, (label, count) in zip(st.columns(4), [("Returned orders", len(frame)), ("Completed", status.isin(["COMPLETED", "EXECUTED", "FILLED"]).sum()), ("Open / pending", status.isin(["OPEN", "PENDING", "TRIGGER PENDING", "PARTIALLY FILLED"]).sum()), ("Rejected / cancelled", status.isin(["REJECTED", "CANCELLED", "CANCELED"]).sum())]):
                col.metric(label, int(count))
            st.bar_chart(status.value_counts().rename("Orders"), height=150)
            st.markdown("### Order activity")
            st.dataframe(frame, use_container_width=True, hide_index=True, height=220)
            open_orders = frame[frame.get("order_status", pd.Series(dtype=str)).astype(str).str.upper().isin(["OPEN", "PENDING", "TRIGGER PENDING", "PARTIALLY FILLED"])] if "order_status" in frame else pd.DataFrame()
            if not open_orders.empty:
                st.subheader("Modify or cancel an open order")
                order_labels = {f"{r.groww_order_id} · {r.trading_symbol} · {r.order_status}": r for r in open_orders.itertuples()}
                chosen_label = st.selectbox("Open order", list(order_labels), key="manage_order_select")
                chosen_order = order_labels[chosen_label]
                with st.form("modify_order_form"):
                    new_qty = st.number_input("New quantity", min_value=1, value=max(1, int(getattr(chosen_order, "quantity", 1))))
                    new_price = st.number_input("New limit price (0 to omit)", min_value=0.0, value=float(getattr(chosen_order, "price", 0) or 0), step=0.05)
                    modify_confirm = st.checkbox("I confirm this order modification.")
                    do_modify = st.form_submit_button("Modify order")
                if do_modify:
                    if not modify_confirm:
                        st.error("Confirm the modification first.")
                    else:
                        try:
                            args = {"quantity": int(new_qty), "order_type": getattr(g, "ORDER_TYPE_LIMIT", "LIMIT"),
                                    "segment": getattr(g, "SEGMENT_CASH" if chosen_order.segment == "CASH" else "SEGMENT_FNO", chosen_order.segment),
                                    "groww_order_id": chosen_order.groww_order_id}
                            if new_price > 0:
                                args["price"] = float(new_price)
                            st.success("Modify request: " + str(g.modify_order(**args)))
                        except Exception as exc:
                            st.error(f"Modify request failed: {str(exc)[:250]}")
                with st.form("cancel_order_form"):
                    cancel_confirm = st.checkbox("I confirm cancellation of this order.")
                    do_cancel = st.form_submit_button("Cancel selected order")
                if do_cancel:
                    if not cancel_confirm:
                        st.error("Confirm cancellation first.")
                    else:
                        try:
                            seg = getattr(g, "SEGMENT_CASH" if chosen_order.segment == "CASH" else "SEGMENT_FNO", chosen_order.segment)
                            st.success("Cancel request: " + str(g.cancel_order(segment=seg, groww_order_id=chosen_order.groww_order_id)))
                        except Exception as exc:
                            st.error(f"Cancel request failed: {str(exc)[:250]}")
        else:
            st.info("No orders were returned for today.")
    except Exception as exc:
        st.error(f"Could not retrieve order list: {str(exc)[:300]}")


def portfolio_visual(frame, kind):
    # Plot only numeric fields actually returned by the broker; never invent P&L.
    symbol = next((k for k in ("trading_symbol", "symbol", "isin") if k in frame), None)
    fields = ("quantity", "net_quantity") if kind == "holdings" else ("net_quantity", "quantity", "realised_pnl", "unrealised_pnl")
    numeric = [k for k in fields if k in frame]
    if symbol and numeric:
        field = st.selectbox("Chart metric", numeric, key="portfolio_metric_" + kind)
        values = pd.to_numeric(frame[field], errors="coerce")
        data = pd.DataFrame({"Instrument": frame[symbol].astype(str), field: values}).dropna()
        if not data.empty:
            st.bar_chart(data.groupby("Instrument")[field].sum(), height=210)
    st.dataframe(frame, use_container_width=True, hide_index=True, height=230)


def render_portfolio_page():
    workspace_header('06 / ACCOUNT', 'Your portfolio', 'Monitor cash, margin, holdings and positions.')
    g = groww_client()
    if st.button("Refresh portfolio", key="refresh_portfolio"):
        st.rerun()
    try:
        margin_resp = g.get_available_margin_details()
        margin = _payload(margin_resp)
        if isinstance(margin, dict):
            cols = st.columns(4)
            for col, (label, key) in zip(cols, [("Clear cash", "clear_cash"), ("Margin used", "net_margin_used"), ("Collateral available", "collateral_available"), ("Brokerage & charges", "brokerage_and_charges")]):
                col.metric(label, f"₹{float(margin.get(key, 0) or 0):,.2f}")
            with st.expander("Full margin breakdown"):
                st.json(margin)
    except Exception as exc:
        st.warning(f"Margin details unavailable: {str(exc)[:250]}")
    left, right = st.tabs(["Holdings", "Positions"])
    with left:
        st.subheader("Holdings")
        try:
            holdings_resp = g.get_holdings_for_user(timeout=5)
            holdings = _records(holdings_resp, "holdings")
            if holdings:
                portfolio_visual(pd.DataFrame(holdings), "holdings")
            else:
                st.info("No holdings returned.")
        except Exception as exc:
            st.warning(f"Holdings unavailable: {str(exc)[:250]}")
    with right:
        st.subheader("Positions")
        try:
            pos_resp = g.get_positions_for_user()
            positions = _records(pos_resp, "positions")
            if positions:
                portfolio_visual(pd.DataFrame(positions), "positions")
            else:
                st.info("No open positions returned.")
        except Exception as exc:
            st.warning(f"Positions unavailable: {str(exc)[:250]}")


def render_watchlists_page():
    workspace_header('07 / RESEARCH', 'Your watchlists', 'Build a personal list of instruments to monitor.')
    if master.empty:
        st.error("Instrument master unavailable.")
        return
    if "_user_watchlist" not in st.session_state:
        st.session_state["_user_watchlist"] = []
    choices = cash_pool(master)
    if choices.empty:
        st.info("No classified instruments available.")
        return
    choices["label"] = choices.exchange + " · " + choices.trading_symbol + " — " + choices.name
    choices = choices.drop_duplicates("label").sort_values("label")
    search_col, action_col = st.columns([4, 1], vertical_alignment="bottom")
    selected = search_col.selectbox("Add instrument", choices.label.tolist(), key="watch_add_select")
    if action_col.button("Add to watchlist", use_container_width=True):
        row = choices[choices.label.eq(selected)].iloc[0]
        item = {"exchange": row.exchange, "segment": row.segment, "trading_symbol": row.trading_symbol}
        if item not in st.session_state["_user_watchlist"]:
            st.session_state["_user_watchlist"].append(item)
    items = st.session_state["_user_watchlist"]
    if not items:
        st.info("Your session watchlist is empty.")
        return
    g = groww_client()
    rows = []
    for item in items:
        try:
            q = _payload(g.get_quote(exchange=getattr(g, "EXCHANGE_NSE" if item["exchange"] == "NSE" else "EXCHANGE_BSE", item["exchange"]), segment=getattr(g, "SEGMENT_CASH", "CASH"), trading_symbol=item["trading_symbol"]))
            rows.append({**item, "last_price": q.get("last_price"), "day_change": q.get("day_change"), "day_change_perc": q.get("day_change_perc")})
        except Exception as exc:
            rows.append({**item, "quote_error": str(exc)[:140]})
    watch_frame = pd.DataFrame(rows)
    changes = pd.to_numeric(watch_frame.get("day_change_perc", pd.Series(dtype=float)), errors="coerce")
    for col, (label, value) in zip(st.columns(3), [("Instruments", len(items)), ("Advancing", int((changes > 0).sum())), ("Declining", int((changes < 0).sum()))]):
        col.metric(label, value)
    if "day_change_perc" in watch_frame:
        moves = watch_frame.assign(change=pd.to_numeric(watch_frame["day_change_perc"], errors="coerce")).dropna(subset=["change"])
        if not moves.empty:
            st.bar_chart(moves.set_index("trading_symbol")["change"], height=200)
    st.dataframe(watch_frame, use_container_width=True, hide_index=True, height=220)
    if st.button("Clear watchlist"):
        st.session_state["_user_watchlist"] = []
        st.rerun()


def render_commodities_page():
    workspace_header('08 / MARKETS', 'Commodities', 'Check supported trading capabilities.')
    for col, (label, value) in zip(st.columns(3), [("Exchange", "MCX"), ("API orders", "Unavailable"), ("Quotes", "Not enabled")]):
        col.metric(label, value)
    st.info("The current documented Groww Trading API does not provide a supported MCX commodity trading flow in the User/Profile and cURL API references. This terminal therefore does not display fabricated commodity prices or submit commodity orders.")
    st.markdown("Groww's Python SDK introduction page contains a broader MCX support statement, but its current API introduction and user-profile notes explicitly state that MCX/COMMODITY trading is unsupported. We are treating the explicit endpoint/profile limitations as authoritative until Groww confirms otherwise.")
    st.markdown("[Groww API introduction](https://groww.in/trade-api/docs/curl) · [Groww user profile API](https://groww.in/trade-api/docs/curl/user) · [Python SDK introduction](https://groww.in/trade-api/docs/python-sdk)")
    st.warning("Use Groww's official app for MCX trading until Groww publishes and confirms supported MCX API endpoints and permissions.")


if page in ("Mutual fund research","Auto paper strategy"):
    from extras60 import render
    render(page)
elif page == "Practice a day":
    from offline5 import render
    render()
elif page == "Market charts":
    render_market_charts_page()
elif page == "F&O charts":
    render_fno_charts_page()
elif page in ("Option chain", "Open interest"):
    render_option_chain_page()
elif page == "Place order":
    render_place_order_page()
elif page == "Orders":
    render_orders_page()
elif page == "Portfolio":
    render_portfolio_page()
elif page == "Watchlists":
    render_watchlists_page()
elif page == "Commodities":
    render_commodities_page()

elif page in ("Historical data", "Backtest Lab", "Time Machine", "Weekly review", "Calculators"):
    from research import render as render_research
    render_research(page, st.session_state.get("_groww_client"))
else:
    def research_quote(k):
        if page == "Paper trading":
            from freshness import age_seconds
            q = live_feed().get(k)
            age = age_seconds(q.get("last_trade_time"))
            if not q.get("ok") or age is None or age > 10:
                raise ValueError("No fresh timestamped quote")
            return {"last_price": q["price"], "source": q.get("source"), "age": age}
        cache = st.session_state.setdefault("_groww_turbo_cache", ReadCache())
        return cache.get(k, lambda: quote_with_client(groww_client(), k), ttl=5)
    if page == "Home":
        from market60 import render_market_cards
        render_market_cards(sara_history, research_quote, sara_go)
    else:
        render_sara3(page, master, research_quote, sara_history, sara_go, tr)


with st.sidebar.expander("Turbo diagnostics"):
    st.caption(f"Server script elapsed: {(time.perf_counter()-_RUN_START)*1000:.1f} ms (not browser latency)")
    cache = st.session_state.get("_groww_turbo_cache")
    if cache: st.write({"quote cache hits":cache.hits,"misses":cache.misses,"last quote API ms":cache.last_ms})
    feed = st.session_state.get("_groww_live_feed")
    if feed: st.write({"last REST ms":feed.last_rest_ms,"subscriptions":len(feed.subs)})
