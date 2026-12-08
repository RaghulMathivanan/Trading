"""
NSE F&O chart (Groww style)
Run:  python -m streamlit run trading_dashboard_groww.py

- Symbols : NSE F&O stocks + indices (official NSE list, downloaded automatically)
- Chart   : time range (1D ... ALL) and candle size (1m ... 1w), hover shows Open/High/Low/Close
- Data    : Groww historical candles API (access token in .env)
- Volume  : optional panel, OFF by default, resets to OFF when symbol / timeframe / range changes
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
OHLCV = ["open", "high", "low", "close", "volume"]


def stretch(fn, *a, **k):
    try:
        return fn(*a, use_container_width=True, **k)
    except TypeError:
        return fn(*a, width="stretch", **k)


# Volume is OFF by default and is reset by the on_change callbacks below.
st.session_state.setdefault("show_volume", False)


def reset_volume():
    st.session_state["show_volume"] = False


# ───────────────────────── NSE F&O list ─────────────────────────
NSE_FO_URL = "https://nsearchives.nseindia.com/content/fo/fo_mktlots.csv"
INDEX_SYMBOLS = ["NIFTY", "BANKNIFTY", "FINNIFTY", "MIDCPNIFTY", "NIFTYNXT50"]
INDEX_NAMES = {"NIFTY": "Nifty 50", "BANKNIFTY": "Nifty Bank", "FINNIFTY": "Nifty Financial Services",
               "MIDCPNIFTY": "Nifty Midcap Select", "NIFTYNXT50": "Nifty Next 50"}
# If an index shows no data, Groww's name for it may differ - change it here.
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
    "4h": ("1h", "4h"),
    # Optional higher timeframes
    "1d": ("1d", None),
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


def resample_ohlc(df, rule):
    """Build custom candles aligned to the NSE session open (09:15 IST)."""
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


def fetch_live_quote(symbol):
    """Fetch the latest Groww quote, falling back to the LTP endpoint."""
    g = groww_client()
    quote_error = None

    try:
        response = g.get_quote(
            exchange=g.EXCHANGE_NSE,
            segment=g.SEGMENT_CASH,
            trading_symbol=symbol,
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
        response = g.get_ltp(
            segment=g.SEGMENT_CASH,
            exchange_trading_symbols=f"NSE_{symbol}",
        )
        payload = response.get("payload", response) if isinstance(response, dict) else {}
        if isinstance(payload, dict):
            value = payload.get(f"NSE_{symbol}")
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


@st.cache_resource(show_spinner=False)
def groww_state():
    return {"legacy": False}          # becomes True if your plan only allows Groww's older historical-data API


# older Groww historical API: candle size -> (interval_in_minutes, max days per request)
LEGACY_INTERVALS = {"1m": (1, 7), "5m": (5, 15), "15m": (5, 15), "1h": (60, 150), "1d": (1440, 1080)}


def is_forbidden(e):
    m = str(e).lower()
    return "forbidden" in m or "403" in m


def rows_to_df(rows):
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


def fetch_new(symbol, base, start, end, is_index):
    """Groww 'Backtesting' historical candles API (history since 2020)."""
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
    return rows_to_df(rows)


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
        resp = g.get_historical_candle_data(trading_symbol=symbol, exchange=g.EXCHANGE_NSE, segment=g.SEGMENT_CASH,
                                            start_time=cur.strftime(fmt), end_time=nxt.strftime(fmt),
                                            interval_in_minutes=minutes)
        rows += (resp or {}).get("candles") or []
        cur = nxt + pd.Timedelta(seconds=1)
        time.sleep(0.25)
    df = rows_to_df(rows)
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
                "is active and includes Backtesting/Historical Data access, and that the token was "
                "generated under the same Groww account. If the plan is active, contact Groww API "
                "support with the endpoint, timestamp, and HTTP 403 response. A new token alone "
                "does not grant historical-data entitlement."
            ) from e
        raise RuntimeError(f"Groww historical candle request failed: {e}") from e


def load_groww(symbol, base, days, is_index):
    """Downloads once into ./data_cache, afterwards only fetches the missing recent candles."""
    now = pd.Timestamp.now(tz="Asia/Kolkata").tz_localize(None)
    start = pd.Timestamp("2020-01-01") if days is None else (now - pd.Timedelta(days=days)).normalize()
    if groww_state()["legacy"] and base != "1d":
        start = max(start, now - pd.Timedelta(days=89))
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


@st.cache_data(ttl=60, show_spinner="Fetching data from Groww (the first download can take a while)…")
def load_data(symbol, interval, days, is_index):
    base, rule = BASE[interval]
    df = load_groww(symbol, base, days, is_index)
    if rule and len(df):
        df = resample_ohlc(df, rule)
    return df


# ───────────────────────── Chart ─────────────────────────
def build_chart(df, interval, show_volume=False, live_price=None):
    """Render the price chart, with an optional separate volume panel."""
    # Only draw the volume panel when it was requested AND the data has volume
    # (indices often report zero volume, which would give an empty panel).
    show_volume = bool(show_volume) and float(df["volume"].fillna(0).sum()) > 0

    if show_volume:
        fig = make_subplots(
            rows=2, cols=1, shared_xaxes=True, vertical_spacing=0.035,
            row_heights=[0.76, 0.24],
            specs=[[{"secondary_y": False}], [{"secondary_y": False}]],
            subplot_titles=("Price", "Volume"),
        )
    else:
        fig = make_subplots(rows=1, cols=1)

    candle_colors = np.where(df["close"] >= df["open"], GREEN, RED)

    fig.add_trace(
        go.Candlestick(
            x=df.index, open=df["open"], high=df["high"],
            low=df["low"], close=df["close"], name="Price",
            increasing=dict(line=dict(color=GREEN), fillcolor=GREEN),
            decreasing=dict(line=dict(color=RED), fillcolor=RED),
        ),
        row=1, col=1,
    )

    if show_volume:
        fig.add_trace(
            go.Bar(
                x=df.index, y=df["volume"], name="Volume",
                marker_color=candle_colors, opacity=0.85,
                hovertemplate="Time: %{x}<br>Volume: %{y:,.0f}<extra></extra>",
            ),
            row=2, col=1,
        )

    last = float(live_price) if live_price is not None else float(df["close"].iloc[-1])
    up = last >= float(df["open"].iloc[0])
    fig.add_hline(
        y=last, line_dash="dot", line_width=1,
        line_color=GREEN if up else RED, row=1, col=1,
        annotation_text=f"{last:,.2f}", annotation_position="right",
        annotation_font_color=GREEN if up else RED,
    )

    range_breaks = []
    if interval != "1w" and len(df):
        present = pd.DatetimeIndex(df.index.normalize().unique())
        missing = pd.date_range(present.min(), present.max(), freq="D").difference(present)
        if len(missing):
            range_breaks.append(dict(values=[d.strftime("%Y-%m-%d") for d in missing]))
    if interval not in ("1d", "1w"):
        range_breaks.append(dict(bounds=[15.5, 9.25], pattern="hour"))

    fig.update_xaxes(
        rangebreaks=range_breaks, showspikes=True, spikemode="across",
        spikesnap="cursor", spikethickness=1, spikecolor="#888",
        showgrid=False, rangeslider_visible=False,
    )
    fig.update_yaxes(
        side="right", showspikes=True, spikethickness=1,
        spikecolor="#888", gridcolor="rgba(128,128,128,0.15)",
        row=1, col=1,
    )

    if show_volume:
        fig.update_yaxes(
            title_text="Volume", side="right", showgrid=True,
            gridcolor="rgba(128,128,128,0.12)", tickformat="~s",
            rangemode="tozero", row=2, col=1,
        )

    fig.update_layout(
        template="plotly_dark", paper_bgcolor="rgba(0,0,0,0)",
        plot_bgcolor="rgba(0,0,0,0)", height=680 if show_volume else 560,
        dragmode="pan", hovermode="x unified", showlegend=False,
        margin=dict(l=8, r=75, t=35 if show_volume else 10, b=10),
        bargap=0.12,
    )
    if show_volume:
        fig.update_annotations(font=dict(size=11, color=GREY))
    return fig


# ───────────────────────── Sidebar: symbol list ─────────────────────────
st.sidebar.title("📈 NSE F&O")
st.sidebar.caption("Market data: Groww historical candles API")
with st.sidebar.expander("F&O list (NSE)"):
    up_file = st.file_uploader("Upload fo_mktlots.csv (optional)", type="csv")
uni, uni_src = fno_universe(up_file.getvalue().decode("utf-8", "ignore") if up_file else "")
st.sidebar.caption(f"{len(uni)} symbols · {uni_src}")

kind = st.sidebar.radio("Show", ["All F&O", "Indices", "Stocks"], horizontal=True)
pool = uni if kind == "All F&O" else uni[uni["type"] == ("Index" if kind == "Indices" else "Stock")]
labels = {r.symbol: f"{r.symbol} — {r.name}" + (f" · lot {int(r.lot)}" if pd.notna(r.lot) else "")
          for r in pool.itertuples()}
opts = list(labels)
symbol = st.sidebar.selectbox(
    "Symbol (type to search)", opts,
    index=opts.index("NIFTY") if "NIFTY" in opts else 0,
    format_func=lambda s: labels[s],
    key="symbol_sel",
    on_change=reset_volume,
)
is_index = symbol in INDEX_SYMBOLS
meta = uni[uni["symbol"] == symbol]
disp_name = meta["name"].iloc[0] if len(meta) else symbol

# ───────────────────────── Main ─────────────────────────
# Main selectors remain outside the refresh fragment so user interaction is stable.
interval = st.radio(
    "Timeframe",
    INTERVALS,
    index=INTERVALS.index("5m"),
    horizontal=True,
    label_visibility="collapsed",
    key="candle_timeframe",
    on_change=reset_volume,
    help="Choose a candle timeframe. 1d and 1w are optional higher timeframes.",
)

rng = st.radio(
    "Range",
    list(RANGES),
    index=list(RANGES).index("6M"),
    horizontal=True,
    label_visibility="collapsed",
    key="rng",
    on_change=reset_volume,
)
rdays, ldays, _default_iv = RANGES[rng]
load_days = None if rdays is None else max(ldays, rdays)

# Optional volume panel. Off by default; reset to off by the callbacks above
# whenever the symbol, timeframe or range changes.
st.checkbox(
    "Show volume",
    key="show_volume",
    help="Optional volume panel. It resets to off when the symbol, timeframe or range changes.",
)


def render_market_view(symbol, interval, rng, rdays, load_days, is_index, disp_name):
    """Render cached historical candles with a freshly fetched Groww live quote."""
    # Read the checkbox state directly so the auto-refreshing fragment never
    # draws with a stale value.
    show_volume = bool(st.session_state.get("show_volume", False))

    try:
        df = load_data(symbol, interval, load_days, is_index)
        if df.empty:
            raise ValueError("Groww returned no historical candles for this symbol / timeframe.")
    except Exception as exc:
        st.error(f"Could not load historical candles for NSE:{symbol} — {exc}")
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

    # This call is deliberately not cached: the live price is fetched on every
    # fragment refresh (10 seconds when supported by the installed Streamlit).
    live_quote = None
    live_price = None
    live_error = None
    quote_fetched_at = pd.Timestamp.now(tz="Asia/Kolkata")
    try:
        live_quote = fetch_live_quote(symbol)
        live_price = live_quote.get("last_price")
    except Exception as exc:
        live_error = str(exc)

    hist_last = float(df["close"].iloc[-1])
    display_price = float(live_price) if live_price is not None else hist_last

    # Prefer live day-change values supplied by Groww; fall back to historical close.
    dates = df.index.normalize()
    today_rows = df[dates == dates[-1]]
    previous_rows = df[dates < dates[-1]]
    previous_close = float(previous_rows["close"].iloc[-1]) if len(previous_rows) else float(today_rows["open"].iloc[0])
    day_change = live_quote.get("day_change") if live_quote else None
    day_change_pct = live_quote.get("day_change_perc") if live_quote else None
    if day_change is None:
        day_change = display_price - previous_close
    if day_change_pct is None:
        day_change_pct = (display_price / previous_close - 1) * 100 if previous_close else 0.0

    range_open = float(view["open"].iloc[0])
    range_change = display_price - range_open
    range_change_pct = (display_price / range_open - 1) * 100 if range_open else 0.0
    price_color = GREEN if day_change >= 0 else RED
    range_color = GREEN if range_change >= 0 else RED

    status_label = "Groww live quote" if live_price is not None else "Historical candle close · live quote unavailable"
    st.markdown(
        f"<div style='color:{GREY};font-size:15px'>{disp_name} · NSE:{symbol}</div>"
        f"<div><span style='font-size:40px;font-weight:700'>₹{display_price:,.2f}</span> "
        f"<span style='color:{price_color};font-size:19px;font-weight:600'>{day_change:+,.2f} ({day_change_pct:+.2f}%)</span> "
        f"<span style='color:{GREY}'>{status_label}</span></div>"
        f"<div style='color:{range_color};font-size:15px'>{range_change:+,.2f} ({range_change_pct:+.2f}%) "
        f"<span style='color:{GREY}'>{rng} · historical candles: Groww</span></div>",
        unsafe_allow_html=True,
    )

    if live_price is not None:
        trade_time = live_quote.get("last_trade_time") if live_quote else None
        trade_time_text = ""
        if trade_time:
            try:
                trade_dt = pd.to_datetime(int(trade_time), unit="ms", utc=True).tz_convert("Asia/Kolkata")
                trade_time_text = f" · last trade {trade_dt.strftime('%H:%M:%S IST')}"
            except (ValueError, TypeError, OverflowError):
                pass
        st.caption(f"Groww quote refreshed at {quote_fetched_at.strftime('%H:%M:%S IST')}{trade_time_text} · auto-refresh every 10 seconds")
    elif live_error:
        st.warning(f"Live price unavailable; showing the latest historical candle close instead. Details: {live_error}")

    # The chart remains historical interval candles. The horizontal marker is
    # updated using live LTP; live quote data is not falsely converted into a
    # fabricated 1m/5m/15m OHLC candle.
    stretch(
        st.plotly_chart,
        build_chart(view, interval, show_volume=show_volume, live_price=live_price),
        config={"scrollZoom": True, "displaylogo": False},
    )
    st.caption("Drag to pan · scroll to zoom · hover for Open / High / Low / Close. The price marker uses Groww LTP when available.")


if hasattr(st, "fragment"):
    @st.fragment(run_every="10s")
    def live_market_fragment(symbol, interval, rng, rdays, load_days, is_index, disp_name):
        render_market_view(symbol, interval, rng, rdays, load_days, is_index, disp_name)

    live_market_fragment(symbol, interval, rng, rdays, load_days, is_index, disp_name)
else:
    st.info("For automatic live-price refresh, upgrade Streamlit: pip install --upgrade streamlit. Use the rerun button to refresh manually in the meantime.")
    render_market_view(symbol, interval, rng, rdays, load_days, is_index, disp_name)
    if st.button("Refresh live price now"):
        st.rerun()