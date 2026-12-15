import streamlit as st
import pandas as pd
from algo60 import Rules,run
from engine5 import validate

def render(page):
    if page=='Mutual fund research':
        st.subheader('Mutual fund research'); st.caption('Import actual NAV history. No fund purchases or recommendations.')
        file=st.file_uploader('CSV with date, nav',type='csv',key='nav60')
        if file:
            try:
                f=pd.read_csv(file); f['date']=pd.to_datetime(f.date); f['nav']=pd.to_numeric(f.nav); f=f.dropna().sort_values('date').drop_duplicates('date'); f=f[f.nav>0].set_index('date'); st.line_chart(f.nav); st.metric('Period return',f'{(f.nav.iloc[-1]/f.nav.iloc[0]-1)*100:.2f}%')
            except Exception as e: st.error(str(e))
        return
    st.subheader('Strategy Studio / Auto paper execution'); st.caption('Historical automatic simulation only. No background or real-money execution.')
    a,b,c=st.columns(3); fast=a.number_input('Fast EMA',1,100,9); slow=b.number_input('Slow EMA',2,300,21); qty=c.number_input('Quantity',1,100000,1)
    a,b,c=st.columns(3); stop=a.number_input('Stop %',.1,50.,1.); target=b.number_input('Target %',.1,90.,2.); loss=c.number_input('Daily loss threshold',1.,100000.,1000.)
    capital=st.number_input('Virtual capital',100.,100000000.,100000.); file=st.file_uploader('OHLC CSV (time, open, high, low, close)',type='csv',key='algo60file')
    if st.button('Run automatic historical paper strategy',type='primary',disabled=file is None):
        try:
            f=pd.read_csv(file); f.index=pd.to_datetime(f.pop('time')); eq,tr=run(f,Rules(fast,slow,qty,stop/100,target/100,loss),capital); st.line_chart(eq); st.line_chart(100*(eq/eq.cummax()-1)); st.dataframe(tr); st.download_button('Export executions',tr.to_csv(index=False),'paper_executions.csv')
        except Exception as e: st.error(str(e))
    st.info('Live automation locked. Daily loss threshold is checked on bar boundaries; gaps can exceed it. No guaranteed stop price.')
