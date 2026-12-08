"""
Trader Dashboard v2  -  Groww-style chart for NSE F&O stocks & indices + strategy triggers + Groww orders
Run:  python -m streamlit run trading_dashboard.py

- Symbol list : NSE's official F&O file (fo_mktlots.csv), downloaded automatically (or upload it in the sidebar)
- Chart       : range buttons (1D 1W 1M 3M 6M 1Y 3Y 5Y ALL), candle size (1m ... 1w), chart type, indicators
- Data        : Groww official API (full history) -> falls back to Yahoo Finance automatically if Groww fails
- Strategies  : built-in + your own in my_strategies.py (template at the bottom of this file)
- Orders      : Groww Trade API, DRY-RUN on by default, always manual (click + confirm)
"""
import io
import os
import re
import runpy
import time
from typing import Dict

import numpy as np
import pandas as pd
import plotly.graph_objects as go
import requests
import streamlit as st
import streamlit.components.v1 as components
from plotly.subplots import make_subplots

try:
    from dotenv import load_dotenv
    load_dotenv()
except ImportError:
    pass

st.set_page_config(page_title="Trader Dashboard", page_icon="📈", layout="wide")

GREEN, RED, GREY = "#00b386", "#eb5b3c", "#9aa0a6"          # Groww-like colours
EXCHANGE = "NSE"
SRC_GROWW = "Groww API (official, full history)"
SRC_YF = "Yahoo Finance"
SRC_TV = "TradingView (tvdatafeed, unofficial)"


def stretch(fn, *a, **k):
    """Full-width widgets that work on old and new Streamlit versions."""
    try:
        return fn(*a, use_container_width=True, **k)
    except TypeError:
        return fn(*a, width="stretch", **k)


# ───────────────────────── Indicators ─────────────────────────
def ema(s, n):
    return s.ewm(span=n, adjust=False).mean()


def rsi(close, n=14):
    d = close.diff()
    up = d.clip(lower=0).ewm(alpha=1 / n, adjust=False).mean()
    dn = (-d.clip(upper=0)).ewm(alpha=1 / n, adjust=False).mean()
    return 100 - 100 / (1 + up / dn.replace(0, np.nan))


def macd(close, fast=12, slow=26, sig=9):
    line = ema(close, fast) - ema(close, slow)
    signal = ema(line, sig)
    return line, signal, line - signal


def atr(df, n=14):
    pc = df["close"].shift()
    tr = pd.concat([df["high"] - df["low"], (df["high"] - pc).abs(), (df["low"] - pc).abs()], axis=1).max(axis=1)
    return tr.ewm(alpha=1 / n, adjust=False).mean()


def heikin_ashi(df):
    c = (df["open"] + df["high"] + df["low"] + df["close"]) / 4
    o = np.empty(len(df))
    o[0] = (df["open"].iloc[0] + df["close"].iloc[0]) / 2
    cv = c.values
    for i in range(1, len(df)):
        o[i] = (o[i - 1] + cv[i - 1]) / 2
    o = pd.Series(o, index=df.index)
    h = pd.concat([df["high"], o, c], axis=1).max(axis=1)
    lo = pd.concat([df["low"], o, c], axis=1).min(axis=1)
    return pd.DataFrame({"open": o, "high": h, "low": lo, "close": c, "volume": df["volume"]})


# ───────────────────────── Strategy registry ─────────────────────────
# A strategy gets an OHLCV DataFrame and returns a Series: +1 = BUY trigger, -1 = SELL trigger, 0 = nothing.
STRATEGIES: Dict[str, dict] = {}


def strategy(name: str, **defaults):
    def deco(fn):
        STRATEGIES[name] = {"fn": fn, "params": defaults}
        return fn
    return deco


@strategy("EMA Crossover", fast=9, slow=21)
def ema_cross(df, fast, slow):
    f, s = ema(df["close"], int(fast)), ema(df["close"], int(slow))
    up = (f > s) & (f.shift() <= s.shift())
    dn = (f < s) & (f.shift() >= s.shift())
    return up.astype(int) - dn.astype(int)


@strategy("RSI Reversal", period=14, oversold=30, overbought=70)
def rsi_reversal(df, period, oversold, overbought):
    r = rsi(df["close"], int(period))
    buy = (r > oversold) & (r.shift() <= oversold)
    sell = (r < overbought) & (r.shift() >= overbought)
    return buy.astype(int) - sell.astype(int)


@strategy("MACD Crossover", fast=12, slow=26, signal=9)
def macd_cross(df, fast, slow, signal):
    line, sig, _ = macd(df["close"], int(fast), int(slow), int(signal))
    up = (line > sig) & (line.shift() <= sig.shift())
    dn = (line < sig) & (line.shift() >= sig.shift())
    return up.astype(int) - dn.astype(int)


@strategy("Supertrend", period=10, multiplier=3.0)
def supertrend(df, period, multiplier):
    a = atr(df, int(period))
    hl2 = (df["high"] + df["low"]) / 2
    ub, lb = (hl2 + multiplier * a).values, (hl2 - multiplier * a).values
    close = df["close"].values
    n = len(df)
    fu, fl, trend = ub.copy(), lb.copy(), np.ones(n, dtype=int)
    for i in range(1, n):
        fu[i] = ub[i] if (ub[i] < fu[i - 1] or close[i - 1] > fu[i - 1]) else fu[i - 1]
        fl[i] = lb[i] if (lb[i] > fl[i - 1] or close[i - 1] < fl[i - 1]) else fl[i - 1]
        if close[i] > fu[i - 1]:
            trend[i] = 1
        elif close[i] < fl[i - 1]:
            trend[i] = -1
        else:
            trend[i] = trend[i - 1]
    d = pd.Series(trend, index=df.index).diff()
    return (d == 2).astype(int) - (d == -2).astype(int)


