"""
Trader Dashboard  -  charts + strategy triggers + Groww order panel
Run:  streamlit run trading_dashboard.py

Data     : Yahoo Finance (default, reliable for NSE/BSE) or tvdatafeed (unofficial TradingView feed)
TradingView: embedded live chart widget + TradingView technical-analysis summary (tradingview-ta)
Strategies: add your own in  my_strategies.py  (see bottom of this file for the template)
Orders   : Groww Trade API (growwapi). DRY-RUN is ON by default, orders are always manual (click + confirm).
"""
import os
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

# ───────────────────────── Indicators ─────────────────────────
def ema(s: pd.Series, n: int) -> pd.Series:
    return s.ewm(span=n, adjust=False).mean()


def rsi(close: pd.Series, n: int = 14) -> pd.Series:
    d = close.diff()
    up = d.clip(lower=0).ewm(alpha=1 / n, adjust=False).mean()
    dn = (-d.clip(upper=0)).ewm(alpha=1 / n, adjust=False).mean()
    return 100 - 100 / (1 + up / dn.replace(0, np.nan))


def macd(close: pd.Series, fast=12, slow=26, sig=9):
    line = ema(close, fast) - ema(close, slow)
    signal = ema(line, sig)
    return line, signal, line - signal


def atr(df: pd.DataFrame, n: int = 14) -> pd.Series:
    pc = df["close"].shift()
    tr = pd.concat([df["high"] - df["low"], (df["high"] - pc).abs(), (df["low"] - pc).abs()], axis=1).max(axis=1)
    return tr.ewm(alpha=1 / n, adjust=False).mean()


# ───────────────────────── Strategy registry ─────────────────────────
# A strategy receives an OHLCV DataFrame (columns: open, high, low, close, volume)
# and returns a Series:  +1 = BUY trigger, -1 = SELL trigger, 0 = nothing.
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


# Load your own strategies from my_strategies.py (same folder) if it exists
_custom = os.path.join(os.path.dirname(os.path.abspath(__file__)), "my_strategies.py")
if os.path.exists(_custom):
    try:
        runpy.run_path(_custom, init_globals={"strategy": strategy, "ema": ema, "rsi": rsi,
                                              "macd": macd, "atr": atr, "pd": pd, "np": np})
    except Exception as e:  # keep the app alive if your file has a bug
        st.sidebar.error(f"my_strategies.py failed to load: {e}")

# ───────────────────────── Data ─────────────────────────
INTERVAL_PERIODS = {
    "1m": ["1d", "5d", "7d"],
    "5m": ["5d", "1mo", "60d"],
    "15m": ["5d", "1mo", "60d"],
    "1h": ["1mo", "3mo", "6mo", "1y", "2y"],
    "1d": ["3mo", "6mo", "1y", "2y", "5y", "10y"],
}
TVDF_BARS = {"1d": 1, "5d": 5, "7d": 7, "1mo": 22, "60d": 60, "3mo": 66, "6mo": 132, "1y": 252, "2y": 504, "5y": 1260, "10y": 2520}


# ── Groww official historical candles (full history since 2020, fetched in chunks) ──
GROWW_PERIODS = {"1mo": 30, "3mo": 90, "6mo": 180, "1y": 365, "2y": 730, "3y": 1095, "5y": 1825, "max (since 2020)": None}
GROWW_CHUNK_DAYS = {"1m": 30, "5m": 30, "15m": 90, "1h": 180, "1d": 180}   # Groww's max duration per request
GROWW_INTERVALS = {"1m": "CANDLE_INTERVAL_MIN_1", "5m": "CANDLE_INTERVAL_MIN_5", "15m": "CANDLE_INTERVAL_MIN_15",
                   "1h": "CANDLE_INTERVAL_HOUR_1", "1d": "CANDLE_INTERVAL_DAY"}


