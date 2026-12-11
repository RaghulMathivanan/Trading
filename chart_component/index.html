<!doctype html>
<html lang="en">
<head>
  <meta charset="utf-8" />
  <meta name="viewport" content="width=device-width, initial-scale=1" />
  <title>Market chart</title>
  <script src="https://cdn.jsdelivr.net/npm/lightweight-charts@4.2.0/dist/lightweight-charts.standalone.production.js"></script>
  <style>
    * { box-sizing: border-box; }
    html, body { margin: 0; padding: 0; width: 100%; background: transparent; color: #262039;
      font-family: -apple-system, BlinkMacSystemFont, "Segoe UI", Roboto, Arial, sans-serif; }
    #root { width: 100%; background: #ffffff; border: 1px solid #e3dfee; border-radius: 14px;
      overflow: hidden; }
    #head { padding: 8px 12px 4px; background: linear-gradient(115deg,#f5f1ff,#eaf2ff); }
    #instrument { color: #625d78; font-size: 13px; font-weight: 550; margin-bottom: 4px; }
    #price-row { display: flex; align-items: baseline; flex-wrap: wrap; gap: 10px; }
    #price { color: #262039; font-size: 27px; line-height: 1.2; font-weight: 750; letter-spacing: -.8px; }
    #day-change { font-size: 15px; font-weight: 650; }
    #source { color: #716b83; font-size: 11px; }
    #range-row { display: flex; align-items: center; gap: 8px; flex-wrap: wrap; margin-top: 6px; }
    #range-change { font-size: 13px; font-weight: 650; }
    #range-label { font-size: 12px; color: #625d78; }
    #status { padding: 2px 18px 7px; color: #716b83; font-size: 11px; min-height: 20px; }
    #chart-wrap { position: relative; padding: 0 2px 2px; }
    #legend { position: absolute; left: 14px; top: 7px; z-index: 4; font-size: 11px;
      color: #625d78; background: rgba(255,255,255,.94); padding: 3px 6px; border-radius: 4px;
      pointer-events: none; white-space: nowrap; }
    #chart { width: 100%; height: 290px; }
    #error { display: none; padding: 14px; color: #c94b64; font-size: 13px; }
    @media (max-width: 640px) {
      #head { padding: 12px 12px 6px; }
      #price { font-size: 27px; }
      #status { padding-left: 12px; }
      #chart { height: 420px; }
      #legend { left: 7px; font-size: 10px; }
    }
  </style>
</head>
<body>
  <div id="root">
    <div id="head">
      <div id="instrument">Market data</div>
      <div id="price-row">
        <span id="price">—</span>
        <span id="day-change"></span>
        <span id="source"></span>
      </div>
      <div id="range-row">
        <span id="range-change"></span>
        <span id="range-label">Selected range</span>
      </div>
    </div>
    <div id="status">Connecting to Groww…</div>
    <div id="chart-wrap">
      <div id="legend"></div>
      <div id="chart"></div>
    </div>
    <div id="error"></div>
  </div>