_custom = os.path.join(os.path.dirname(os.path.abspath(__file__)), "my_strategies.py")
if os.path.exists(_custom):
    try:
        runpy.run_path(_custom, init_globals={"strategy": strategy, "ema": ema, "rsi": rsi,
                                              "macd": macd, "atr": atr, "pd": pd, "np": np})
    except Exception as e:
        st.sidebar.error(f"my_strategies.py failed to load: {e}")

# ───────────────────────── NSE F&O universe ─────────────────────────
NSE_FO_URL = "https://nsearchives.nseindia.com/content/fo/fo_mktlots.csv"
INDEX_SYMBOLS = ["NIFTY", "BANKNIFTY", "FINNIFTY", "MIDCPNIFTY", "NIFTYNXT50"]
INDEX_NAMES = {"NIFTY": "Nifty 50", "BANKNIFTY": "Nifty Bank", "FINNIFTY": "Nifty Financial Services",
               "MIDCPNIFTY": "Nifty Midcap Select", "NIFTYNXT50": "Nifty Next 50"}
# Symbol names differ per provider. If an index shows no data, adjust the name here.
YF_INDEX = {"NIFTY": "^NSEI", "BANKNIFTY": "^NSEBANK", "FINNIFTY": "NIFTY_FIN_SERVICE.NS",
            "MIDCPNIFTY": "NIFTY_MID_SELECT.NS", "NIFTYNXT50": "^NSMIDCP"}
GROWW_INDEX = {s: f"NSE-{s}" for s in INDEX_SYMBOLS}
TV_INDEX = {"FINNIFTY": "CNXFINANCE", "MIDCPNIFTY": "NIFTY_MID_SELECT", "NIFTYNXT50": "NIFTYJR"}
FALLBACK_STOCKS = ["RELIANCE", "TCS", "INFY", "HDFCBANK", "ICICIBANK", "SBIN", "AXISBANK", "KOTAKBANK", "LT", "ITC",
                   "HINDUNILVR", "BHARTIARTL", "MARUTI", "M&M", "TATASTEEL", "SUNPHARMA", "BAJFINANCE", "BAJAJFINSV",
                   "ASIANPAINT", "TITAN", "ULTRACEMCO", "NTPC", "POWERGRID", "ONGC", "COALINDIA", "ADANIENT",
                   "ADANIPORTS", "WIPRO", "HCLTECH", "TECHM", "JSWSTEEL", "HINDALCO", "DRREDDY", "CIPLA", "EICHERMOT",
                   "HEROMOTOCO", "BAJAJ-AUTO", "INDUSINDBK", "BPCL", "GRASIM", "DIVISLAB", "APOLLOHOSP", "SBILIFE",
                   "HDFCLIFE", "TRENT", "VEDL", "PNB", "BANKBARODA", "DLF", "HAL", "BEL"]


def parse_fo_csv(text: str) -> pd.DataFrame:
    raw = pd.read_csv(io.StringIO(text), skipinitialspace=True)
    raw.columns = [str(c).strip() for c in raw.columns]
    cols = list(raw.columns)                      # UNDERLYING, SYMBOL, <current month lot>, ...
    df = raw[[cols[0], cols[1], cols[2]]].copy()
    df.columns = ["name", "symbol", "lot"]
    for c in ("name", "symbol"):
        df[c] = df[c].fillna("").astype(str).str.strip()
    df = df[~df["symbol"].str.upper().isin(["", "NAN", "SYMBOL"])]
    df["lot"] = pd.to_numeric(df["lot"].astype(str).str.strip(), errors="coerce")
    df["type"] = np.where(df["symbol"].isin(INDEX_SYMBOLS), "Index", "Stock")
    return df.drop_duplicates("symbol").reset_index(drop=True)


@st.cache_data(ttl=6 * 3600, show_spinner="Loading NSE F&O list…")
def fno_universe(uploaded_text: str = ""):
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
        return df, "NSE (live download)"
    except Exception:
        if os.path.exists(cache):
            try:
                with open(cache, encoding="utf-8") as f:
                    return parse_fo_csv(f.read()), "NSE (last saved copy)"
            except Exception:
                pass
    syms = INDEX_SYMBOLS + FALLBACK_STOCKS
    fb = pd.DataFrame({"symbol": syms})
    fb["name"] = fb["symbol"].map(INDEX_NAMES).fillna(fb["symbol"])
    fb["lot"] = np.nan
    fb["type"] = np.where(fb["symbol"].isin(INDEX_SYMBOLS), "Index", "Stock")
    return fb, "built-in fallback list (NSE download failed - upload fo_mktlots.csv in the sidebar)"


# ───────────────────────── Market data ─────────────────────────
# interval -> (native interval to download, pandas resample rule or None)
BASE = {"1m": ("1m", None), "5m": ("5m", None), "15m": ("15m", None), "30m": ("15m", "30min"),
        "1h": ("1h", None), "1d": ("1d", None), "1w": ("1d", "W-FRI")}
INTERVALS = list(BASE)
BARS_PER_DAY = {"1m": 375, "5m": 75, "15m": 25, "30m": 12, "1h": 7, "1d": 1, "1w": 0.2}
YF_LIMIT_DAYS = {"1m": 6, "5m": 58, "15m": 58, "1h": 700, "1d": None}      # Yahoo's intraday history limits
GROWW_CHUNK_DAYS = {"1m": 30, "5m": 30, "15m": 90, "1h": 180, "1d": 180}   # Groww's max duration per request
GROWW_INTERVALS = {"1m": "CANDLE_INTERVAL_MIN_1", "5m": "CANDLE_INTERVAL_MIN_5", "15m": "CANDLE_INTERVAL_MIN_15",
                   "1h": "CANDLE_INTERVAL_HOUR_1", "1d": "CANDLE_INTERVAL_DAY"}