def fetch_groww_candles(symbol, exchange, interval, start, end):
    g = groww_client()
    const = getattr(g, GROWW_INTERVALS[interval], None)
    if const is None:
        avail = ", ".join(a for a in dir(g) if a.startswith("CANDLE_INTERVAL"))
        raise RuntimeError(f"Candle-interval constant not found in your growwapi version. Available: {avail}")
    exch = g.EXCHANGE_NSE if exchange == "NSE" else g.EXCHANGE_BSE
    fmt, rows, cur = "%Y-%m-%d %H:%M:%S", [], start
    step = pd.Timedelta(days=GROWW_CHUNK_DAYS[interval] - 1)
    while cur < end:
        nxt = min(cur + step, end)
        resp = g.get_historical_candles(exchange=exch, segment=g.SEGMENT_CASH, groww_symbol=f"{exchange}-{symbol}",
                                        start_time=cur.strftime(fmt), end_time=nxt.strftime(fmt), candle_interval=const)
        rows += (resp or {}).get("candles") or []
        cur = nxt + pd.Timedelta(seconds=1)
        time.sleep(0.25)   # be gentle with Groww's rate limits
    cols = ["open", "high", "low", "close", "volume"]
    if not rows:
        return pd.DataFrame(columns=cols, index=pd.DatetimeIndex([]), dtype=float)
    df = pd.DataFrame([r[:6] for r in rows], columns=["ts"] + cols)
    if pd.api.types.is_numeric_dtype(df["ts"]):
        df["ts"] = pd.to_datetime(df["ts"], unit="s", utc=True).dt.tz_convert("Asia/Kolkata").dt.tz_localize(None)
    else:
        df["ts"] = pd.to_datetime(df["ts"])
    df = df.set_index("ts").sort_index().apply(pd.to_numeric, errors="coerce")
    df["volume"] = df["volume"].fillna(0)
    return df[~df.index.duplicated(keep="last")].dropna(subset=["close"])


def load_groww(symbol, exchange, interval, period):
    """Downloads once, stores in ./data_cache, and afterwards only fetches the missing recent candles."""
    now = pd.Timestamp.now(tz="Asia/Kolkata").tz_localize(None)
    days = GROWW_PERIODS[period]
    start = pd.Timestamp("2020-01-01") if days is None else (now - pd.Timedelta(days=days)).normalize()
    os.makedirs("data_cache", exist_ok=True)
    path = f"data_cache/{exchange}_{symbol}_{interval}.csv"
    cached = pd.read_csv(path, index_col=0, parse_dates=True) if os.path.exists(path) else pd.DataFrame()
    fetch_from = start
    if len(cached) and cached.index.min() <= start + pd.Timedelta(days=5):   # cache already reaches back far enough
        fetch_from = cached.index.max()
    new = fetch_groww_candles(symbol, exchange, interval, fetch_from, now)
    df = pd.concat([cached, new]) if len(cached) else new
    df = df[~df.index.duplicated(keep="last")].sort_index()
    if len(df):
        df.to_csv(path)
    return df[df.index >= start]


@st.cache_data(ttl=60, show_spinner="Fetching data (first Groww download can take a while)…")
def load_data(source: str, symbol: str, exchange: str, interval: str, period: str) -> pd.DataFrame:
    if source.startswith("Groww"):
        return load_groww(symbol, exchange, interval, period)
    if source.startswith("Yahoo"):
        import yfinance as yf
        ticker = symbol if symbol.startswith("^") else symbol + (".NS" if exchange == "NSE" else ".BO")
        df = yf.download(ticker, period=period, interval=interval, auto_adjust=False, progress=False)
        if isinstance(df.columns, pd.MultiIndex):
            df.columns = df.columns.get_level_values(0)
        df = df.rename(columns=str.lower)[["open", "high", "low", "close", "volume"]].dropna()
        if df.index.tz is not None:
            df.index = df.index.tz_convert("Asia/Kolkata").tz_localize(None)
    else:
        from tvDatafeed import Interval, TvDatafeed
        imap = {"1m": Interval.in_1_minute, "5m": Interval.in_5_minute, "15m": Interval.in_15_minute,
                "1h": Interval.in_1_hour, "1d": Interval.in_daily}
        bars_per_day = {"1m": 375, "5m": 75, "15m": 25, "1h": 7, "1d": 1}[interval]
        n = min(5000, TVDF_BARS.get(period, 100) * bars_per_day)
        df = TvDatafeed().get_hist(symbol=symbol, exchange=exchange, interval=imap[interval], n_bars=n)
        df = df[["open", "high", "low", "close", "volume"]].dropna()
    return df


