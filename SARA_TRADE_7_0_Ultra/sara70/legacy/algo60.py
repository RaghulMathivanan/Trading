"""Deterministic paper-only strategy runner; no broker dependency."""
from dataclasses import dataclass
import pandas as pd
from engine5 import validate, fill

@dataclass(frozen=True)
class Rules:
    fast:int=9
    slow:int=21
    quantity:int=1
    stop:float=.01
    target:float=.02
    max_loss:float=1000
    fee:float=.001
    slip:float=.0005
    def __post_init__(self):
        if not (0<self.fast<self.slow and self.quantity>0 and 0<self.stop<1 and 0<self.target<1 and self.max_loss>0 and 0<=self.fee<1 and 0<=self.slip<1): raise ValueError('Invalid risk configuration')

def run(frame, rules, capital=100000):
    f=validate(frame); cash=float(capital); holdings={}; trades=[]; equity=[]; entry=None; halted=False; day=None; baseline=capital
    signals=(f.close.ewm(span=rules.fast,adjust=False).mean()>f.close.ewm(span=rules.slow,adjust=False).mean())
    for i,(t,r) in enumerate(f.iterrows()):
        if day!=t.date(): day=t.date(); baseline=cash+holdings.get('asset',0)*r.open; halted=False
        qty=holdings.get('asset',0)
        def execute(side,price):
            nonlocal cash,holdings,entry
            cash,holdings,trade=fill(cash,holdings,'asset',side,rules.quantity,float(price),rules.fee,rules.slip)
            trades.append(dict(time=t,**trade)); entry=trade['Price'] if side=='Buy' else None
        if cash+qty*r.open<=baseline-rules.max_loss: halted=True
        if qty and (halted or (i>0 and not signals.iloc[i-1])): execute('Sell',r.open)
        if not holdings.get('asset',0) and not halted and i>=rules.slow and signals.iloc[i-1] and not signals.iloc[i-2]:
            try: execute('Buy',r.open)
            except ValueError: pass
        if entry is not None:
            stop=entry*(1-rules.stop); target=entry*(1+rules.target)
            if r.low<=stop: execute('Sell',min(stop,r.open))
            elif r.high>=target: execute('Sell',target)
        value=cash+holdings.get('asset',0)*r.close
        if value<=baseline-rules.max_loss: halted=True
        equity.append(value)
    return pd.Series(equity,index=f.index,name='Equity'),pd.DataFrame(trades)