# range -> (days to show, days to load incl. warm-up for strategies, default candle size)
RANGES = {"1D": (1, 6, "1m"), "1W": (7, 14, "5m"), "1M": (30, 60, "15m"), "3M": (91, 150, "1h"),
          "6M": (182, 300, "1d"), "1Y": (365, 600, "1d"), "3Y": (1095, 1500, "1d"), "5Y": (1825, 2300, "1d"),
          "ALL": (None, None, "1w")}
OHLCV = ["open", "high", "low", "close", "volume"]


def resample_ohlc(df, rule):
    kw = {"offset": "15min"} if rule.endswith("min") else {"closed": "right", "label": "right"}
    out = df.resample(rule, **kw).agg({"open": "first", "high": "max", "low": "min", "close": "last", "volume": "sum"})
    return out.dropna(subset=["close"])


def load_yahoo(symbol, base, days, is_index):
    import yfinance as yf
    t = YF_INDEX.get(symbol, symbol + ".NS") if is_index else symbol + ".NS"
    d = days or 365 * 30
    if YF_LIMIT_DAYS[base]:
        d = min(d, YF_LIMIT_DAYS[base])
    start = (pd.Timestamp.now() - pd.Timedelta(days=d)).strftime("%Y-%m-%d")
    df = yf.download(t, start=start, interval=base, auto_adjust=False, progress=False)
    if isinstance(df.columns, pd.MultiIndex):
        df.columns = df.columns.get_level_values(0)
    df = df.rename(columns=str.lower)[OHLCV].dropna(subset=["close"])
    if df.index.tz is not None:
        df.index = df.index.tz_convert("Asia/Kolkata").tz_localize(None)
    return df


def load_tv(symbol, base, days, is_index):
    from tvDatafeed import Interval, TvDatafeed
    imap = {"1m": Interval.in_1_minute, "5m": Interval.in_5_minute, "15m": Interval.in_15_minute,
            "1h": Interval.in_1_hour, "1d": Interval.in_daily}
    n = min(5000, int((days or 2500) * 5 / 7 * BARS_PER_DAY[base]) + 50)
    s = TV_INDEX.get(symbol, symbol) if is_index else symbol.replace("&", "_").replace("-", "_")
    df = TvDatafeed().get_hist(symbol=s, exchange=EXCHANGE, interval=imap[base], n_bars=n)
    return df[OHLCV].dropna(subset=["close"])


def fetch_groww_candles(symbol, base, start, end, is_index):
    g = groww_client()
    const = getattr(g, GROWW_INTERVALS[base], None)
    if const is None:
        avail = ", ".join(a for a in dir(g) if a.startswith("CANDLE_INTERVAL"))
        raise RuntimeError(f"Candle-interval constant not found in your growwapi version. Available: {avail}")
    gsym = GROWW_INDEX.get(symbol, f"NSE-{symbol}") if is_index else f"NSE-{symbol}"
    fmt, rows, cur = "%Y-%m-%d %H:%M:%S", [], start
    step = pd.Timedelta(days=GROWW_CHUNK_DAYS[base] - 1)
    while cur < end:
        nxt = min(cur + step, end)
        resp = g.get_historical_candles(exchange=g.EXCHANGE_NSE, segment=g.SEGMENT_CASH, groww_symbol=gsym,
                                        start_time=cur.strftime(fmt), end_time=nxt.strftime(fmt), candle_interval=const)
        rows += (resp or {}).get("candles") or []
        cur = nxt + pd.Timedelta(seconds=1)
        time.sleep(0.25)
    if not rows:
        return pd.DataFrame(columns=OHLCV, index=pd.DatetimeIndex([]), dtype=float)
    df = pd.DataFrame([r[:6] for r in rows], columns=["ts"] + OHLCV)
    if pd.api.types.is_numeric_dtype(df["ts"]):
        df["ts"] = pd.to_datetime(df["ts"], unit="s", utc=True).dt.tz_convert("Asia/Kolkata").dt.tz_localize(None)
    else:
        df["ts"] = pd.to_datetime(df["ts"])
    df = df.set_index("ts").sort_index().apply(pd.to_numeric, errors="coerce")
    df["volume"] = df["volume"].fillna(0)
    return df[~df.index.duplicated(keep="last")].dropna(subset=["close"])


def load_groww(symbol, base, days, is_index):
    """Downloads once into ./data_cache, afterwards only fetches the missing recent candles."""
    now = pd.Timestamp.now(tz="Asia/Kolkata").tz_localize(None)
    start = pd.Timestamp("2020-01-01") if days is None else (now - pd.Timedelta(days=days)).normalize()
    os.makedirs("data_cache", exist_ok=True)
    path = os.path.join("data_cache", f"NSE_{re.sub(r'[^A-Za-z0-9_-]', '_', symbol)}_{base}.csv")
    cached = pd.read_csv(path, index_col=0, parse_dates=True) if os.path.exists(path) else pd.DataFrame()
    fetch_from = start
    if len(cached) and cached.index.min() <= start + pd.Timedelta(days=5):
        fetch_from = cached.index.max()
    new = fetch_groww_candles(symbol, base, fetch_from, now, is_index)
    df = pd.concat([cached, new]) if len(cached) else new
    df = df[~df.index.duplicated(keep="last")].sort_index()
    if len(df):
        df.to_csv(path)
    return df[df.index >= start]