@st.cache_data(ttl=60, show_spinner=False)
def tv_analysis(symbol: str, exchange: str, interval: str):
    from tradingview_ta import Interval, TA_Handler
    m = {"1m": Interval.INTERVAL_1_MINUTE, "5m": Interval.INTERVAL_5_MINUTES, "15m": Interval.INTERVAL_15_MINUTES,
         "1h": Interval.INTERVAL_1_HOUR, "1d": Interval.INTERVAL_1_DAY}
    a = TA_Handler(symbol=symbol, screener="india", exchange=exchange, interval=m[interval]).get_analysis()
    return a.summary, a.oscillators, a.moving_averages


# ───────────────────────── Backtest (rough, long-only) ─────────────────────────
def backtest(df: pd.DataFrame, sig: pd.Series, cost_pct: float = 0.05):
    state = sig.replace(0, np.nan).ffill().fillna(-1)
    pos = (state == 1).astype(int).shift(1).fillna(0)
    ret = df["close"].pct_change().fillna(0) * pos
    ret -= pos.diff().abs().fillna(0) * cost_pct / 100          # cost on every entry/exit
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
    dd = (equity / equity.cummax() - 1).min()
    return {
        "equity": equity,
        "buy_hold": df["close"] / df["close"].iloc[0],
        "Total return %": (equity.iloc[-1] - 1) * 100,
        "Buy & hold %": (df["close"].iloc[-1] / df["close"].iloc[0] - 1) * 100,
        "Closed trades": len(trades),
        "Win rate %": (trades > 0).mean() * 100 if len(trades) else 0.0,
        "Max drawdown %": dd * 100,
    }


# ───────────────────────── Chart ─────────────────────────
def build_chart(df, sig, symbol, interval, n_bars=1500):
    emas = {n: ema(df["close"], n).tail(n_bars) for n in (20, 50)}   # indicators use the full history
    rsi_s = rsi(df["close"]).tail(n_bars)
    df, sig = df.tail(n_bars), sig.tail(n_bars)
    fig = make_subplots(rows=3, cols=1, shared_xaxes=True, row_heights=[0.62, 0.17, 0.21], vertical_spacing=0.02)
    fig.add_trace(go.Candlestick(x=df.index, open=df["open"], high=df["high"], low=df["low"], close=df["close"],
                                 name=symbol, increasing_line_color="#26a69a", decreasing_line_color="#ef5350"), 1, 1)
    for n, c in ((20, "#f5a623"), (50, "#4a90e2")):
        fig.add_trace(go.Scatter(x=df.index, y=emas[n], name=f"EMA {n}", line=dict(width=1.2, color=c)), 1, 1)
    b, s = sig == 1, sig == -1
    fig.add_trace(go.Scatter(x=df.index[b], y=df["low"][b] * 0.997, mode="markers", name="BUY",
                             marker=dict(symbol="triangle-up", size=13, color="#00e676")), 1, 1)
    fig.add_trace(go.Scatter(x=df.index[s], y=df["high"][s] * 1.003, mode="markers", name="SELL",
                             marker=dict(symbol="triangle-down", size=13, color="#ff5252")), 1, 1)
    colors = np.where(df["close"] >= df["open"], "#26a69a", "#ef5350")
    fig.add_trace(go.Bar(x=df.index, y=df["volume"], marker_color=colors, name="Volume", showlegend=False), 2, 1)
    fig.add_trace(go.Scatter(x=df.index, y=rsi_s, name="RSI 14", line=dict(color="#ab47bc", width=1.2)), 3, 1)
    for lvl in (30, 70):
        fig.add_hline(y=lvl, line_dash="dot", line_color="gray", row=3, col=1)
    breaks = [dict(bounds=["sat", "mon"])]
    if interval != "1d":
        breaks.append(dict(bounds=[15.5, 9.25], pattern="hour"))   # NSE hours 09:15-15:30 IST
    fig.update_xaxes(rangebreaks=breaks)
    fig.update_layout(template="plotly_dark", height=740, xaxis_rangeslider_visible=False,
                      margin=dict(l=10, r=10, t=30, b=10), legend=dict(orientation="h", y=1.04))
    return fig


