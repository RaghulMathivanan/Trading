import hashlib
import pandas as pd
import streamlit as st
import streamlit.components.v1 as components
from pathlib import Path
from engine5 import validate
component=components.declare_component('sara_terminal60',path=str(Path(__file__).parent/'chart_component'))
def render_chart(frame,quote,key,name,interval,volume=False):
    f=validate(frame).tail(6000)
    if f.empty: st.warning('No valid candles'); return
    rows=[]
    for t,r in f.iterrows():
        rows.append(dict(time=int((pd.Timestamp(t)-pd.Timestamp("1970-01-01")).total_seconds()),open=float(r.open),high=float(r.high),low=float(r.low),close=float(r.close),volume=float(r.get('volume',0)) if pd.notna(r.get('volume',0)) else 0))
    token=hashlib.sha256(repr(rows).encode()).hexdigest()[:20]
    # Stable key; JS updates last bar without resetting the viewport.
    component(bars=rows,quote={},config=dict(name=name,kind='intraday' if interval[-1] in 'mh' else 'day',range='1D',show_volume=volume,hist_last=rows[-1]['close'],chart_token='',data_hash=token),key='lw60_'+key,default=None)