@st.cache_data(ttl=60, show_spinner="Fetching data (the first Groww download can take a while)…")
def load_data(source, symbol, interval, days, is_index):
    base, rule = BASE[interval]
    if source == SRC_GROWW:
        df = load_groww(symbol, base, days, is_index)
    elif source == SRC_TV:
        df = load_tv(symbol, base, days, is_index)
    else:
        df = load_yahoo(symbol, base, days, is_index)
    if rule and len(df):
        df = resample_ohlc(df, rule)
    return df


def get_data(source, symbol, interval, days, is_index):
    """Returns (df, source_used, warning). Falls back to Yahoo if Groww / TradingView fail."""
    try:
        df = load_data(source, symbol, interval, days, is_index)
        if df.empty:
            raise ValueError("no candles returned")
        return df, source, None
    except Exception as first:
        if source == SRC_YF:
            raise
        try:
            df = load_data(SRC_YF, symbol, interval, days, is_index)
            if df.empty:
                raise ValueError("no candles returned")
            return df, SRC_YF, f"{source.split(' (')[0]} failed ({first}) — showing Yahoo Finance data instead."
        except Exception:
            raise first


def tv_symbol(symbol, is_index):
    return TV_INDEX.get(symbol, symbol) if is_index else symbol.replace("&", "_").replace("-", "_")


@st.cache_data(ttl=60, show_spinner=False)
def tv_analysis(symbol, interval):
    from tradingview_ta import Interval, TA_Handler
    m = {"1m": Interval.INTERVAL_1_MINUTE, "5m": Interval.INTERVAL_5_MINUTES, "15m": Interval.INTERVAL_15_MINUTES,
         "30m": Interval.INTERVAL_30_MINUTES, "1h": Interval.INTERVAL_1_HOUR, "1d": Interval.INTERVAL_1_DAY,
         "1w": Interval.INTERVAL_1_WEEK}
    a = TA_Handler(symbol=symbol, screener="india", exchange=EXCHANGE, interval=m[interval]).get_analysis()
    return a.summary, a.oscillators, a.moving_averages


# ───────────────────────── Backtest (rough, long-only) ─────────────────────────
def backtest(df, sig, cost_pct=0.05):
    state = sig.replace(0, np.nan).ffill().fillna(-1)
    pos = (state == 1).astype(int).shift(1).fillna(0)
    ret = df["close"].pct_change().fillna(0) * pos
    ret -= pos.diff().abs().fillna(0) * cost_pct / 100
    equity = (1 + ret).cumprod()
    trades, entry = [], None
    closes, sg = df["close"].values, sig.values
    for i in range(len(sg)):
        if sg[i] == 1 and entry is None:
            entry = closes[i]
        elif sg[i] == -1 and entry is not None:
            trades.append(closes[i] / entry - 1)
            entry = None
    trades = np.array(trades)
    return {"equity": equity, "buy_hold": df["close"] / df["close"].iloc[0],
            "Total return %": (equity.iloc[-1] - 1) * 100,
            "Buy & hold %": (df["close"].iloc[-1] / df["close"].iloc[0] - 1) * 100,
            "Closed trades": len(trades),
            "Win rate %": (trades > 0).mean() * 100 if len(trades) else 0.0,
            "Max drawdown %": (equity / equity.cummax() - 1).min() * 100}


