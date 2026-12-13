"""Historical research only; never submits broker orders."""
import pandas as pd
import numpy as np
import streamlit as st
import plotly.graph_objects as go
from datetime import timedelta
import time

INTERVALS={'1minute':30,'2minute':30,'3minute':30,'5minute':30,'10minute':90,'15minute':90,'30minute':90,'1hour':180,'4hour':180,'1day':180,'1week':180,'1month':180}

def payload(r):
    return r.get('payload',r) if isinstance(r,dict) else r

def normalize(rows):
    records=[]
    for r in rows:
        if len(r)<5: continue
        t=pd.to_datetime(r[0],unit='s',utc=True).tz_convert('Asia/Kolkata').tz_localize(None) if isinstance(r[0],(int,float)) else pd.Timestamp(r[0])
        if t.tzinfo: t=t.tz_convert('Asia/Kolkata').tz_localize(None)
        records.append([t,*list(r[1:7]),*([None]*max(0,7-len(r)))])
    f=pd.DataFrame(records,columns=['time','open','high','low','close','volume','oi']).set_index('time')
    f=f.apply(pd.to_numeric,errors='coerce').sort_index(); f=f[~f.index.duplicated(keep='last')]
    return f

def download(g,exchange,segment,symbol,start,end,interval):
    rows=[]; errors=[]; cursor=pd.Timestamp(start); end=pd.Timestamp(end)+pd.Timedelta(days=1)
    while cursor<end:
        stop=min(cursor+pd.Timedelta(days=INTERVALS[interval]),end)
        try:
            p=payload(g.get_historical_candles(exchange=exchange,segment=segment,groww_symbol=symbol,start_time=str(cursor),end_time=str(stop-pd.Timedelta(seconds=1)),candle_interval=interval))
            if not isinstance(p,dict) or 'candles' not in p: raise ValueError('Unexpected response')
            if not p['candles']: errors.append(f'{cursor.date()} to {stop.date()}: empty response')
            rows.extend(p['candles'])
        except Exception as e: errors.append(f'{cursor.date()} to {stop.date()}: {str(e)[:180]}'); break
        cursor=stop
        time.sleep(0.3)
    return normalize(rows),errors

def simulate(f,capital,qty,stop,target,fee,slippage,fast,slow,side,rule):
    f=f.dropna(subset=['open','high','low','close']).copy(); f=f[(f[['open','high','low','close']]>0).all(axis=1)]
    if f.empty: raise ValueError('No valid OHLC rows')
    signal=f.close.ewm(span=fast,adjust=False).mean()>f.close.ewm(span=slow,adjust=False).mean()
    if side=='Short': signal=~signal
    entries=(signal & ~signal.shift(1,fill_value=False)).shift(1,fill_value=False) if rule=='EMA crossover' else pd.Series(True,index=f.index)
    direction=1 if side=='Long' else -1; cash=capital; entry=None; trades=[]; equity=[]
    for i,(t,r) in enumerate(f.iterrows()):
        if entry is None and entries.iloc[i] and i<len(f)-1 and cash>=r.open*qty*(1+slippage+fee):
            entry=r.open*(1+direction*slippage); et=t; cash-=entry*qty*fee
        if entry is not None:
            sl=entry-direction*stop; tp=entry+direction*target
            hit_sl=r.low<=sl if direction==1 else r.high>=sl; hit_tp=r.high>=tp if direction==1 else r.low<=tp
            reason='Stop' if hit_sl else 'Target' if hit_tp else 'End' if i==len(f)-1 else None
            if reason:
                raw=(min(sl,r.open) if direction==1 else max(sl,r.open)) if hit_sl else tp if hit_tp else r.close
                exit=raw*(1-direction*slippage); pnl=direction*(exit-entry)*qty-(entry+exit)*qty*fee
                cash+=direction*(exit-entry)*qty-exit*qty*fee
                trades.append(dict(entry_time=et,exit_time=t,entry=entry,exit=exit,quantity=qty,pnl=pnl,reason=reason)); entry=None
        equity.append(cash+(direction*(r.close-entry)*qty if entry is not None else 0))
    return pd.DataFrame(trades),pd.Series(equity,index=f.index,name='Equity')

