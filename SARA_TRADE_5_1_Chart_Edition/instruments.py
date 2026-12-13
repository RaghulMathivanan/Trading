"""Shared conservative cash instrument classification; retain original master for history."""
import pandas as pd

def classify(frame):
    f=frame.copy()
    def col(k): return f.get(k,pd.Series('',index=f.index)).fillna('').astype(str).str.upper().str.strip()
    t,s,n,series=map(col,['instrument_type','trading_symbol','name','series'])
    idx=t.isin(['INDEX','IDX','INDICES'])
    debt=t.str.contains('BOND|DEBT|GSEC|NCD|DEBENTURE|T-BILL') | n.str.contains(r'\b(?:BOND|BONDS|DEBENTURE|DEBENTURES|GOVERNMENT SECURITIES|TREASURY BILL|NCD)\b',regex=True) | s.str.match(r'^\d') | s.str.endswith('-GS')
    etf=t.eq('ETF') | n.str.contains(r'\bETF\b') | s.str.endswith('BEES')
    equity=t.isin(['EQ','EQUITY','STOCK','STOCKS','SHARE','SHARES']) & (series.isin(['','EQ','BE','BZ','SM','ST','A','B','T','X','XT']))
    out=pd.Series('Other',index=f.index); out.loc[equity & ~debt]='Stocks'; out.loc[etf & ~debt]='ETFs'; out.loc[idx]='Indices'; out.loc[debt & ~idx]='Debt / other'; return out

def cash_pool(master, tradable=False):
    if master.empty: return master.copy()
    f=master[master.segment.eq('CASH')].copy(); f['asset_category']=classify(f)
    return f[f.asset_category.isin(['Stocks','ETFs'] if tradable else ['Stocks','ETFs','Indices'])].copy()