# ───────────────────────── Chart ─────────────────────────
def build_chart(df, sig, vs, interval, chart_type, overlays, panels, show_signals):
    """df/sig = full loaded history (indicators warm up on it); vs = first timestamp to display."""
    src = heikin_ashi(df) if chart_type == "Heikin Ashi" else df
    p = src[src.index >= vs]
    real = df[df.index >= vs]
    heights = ([0.62] + [0.38 / len(panels)] * len(panels)) if panels else [1.0]
    fig = make_subplots(rows=1 + len(panels), cols=1, shared_xaxes=True, vertical_spacing=0.025, row_heights=heights)
    up = real["close"].iloc[-1] >= real["close"].iloc[0]
    line_col = GREEN if up else RED

    if chart_type in ("Candles", "Heikin Ashi"):
        fig.add_trace(go.Candlestick(x=p.index, open=p["open"], high=p["high"], low=p["low"], close=p["close"], name="Price",
                                     increasing=dict(line=dict(color=GREEN), fillcolor=GREEN),
                                     decreasing=dict(line=dict(color=RED), fillcolor=RED)), 1, 1)
    elif chart_type == "OHLC bars":
        fig.add_trace(go.Ohlc(x=p.index, open=p["open"], high=p["high"], low=p["low"], close=p["close"], name="Price",
                              increasing_line_color=GREEN, decreasing_line_color=RED), 1, 1)
    else:
        area = chart_type == "Area"
        fig.add_trace(go.Scatter(x=real.index, y=real["close"], mode="lines", name="Price", line=dict(color=line_col, width=2),
                                 fill="tozeroy" if area else None,
                                 fillcolor=("rgba(0,179,134,0.15)" if up else "rgba(235,91,60,0.15)") if area else None), 1, 1)
        if area:
            lo, hi = real["close"].min(), real["close"].max()
            pad = (hi - lo) * 0.08 or hi * 0.01
            fig.update_yaxes(range=[lo - pad, hi + pad], row=1, col=1)

    calc = {"EMA 20": ("#f5a623", lambda: ema(df["close"], 20)), "EMA 50": ("#4a90e2", lambda: ema(df["close"], 50)),
            "SMA 200": ("#e040fb", lambda: df["close"].rolling(200).mean())}
    for k in overlays:
        if k in calc:
            s = calc[k][1]()
            s = s[s.index >= vs]
            fig.add_trace(go.Scatter(x=s.index, y=s, name=k, mode="lines", line=dict(width=1.2, color=calc[k][0])), 1, 1)
    if "Bollinger" in overlays:
        mid, sd = df["close"].rolling(20).mean(), df["close"].rolling(20).std()
        for nm, s in (("BB upper", mid + 2 * sd), ("BB lower", mid - 2 * sd)):
            s = s[s.index >= vs]
            fig.add_trace(go.Scatter(x=s.index, y=s, name=nm, mode="lines", line=dict(width=1, color="#888", dash="dot")), 1, 1)
    if "VWAP" in overlays and interval not in ("1d", "1w"):
        tp = (df["high"] + df["low"] + df["close"]) / 3
        day = df.index.normalize()
        v = (tp * df["volume"]).groupby(day).cumsum() / df["volume"].groupby(day).cumsum().replace(0, np.nan)
        v = v[v.index >= vs]
        fig.add_trace(go.Scatter(x=v.index, y=v, name="VWAP", mode="lines", line=dict(width=1.3, color="#26c6da")), 1, 1)

    if show_signals:
        s = sig[sig.index >= vs]
        b, sl = (s == 1).values, (s == -1).values
        fig.add_trace(go.Scatter(x=real.index[b], y=real["low"].values[b] * 0.997, mode="markers", name="BUY",
                                 marker=dict(symbol="triangle-up", size=13, color="#00e676")), 1, 1)
        fig.add_trace(go.Scatter(x=real.index[sl], y=real["high"].values[sl] * 1.003, mode="markers", name="SELL",
                                 marker=dict(symbol="triangle-down", size=13, color="#ff5252")), 1, 1)

    row = 2
    for pn in panels:
        if pn == "Volume":
            cols = np.where(real["close"] >= real["open"], GREEN, RED)
            fig.add_trace(go.Bar(x=real.index, y=real["volume"], marker_color=cols, name="Volume"), row, 1)
        elif pn == "RSI":
            s = rsi(df["close"])
            s = s[s.index >= vs]
            fig.add_trace(go.Scatter(x=s.index, y=s, name="RSI 14", mode="lines", line=dict(color="#ab47bc", width=1.2)), row, 1)
            for lvl in (30, 70):
                fig.add_hline(y=lvl, line_dash="dot", line_color="gray", line_width=1, row=row, col=1)
        elif pn == "MACD":
            line, signal, hist = macd(df["close"])
            line, signal, hist = (x[x.index >= vs] for x in (line, signal, hist))
            fig.add_trace(go.Bar(x=hist.index, y=hist, name="MACD hist", marker_color=np.where(hist >= 0, GREEN, RED)), row, 1)
            fig.add_trace(go.Scatter(x=line.index, y=line, name="MACD", mode="lines", line=dict(color="#4a90e2", width=1.2)), row, 1)
            fig.add_trace(go.Scatter(x=signal.index, y=signal, name="Signal", mode="lines", line=dict(color="#f5a623", width=1.2)), row, 1)
        row += 1

    last = real["close"].iloc[-1]
    fig.add_hline(y=last, line_dash="dot", line_color=line_col, line_width=1, row=1, col=1,
                  annotation_text=f"{last:,.2f}", annotation_position="right", annotation_font_color=line_col)

    # Hide non-trading time so there are no empty gaps (weekends, holidays, nights)
    rb = []
    if interval != "1w":
        present = pd.DatetimeIndex(real.index.normalize().unique())
        missing = pd.date_range(present.min(), present.max(), freq="D").difference(present)
        if len(missing):
            rb.append(dict(values=[d.strftime("%Y-%m-%d") for d in missing]))
    if interval not in ("1d", "1w"):
        rb.append(dict(bounds=[15.5, 9.25], pattern="hour"))        # NSE 09:15-15:30 IST
    fig.update_xaxes(rangebreaks=rb, showspikes=True, spikemode="across", spikesnap="cursor",
                     spikethickness=1, spikecolor="#888", showgrid=False, rangeslider_visible=False)
    fig.update_yaxes(side="right", showspikes=True, spikethickness=1, spikecolor="#888", gridcolor="rgba(128,128,128,0.15)")
    fig.update_layout(template="plotly_dark", paper_bgcolor="rgba(0,0,0,0)", plot_bgcolor="rgba(0,0,0,0)",
                      height=470 + 140 * len(panels), dragmode="pan", hovermode="x unified",
                      margin=dict(l=8, r=70, t=10, b=10), legend=dict(orientation="h", y=1.03, x=0))
    return fig


PLOT_CONFIG = {"scrollZoom": True, "displaylogo": False,
               "modeBarButtonsToAdd": ["drawline", "drawopenpath", "drawrect", "eraseshape"]}


def tv_widget(symbol, interval, height=650):
    iv = {"1m": "1", "5m": "5", "15m": "15", "30m": "30", "1h": "60", "1d": "D", "1w": "W"}[interval]
    html = f"""
    <div style="height:{height}px;width:100%"><div id="tv_chart" style="height:100%"></div>
    <script src="https://s3.tradingview.com/tv.js"></script>
    <script>new TradingView.widget({{autosize:true,symbol:"{EXCHANGE}:{symbol}",interval:"{iv}",
    timezone:"Asia/Kolkata",theme:"dark",style:"1",locale:"en",allow_symbol_change:true,
    studies:["RSI@tv-basicstudies","MACD@tv-basicstudies"],container_id:"tv_chart"}});</script></div>"""
    components.html(html, height=height)


def fmt_vol(v):
    for unit, d in (("Cr", 1e7), ("L", 1e5), ("K", 1e3)):
        if v >= d:
            return f"{v / d:.2f} {unit}"
    return f"{int(v)}"


