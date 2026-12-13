"""Session-local read cache and timestamped chart preview. Never used for order writes."""
import time
from collections import OrderedDict
from copy import deepcopy
import pandas as pd
from freshness import age_seconds

class ReadCache:
    def __init__(self, limit=128, clock=time.monotonic):
        self.limit=limit; self.clock=clock; self.items=OrderedDict(); self.hits=0; self.misses=0; self.last_ms=None
    def get(self,key,loader,ttl=5):
        now=self.clock(); item=self.items.get(key)
        if item and now-item[0]<ttl:
            self.hits+=1; self.items.move_to_end(key); return deepcopy(item[1])
        self.misses+=1; start=self.clock()
        try: value=loader()
        finally: self.last_ms=(self.clock()-start)*1000
        self.items[key]=(self.clock(),deepcopy(value)); self.items.move_to_end(key)
        while len(self.items)>self.limit: self.items.popitem(last=False)
        return value

def preview(frame, quote, interval, now=None):
    """Update a display-only candle from a fresh trade. No fabricated volume or backfill."""
    if frame.empty or interval not in ('1m','3m','5m','15m','30m','45m','1h','2h','3h','4h') or not quote.get('ok'): return frame
    ts=quote.get('last_trade_time'); age=age_seconds(ts,now)
    if age is None or age>10: return frame
    try:
        n=float(ts); stamp=pd.Timestamp(n,unit='ms' if n>1e12 else 's',tz='UTC')
    except (ValueError,TypeError): stamp=pd.Timestamp(ts)
    stamp=stamp.tz_convert('Asia/Kolkata').tz_localize(None)
    origin=stamp.normalize()+pd.Timedelta(hours=9,minutes=15)
    if stamp.weekday()>=5 or not origin<=stamp<origin+pd.Timedelta(minutes=375): return frame
    step=pd.Timedelta(minutes=int(interval[:-1])*(60 if interval.endswith('h') else 1)); bucket=origin+((stamp-origin)//step)*step
    if bucket<frame.index[-1] or bucket>frame.index[-1]+step: return frame
    p=float(quote['price'])
    if not 0<p<float('inf'): return frame
    out=frame.copy()
    if bucket==out.index[-1]:
        out.loc[bucket,'high']=max(p,out.loc[bucket,'high']); out.loc[bucket,'low']=min(p,out.loc[bucket,'low']); out.loc[bucket,'close']=p
    else:
        out.loc[bucket,['open','high','low','close']]=p
    return out