<script>
(() => {
  const $ = (id) => document.getElementById(id);
  const nf = (value) => Number(value).toLocaleString("en-IN", {minimumFractionDigits: 2, maximumFractionDigits: 2});
  const signed = (value) => `${value >= 0 ? "+" : "−"}₹${nf(Math.abs(value))}`;
  const pct = (value) => `${value >= 0 ? "+" : "−"}${Math.abs(value).toFixed(2)}%`;
  const colorFor = (value) => value >= 0 ? "#16856b" : "#c94b64";
  const asDate = (seconds) => new Date(Number(seconds) * 1000);
  const iso = (seconds) => asDate(seconds).toISOString();
  const barTime = (seconds, kind) => {
    const s = iso(seconds);
    return kind === "intraday" ? `${s.slice(0, 10)} ${s.slice(11, 16)}` : s.slice(0, 10);
  };
  const dateLabel = (date) => `${date.getUTCDate().toString().padStart(2, "0")} ${date.toLocaleString("en-IN", {month:"short", timeZone:"UTC"})}`;

  let chart = null;
  let candleSeries = null;
  let volumeSeries = null;
  let cfg = {};
  let bars = [];
  let last = null;
  let lastPrice = null;
  let hovering = false;
  let initialized = false;

  function legendFor(bar) {
    if (!bar) { $("legend").textContent = ""; return; }
    const move = bar.close - bar.open;
    const color = colorFor(move);
    const time = barTime(bar.time, cfg.kind || "intraday");
    $("legend").innerHTML = `<span>${time}</span> &nbsp; O <b style="color:${color}">${nf(bar.open)}</b>` +
      ` &nbsp; H <b style="color:${color}">${nf(bar.high)}</b>` +
      ` &nbsp; L <b style="color:${color}">${nf(bar.low)}</b>` +
      ` &nbsp; C <b style="color:${color}">${nf(bar.close)}</b>`;
  }

  function createChart() {
    if (typeof LightweightCharts === "undefined") {
      $("error").style.display = "block";
      $("error").textContent = "Chart library could not be loaded. Check access to the chart CDN.";
      return;
    }
    const el = $("chart");
    chart = LightweightCharts.createChart(el, {
      width: el.clientWidth,
      height: el.clientHeight,
      layout: { background: {type:"solid", color:"#ffffff"}, textColor:"#625d78", fontSize:11,
        attributionLogo:false },
      grid: { vertLines:{visible:true,color:"#efedf5"}, horzLines:{color:"#e7e4ef"} },
      rightPriceScale: { borderVisible:false, scaleMargins:{top:0.08, bottom:0.08} },
      timeScale: {
        borderVisible:false, timeVisible: cfg.kind === "intraday", secondsVisible:false,
        rightOffset:6, barSpacing:8, minBarSpacing:2,
        tickMarkFormatter: (time) => {
          const d = asDate(typeof time === "number" ? time : time.timestamp);
          if (cfg.kind === "intraday" && cfg.range === "1D") return `${d.getUTCHours().toString().padStart(2,"0")}:${d.getUTCMinutes().toString().padStart(2,"0")}`;
          return dateLabel(d);
        }
      },
      crosshair: { mode:LightweightCharts.CrosshairMode.Normal,
        vertLine:{color:"#9b8bd4",width:1,style:2,labelBackgroundColor:"#5942a0"},
        horzLine:{color:"#9b8bd4",width:1,style:2,labelBackgroundColor:"#5942a0"} },
      localization: {
        priceFormatter:(price) => `₹${nf(price)}`,
        timeFormatter:(time) => {
          const seconds = typeof time === "number" ? time : time.timestamp;
          return barTime(seconds, cfg.kind || "intraday");
        }
      }
    });
    candleSeries = chart.addCandlestickSeries({
      upColor:"#16856b", downColor:"#c94b64", borderVisible:false,
      wickUpColor:"#16856b", wickDownColor:"#c94b64",
      priceLineColor:"#a78bfa", priceLineStyle:LightweightCharts.LineStyle.Dotted,
      priceLineWidth:1, lastValueVisible:true, priceLineVisible:true,
      priceFormat:{type:"price", precision:2, minMove:0.01}
    });
    volumeSeries = chart.addHistogramSeries({
      priceScaleId:"volume", priceFormat:{type:"volume"}, lastValueVisible:false,
      priceLineVisible:false, base:0, visible:!!cfg.show_volume
    });
    chart.priceScale("volume").applyOptions({
      scaleMargins:{top:0.82,bottom:0}, borderVisible:false, visible:false
    });
    chart.timeScale().subscribeVisibleLogicalRangeChange(() => {});
    chart.subscribeCrosshairMove((param) => {
      const point = param && param.time ? param.seriesData.get(candleSeries) : null;
      hovering = !!point;
      if (point && param.time) {
        const t = typeof param.time === "number" ? param.time : param.time.timestamp;
        legendFor({time:t, open:point.open, high:point.high, low:point.low, close:point.close});
      } else {
        legendFor(last);
      }
    });
    if (window.ResizeObserver) {
      new ResizeObserver(() => chart.applyOptions({width:el.clientWidth,height:el.clientHeight})).observe(el);
    }
    initialized = true;
  }

  function setBars(nextBars) {
    if (!Array.isArray(nextBars) || !nextBars.length || !candleSeries) return;
    const oldLength = bars.length;
    const oldRange = chart.timeScale().getVisibleLogicalRange();
    const wasAtRight = !!oldRange && oldRange.to >= oldLength - 3;
    bars = nextBars;
    candleSeries.setData(bars.map(({time,open,high,low,close}) => ({time,open,high,low,close})));
    volumeSeries.setData(bars.filter(b => Number(b.volume) > 0).map(b => ({
      time:b.time, value:Number(b.volume), color:b.close >= b.open ? "rgba(0,179,134,.28)" : "rgba(235,91,60,.25)"
    })));
    volumeSeries.applyOptions({visible:!!cfg.show_volume});
    chart.priceScale("volume").applyOptions({scaleMargins:{top:cfg.show_volume ? 0.82 : 1,bottom:0},visible:!!cfg.show_volume});
    chart.priceScale("right").applyOptions({scaleMargins:{top:0.08,bottom:cfg.show_volume ? 0.22 : 0.08}});
    last = Object.assign({}, bars[bars.length - 1]);
    lastPrice = null;
    if (oldRange && oldLength) {
      const added = bars.length - oldLength;
      if (wasAtRight && added > 0) {
        chart.timeScale().setVisibleLogicalRange({from:oldRange.from + added,to:oldRange.to + added});
      } else {
        chart.timeScale().setVisibleLogicalRange(oldRange);
      }
    } else {
      chart.timeScale().fitContent();
    }
    legendFor(last);
  }

  function bucketTime(tsMs) {
    // GrowwFeed tsInMillis is an absolute epoch-millisecond timestamp. We encode
    // the IST wall clock as UTC seconds to keep chart labels in IST on every device.
    const ms = Number(tsMs) > 0 ? Number(tsMs) : Date.now();
    const sec = Math.floor(ms / 1000) + 19800;
    const dayStart = sec - (sec % 86400);
    if (cfg.kind === "day") return dayStart;
    if (cfg.kind === "week") {
      const dow = (Math.floor(dayStart / 86400) + 4) % 7;
      return dayStart + ((5 - dow + 7) % 7) * 86400;
    }
    const minutes = (sec - dayStart) / 60;
    // Use the same IST session boundaries as Python. End is exclusive (15:45),
    // so a 15:30 candle can form the final partial bucket through 15:45.
    const sessionStart = Number(cfg.session_start_min ?? 555);
    const sessionEnd = Number(cfg.session_end_min ?? 945);
    if (minutes < sessionStart || minutes >= sessionEnd) return null;
    const bucketSize = Number(cfg.bucket_min || 1);
    const bucket = Math.floor((minutes - sessionStart) / bucketSize);
    return dayStart + (sessionStart + bucket * bucketSize) * 60;
  }

  function applyTick(price, tsMs) {
    if (!candleSeries || !last || !Number.isFinite(price)) return;
    const time = bucketTime(tsMs);
    if (time === null || time < last.time) return;
    if (time === last.time) {
      last.high = Math.max(last.high, price);
      last.low = Math.min(last.low, price);
      last.close = price;
    } else {
      last = {time,open:price,high:price,low:price,close:price};
    }
    candleSeries.update({time:last.time,open:last.open,high:last.high,low:last.low,close:last.close});
    if (!hovering) legendFor(last);
  }

  function paintPrice(price, prevClose, source) {
    const pc = Number(prevClose || cfg.prev_close || 0);
    const dayMove = pc ? price - pc : 0;
    const dayPct = pc ? (price / pc - 1) * 100 : 0;
    const rangeOpen = Number(cfg.range_open || 0);
    const rangeMove = rangeOpen ? price - rangeOpen : 0;
    const rangePct = rangeOpen ? (price / rangeOpen - 1) * 100 : 0;
    $("price").textContent = `₹${nf(price)}`;
    $("day-change").textContent = pc ? `${signed(dayMove)} (${pct(dayPct)})` : "";
    $("day-change").style.color = colorFor(dayMove);
    $("range-change").textContent = rangeOpen ? `${signed(rangeMove)} (${pct(rangePct)})` : "";
    $("range-change").style.color = colorFor(rangeMove);
    $("source").textContent = source;
  }

  function update(args) {
    cfg = args.config || cfg;
    $("instrument").textContent = cfg.name || "Market chart";
    $("range-label").textContent = `${cfg.range_label || ""} · Groww market data`;
    if (!initialized) createChart();
    if (!initialized) return;

    // bars=null means quote-only refresh. The component keeps its in-memory history,
    // avoiding a multi-thousand-candle payload on every one-second update.
    if (Array.isArray(args.bars) && args.bars.length) {
      setBars(args.bars);
      // Tell Streamlit that the full candle payload is now mounted in this iframe.
      // Python can then stop repeating the larger history payload on every tick.
      if (cfg.chart_token) {
        window.parent.postMessage({
          isStreamlitMessage: true,
          type: "streamlit:setComponentValue",
          dataType: "json",
          value: {chart_token: cfg.chart_token}
        }, "*");
      }
    }
    if (cfg.show_volume !== undefined && volumeSeries) {
      volumeSeries.applyOptions({visible:!!cfg.show_volume});
      chart.priceScale("volume").applyOptions({scaleMargins:{top:cfg.show_volume ? 0.82 : 1,bottom:0},visible:!!cfg.show_volume});
      chart.priceScale("right").applyOptions({scaleMargins:{top:0.08,bottom:cfg.show_volume ? 0.22 : 0.08}});
    }
    const q = args.quote || {};
    if (q.ok && Number.isFinite(Number(q.price))) {
      const price = Number(q.price);
      const prev = q.prev_close ? Number(q.prev_close) : Number(cfg.prev_close || 0);
      paintPrice(price, prev, q.source === "stream" ? "Groww live feed" : "Groww quote · REST fallback");
      applyTick(price, q.last_trade_time);
      const checked = new Date();
      const checkedText = checked.toLocaleTimeString("en-IN", {timeZone:"Asia/Kolkata",hour12:false});
      let traded = "";
      if (q.last_trade_time) {
        const td = new Date(Number(q.last_trade_time));
        traded = ` · last trade ${td.toLocaleTimeString("en-IN", {timeZone:"Asia/Kolkata",hour12:false})} IST`;
      }
      $("status").textContent = `Live · checked ${checkedText} IST${traded}`;
    } else {
      paintPrice(Number(cfg.hist_last || 0), Number(cfg.prev_close || 0), "Historical close");
      $("status").textContent = q.info ? `Connecting to Groww live feed · ${q.info}` : "Connecting to Groww live feed…";
    }
  }

  // Streamlit component protocol. A stable component key keeps this iframe alive
  // between fragment refreshes, so pan/zoom and the JS chart instance are preserved.
  window.addEventListener("message", (event) => {
    const data = event.data || {};
    if (data.type === "streamlit:render") update(data.args || {});
  });
  window.parent.postMessage({isStreamlitMessage:true,type:"streamlit:componentReady",apiVersion:1}, "*");
  function fitChart() {
    const height = Math.max(180, window.innerHeight - $("head").offsetHeight - $("status").offsetHeight - 8);
    $("chart").style.height = height + "px";
  }
  window.addEventListener("resize", fitChart);
  fitChart();
  window.parent.postMessage({isStreamlitMessage:true,type:"streamlit:setFrameHeight",height:420}, "*");
})();
</script>
</body>
</html>
