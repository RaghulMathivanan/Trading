"""
NSE + BSE F&O chart (Groww style)
Run:  python -m streamlit run trading_dashboard_v13_ugly.py

- Symbols : NSE F&O stocks + indices (official NSE list, downloaded automatically)
            BSE F&O stocks + indices (from Groww's instrument master). A stock that is in NSE F&O is
            never listed from BSE: overlaps always come from NSE. BSE symbols are keyed "BSE:<symbol>".
- Chart   : TradingView-style canvas chart (Lightweight Charts). The last candle moves with every live
            tick and new candles open on time, like Groww. Drag to pan, scroll to zoom, hover for OHLC.
- Data    : Groww historical candles API (access token in .env)
- Live    : prices come from Groww's WebSocket stream (GrowwFeed), the same kind of push feed
            Groww's own site uses. A tiny local server hands the newest tick to the browser, which
            updates the price header and the dotted price line WITHOUT rerunning the Streamlit page.
            If the stream is unavailable it falls back to the (slower) REST quote API.
"""
import html as htmllib
import io
import json
import os
import re
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlparse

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
OHLCV = ["open", "high", "low", "close", "volume"]   # volume is still downloaded, but never drawn

# ───────────────────────── Settings ─────────────────────────
REFRESH_SECONDS = 0.05         # how often the browser asks the LOCAL feed for the newest tick (no Groww call)
REST_FALLBACK_SECONDS = 1.0    # REST quote polling interval, used only when the stream has no data
CANDLE_RELOAD_SECONDS = 60     # how often historical candles are reloaded (0 = never reload automatically)
LIVE_PORT = int(os.getenv("LIVE_FEED_PORT", "8765"))   # local port for the live price feed (127.0.0.1 only)
CACHE_VERSION = "v3"           # bump to ignore old cached candle files


# ───────────────────────── NSE F&O list ─────────────────────────
NSE_FO_URL = "https://nsearchives.nseindia.com/content/fo/fo_mktlots.csv"
INDEX_SYMBOLS = ["NIFTY", "BANKNIFTY", "FINNIFTY", "MIDCPNIFTY", "NIFTYJR"]  # Groww NSE index symbols
BSE_INDEX_SYMBOLS = ["SENSEX", "BANKEX", "SNSX50"]                            # Groww BSE index symbols
ALL_INDEX_KEYS = set(INDEX_SYMBOLS) | {"BSE:" + s for s in BSE_INDEX_SYMBOLS}
INDEX_NAMES = {"NIFTY": "Nifty 50", "BANKNIFTY": "Nifty Bank", "FINNIFTY": "Nifty Financial Services",
               "MIDCPNIFTY": "Nifty Midcap Select", "NIFTYJR": "Nifty Next 50",
               "BSE:SENSEX": "BSE Sensex", "BSE:BANKEX": "BSE Bankex", "BSE:SNSX50": "BSE Sensex 50"}
# Filled from Groww's instrument master after the universe is loaded. Exact symbols
# from the master are preferred over constructing exchange-symbol strings.
GROWW_SYMBOL_LOOKUP = {}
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
    return GROWW_INDEX_OVERRIDE.get(key) or GROWW_SYMBOL_LOOKUP.get(key) or f"{exch}-{sym}"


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
INSTR_COLS = {"exchange", "exchange_token", "segment", "trading_symbol", "groww_symbol", "name",
              "instrument_type", "isin", "underlying_symbol", "lot_size", "series"}


