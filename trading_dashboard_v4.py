"""
NSE F&O chart (Groww style)
Run:  python -m streamlit run trading_dashboard.py

- Symbols : NSE F&O stocks + indices (official NSE list, downloaded automatically)
- Chart   : time range (1D ... ALL) and candle size (1m ... 1w), hover shows Open/High/Low/Close
- Data    : Groww API (needs your token in .env); falls back to Yahoo Finance if Groww fails
"""
import io
import os
import re
import time

import numpy as np
import pandas as pd
import plotly.graph_objects as go
import requests
import streamlit as st
from plotly.subplots import make_subplots

try:
    from dotenv import load_dotenv
    load_dotenv()
except ImportError:
    pass

st.set_page_config(page_title="NSE F&O Chart", page_icon="📈", layout="wide")

GREEN, RED, GREY = "#00b386", "#eb5b3c", "#9aa0a6"
SRC_GROWW, SRC_YF = "Groww API", "Yahoo Finance"
OHLCV = ["open", "high", "low", "close", "volume"]


def stretch(fn, *a, **k):
    try:
        return fn(*a, use_container_width=True, **k)
    except TypeError:
        return fn(*a, width="stretch", **k)


# ───────────────────────── NSE F&O list ─────────────────────────
NSE_FO_URL = "https://nsearchives.nseindia.com/content/fo/fo_mktlots.csv"
INDEX_SYMBOLS = ["NIFTY", "BANKNIFTY", "FINNIFTY", "MIDCPNIFTY", "NIFTYNXT50"]
INDEX_NAMES = {"NIFTY": "Nifty 50", "BANKNIFTY": "Nifty Bank", "FINNIFTY": "Nifty Financial Services",
               "MIDCPNIFTY": "Nifty Midcap Select", "NIFTYNXT50": "Nifty Next 50"}
# Symbol names differ per data provider. If an index shows no data, change its name here.
YF_INDEX = {"NIFTY": "^NSEI", "BANKNIFTY": "^NSEBANK", "FINNIFTY": "NIFTY_FIN_SERVICE.NS",
            "MIDCPNIFTY": "NIFTY_MID_SELECT.NS", "NIFTYNXT50": "^NSMIDCP"}
GROWW_INDEX = {s: f"NSE-{s}" for s in INDEX_SYMBOLS}
FALLBACK_STOCKS = ["RELIANCE", "TCS", "INFY", "HDFCBANK", "ICICIBANK", "SBIN", "AXISBANK", "KOTAKBANK", "LT", "ITC",
                   "HINDUNILVR", "BHARTIARTL", "MARUTI", "M&M", "TATASTEEL", "SUNPHARMA", "BAJFINANCE", "BAJAJFINSV",
                   "ASIANPAINT", "TITAN", "ULTRACEMCO", "NTPC", "POWERGRID", "ONGC", "COALINDIA", "ADANIENT",
                   "ADANIPORTS", "WIPRO", "HCLTECH", "TECHM", "JSWSTEEL", "HINDALCO", "DRREDDY", "CIPLA", "EICHERMOT",
                   "HEROMOTOCO", "BAJAJ-AUTO", "INDUSINDBK", "BPCL", "GRASIM", "DIVISLAB", "APOLLOHOSP", "SBILIFE",
                   "HDFCLIFE", "TRENT", "VEDL", "PNB", "BANKBARODA", "DLF", "HAL", "BEL"]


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
    return fb, "built-in list (NSE download failed — upload fo_mktlots.csv in the sidebar)"


# ───────────────────────── Data ─────────────────────────
# candle size -> (native interval to download, resample rule or None)
BASE = {"1m": ("1m", None), "5m": ("5m", None), "15m": ("15m", None), "30m": ("15m", "30min"),
        "1h": ("1h", None), "1d": ("1d", None), "1w": ("1d", "W-FRI")}
INTERVALS = list(BASE)
YF_LIMIT_DAYS = {"1m": 6, "5m": 58, "15m": 58, "1h": 700, "1d": None}      # Yahoo's intraday limits
GROWW_CHUNK_DAYS = {"1m": 30, "5m": 30, "15m": 90, "1h": 180, "1d": 180}   # Groww's max days per request
GROWW_INTERVALS = {"1m": "CANDLE_INTERVAL_MIN_1", "5m": "CANDLE_INTERVAL_MIN_5", "15m": "CANDLE_INTERVAL_MIN_15",
                   "1h": "CANDLE_INTERVAL_HOUR_1", "1d": "CANDLE_INTERVAL_DAY"}
