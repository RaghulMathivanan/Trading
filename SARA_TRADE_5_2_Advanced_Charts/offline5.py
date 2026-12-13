"""CSV-based historical practice. No broker dependency or live orders."""
import streamlit as st
import pandas as pd
from engine5 import validate,fill

def render():
    s=st.session_state; st.title('Practice a market session'); st.caption('Historical replay · virtual money · no broker orders')
    if 'rp_data' not in s or s['rp_data'][2].empty:
        st.info('Import OHLC CSV in Strategies → Historical data first.'); return
    sym,iv,f,_=s['rp_data']; f=validate(f)
    if f.empty: st.error('No valid candles'); return
    ident=(sym,iv,len(f),str(f.index[0]),str(f.index[-1]),int(pd.util.hash_pandas_object(f,index=True).sum()))
    if s.get('_replay_id')!=ident:
        s.update(_replay_id=ident,_replay_n=1,_replay_cash=100000.,_replay_hold={},_replay_log=[])
    n=s['_replay_n']; p=float(f.close.iloc[n-1]); h=s['_replay_hold']; cash=s['_replay_cash']
    a,b,c=st.columns(3); a.metric('Virtual cash',f'₹{cash:,.2f}'); b.metric('Equity',f'₹{cash+h.get(sym,0)*p:,.2f}'); c.metric('Units',h.get(sym,0)); st.caption(f'{sym} · {f.index[n-1]} · revealed {n}/{len(f)} candles')
    from chart51 import figure, CONFIG
    st.plotly_chart(figure(f.iloc[:n],revision=str(ident)),use_container_width=True,config=CONFIG,key="replay52_chart")
    a,b,c=st.columns(3); side=a.selectbox('Action',['Buy','Sell']); qty=b.number_input('Units',1,100000,1); fee=c.number_input('Fee %',0.,5.,0.05)/100
    st.caption('Orders fill at the next candle open with 0.05% slippage. Advancing reveals that candle.')
    a,b=st.columns(2)
    if a.button('Simulate next-open order',disabled=n>=len(f)):
        try:
            cash,h,trade=fill(cash,h,sym,side,int(qty),float(f.open.iloc[n]),fee,.0005); trade['Time']=str(f.index[n]); s.update(_replay_cash=cash,_replay_hold=h,_replay_n=n+1); s['_replay_log'].append(trade); st.rerun()
        except ValueError as e: st.error(str(e))
    if b.button('Next candle',disabled=n>=len(f)): s['_replay_n']=n+1; st.rerun()
    st.dataframe(pd.DataFrame(s['_replay_log']),height=160); st.download_button('Export practice trades',pd.DataFrame(s['_replay_log']).to_csv(index=False),'replay.csv')