def build_bse_list(ins, nse_symbols):
    """Build BSE F&O underlyings using Groww's exact instrument identifiers."""
    ins = ins.copy()
    for c in INSTR_COLS:
        if c not in ins:
            ins[c] = np.nan
    for c in ("exchange", "segment", "trading_symbol", "underlying_symbol", "instrument_type"):
        ins[c] = ins[c].fillna("").astype(str).str.strip().str.upper()
    ins["isin"] = ins["isin"].fillna("").astype(str).str.strip()
    ins["groww_symbol"] = ins["groww_symbol"].fillna("").astype(str).str.strip()

    nse_cash = ins[(ins.exchange == "NSE") & (ins.segment == "CASH")]
    nse_isins = set(nse_cash.loc[nse_cash.trading_symbol.isin(nse_symbols), "isin"].replace("", np.nan).dropna())
    bse_cash = (ins[(ins.exchange == "BSE") & (ins.segment == "CASH")]
                .drop_duplicates("trading_symbol").set_index("trading_symbol"))
    bse_fo = ins[(ins.exchange == "BSE") & (ins.segment == "FNO") & (ins.underlying_symbol != "")]
    futs = bse_fo[bse_fo.instrument_type == "FUT"].groupby("underlying_symbol")["lot_size"].first()

    rows, dropped = [], 0
    for u in sorted(bse_fo.underlying_symbol.unique()):
        if u in BSE_INDEX_SYMBOLS:
            continue
        cash = bse_cash.loc[u] if u in bse_cash.index else None
        isin = str(cash.get("isin", "")) if cash is not None else ""
        if u in nse_symbols or (isin and isin in nse_isins):
            dropped += 1
            continue
        name = cash.get("name", u) if cash is not None else u
        gsym = cash.get("groww_symbol", "") if cash is not None else ""
        if not gsym or gsym == "nan":
            gsym = f"BSE-{u}"
        rows.append({"name": name if pd.notna(name) else u, "symbol": "BSE:" + u,
                     "groww_symbol": gsym, "lot": futs.get(u, np.nan), "type": "Stock"})

    # Add supported BSE indices only when they are present in Groww's CASH master.
    for sym in BSE_INDEX_SYMBOLS:
        cash = bse_cash.loc[sym] if sym in bse_cash.index else None
        gsym = cash.get("groww_symbol", "") if cash is not None else ""
        if not gsym or gsym == "nan":
            gsym = f"BSE-{sym}"
        rows.append({"name": INDEX_NAMES["BSE:" + sym], "symbol": "BSE:" + sym,
                     "groww_symbol": gsym, "lot": np.nan, "type": "Index"})
    df = pd.DataFrame(rows)
    if df.empty:
        df = pd.DataFrame(columns=["name", "symbol", "groww_symbol", "lot", "type"])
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
    idx["groww_symbol"] = idx["symbol"].map(lambda x: x.replace(":", "-"))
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
    "1h": ("1h", None),
    "2h": ("1h", "2h"),
    "3h": ("1h", "3h"),
    "4h": ("4h", None),
    # Optional higher timeframes
    "1d": ("1d", None),
    "1w": ("1d", "W-FRI"),
}
INTERVALS = list(BASE)
GROWW_CHUNK_DAYS = {"1m": 30, "5m": 30, "15m": 90, "1h": 150, "4h": 365, "1d": 180}
GROWW_INTERVALS = {"1m": "CANDLE_INTERVAL_MIN_1", "5m": "CANDLE_INTERVAL_MIN_5", "15m": "CANDLE_INTERVAL_MIN_15",
                   "1h": "CANDLE_INTERVAL_HOUR_1", "4h": "CANDLE_INTERVAL_HOUR_4", "1d": "CANDLE_INTERVAL_DAY"}
# range -> (days shown, days loaded, default candle size)
RANGES = {"1D": (1, 6, "1m"), "1W": (7, 14, "5m"), "1M": (30, 60, "15m"), "3M": (91, 150, "1h"),
          "6M": (182, 300, "1d"), "1Y": (365, 600, "1d"), "3Y": (1095, 1500, "1d"), "5Y": (1825, 2300, "1d"),
          "ALL": (None, None, "1w")}

# NSE/BSE cash session in minutes after midnight (a little early on purpose, in case a feed
# stamps hourly candles at 09:00).
SESSION_START, SESSION_END = 9 * 60, 15 * 60 + 30


def resample_ohlc(df, rule):
    """Resample intraday candles from the NSE/BSE session open (09:15 Asia/Kolkata)."""
    if df.empty:
        return df
    aggregation = {"open": "first", "high": "max", "low": "min", "close": "last", "volume": "sum"}
    if rule == "W-FRI":
        out = df.resample(rule, closed="right", label="right").agg(aggregation)
    else:
        # Explicit session origin avoids midnight-anchored 2h/3h/4h buckets.
        out = df.resample(rule, origin="start_day", offset="9h15min",
                          closed="left", label="left").agg(aggregation)
    return out.dropna(subset=["close"]).sort_index()