def render(page,g):
    s=st.session_state
    st.subheader(page)
    if page=='Historical data':
        st.caption('Download exact historical contracts, including expired options. No invented candles.')
        a,b,c=st.columns(3); ex=a.selectbox('Exchange',['NSE','BSE']); seg=b.selectbox('Segment',['CASH','FNO']); underlying=c.text_input('Underlying','NIFTY').upper().strip()
        if seg=='FNO':
            year=st.number_input('Expiry year',2020,pd.Timestamp.today().year,pd.Timestamp.today().year)
            if st.button('Discover expiries'):
                try: s['rp_exp']=(ex,underlying,year,payload(g.get_expiries(exchange=ex,underlying_symbol=underlying,year=year)))
                except Exception as e: st.error(str(e))
            record=s.get('rp_exp'); expiries=record[3] if record and record[:3]==(ex,underlying,year) else []; expiries=expiries.get('expiries',[]) if isinstance(expiries,dict) else expiries
            if expiries:
                expiry=st.selectbox('Expiry',expiries)
                if st.button('Discover contracts'):
                    try: s['rp_contract']=(ex,underlying,expiry,payload(g.get_contracts(exchange=ex,underlying_symbol=underlying,expiry_date=expiry)))
                    except Exception as e: st.error(str(e))
                rec=s.get('rp_contract'); contracts=rec[3] if rec and rec[:3]==(ex,underlying,expiry) else []; contracts=contracts.get('contracts',[]) if isinstance(contracts,dict) else contracts
            else: contracts=[]
        else: contracts=[]
        symbol=st.selectbox('Historical contract',contracts) if contracts else st.text_input('Exact Groww symbol',f'{ex}-{underlying}' if seg=='CASH' else '')
        a,b,c=st.columns(3); start=a.date_input('From',pd.Timestamp.today().date()-timedelta(days=30),min_value=pd.Timestamp('2020-01-01').date()); end=b.date_input('To',pd.Timestamp.today().date(),max_value=pd.Timestamp.today().date()); interval=c.selectbox('Interval',list(INTERVALS),index=3)
        if st.button('Download history',type='primary'):
            if not symbol or start>end: st.error('Enter a valid symbol and date range.')
            else:
                with st.spinner('Fetching historical batches…'):
                    f,errors=download(g,ex,seg,symbol,start,end,interval); s['rp_data']=(symbol,interval,f,errors); s.pop('rp_result',None)
        uploaded=st.file_uploader('Import previously downloaded OHLCV CSV',type=['csv'])
        if uploaded is not None and st.button('Load CSV for research'):
            try:
                f=pd.read_csv(uploaded); f['time']=pd.to_datetime(f['time'],errors='raise'); f=f.set_index('time').sort_index(); f=f[~f.index.duplicated(keep='last')]
                for col in ['open','high','low','close']: f[col]=pd.to_numeric(f[col],errors='raise')
                if f.empty or not np.isfinite(f[['open','high','low','close']]).all().all(): raise ValueError('Invalid OHLC data')
                s['rp_data']=(uploaded.name,'Imported',f,['Imported data: coverage and provenance not independently verified']); s.pop('rp_result',None)
            except Exception as e: st.error(str(e))
        if 'rp_data' in s:
            sym,iv,f,errors=s['rp_data']; st.caption(f'{sym} · {iv} · {len(f):,} rows · {f.index.min()} — {f.index.max()}')
            for e in errors: st.warning(e)
            st.download_button('Export OHLCV + OI CSV',f.to_csv(),file_name=f'{sym}_{iv}.csv'); st.dataframe(f,height=240)
    elif page=='Backtest Lab':
        if 'rp_data' not in s: st.info('Download an instrument in Historical data first.'); return
        sym,iv,f,errors=s['rp_data']; st.caption(f'{sym} · {iv} · {len(f):,} candles');
        if errors: st.warning('Dataset has incomplete requests; results may be incomplete.')
        a,b=st.columns(2); rule=a.selectbox('Strategy',['EMA crossover','Bracket (re-enter next candle)']); side=b.selectbox('Side',['Long','Short']); a,b,c=st.columns(3); capital=a.number_input('Capital ₹',min_value=1.,value=100000.); qty=b.number_input('Units',min_value=1,value=1); fee=c.number_input('Fee per side (%)',min_value=0.,value=.05)/100
        a,b,c=st.columns(3); stop=a.number_input('Stop points',min_value=.01,value=15.); target=b.number_input('Target points',min_value=.01,value=30.); slip=c.number_input('Slippage (%)',min_value=0.,value=.05)/100
        a,b=st.columns(2); fast=a.number_input('Fast EMA',2,100,9); slow=b.number_input('Slow EMA',3,300,21)
        if st.button('Run simulation',type='primary'):
            if fast>=slow: st.error('Fast EMA must be shorter than slow EMA.')
            else:
                try: s['rp_result']=(sym,simulate(f,capital,qty,stop,target,fee,slip,fast,slow,side,rule),capital)
                except ValueError as e: st.error(str(e))
        if 'rp_result' in s:
            sym,(tr,eq),cap=s['rp_result']; dd=100*(eq/eq.cummax()-1); a,b,c,d=st.columns(4); a.metric('Net P&L',f'₹{eq.iloc[-1]-cap:,.2f}'); b.metric('Trades',len(tr)); c.metric('Win rate',f'{(tr.pnl.gt(0).mean()*100 if len(tr) else 0):.1f}%'); d.metric('Max drawdown',f'{dd.min():.2f}%'); st.line_chart(eq,height=200); st.area_chart(dd,height=120); st.dataframe(tr,height=180); st.download_button('Export trades',tr.to_csv(index=False),'trades.csv'); st.download_button('Export equity',eq.to_csv(),'equity.csv')
        st.caption('Next-open entries; stop-first when both levels touch; no margin model, expiry settlement, or tick replay. Missing OHLC rows excluded. Simulation only.')
    elif page=='Time Machine':
        if 'rp_data' not in s or s['rp_data'][2].empty: st.info('Download historical candles first.'); return
        sym,iv,f,_=s['rp_data']; n=st.slider('Reveal candles',1,len(f),min(50,len(f))) if len(f)>1 else 1; v=f.iloc[:n]; fig=go.Figure(go.Candlestick(x=v.index,open=v.open,high=v.high,low=v.low,close=v.close)); fig.update_layout(height=420,xaxis_rangeslider_visible=False,margin=dict(l=10,r=10,t=10,b=10)); st.plotly_chart(fig,use_container_width=True); st.caption(f'{sym} · {v.index[-1]} · manual historical replay')
    elif page=='Calculators':
        a,b,c=st.columns(3); cap=a.number_input('Capital ₹',min_value=1.,value=100000.); risk=b.number_input('Risk budget %',min_value=0.,max_value=100.,value=1.); lot=c.number_input('Lot size',min_value=1,value=1); a,b,c=st.columns(3); entry=a.number_input('Entry',min_value=.01,value=150.); stop=b.number_input('Stop',min_value=.01,value=135.); target=c.number_input('Target',min_value=.01,value=180.); distance=abs(entry-stop); units=int(cap*risk/100/distance//lot*lot) if distance else 0; a,b,c=st.columns(3); a.metric('Risk-based units',units); b.metric('Estimated loss',f'₹{units*distance:,.2f}'); c.metric('Reward/risk',f'{abs(target-entry)/distance:.2f}' if distance else '—'); st.caption('Arithmetic only; excludes margin, fees, gaps and slippage.')
    elif page=='Weekly review':
        if 'rp_result' not in s: st.info('Run a backtest first.'); return
        _,(tr,eq),_=s['rp_result']; st.caption('Simulated backtest trades only');
        if tr.empty: st.info('No completed trades.'); return
        weekly=tr.groupby(pd.to_datetime(tr.exit_time).dt.to_period('W')).pnl.agg(['sum','count','max','min']); weekly.index=weekly.index.astype(str); st.bar_chart(weekly['sum'],height=260); st.dataframe(weekly)