BARS_PER_DAY = {"1m": 375, "5m": 75, "15m": 25, "30m": 12, "1h": 7, "1d": 1, "1w": 0.2}
# range -> (days shown, days loaded, default candle size)
RANGES = {"1D": (1, 6, "1m"), "1W": (7, 14, "5m"), "1M": (30, 60, "15m"), "3M": (91, 150, "1h"),
          "6M": (182, 300, "1d"), "1Y": (365, 600, "1d"), "3Y": (1095, 1500, "1d"), "5Y": (1825, 2300, "1d"),
          "ALL": (None, None, "1w")}


def resample_ohlc(df, rule):
    kw = {"offset": "15min"} if rule.endswith("min") else {"closed": "right", "label": "right"}
    out = df.resample(rule, **kw).agg({"open": "first", "high": "max", "low": "min", "close": "last", "volume": "sum"})
    return out.dropna(subset=["close"])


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
                    "Or set GROWW_API_TOKEN and remove the key/secret lines.") from e
    if not token:
        raise RuntimeError("Set GROWW_API_TOKEN, or GROWW_API_KEY + GROWW_API_SECRET, in your .env file.")
    return GrowwAPI(token)


def fetch_groww(symbol, base, start, end, is_index):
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
    new = fetch_groww(symbol, base, fetch_from, now, is_index)
    df = pd.concat([cached, new]) if len(cached) else new
    df = df[~df.index.duplicated(keep="last")].sort_index()
    if len(df):
        df.to_csv(path)
    return df[df.index >= start]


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


@st.cache_data(ttl=60, show_spinner="Fetching data (the first Groww download can take a while)…")
def load_data(source, symbol, interval, days, is_index):
    base, rule = BASE[interval]
    df = load_groww(symbol, base, days, is_index) if source == SRC_GROWW else load_yahoo(symbol, base, days, is_index)
    if rule and len(df):
        df = resample_ohlc(df, rule)
    return df


def get_data(source, symbol, interval, days, is_index):
    """Returns (df, source_used, warning). Falls back to Yahoo if Groww fails."""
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
            return df, SRC_YF, f"Groww failed ({first}) — showing Yahoo Finance data instead."
        except Exception:
            raise first


# ───────────────────────── Chart ─────────────────────────
def build_chart(df, interval):
    fig = make_subplots(rows=2, cols=1, shared_xaxes=True, vertical_spacing=0.02, row_heights=[0.78, 0.22])
    fig.add_trace(go.Candlestick(x=df.index, open=df["open"], high=df["high"], low=df["low"], close=df["close"], name="Price",
                                 increasing=dict(line=dict(color=GREEN), fillcolor=GREEN),
                                 decreasing=dict(line=dict(color=RED), fillcolor=RED)), 1, 1)
    fig.add_trace(go.Bar(x=df.index, y=df["volume"], name="Volume",
                         marker_color=np.where(df["close"] >= df["open"], GREEN, RED)), 2, 1)
    last = df["close"].iloc[-1]
    up = last >= df["open"].iloc[0]
    fig.add_hline(y=last, line_dash="dot", line_width=1, line_color=GREEN if up else RED, row=1, col=1,
                  annotation_text=f"{last:,.2f}", annotation_position="right",
                  annotation_font_color=GREEN if up else RED)

    rb = []                                         # hide weekends, holidays and non-market hours
    if interval != "1w":
        present = pd.DatetimeIndex(df.index.normalize().unique())
        missing = pd.date_range(present.min(), present.max(), freq="D").difference(present)
        if len(missing):
            rb.append(dict(values=[d.strftime("%Y-%m-%d") for d in missing]))
    if interval not in ("1d", "1w"):
        rb.append(dict(bounds=[15.5, 9.25], pattern="hour"))      # NSE hours 09:15–15:30 IST
    fig.update_xaxes(rangebreaks=rb, showspikes=True, spikemode="across", spikesnap="cursor", spikethickness=1,
                     spikecolor="#888", showgrid=False, rangeslider_visible=False)
    fig.update_yaxes(side="right", showspikes=True, spikethickness=1, spikecolor="#888",
                     gridcolor="rgba(128,128,128,0.15)")
    fig.update_layout(template="plotly_dark", paper_bgcolor="rgba(0,0,0,0)", plot_bgcolor="rgba(0,0,0,0)", height=560,
                      dragmode="pan", hovermode="x unified", showlegend=False, margin=dict(l=8, r=70, t=10, b=10))
    return fig