def align_to_session(df, base, label=""):
    """Normalize exchange-local candle timestamps without silently shifting valid bars."""
    if df.empty:
        return df
    df = df.copy().sort_index()
    if base == "1d":
        df.index = df.index.normalize()
        return df[~df.index.duplicated(keep="last")]

    df.index = df.index.floor("min")
    minutes = df.index.hour * 60 + df.index.minute
    # Groww may label the first hourly candle 09:00; normalize that single opening label
    # to the actual NSE/BSE session start. Later hourly bars retain their source times.
    if base == "1h":
        # Groww feeds can label hourly bars either at :00 or at the session-open :15.
        # If the batch is consistently :00, shift the whole series by 15 minutes;
        # do not shift individual candles or create mixed x-axis spacing.
        minute_mode = pd.Series(df.index.minute).mode()
        if len(minute_mode) and int(minute_mode.iloc[0]) == 0:
            df.index = df.index + pd.Timedelta(minutes=15)
    minutes = df.index.hour * 60 + df.index.minute
    keep = (minutes >= SESSION_START) & (minutes < SESSION_END)
    dropped = int((~keep).sum())
    if dropped:
        print(f"[data] {label} {base}: dropped {dropped} candles outside 09:15–15:30 IST")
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

    # IMPORTANT: prefer the fresh access token, even if old TOTP values
    # are still present in the .env file.
    access_token = clean(os.getenv("GROWW_API_TOKEN"))

    # Optional fallback: generate a token through TOTP only when no manual
    # access token has been configured.
    if not access_token:
        api_key = clean(os.getenv("GROWW_TOTP_TOKEN"))
        totp_secret = clean(os.getenv("GROWW_TOTP_SECRET")).upper()
        if api_key and totp_secret:
            try:
                import pyotp
                totp_code = pyotp.TOTP(totp_secret).now()
                access_token = GrowwAPI.get_access_token(api_key=api_key, totp=totp_code)
            except Exception as e:
                raise RuntimeError(f"Could not generate Groww access token using TOTP: {e}") from e

    if not access_token:
        raise RuntimeError(
            "Groww access token not found. Add GROWW_API_TOKEN=your_token to the .env file."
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


# ───────────────────────── Live price feed (Groww stream + local server) ─────────────────────────
def _find_token(obj, token):
    """Find the {"ltp": ..} / {"value": ..} record for an exchange token anywhere in a feed reply."""
    if isinstance(obj, dict):
        for k, v in obj.items():
            if str(k) == token and isinstance(v, dict) and ("ltp" in v or "value" in v):
                return v
        for v in obj.values():
            found = _find_token(v, token)
            if found is not None:
                return found
    return None


class LiveFeed:
    """Subscribes to Groww's push stream (GrowwFeed) for the symbol being viewed and serves the newest
    tick on http://127.0.0.1:<port>/quote?symbol=XYZ so the browser can read it without a Streamlit rerun.
    If the stream gives nothing for a symbol, the REST quote API is polled slowly as a fallback."""

    def __init__(self, client, refresh_seconds, port_base):
        self.client = client
        self.refresh = float(refresh_seconds)
        self.feed = None
        self.subs = {}            # symbol -> (kind, token, instrument list)
        self.failed = {}          # symbol -> why the stream subscription failed
        self.rest = {}            # symbol -> latest REST fallback quote
        self.rest_error = {}
        self.prev_close = {}      # symbol -> previous day's close (for the day change)
        self.requested = {}       # symbol -> last time the browser asked for it
        self.lock = threading.Lock()
        self.sdk_lock = threading.Lock()
        self.port = None
        self._start_server(port_base)
        threading.Thread(target=self._run, daemon=True).start()

    # ---- what the browser reads ----
    def get(self, symbol):
        with self.lock:
            self.requested[symbol] = time.time()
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
            data = self.feed.get_index_value() if kind == "index" else self.feed.get_ltp()
        except Exception:
            return None
        node = _find_token(data, token)
        if not node:
            return None
        price = node.get("value") if kind == "index" else node.get("ltp")
        if price is None:
            return None
        return {"ok": True, "price": float(price), "last_trade_time": node.get("tsInMillis"), "source": "stream"}

    # ---- background work ----
    def _subscribe(self, symbol):
        try:
            if self.feed is None:
                from growwapi import GrowwFeed
                self.feed = GrowwFeed(self.client)
            exch, sym = split_key(symbol)
            kind = "index" if is_index_key(symbol) else "ltp"
            if kind == "index" and exch == "NSE":
                token = sym                          # NSE index feeds are keyed by name, e.g. NIFTY
            else:
                try:
                    inst = self.client.get_instrument_by_groww_symbol(groww_symbol(symbol))
                    token = str(inst["exchange_token"])
                except Exception:
                    if kind != "index":
                        raise
                    token = sym                      # BSE index: fall back to the name
            instruments = [{"exchange": exch, "segment": "CASH", "exchange_token": token}]
            with self.sdk_lock:
                if kind == "index":
                    self.feed.subscribe_index_value(instruments)
                else:
                    self.feed.subscribe_ltp(instruments)
            self.subs[symbol] = (kind, token, instruments)
        except Exception as exc:
            self.failed[symbol] = f"stream not available: {str(exc)[:200]}"

    def _rest_poll(self, symbol):
        try:
            q = quote_with_client(self.client, symbol)
            price = float(q["last_price"])
            day_change = q.get("day_change")
            if day_change is not None:
                self.prev_close[symbol] = price - float(day_change)
            self.rest[symbol] = {"ok": True, "price": price, "last_trade_time": q.get("last_trade_time"),
                                 "source": "rest"}
            self.rest_error.pop(symbol, None)
        except Exception as exc:
            self.rest_error[symbol] = str(exc)[:300]

    def _drop_idle(self, now):
        for symbol, (kind, _token, instruments) in list(self.subs.items()):
            if now - self.requested.get(symbol, 0) > 60:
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
        last = {}
        while True:
            now = time.time()
            with self.lock:
                active = [s for s, t in self.requested.items() if now - t < 10]
            for sym in active:
                if sym not in self.subs and sym not in self.failed:
                    self._subscribe(sym)
                # Previous close (for the day change) comes from one REST quote per symbol.
                if sym not in self.prev_close and now - last.get(("pc", sym), 0) > 5:
                    last[("pc", sym)] = now
                    self._rest_poll(sym)
                # REST fallback only while the stream has no data for this symbol.
                if self._read_stream(sym) is None and now - last.get(sym, 0) >= REST_FALLBACK_SECONDS:
                    last[sym] = now
                    self._rest_poll(sym)
            self._drop_idle(now)
            time.sleep(0.05)

    def _start_server(self, port_base):
        feed = self

        class Handler(BaseHTTPRequestHandler):
            protocol_version = "HTTP/1.1"

            def _headers(self, code, length):
                self.send_response(code)
                self.send_header("Content-Type", "application/json")
                self.send_header("Access-Control-Allow-Origin", "*")
                self.send_header("Access-Control-Allow-Private-Network", "true")
                self.send_header("Cache-Control", "no-store")
                self.send_header("Content-Length", str(length))
                self.end_headers()

            def do_OPTIONS(self):
                self.send_response(204)
                self.send_header("Access-Control-Allow-Origin", "*")
                self.send_header("Access-Control-Allow-Methods", "GET, OPTIONS")
                self.send_header("Access-Control-Allow-Headers", "*")
                self.send_header("Access-Control-Allow-Private-Network", "true")
                self.send_header("Content-Length", "0")
                self.end_headers()

            def do_GET(self):
                try:
                    url = urlparse(self.path)
                    if url.path != "/quote":
                        body, code = b'{"error": "not found"}', 404
                    else:
                        symbol = parse_qs(url.query).get("symbol", [""])[0]
                        body, code = json.dumps(feed.get(symbol), default=str).encode(), 200
                    self._headers(code, len(body))
                    self.wfile.write(body)
                except (BrokenPipeError, ConnectionError):
                    pass

            def log_message(self, *args):
                pass

        for port in range(port_base, port_base + 20):
            try:
                server = ThreadingHTTPServer(("127.0.0.1", port), Handler)
            except OSError:
                continue
            self.port = port
            threading.Thread(target=server.serve_forever, daemon=True).start()
            return


@st.cache_resource(show_spinner=False)
def live_feed(refresh_seconds, port_base):
    return LiveFeed(groww_client(), refresh_seconds, port_base)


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
    """Parse Groww candles; numeric epochs are UTC, naive ISO timestamps are exchange-local IST."""
    if not rows:
        return pd.DataFrame(columns=OHLCV, index=pd.DatetimeIndex([]), dtype=float)
    df = pd.DataFrame([r[:6] for r in rows], columns=["ts"] + OHLCV)
    parsed = []
    for value in df["ts"]:
        if isinstance(value, (int, float, np.integer, np.floating)) or (isinstance(value, str) and value.strip().isdigit()):
            raw_ts = int(float(value))
            unit = "ms" if raw_ts > 10**12 else "s"
            stamp = pd.to_datetime(raw_ts, unit=unit, utc=True).tz_convert("Asia/Kolkata").tz_localize(None)
        else:
            stamp = pd.Timestamp(value)
            if stamp.tzinfo is not None:
                stamp = stamp.tz_convert("Asia/Kolkata").tz_localize(None)
            # Groww's ISO candle timestamps are exchange-local when no offset is supplied.
        parsed.append(stamp)
    df.index = pd.DatetimeIndex(parsed, name="ts")
    df = df.drop(columns=["ts"]).sort_index().apply(pd.to_numeric, errors="coerce")
    df["volume"] = df["volume"].fillna(0)
    return df[~df.index.duplicated(keep="last")].dropna(subset=["close"])[OHLCV]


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
    fetch_from = start
    if len(cached) and cached.index.min() <= start + pd.Timedelta(days=5):
        fetch_from = cached.index.max()
    new = fetch_groww(symbol, base, fetch_from, now, is_index)
    df = pd.concat([cached, new]) if len(cached) else new
    df = df[~df.index.duplicated(keep="last")].sort_index()
    if len(df):
        df.to_csv(path)
    return df[df.index >= start]


@st.cache_data(ttl=60, show_spinner="Fetching data from Groww (the first download can take a while)…")
def load_data(symbol, interval, days, is_index):
    base, rule = BASE[interval]
    df = load_groww(symbol, base, days, is_index)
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
    """Candles as [{time, open, high, low, close}] for the chart.

    `time` is the IST wall-clock time written as UTC seconds, so the chart axis shows IST.
    The chart spaces bars evenly, so nights, weekends and holidays leave no gaps."""
    v = view[["open", "high", "low", "close"]].dropna()
    v = v[~v.index.duplicated(keep="last")].sort_index()
    secs = ((v.index - pd.Timestamp("1970-01-01")) // pd.Timedelta(seconds=1)).astype("int64")
    return [
        {"time": int(t), "open": round(float(o), 2), "high": round(float(h), 2),
         "low": round(float(lo), 2), "close": round(float(c), 2)}
        for t, o, h, lo, c in zip(secs, v["open"], v["high"], v["low"], v["close"])
    ]


# Header + chart + live-update script, rendered as one self-updating block.
LIVE_HTML = """
<style>
  html, body { margin: 0; padding: 0; background: transparent; color: __TEXT__;
               font-family: -apple-system, "Segoe UI", Roboto, Helvetica, Arial, sans-serif; }
  .sub { color: #9aa0a6; }
  #name { font-size: 15px; }
  #price { font-size: 40px; font-weight: 700; }
  #dchg { font-size: 19px; font-weight: 600; margin-left: 8px; }
  #src { margin-left: 8px; }
  #rchg { font-size: 15px; }
  #status { color: #9aa0a6; font-size: 13px; margin: 4px 0 6px 0; }
  #wrap { position: relative; }
  #legend { position: absolute; left: 10px; top: 8px; z-index: 5; font-size: 13px; pointer-events: none; }
  #chart { width: 100%; height: 560px; }
  #fail { color: #eb5b3c; padding: 12px; display: none; }
</style>
<div id="name" class="sub">__NAME__</div>
<div><span id="price"></span><span id="dchg"></span><span id="src" class="sub"></span></div>
<div><span id="rchg"></span> <span class="sub">__RANGE_LABEL__</span></div>
<div id="status"></div>
<div id="wrap"><div id="legend"></div><div id="chart"></div></div>
<div id="fail"></div>
<script src="https://cdn.jsdelivr.net/npm/lightweight-charts@4.2.0/dist/lightweight-charts.standalone.production.js"></script>
<script>
(function () {
  const CFG = __CFG__;
  const BARS = __BARS__;
  const GREEN = "#00b386", RED = "#eb5b3c";
  const $ = (id) => document.getElementById(id);
  const nf = (v) => v.toLocaleString("en-US", { minimumFractionDigits: 2, maximumFractionDigits: 2 });
  const sg = (v) => (v >= 0 ? "+" : "-") + nf(Math.abs(v));
  const col = (v) => (v >= 0 ? GREEN : RED);
  const ist = (d) => d.toLocaleTimeString("en-GB", { timeZone: "Asia/Kolkata" });
  const barTime = (t) => {
    const s = new Date(t * 1000).toISOString();
    return CFG.kind === "intraday" ? s.slice(0, 10) + " " + s.slice(11, 16) : s.slice(0, 10);
  };

  let chart = null, series = null, hovering = false;
  let last = BARS.length ? Object.assign({}, BARS[BARS.length - 1]) : null;
  let lastPrice = null, lastPrev = null;
  window.__liveBar = () => last;

  function setLegend(bar) {
    if (!bar) { $("legend").textContent = ""; return; }
    const c = col(bar.close - bar.open);
    const chg = bar.close - bar.open;
    const pct = bar.open ? (chg / bar.open) * 100 : 0;
    const b = (v) => '<b style="color:' + c + '">' + nf(v) + "</b>";
    $("legend").innerHTML = '<span style="color:#9aa0a6">' + barTime(bar.time) + "</span>&nbsp; " +
      "O " + b(bar.open) + " H " + b(bar.high) + " L " + b(bar.low) + " C " + b(bar.close) +
      ' <span style="color:' + c + '">' + sg(chg) + " (" + sg(pct) + "%)</span>";
  }

  function buildChart() {
    if (typeof LightweightCharts === "undefined") {
      $("fail").style.display = "block";
      $("fail").textContent = "The chart library could not be loaded (check your internet connection).";
      return false;
    }
    const el = $("chart");
    chart = LightweightCharts.createChart(el, {
      width: el.clientWidth, height: 560,
      layout: { background: { type: "solid", color: "transparent" }, textColor: CFG.text, fontSize: 12 },
      grid: { vertLines: { visible: false }, horzLines: { color: "rgba(128,128,128,0.15)" } },
      rightPriceScale: { borderVisible: false, scaleMargins: { top: 0.08, bottom: 0.08 } },
      timeScale: {
        borderVisible: false, timeVisible: CFG.kind === "intraday", secondsVisible: false, rightOffset: 6,
        // bars_payload encodes IST wall-clock as UTC seconds; format explicitly in UTC
        // so the browser/Windows timezone cannot shift the x-axis by 5h30m.
        tickMarkFormatter: (time) => {
          const d = new Date(Number(time) * 1000);
          const pad = (n) => String(n).padStart(2, "0");
          return CFG.kind === "intraday" ? pad(d.getUTCHours()) + ":" + pad(d.getUTCMinutes())
            : pad(d.getUTCDate()) + " " + d.toLocaleString("en", { month: "short", timeZone: "UTC" });
        }
      },
      crosshair: { mode: LightweightCharts.CrosshairMode.Normal },
      localization: {
        priceFormatter: (p) => nf(p),
        timeFormatter: (time) => {
          const d = new Date(Number(time) * 1000);
          return d.toISOString().slice(0, 16).replace("T", " ") + " IST";
        }
      },
    });
    series = chart.addCandlestickSeries({
      upColor: GREEN, downColor: RED, borderVisible: false, wickUpColor: GREEN, wickDownColor: RED,
      priceLineStyle: LightweightCharts.LineStyle.Dotted, priceLineWidth: 1,
      lastValueVisible: true, priceLineVisible: true,
      priceFormat: { type: "price", precision: 2, minMove: 0.01 },
    });
    series.setData(BARS);

    // Keep the zoom / pan position when the candles are reloaded in the background.
    const key = "lwc:" + CFG.symbol + ":" + CFG.interval + ":" + CFG.rng;
    let restored = false;
    try {
      const saved = JSON.parse(sessionStorage.getItem(key) || "null");
      if (saved && BARS.length > 5) {
        const to = BARS.length - 1 - saved.fromRight;
        chart.timeScale().setVisibleLogicalRange({ from: to - saved.span, to: to });
        restored = true;
      }
    } catch (e) {}
    if (!restored) chart.timeScale().fitContent();
    chart.timeScale().subscribeVisibleLogicalRangeChange((range) => {
      if (!range) return;
      try {
        sessionStorage.setItem(key, JSON.stringify({ fromRight: (BARS.length - 1) - range.to, span: range.to - range.from }));
      } catch (e) {}
    });

    chart.subscribeCrosshairMove((param) => {
      const bar = param && param.time ? param.seriesData.get(series) : null;
      hovering = !!bar;
      setLegend(bar ? { time: param.time, open: bar.open, high: bar.high, low: bar.low, close: bar.close } : last);
    });
    new ResizeObserver(() => chart.applyOptions({ width: el.clientWidth })).observe(el);
    setLegend(last);
    return true;
  }

  // Start time (IST wall clock as UTC seconds) of the candle a tick belongs to.
  function bucketTime(tsMs) {
    const sec = Math.floor(tsMs / 1000) + 19800;
    const dayStart = sec - (sec % 86400);
    if (CFG.kind === "day") return dayStart;
    if (CFG.kind === "week") {
      const dow = (Math.floor(dayStart / 86400) + 4) % 7;        // 0 = Sunday
      return dayStart + ((5 - dow + 7) % 7) * 86400;              // weekly candle is labelled with its Friday
    }
    const minutes = (sec - dayStart) / 60;
    if (minutes < 555 || minutes >= 930) return null;             // outside 09:15 - 15:30
    const index = Math.floor((minutes - 555) / CFG.bucket_min);
    return dayStart + (555 + index * CFG.bucket_min) * 60;
  }

  function applyTick(price, tsMs) {
    if (!series || !last) return;
    const b = bucketTime(tsMs || Date.now());
    if (b === null || b < last.time) return;
    if (b === last.time) {
      last.high = Math.max(last.high, price);
      last.low = Math.min(last.low, price);
      last.close = price;
    } else {
      last = { time: b, open: price, high: price, low: price, close: price };
    }
    series.update(Object.assign({}, last));     // copy: the chart library adds private fields to what it is given
    if (!hovering) setLegend(last);
  }

  function paint(price, prevClose, note) {
    const prev = prevClose || CFG.prev_close;
    const dChg = price - prev;
    const dPct = prev ? (price / prev - 1) * 100 : 0;
    const rChg = price - CFG.range_open;
    const rPct = CFG.range_open ? (price / CFG.range_open - 1) * 100 : 0;
    $("price").textContent = "\\u20B9" + nf(price);
    const d = $("dchg");
    d.textContent = sg(dChg) + " (" + sg(dPct) + "%)";
    d.style.color = col(dChg);
    const r = $("rchg");
    r.textContent = sg(rChg) + " (" + sg(rPct) + "%)";
    r.style.color = col(rChg);
    $("src").textContent = note;
  }

  async function tick() {
    const t0 = performance.now();
    try {
      if (!CFG.port) throw new Error("live feed server could not start");
      const res = await fetch("http://127.0.0.1:" + CFG.port + "/quote?symbol=" + encodeURIComponent(CFG.symbol),
                              { cache: "no-store" });
      const q = await res.json();
      if (q.ok) {
        const price = Number(q.price);
        const prev = q.prev_close ? Number(q.prev_close) : null;
        const note = q.source === "stream" ? "Groww live stream" : "Groww quote (REST, slower than the stream)";
        if (price !== lastPrice || prev !== lastPrev) {
          paint(price, prev, note);
          if (price !== lastPrice) applyTick(price, q.last_trade_time ? Number(q.last_trade_time) : null);
          lastPrev = prev;
          lastPrice = price;
        }
        let trade = "";
        if (q.last_trade_time) {
          try { trade = " \\u00B7 last tick " + ist(new Date(Number(q.last_trade_time))) + " IST"; } catch (e) {}
        }
        $("status").textContent = "Live \\u00B7 source: " + (q.source === "stream" ? "stream" : "REST fallback") +
                                  " \\u00B7 checked " + ist(new Date()) + " IST" + trade;
      } else if (q.pending) {
        $("status").textContent = "Connecting to live stream\\u2026" + (q.info ? " (" + q.info + ")" : "");
      } else {
        lastPrice = null;
        paint(CFG.hist_last, null, "Historical candle close \\u00B7 live quote unavailable");
        $("status").textContent = "Live price unavailable: " + (q.error || "unknown error");
      }
    } catch (e) {
      lastPrice = null;
      paint(CFG.hist_last, null, "Historical candle close \\u00B7 live quote unavailable");
      $("status").textContent = "Live feed unreachable: " + e.message;
    }
    setTimeout(tick, Math.max(0, CFG.refresh_ms - (performance.now() - t0)));
  }

  buildChart();
  paint(CFG.hist_last, null, "Historical candle close");
  tick();
})();
</script>
"""


def build_live_html(bars, cfg, text_color, name_label, range_label):
    def js(obj):
        return json.dumps(obj).replace("</", "<\\/")

    return (LIVE_HTML
            .replace("__TEXT__", text_color)
            .replace("__NAME__", htmllib.escape(name_label))
            .replace("__RANGE_LABEL__", htmllib.escape(range_label))
            .replace("__CFG__", js(cfg))
            .replace("__BARS__", js(bars)))


# ───────────────────────── Sidebar: symbol list ─────────────────────────
st.sidebar.title("📈 NSE + BSE Market Dashboard")
st.sidebar.caption("Market data: Groww historical candles + live feed")
st.sidebar.info("MCX commodities are not enabled in the current Groww Trading API market-data documentation. They are intentionally not shown as live instruments rather than displaying stale or fabricated prices.")
with st.sidebar.expander("F&O lists (optional uploads)"):
    up_file = st.file_uploader("NSE: upload fo_mktlots.csv", type="csv")
    up_ins = st.file_uploader("BSE: upload Groww instrument.csv", type="csv")

nse_df, nse_src = fno_universe(up_file.getvalue().decode("utf-8", "ignore") if up_file else "")
bse_df, bse_src = bse_universe(tuple(nse_df["symbol"]), up_ins.getvalue().decode("utf-8", "ignore") if up_ins else "")
# Safety net (also covers the saved copy): a stock that is on NSE F&O is never shown from BSE.
bse_df = bse_df[(bse_df["type"] == "Index") | ~bse_df["symbol"].str[4:].isin(set(nse_df["symbol"]))]
# Preserve exact Groww instrument identifiers wherever available.
if "groww_symbol" not in nse_df:
    nse_df["groww_symbol"] = nse_df["symbol"].map(lambda x: "NSE-" + x)
if "groww_symbol" not in bse_df:
    bse_df["groww_symbol"] = bse_df["symbol"].map(lambda x: x.replace(":", "-"))
uni = pd.concat([nse_df, bse_df], ignore_index=True)
uni["name"] = uni["name"].fillna(uni["symbol"]).astype(str)
uni["symbol"] = uni["symbol"].astype(str)
uni = uni.sort_values(["name", "symbol"], key=lambda col: col.astype(str).str.casefold()).drop_duplicates("symbol").reset_index(drop=True)
GROWW_SYMBOL_LOOKUP.clear()
GROWW_SYMBOL_LOOKUP.update(dict(zip(uni["symbol"], uni["groww_symbol"].fillna(""))))
st.sidebar.caption(f"NSE: {len(nse_df)} · {nse_src}")
st.sidebar.caption(f"BSE: {len(bse_df)} · {bse_src}")

exch_pick = st.sidebar.radio("Exchange", ["Both", "NSE", "BSE"], horizontal=True)
kind = st.sidebar.radio("Show", ["All F&O", "Indices", "Stocks"], horizontal=True)
pool = uni if exch_pick == "Both" else uni[uni["exchange"] == exch_pick]
pool = pool if kind == "All F&O" else pool[pool["type"] == ("Index" if kind == "Indices" else "Stock")]


def _label(r):
    exch, sym = split_key(r.symbol)
    return (f"{sym}{' · BSE' if exch == 'BSE' else ''} — {r.name}"
            + (f" · lot {int(r.lot)}" if pd.notna(r.lot) else ""))


labels = {r.symbol: _label(r) for r in pool.itertuples()}
opts = sorted(labels, key=lambda key: (str(labels[key]).casefold(), key.casefold()))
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
# Main selectors stay outside the refresh fragment so user interaction is stable.
interval = st.radio(
    "Timeframe",
    INTERVALS,
    index=INTERVALS.index("5m"),
    horizontal=True,
    label_visibility="collapsed",
    key="candle_timeframe",
    help="Choose a candle timeframe. 1d and 1w are optional higher timeframes.",
)

rng = st.radio(
    "Range",
    list(RANGES),
    index=list(RANGES).index("6M"),
    horizontal=True,
    label_visibility="collapsed",
    key="rng",
)
rdays, ldays, _default_iv = RANGES[rng]
load_days = None if rdays is None else max(ldays, rdays)


def render_market_view(symbol, interval, rng, rdays, load_days, is_index, disp_name):
    """Historical candles are rendered by Streamlit; the live price is updated in the browser."""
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
        st.caption("Showing the latest 6,000 candles — choose a larger candle size to see the full range.")

    # Reference prices used by the browser script to compute the day / range change.
    hist_last = float(df["close"].iloc[-1])
    dates = df.index.normalize()
    today_rows = df[dates == dates[-1]]
    previous_rows = df[dates < dates[-1]]
    prev_close = float(previous_rows["close"].iloc[-1]) if len(previous_rows) else float(today_rows["open"].iloc[0])
    range_open = float(view["open"].iloc[0])

    # Start (or reuse) the background live feed.
    feed, feed_error = None, None
    try:
        feed = live_feed(REFRESH_SECONDS, LIVE_PORT)
        if feed.port is None:
            feed_error = f"Could not open a local port ({LIVE_PORT}-{LIVE_PORT + 19}) for the live feed."
    except Exception as exc:
        feed_error = str(exc)
    if feed_error:
        st.warning(f"Live price feed is not running; showing the latest candle close. Details: {feed_error}")

    kind, bucket_min = bar_kind(interval)
    text_color = "#31333f" if st.get_option("theme.base") == "light" else "#fafafa"
    cfg = {
        "symbol": symbol, "interval": interval, "rng": rng, "kind": kind, "bucket_min": bucket_min,
        "port": feed.port if feed else None,
        "refresh_ms": int(REFRESH_SECONDS * 1000),
        "hist_last": hist_last, "prev_close": prev_close, "range_open": range_open,
        "text": text_color,
    }
    # Candles come from Groww's historical API; the browser then moves the last candle (and opens new ones)
    # with every live tick, so the chart behaves like Groww's.
    components.html(
        build_live_html(bars_payload(view), cfg, text_color, f"{disp_name} · {exch}:{sym}",
                        f"{rng} · historical candles: Groww"),
        height=720, scrolling=False,
    )
    st.caption(
        f"{len(view):,} candles · {view.index[0]:%d %b %Y %H:%M} → {view.index[-1]:%d %b %Y %H:%M} IST · "
        "Drag to pan · scroll to zoom · hover for Open / High / Low / Close."
    )

if CANDLE_RELOAD_SECONDS and hasattr(st, "fragment"):
    # Only the candle data is reloaded here (slowly). The live price never goes through Streamlit.
    @st.fragment(run_every=CANDLE_RELOAD_SECONDS)
    def candle_fragment(symbol, interval, rng, rdays, load_days, is_index, disp_name):
        render_market_view(symbol, interval, rng, rdays, load_days, is_index, disp_name)

    candle_fragment(symbol, interval, rng, rdays, load_days, is_index, disp_name)
else:
    render_market_view(symbol, interval, rng, rdays, load_days, is_index, disp_name)