# ───────────────────────── Alerts & Groww ─────────────────────────
def notify(msg):
    st.toast(msg, icon="🔔")
    tok, chat = os.getenv("TELEGRAM_BOT_TOKEN"), os.getenv("TELEGRAM_CHAT_ID")
    if tok and chat:
        try:
            requests.post(f"https://api.telegram.org/bot{tok}/sendMessage", data={"chat_id": chat, "text": msg}, timeout=5)
        except requests.RequestException:
            pass


@st.cache_resource(show_spinner=False)
def groww_client():
    from growwapi import GrowwAPI
    key, secret, token = os.getenv("GROWW_API_KEY"), os.getenv("GROWW_API_SECRET"), os.getenv("GROWW_API_TOKEN")
    if key and secret:
        try:
            import pyotp
            clean = secret.strip().strip("\"'").replace(" ", "").upper()
            token = GrowwAPI.get_access_token(key.strip().strip("\"'"), pyotp.TOTP(clean).now())
        except Exception as e:
            if not token:
                raise RuntimeError(
                    f"Groww TOTP login failed ({e}). GROWW_API_SECRET must be the TOTP secret "
                    "(only letters A-Z and digits 2-7, no spaces or quotes). "
                    "Alternatively set GROWW_API_TOKEN and remove the key/secret lines.") from e
    if not token:
        raise RuntimeError("Set GROWW_API_TOKEN, or GROWW_API_KEY + GROWW_API_SECRET, in your .env file.")
    return GrowwAPI(token)


# ───────────────────────── Sidebar ─────────────────────────
st.sidebar.title("📈 Trader Dashboard")
source = st.sidebar.selectbox("Data source", [SRC_GROWW, SRC_YF, SRC_TV])

with st.sidebar.expander("F&O list (NSE)"):
    up_file = st.file_uploader("Upload fo_mktlots.csv (optional)", type="csv")
uni, uni_src = fno_universe(up_file.getvalue().decode("utf-8", "ignore") if up_file else "")
st.sidebar.caption(f"{len(uni)} F&O symbols · source: {uni_src}")

kind = st.sidebar.radio("Universe", ["All F&O", "Indices", "Stocks"], horizontal=True)
pool = uni if kind == "All F&O" else uni[uni["type"] == ("Index" if kind == "Indices" else "Stock")]
labels = {r.symbol: f"{r.symbol} — {r.name}" + (f" · lot {int(r.lot)}" if pd.notna(r.lot) else "")
          for r in pool.itertuples()}
opts = list(labels)
symbol = st.sidebar.selectbox("Symbol (type to search)", opts, index=opts.index("NIFTY") if "NIFTY" in opts else 0,
                              format_func=lambda s: labels[s])
custom = st.sidebar.text_input("…or type any NSE symbol").strip().upper()
if custom:
    symbol = custom
is_index = symbol in INDEX_SYMBOLS
meta = uni[uni["symbol"] == symbol]
disp_name = meta["name"].iloc[0] if len(meta) else symbol
lot = meta["lot"].iloc[0] if len(meta) else np.nan

st.sidebar.divider()
strat_name = st.sidebar.selectbox("Strategy", list(STRATEGIES))
params = {}
for k, v in STRATEGIES[strat_name]["params"].items():
    params[k] = st.sidebar.number_input(k, value=v, step=0.5 if isinstance(v, float) else 1)
show_signals = st.sidebar.checkbox("Show BUY/SELL markers on chart", value=True)

st.sidebar.divider()
wl_default = [s for s in ["NIFTY", "BANKNIFTY", "RELIANCE", "TCS", "INFY", "HDFCBANK", "SBIN"] if s in set(uni["symbol"])]
watchlist = st.sidebar.multiselect("Watchlist", list(uni["symbol"]), default=wl_default)
refresh = st.sidebar.slider("Auto-refresh (seconds, 0 = off)", 0, 300, 0, step=15)
if refresh:
    try:
        from streamlit_autorefresh import st_autorefresh
        st_autorefresh(interval=refresh * 1000, key="auto")
    except ImportError:
        st.sidebar.warning("pip install streamlit-autorefresh")

# ───────────────────────── Main: header + Groww-style controls ─────────────────────────
header_box = st.container()

rng = st.radio("Range", list(RANGES), index=list(RANGES).index("6M"), horizontal=True, label_visibility="collapsed", key="rng")
rdays, ldays, default_iv = RANGES[rng]
c1, c2, c3, c4 = st.columns([1, 1.2, 2.2, 2])
interval = c1.selectbox("Candle size", INTERVALS, index=INTERVALS.index(default_iv), key=f"iv_{rng}")
chart_type = c2.selectbox("Chart type", ["Candles", "Line", "Area", "Heikin Ashi", "OHLC bars"])
overlays = c3.multiselect("Overlays", ["EMA 20", "EMA 50", "SMA 200", "Bollinger", "VWAP"], default=["EMA 20", "EMA 50"])
panels = c4.multiselect("Panels", ["Volume", "RSI", "MACD"], default=["Volume"])

# days to load = what is shown + warm-up so strategies/indicators have ~250 candles
load_days = None if rdays is None else max(ldays, int(250 / BARS_PER_DAY[interval] * 1.5) + 1)
if source == SRC_YF and YF_LIMIT_DAYS[BASE[interval][0]] and (load_days is None or load_days > YF_LIMIT_DAYS[BASE[interval][0]]):
    st.caption(f"Yahoo Finance only provides the last ~{YF_LIMIT_DAYS[BASE[interval][0]]} days of {BASE[interval][0]} candles. "
               "Use the Groww source for longer intraday history.")

try:
    df, used_src, warn = get_data(source, symbol, interval, load_days, is_index)