# ───────────────────────── Sidebar: symbol list ─────────────────────────
st.sidebar.title("📈 NSE F&O")
source = st.sidebar.selectbox("Data source", [SRC_GROWW, SRC_YF])
with st.sidebar.expander("F&O list (NSE)"):
    up_file = st.file_uploader("Upload fo_mktlots.csv (optional)", type="csv")
uni, uni_src = fno_universe(up_file.getvalue().decode("utf-8", "ignore") if up_file else "")
st.sidebar.caption(f"{len(uni)} symbols · {uni_src}")

kind = st.sidebar.radio("Show", ["All F&O", "Indices", "Stocks"], horizontal=True)
pool = uni if kind == "All F&O" else uni[uni["type"] == ("Index" if kind == "Indices" else "Stock")]
labels = {r.symbol: f"{r.symbol} — {r.name}" + (f" · lot {int(r.lot)}" if pd.notna(r.lot) else "")
          for r in pool.itertuples()}
opts = list(labels)
symbol = st.sidebar.selectbox("Symbol (type to search)", opts, index=opts.index("NIFTY") if "NIFTY" in opts else 0,
                              format_func=lambda s: labels[s])
is_index = symbol in INDEX_SYMBOLS
meta = uni[uni["symbol"] == symbol]
disp_name = meta["name"].iloc[0] if len(meta) else symbol

# ───────────────────────── Main ─────────────────────────
header_box = st.container()
rng = st.radio("Range", list(RANGES), index=list(RANGES).index("6M"), horizontal=True,
               label_visibility="collapsed", key="rng")
rdays, ldays, default_iv = RANGES[rng]
interval = st.selectbox("Candle size", INTERVALS, index=INTERVALS.index(default_iv), key=f"iv_{rng}")

load_days = None if rdays is None else max(ldays, rdays)
if source == SRC_YF and YF_LIMIT_DAYS[BASE[interval][0]] and rdays and rdays > YF_LIMIT_DAYS[BASE[interval][0]]:
    st.caption(f"Yahoo Finance only has the last ~{YF_LIMIT_DAYS[BASE[interval][0]]} days of {BASE[interval][0]} candles. "
               "Use the Groww source for longer history.")

try:
    df, used_src, warn = get_data(source, symbol, interval, load_days, is_index)
except Exception as e:
    st.error(f"Could not load data for NSE:{symbol} — {e}")
    st.stop()
if warn:
    st.warning(warn)

last_ts = df.index[-1]
if rng == "1D":
    view = df[df.index.normalize() == last_ts.normalize()]
elif rdays:
    view = df[df.index >= last_ts - pd.Timedelta(days=rdays)]
else:
    view = df
if len(view) > 6000:
    view = view.tail(6000)
    st.caption("Showing the latest 6,000 candles — pick a larger candle size to see the full range.")

d = df.index.normalize()
today, prev = df[d == d[-1]], df[d < d[-1]]
prev_close = prev["close"].iloc[-1] if len(prev) else today["open"].iloc[0]
last = df["close"].iloc[-1]
chg, pct = last - prev_close, (last / prev_close - 1) * 100
rchg, rpct = last - view["open"].iloc[0], (last / view["open"].iloc[0] - 1) * 100
col, rcol = (GREEN if chg >= 0 else RED), (GREEN if rchg >= 0 else RED)
with header_box:
    st.markdown(
        f"<div style='color:{GREY};font-size:15px'>{disp_name} · NSE:{symbol}</div>"
        f"<div><span style='font-size:40px;font-weight:700'>₹{last:,.2f}</span> "
        f"<span style='color:{col};font-size:19px;font-weight:600'>{chg:+,.2f} ({pct:+.2f}%)</span> "
        f"<span style='color:{GREY}'>latest session</span></div>"
        f"<div style='color:{rcol};font-size:15px'>{rchg:+,.2f} ({rpct:+.2f}%) "
        f"<span style='color:{GREY}'>{rng} · data: {used_src}</span></div>",
        unsafe_allow_html=True)

stretch(st.plotly_chart, build_chart(view, interval),
        config={"scrollZoom": True, "displaylogo": False})
st.caption("Drag to pan · scroll to zoom · hover for Open / High / Low / Close.")