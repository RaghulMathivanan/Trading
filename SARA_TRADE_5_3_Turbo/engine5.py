"""Broker-independent research and virtual execution primitives."""
import math
import pandas as pd
import numpy as np

def candles(rows):
    out=[]
    for r in rows:
        try:
            if len(r)<5: continue
            try:
                n=float(r[0]); t=pd.to_datetime(n,unit='ms' if abs(n)>=1e12 else 's',utc=True)
            except (ValueError,TypeError): t=pd.Timestamp(r[0])
            if t.tzinfo: t=t.tz_convert('Asia/Kolkata').tz_localize(None)
            out.append([t]+(list(r[1:7])+[None]*6)[:6])
        except (ValueError,TypeError,OverflowError): continue
    f=pd.DataFrame(out,columns=['time','open','high','low','close','volume','oi']).set_index('time').apply(pd.to_numeric,errors='coerce')
    return validate(f)

def validate(f):
    f=f.copy(); f.index=pd.DatetimeIndex(f.index); f=f.loc[~f.index.isna()]; f=f.sort_index(); f=f[~f.index.duplicated(keep='last')]
    cols=['open','high','low','close']; f[cols]=f[cols].apply(pd.to_numeric,errors='coerce'); x=f[cols]
    return f[np.isfinite(x).all(axis=1)&(x>0).all(axis=1)&(x.high>=x.max(axis=1))&(x.low<=x.min(axis=1))]

def fill(cash, holdings, symbol, side, qty, price, fee=0., slip=0.):
    if side not in ('Buy','Sell') or not isinstance(qty,int) or qty<=0 or not all(math.isfinite(x) for x in (cash,price,fee,slip)) or price<=0 or cash<0 or not 0<=fee<1 or not 0<=slip<1: raise ValueError('Invalid order inputs')
    h=dict(holdings); sign=1 if side=='Buy' else -1; p=price*(1+sign*slip); charge=p*qty*fee; newcash=cash-sign*p*qty-charge
    if newcash<0 or h.get(symbol,0)+sign*qty<0: raise ValueError('Insufficient virtual cash or shares')
    h[symbol]=h.get(symbol,0)+sign*qty
    return newcash,h,{'Symbol':symbol,'Side':side,'Qty':qty,'Price':p,'Fee':charge}