def tv_widget(symbol, exchange, interval, height=650):
    iv = {"1m": "1", "5m": "5", "15m": "15", "1h": "60", "1d": "D"}[interval]
    html = f"""
    <div style="height:{height}px;width:100%"><div id="tv_chart" style="height:100%"></div>
    <script src="https://s3.tradingview.com/tv.js"></script>
    <script>new TradingView.widget({{autosize:true,symbol:"{exchange}:{symbol}",interval:"{iv}",
    timezone:"Asia/Kolkata",theme:"dark",style:"1",locale:"en",allow_symbol_change:true,
    studies:["RSI@tv-basicstudies","MACD@tv-basicstudies"],container_id:"tv_chart"}});</script></div>"""
    components.html(html, height=height)


# ───────────────────────── Alerts ─────────────────────────
def notify(msg: str):
    st.toast(msg, icon="🔔")
    tok, chat = os.getenv("TELEGRAM_BOT_TOKEN"), os.getenv("TELEGRAM_CHAT_ID")
    if tok and chat:
        try:
            requests.post(f"https://api.telegram.org/bot{tok}/sendMessage", data={"chat_id": chat, "text": msg}, timeout=5)
        except requests.RequestException:
            pass


# ───────────────────────── Groww ─────────────────────────
@st.cache_resource(show_spinner=False)
def groww_client():
    from growwapi import GrowwAPI
    key, secret, token = os.getenv("GROWW_API_KEY"), os.getenv("GROWW_API_SECRET"), os.getenv("GROWW_API_TOKEN")
    if key and secret:
        import pyotp
        token = GrowwAPI.get_access_token(key, pyotp.TOTP(secret).now())
    if not token:
        raise RuntimeError("Set GROWW_API_TOKEN, or GROWW_API_KEY + GROWW_API_SECRET, in your .env file.")
    return GrowwAPI(token)


# ───────────────────────── Sidebar ─────────────────────────
st.sidebar.title("📈 Trader Dashboard")
source = st.sidebar.selectbox("Data source", ["Groww API (official, full history)", "Yahoo Finance (NSE/BSE)", "TradingView (tvdatafeed, unofficial)"])
exchange = st.sidebar.selectbox("Exchange", ["NSE", "BSE"])
symbol = st.sidebar.text_input("Symbol", "RELIANCE").strip().upper()
interval = st.sidebar.selectbox("Interval", list(INTERVAL_PERIODS), index=4)
if source.startswith("Groww"):
    period = st.sidebar.selectbox("History", list(GROWW_PERIODS), index=3)
else:
    period = st.sidebar.selectbox("History", INTERVAL_PERIODS[interval], index=min(2, len(INTERVAL_PERIODS[interval]) - 1))
n_bars = st.sidebar.slider("Candles drawn on chart", 200, 5000, 1500, step=100,
                           help="Strategies/backtest use ALL loaded data; this only limits what is drawn.")

st.sidebar.divider()
strat_name = st.sidebar.selectbox("Strategy", list(STRATEGIES))
params = {}
for k, v in STRATEGIES[strat_name]["params"].items():
    params[k] = st.sidebar.number_input(k, value=v, step=0.5 if isinstance(v, float) else 1)