except Exception as e:
    st.error(f"Could not load data for {EXCHANGE}:{symbol} — {e}")
    st.stop()
if warn:
    st.warning(warn)

# slice for the selected range
last_ts = df.index[-1]
if rng == "1D":
    view = df[df.index.normalize() == last_ts.normalize()]
elif rdays:
    view = df[df.index >= last_ts - pd.Timedelta(days=rdays)]
else:
    view = df
vs = view.index[0]
if chart_type in ("Candles", "Heikin Ashi", "OHLC bars") and len(view) > 6000:
    chart_type = "Line"
    st.caption("More than 6,000 candles in view — switched to a line chart for speed. Pick a larger candle size for candles.")

sig = STRATEGIES[strat_name]["fn"](df, **params).fillna(0).astype(int)
events = sig[sig != 0]

# Header like the Groww app
d = df.index.normalize()
today = df[d == d[-1]]
prev = df[d < d[-1]]
prev_close = prev["close"].iloc[-1] if len(prev) else today["open"].iloc[0]
last = df["close"].iloc[-1]
chg, pct = last - prev_close, (last / prev_close - 1) * 100
rchg, rpct = last - view["open"].iloc[0], (last / view["open"].iloc[0] - 1) * 100
col, rcol = (GREEN if chg >= 0 else RED), (GREEN if rchg >= 0 else RED)
with header_box:
    st.markdown(
        f"<div style='color:{GREY};font-size:15px'>{disp_name} · {EXCHANGE}:{symbol}"
        f"{'' if pd.isna(lot) else f' · lot size {int(lot)}'}</div>"
        f"<div><span style='font-size:40px;font-weight:700'>₹{last:,.2f}</span> "
        f"<span style='color:{col};font-size:19px;font-weight:600'>{chg:+,.2f} ({pct:+.2f}%)</span> "
        f"<span style='color:{GREY}'>latest session</span></div>"
        f"<div style='color:{rcol};font-size:15px'>{rchg:+,.2f} ({rpct:+.2f}%) <span style='color:{GREY}'>{rng}</span>"
        f" <span style='color:{GREY}'>· {len(df):,} candles loaded · data: {used_src.split(' (')[0]}</span></div>",
        unsafe_allow_html=True)

# Latest trigger banner
if len(events):
    ts, side = events.index[-1], events.iloc[-1]
    bars_ago = len(df) - 1 - df.index.get_loc(ts)
    msg = (f"{'BUY' if side == 1 else 'SELL'} trigger · {strat_name} · {symbol} @ ₹{df['close'].loc[ts]:,.2f} "
           f"· {ts} · {interval} candles · {bars_ago} bar(s) ago")
    (st.success if side == 1 else st.error)(f"**{msg}**")
    key = f"{symbol}|{strat_name}|{interval}|{ts}"
    if bars_ago <= 1 and key not in st.session_state.setdefault("alerted", set()):
        st.session_state["alerted"].add(key)
        notify(msg)
else:
    st.info(f"No {strat_name} trigger in the loaded history ({interval} candles).")

tab_chart, tab_tv, tab_scan, tab_bt, tab_trade, tab_port = st.tabs(
    ["📊 Chart", "🖥 TradingView chart", "🔎 Scanner", "🧪 Backtest", "💰 Trade on Groww", "📂 Portfolio"])

with tab_chart:
    fig = build_chart(df, sig, vs, interval, chart_type, overlays, panels, show_signals)
    stretch(st.plotly_chart, fig, config=PLOT_CONFIG)
    st.caption("Drag to pan · scroll to zoom · hover for Open/High/Low/Close · use the chart toolbar to draw trend lines.")
    t = today
    s1, s2, s3, s4, s5, s6 = st.columns(6)
    s1.metric("Open", f"₹{t['open'].iloc[0]:,.2f}")
    s2.metric("High", f"₹{t['high'].max():,.2f}")
    s3.metric("Low", f"₹{t['low'].min():,.2f}")
    s4.metric("Prev. close", f"₹{prev_close:,.2f}")
    s5.metric("Volume", fmt_vol(t["volume"].sum()) if t["volume"].sum() else "—")
    s6.metric("Lot size", "—" if pd.isna(lot) else f"{int(lot)}")
    try:
        summ, osc, ma = tv_analysis(tv_symbol(symbol, is_index), interval)
        st.subheader("TradingView technical rating")
        a, b, c = st.columns(3)
        for colm, title, dd in ((a, "Overall", summ), (b, "Oscillators", osc), (c, "Moving averages", ma)):
            colm.metric(title, dd["RECOMMENDATION"].replace("_", " "), f"B {dd['BUY']} · N {dd['NEUTRAL']} · S {dd['SELL']}", delta_color="off")
    except Exception as e:
        st.caption(f"TradingView rating unavailable ({e}).")

with tab_tv:
    tv_widget(tv_symbol(symbol, is_index), interval)
    st.caption("Embedded TradingView widget (display only).")