st.sidebar.divider()
watchlist = [s.strip().upper() for s in st.sidebar.text_area(
    "Watchlist (one per line)", "RELIANCE\nTCS\nINFY\nHDFCBANK\nSBIN").splitlines() if s.strip()]
refresh = st.sidebar.slider("Auto-refresh (seconds, 0 = off)", 0, 300, 0, step=15)
if refresh:
    try:
        from streamlit_autorefresh import st_autorefresh
        st_autorefresh(interval=refresh * 1000, key="auto")
    except ImportError:
        st.sidebar.warning("pip install streamlit-autorefresh")

# ───────────────────────── Main ─────────────────────────
try:
    df = load_data(source, symbol, exchange, interval, period)
    if df.empty:
        raise ValueError("No data returned. Check the symbol / interval / history combination.")
except Exception as e:
    st.error(f"Could not load data for {exchange}:{symbol} — {e}")
    st.stop()

sig = STRATEGIES[strat_name]["fn"](df, **params).fillna(0).astype(int)
events = sig[sig != 0]
last, prev = df["close"].iloc[-1], df["close"].iloc[-2] if len(df) > 1 else df["close"].iloc[-1]

st.title(f"{exchange}:{symbol}")
st.caption(f"{len(df):,} candles loaded · {df.index[0]} → {df.index[-1]}")
c1, c2, c3, c4 = st.columns(4)
c1.metric("Last price", f"₹{last:,.2f}", f"{(last / prev - 1) * 100:+.2f}%")
c2.metric("Day/period high", f"₹{df['high'].max():,.2f}")
c3.metric("Day/period low", f"₹{df['low'].min():,.2f}")
c4.metric("Last volume", f"{int(df['volume'].iloc[-1]):,}")

# Latest trigger banner
if len(events):
    ts, side = events.index[-1], events.iloc[-1]
    bars_ago = len(df) - 1 - df.index.get_loc(ts)
    label = "BUY" if side == 1 else "SELL"
    msg = f"{label} trigger · {strat_name} · {exchange}:{symbol} @ ₹{df['close'].loc[ts]:,.2f} · {ts} ({bars_ago} bar(s) ago)"
    (st.success if side == 1 else st.error)(f"**{msg}**")
    key = f"{symbol}|{strat_name}|{ts}"
    if bars_ago <= 1 and key not in st.session_state.setdefault("alerted", set()):
        st.session_state["alerted"].add(key)
        notify(msg)
else:
    st.info(f"No {strat_name} trigger in the loaded history.")

tab_chart, tab_tv, tab_scan, tab_bt, tab_trade, tab_port = st.tabs(
    ["📊 Signals chart", "🖥 TradingView chart", "🔎 Scanner", "🧪 Backtest", "💰 Trade on Groww", "📂 Portfolio"])

with tab_chart:
    st.plotly_chart(build_chart(df, sig, symbol, interval, n_bars), use_container_width=True)
    try:
        summ, osc, ma = tv_analysis(symbol, exchange, interval)
        st.subheader("TradingView technical rating")
        a, b, c = st.columns(3)
        for col, title, d in ((a, "Overall", summ), (b, "Oscillators", osc), (c, "Moving averages", ma)):
            col.metric(title, d["RECOMMENDATION"].replace("_", " "), f"B {d['BUY']} · N {d['NEUTRAL']} · S {d['SELL']}", delta_color="off")
    except Exception as e:
        st.caption(f"TradingView rating unavailable ({e}).")

with tab_tv:
    tv_widget(symbol, exchange, interval)
    st.caption("Embedded TradingView widget (display only). Strategy signals are computed on the chart in the previous tab.")

with tab_scan:
    st.write(f"Latest **{strat_name}** trigger for each watchlist symbol ({interval}, {period}).")
    rows = []
    for s in watchlist:
        try:
            d = load_data(source, s, exchange, interval, period)
            g = STRATEGIES[strat_name]["fn"](d, **params).fillna(0).astype(int)
            ev = g[g != 0]
            if len(ev):
                t = ev.index[-1]
                rows.append({"Symbol": s, "Last": round(d["close"].iloc[-1], 2),
                             "Trigger": "BUY" if ev.iloc[-1] == 1 else "SELL",
                             "At price": round(d["close"].loc[t], 2), "When": t,
                             "Bars ago": len(d) - 1 - d.index.get_loc(t)})
            else:
                rows.append({"Symbol": s, "Last": round(d["close"].iloc[-1], 2), "Trigger": "—"})
        except Exception as e:
            rows.append({"Symbol": s, "Trigger": f"error: {e}"})
    st.dataframe(pd.DataFrame(rows), use_container_width=True, hide_index=True)

with tab_bt:
    cost = st.number_input("Cost per side (%)", value=0.05, step=0.01)
    r = backtest(df, sig, cost)
    cols = st.columns(5)
    for col, k in zip(cols, ["Total return %", "Buy & hold %", "Closed trades", "Win rate %", "Max drawdown %"]):
        col.metric(k, f"{r[k]:.2f}" if isinstance(r[k], float) else r[k])
    f = go.Figure()
    f.add_trace(go.Scatter(x=df.index, y=r["equity"], name="Strategy"))
    f.add_trace(go.Scatter(x=df.index, y=r["buy_hold"], name="Buy & hold"))
    f.update_layout(template="plotly_dark", height=420, margin=dict(l=10, r=10, t=20, b=10))
    st.plotly_chart(f, use_container_width=True)
    st.caption("Rough check only: long-only, enters/exits at the signal bar's close, no slippage, taxes or position sizing.")

with tab_trade:
    st.warning("Orders are placed manually from here. DRY-RUN is on by default — switch it off only when you're ready.")
    dry = st.toggle("Dry-run (don't send to Groww)", value=True)
    a, b, c = st.columns(3)
    side = a.radio("Side", ["BUY", "SELL"], index=0 if not len(events) or events.iloc[-1] == 1 else 1, horizontal=True)
    qty = b.number_input("Quantity", min_value=1, value=1, step=1)
    product = c.selectbox("Product", ["Delivery (CNC)", "Intraday (MIS)"])
    d1, d2 = st.columns(2)
    otype = d1.selectbox("Order type", ["MARKET", "LIMIT"])
    limit_px = d2.number_input("Limit price", value=float(round(last, 2)), disabled=otype == "MARKET")
    max_qty = int(os.getenv("MAX_ORDER_QTY", "100"))
    est = qty * (limit_px if otype == "LIMIT" else last)
    st.write(f"**{side} {qty} × {exchange}:{symbol}** · {otype} · {product} · approx. value ₹{est:,.0f}")
    confirm = st.checkbox("I have reviewed this order")
    if st.button("Place order", type="primary", disabled=not confirm):
        if qty > max_qty:
            st.error(f"Quantity above your safety cap ({max_qty}). Raise MAX_ORDER_QTY in .env if intended.")
        elif dry:
            st.success("DRY-RUN: order NOT sent.")
        else:
            try:
                g = groww_client()
                kwargs = dict(
                    trading_symbol=symbol, quantity=int(qty), validity=g.VALIDITY_DAY,
                    exchange=g.EXCHANGE_NSE if exchange == "NSE" else g.EXCHANGE_BSE,
                    segment=g.SEGMENT_CASH,
                    product=g.PRODUCT_CNC if product.startswith("Delivery") else g.PRODUCT_MIS,
                    order_type=g.ORDER_TYPE_MARKET if otype == "MARKET" else g.ORDER_TYPE_LIMIT,
                    transaction_type=g.TRANSACTION_TYPE_BUY if side == "BUY" else g.TRANSACTION_TYPE_SELL)
                if otype == "LIMIT":
                    kwargs["price"] = float(limit_px)
                st.json(g.place_order(**kwargs))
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
# Create a file named my_strategies.py next to this script with content like:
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
# `strategy`, `ema`, `rsi`, `macd`, `atr`, `pd`, `np` are already available inside that file.