with tab_scan:
    scope = st.radio("Scan", ["My watchlist", "All F&O stocks", "All F&O (stocks + indices)"], horizontal=True)
    syms = (watchlist if scope == "My watchlist" else
            list(uni[uni["type"] == "Stock"]["symbol"]) if scope == "All F&O stocks" else list(uni["symbol"]))
    st.write(f"Latest **{strat_name}** trigger on **{interval}** candles for {len(syms)} symbols. "
             "Scanning many symbols is slow the first time (data is cached afterwards).")
    if st.button("Run scan"):
        rows, bar = [], st.progress(0.0)
        for i, s in enumerate(syms):
            try:
                idx = s in INDEX_SYMBOLS
                dd, _, _ = get_data(source, s, interval, load_days, idx)
                g = STRATEGIES[strat_name]["fn"](dd, **params).fillna(0).astype(int)
                ev = g[g != 0]
                row = {"Symbol": s, "Last": round(dd["close"].iloc[-1], 2),
                       "Chg %": round((dd["close"].iloc[-1] / dd["close"].iloc[-2] - 1) * 100, 2) if len(dd) > 1 else None,
                       "Trigger": "—"}
                if len(ev):
                    t_ = ev.index[-1]
                    row.update({"Trigger": "BUY" if ev.iloc[-1] == 1 else "SELL", "At price": round(dd["close"].loc[t_], 2),
                                "When": t_, "Bars ago": len(dd) - 1 - dd.index.get_loc(t_)})
                rows.append(row)
            except Exception as e:
                rows.append({"Symbol": s, "Trigger": f"error: {str(e)[:60]}"})
            bar.progress((i + 1) / len(syms))
        st.session_state["scan"] = pd.DataFrame(rows)
    if "scan" in st.session_state:
        res = st.session_state["scan"]
        only = st.checkbox("Only show BUY/SELL triggers", value=False)
        stretch(st.dataframe, res[res["Trigger"].isin(["BUY", "SELL"])] if only else res, hide_index=True)

with tab_bt:
    cost = st.number_input("Cost per side (%)", value=0.05, step=0.01)
    r = backtest(df, sig, cost)
    for colm, k in zip(st.columns(5), ["Total return %", "Buy & hold %", "Closed trades", "Win rate %", "Max drawdown %"]):
        colm.metric(k, f"{r[k]:.2f}" if isinstance(r[k], float) else r[k])
    f = go.Figure()
    f.add_trace(go.Scatter(x=df.index, y=r["equity"], name="Strategy"))
    f.add_trace(go.Scatter(x=df.index, y=r["buy_hold"], name="Buy & hold"))
    f.update_layout(template="plotly_dark", height=420, margin=dict(l=10, r=10, t=20, b=10))
    stretch(st.plotly_chart, f)
    st.caption("Rough check only: long-only, uses ALL loaded candles, enters/exits at the signal candle's close, no slippage or taxes.")

with tab_trade:
    if is_index:
        st.info("An index can't be bought directly. Trading index/stock F&O contracts (futures & options) is not built into this "
                "dashboard yet — this panel only places normal NSE cash-market orders for stocks.")
    else:
        st.warning("Cash-market orders only (not futures/options). Orders are manual. DRY-RUN is on by default.")
        dry = st.toggle("Dry-run (don't send to Groww)", value=True)
        a, b, c = st.columns(3)
        side = a.radio("Side", ["BUY", "SELL"], index=0 if not len(events) or events.iloc[-1] == 1 else 1, horizontal=True)
        qty = b.number_input("Quantity", min_value=1, value=1, step=1)
        product = c.selectbox("Product", ["Delivery (CNC)", "Intraday (MIS)"])
        d1, d2 = st.columns(2)
        otype = d1.selectbox("Order type", ["MARKET", "LIMIT"])
        limit_px = d2.number_input("Limit price", value=float(round(last, 2)), disabled=otype == "MARKET")
        max_qty = int(os.getenv("MAX_ORDER_QTY", "100"))
        st.write(f"**{side} {qty} × {EXCHANGE}:{symbol}** · {otype} · {product} · approx. ₹{qty * (limit_px if otype == 'LIMIT' else last):,.0f}")
        confirm = st.checkbox("I have reviewed this order")
        if st.button("Place order", type="primary", disabled=not confirm):
            if qty > max_qty:
                st.error(f"Quantity above your safety cap ({max_qty}). Raise MAX_ORDER_QTY in .env if intended.")
            elif dry:
                st.success("DRY-RUN: order NOT sent.")
            else:
                try:
                    g = groww_client()
                    kw = dict(trading_symbol=symbol, quantity=int(qty), validity=g.VALIDITY_DAY, exchange=g.EXCHANGE_NSE,
                              segment=g.SEGMENT_CASH,
                              product=g.PRODUCT_CNC if product.startswith("Delivery") else g.PRODUCT_MIS,
                              order_type=g.ORDER_TYPE_MARKET if otype == "MARKET" else g.ORDER_TYPE_LIMIT,
                              transaction_type=g.TRANSACTION_TYPE_BUY if side == "BUY" else g.TRANSACTION_TYPE_SELL)
                    if otype == "LIMIT":
                        kw["price"] = float(limit_px)
                    st.json(g.place_order(**kw))
                except Exception as e:
                    st.error(f"Order failed: {e}")

with tab_port:
    if st.button("Load holdings & positions from Groww"):
        try:
            g = groww_client()
            st.subheader("Holdings")
            st.json(g.get_holdings_for_user())
            st.subheader("Positions")
            st.json(g.get_positions_for_user())
        except Exception as e:
            st.error(f"Could not load portfolio: {e}")

# ───────────────────────── Template for my_strategies.py ─────────────────────────
# Create my_strategies.py next to this script:
#
#   @strategy("Breakout 20", lookback=20, vol_mult=1.5)
#   def breakout(df, lookback, vol_mult):
#       hh = df["high"].rolling(int(lookback)).max().shift()
#       ll = df["low"].rolling(int(lookback)).min().shift()
#       vol_ok = df["volume"] > df["volume"].rolling(int(lookback)).mean() * vol_mult
#       buy  = (df["close"] > hh) & vol_ok
#       sell = df["close"] < ll
#       return buy.astype(int) - sell.astype(int)     # +1 buy, -1 sell, 0 nothing
#
# `strategy`, `ema`, `rsi`, `macd`, `atr`, `pd`, `np` are available inside that file.