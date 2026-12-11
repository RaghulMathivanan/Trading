"""Session-only research and simulation. No broker order calls in this module."""
import streamlit as st
import pandas as pd
import numpy as np
import plotly.graph_objects as go
import plotly.express as px


def backtest(frame, fast, slow, capital, fee):
    c=frame.close.dropna().astype(float)
    o=frame.open.reindex(c.index).astype(float)
    signal=(c.ewm(span=fast,adjust=False).mean()>c.ewm(span=slow,adjust=False).mean()).astype(int)
    # Signal at close, execution at next open; mark equity at each open.
    position=signal.shift(1).fillna(0)
    turnover=position.diff().abs().fillna(position.abs())
    returns=o.pct_change().fillna(0)*position.shift(1).fillna(0)-turnover*fee
    equity=capital*(1+returns).cumprod()
    return pd.DataFrame({'Equity':equity,'Drawdown %':100*(equity/equity.cummax()-1),'Position':position})


def render(page, master, quote, history, go_page, tr):
    s=st.session_state
    def title(a,b):
        st.subheader(tr(a)); st.caption(b)
    def universe():
        if master.empty: return ['RELIANCE','TCS','INFY','SBIN','NIFTY']
        f=master[master.segment.eq('CASH') & master.exchange.eq('NSE')]
        return sorted(set(f.trading_symbol.astype(str))) or ['RELIANCE']
    def symbol(key):
        u=universe(); return st.selectbox(tr('Instrument'),u,index=u.index('RELIANCE') if 'RELIANCE' in u else 0,key=key)
    def chart(df, kind='Line', indicators=False, level=0):
        fig=go.Figure()
        if kind=='Candles': fig.add_candlestick(x=df.index,open=df.open,high=df.high,low=df.low,close=df.close,increasing_line_color='#2dd4bf',decreasing_line_color='#fb7185')
        else: fig.add_scatter(x=df.index,y=df.close,line_color='#a78bfa',name='Close')
        if indicators:
            for n in (9,21): fig.add_scatter(x=df.index,y=df.close.ewm(span=n,adjust=False).mean(),name=f'EMA {n}')
            avg=df.close.rolling(20).mean(); sd=df.close.rolling(20).std()
            for y,n in [(avg+2*sd,'Upper band'),(avg-2*sd,'Lower band')]: fig.add_scatter(x=df.index,y=y,name=n,line=dict(dash='dot'))
        if level>0: fig.add_hline(y=level,line_color='#22d3ee')
        fig.update_layout(template='plotly_white',paper_bgcolor='#ffffff',plot_bgcolor='#ffffff',height=330,margin=dict(l=10,r=10,t=10,b=10),xaxis_rangeslider_visible=False,dragmode='pan')
        st.plotly_chart(fig,use_container_width=True,config={'modeBarButtonsToAdd':['drawline','drawrect','eraseshape'],'displaylogo':False})
    if page=='Home':
        title('Home','Your personal market workspace · quotes are fetched on demand.')
        for col,p in zip(st.columns(4),['Explore','Stock details','Portfolio','Academy']):
            if col.button(tr(p),use_container_width=True): go_page(p)
        if st.button('Load market snapshot'):
            s['_s3_home']={}
            for k in ['NIFTY','BANKNIFTY','BSE:SENSEX']:
                try: s['_s3_home'][k]=quote(k)
                except Exception: pass
        for col,k in zip(st.columns(3),['NIFTY','BANKNIFTY','BSE:SENSEX']):
            q=s.get('_s3_home',{}).get(k,{})
            col.metric(k,q.get('last_price','—'),q.get('day_change_perc'))
        st.info('New to trading? Start with Academy and Paper trading. No virtual order reaches Groww.')
    elif page=='Stock details':
        title('Stock details','Price history, technical overlays and broker quote.')
        k=symbol('s3_stock'); a,b,c=st.columns(3); interval=a.selectbox('Interval',['1d','5m','15m','1h']); kind=b.radio('Chart',['Line','Candles'],horizontal=True); ind=c.checkbox('EMA + Bollinger bands')
        level=st.number_input('Horizontal price marker (0 = off)',min_value=0.0)
        try:
            df=history(k,interval); q=quote(k); st.metric(k,q.get('last_price','—'),q.get('day_change_perc')); chart(df,kind,ind,level)
        except Exception: st.warning('Price data unavailable. Check broker access and interval.')
        a,b=st.columns(2)
        if a.button('Review buy / sell'): go_page('Place order',k)
        if b.button('Practise trade'): go_page('Paper trading')
        st.caption('Company financials, news and shareholding require a separate licensed data source.')
    elif page=='Explore':
        title('Explore','Screen a selected basket using actual broker quotes; not an exchange-wide scan.')
        picks=st.multiselect('Instruments (up to 12)',universe(),default=[x for x in ['RELIANCE','TCS','INFY','SBIN'] if x in universe()],max_selections=12)
        if st.button('Scan selected instruments'):
            rows=[]
            for k in picks:
                try:
                    q=quote(k); rows.append({'Symbol':k,'Price':q.get('last_price'),'Change %':q.get('day_change_perc')})
                except Exception: pass
            s['_s3_scan']=pd.DataFrame(rows)
        f=s.get('_s3_scan',pd.DataFrame()).copy()
        if not f.empty:
            f['Change %']=pd.to_numeric(f['Change %'],errors='coerce'); f=f.dropna(subset=['Change %']); lo=st.number_input('Minimum change %',value=-100.0); f=f[f['Change %']>=lo]
            if not f.empty:
                f['Size']=1; st.plotly_chart(px.treemap(f,path=['Symbol'],values='Size',color='Change %',color_continuous_scale='RdYlGn',color_continuous_midpoint=0).update_layout(height=280,margin=dict(l=0,r=0,t=0,b=0)),use_container_width=True); st.dataframe(f.drop(columns='Size').sort_values('Change %',ascending=False),height=180,hide_index=True)
    elif page=='Multi-chart':
        title('Multi-chart','Compare two or four instruments using historical candles.')
        n=st.radio('Panels',[2,4],horizontal=True); picks=st.multiselect('Symbols',universe(),max_selections=n)
        if st.button('Load charts'): s['_s3_multi']=picks
        for i,k in enumerate(s.get('_s3_multi',[])[:n]):
            if i%2==0: cols=st.columns(2)
            with cols[i%2]:
                st.write(k)
                try: chart(history(k,'1d'),'Candles')
                except Exception: st.warning('Unavailable')
    elif page=='Payoff':
        title('Payoff','Expiry-only hypothetical option payoff; excludes fees and margin.')
        spot=st.number_input('Reference underlying price',min_value=1.0,value=100.0); n=st.slider('Legs',1,4,2); x=np.linspace(spot*.5,spot*1.5,201); y=np.zeros_like(x)
        for i in range(n):
            a,b,c,d,e=st.columns(5); side=a.selectbox('Side',['Buy','Sell'],key=f'ps{i}'); typ=b.selectbox('Type',['Call','Put'],key=f'pt{i}'); strike=c.number_input('Strike',min_value=1.,value=spot,key=f'pk{i}'); premium=d.number_input('Premium',min_value=0.,value=5.,key=f'pp{i}'); qty=e.number_input('Units',min_value=1,value=1,key=f'pq{i}'); y+=(1 if side=='Buy' else -1)*qty*(np.maximum(x-strike if typ=='Call' else strike-x,0)-premium)
        st.line_chart(pd.DataFrame({'Expiry P&L':y},index=x),height=260)
    elif page=='Paper trading':
        title('Paper trading','Session-only virtual cash equity simulation. No live orders.')
        cash=s.setdefault('_s3_cash',100000.); holdings=s.setdefault('_s3_holdings',{}); log=s.setdefault('_s3_trades',[])
        st.metric('Virtual cash',f'₹{cash:,.2f}'); k=st.selectbox('Stock', [x for x in universe() if x not in {'NIFTY','BANKNIFTY','FINNIFTY','MIDCPNIFTY','NIFTYNXT50','INDIAVIX'} and (master.empty or not master.loc[master.trading_symbol.eq(x),'instrument_type'].astype(str).str.contains('INDEX|IDX',case=False).any())]); side=st.radio('Action',['Buy','Sell'],horizontal=True); qty=st.number_input('Shares',min_value=1,max_value=100000,value=1)
        if st.button('Simulate at latest available quote'):
            try:
                p=float(quote(k)['last_price']); cost=p*qty
                if not np.isfinite(p) or p<=0: raise ValueError()
                if (side=='Buy' and cost>cash) or (side=='Sell' and qty>holdings.get(k,0)): st.error('Insufficient virtual cash or shares.')
                else:
                    sign=1 if side=='Buy' else -1; s['_s3_cash']=cash-sign*cost; holdings[k]=holdings.get(k,0)+sign*qty; log.append({'Symbol':k,'Side':side,'Qty':qty,'Price':p,'Time':str(pd.Timestamp.now(tz='Asia/Kolkata'))}); st.rerun()
            except Exception: st.error('Quote unavailable; no simulated fill.')
        st.dataframe(pd.DataFrame(list(holdings.items()),columns=['Symbol','Shares']),height=140); st.caption('Latest quote is not a guaranteed executable price. Fees and slippage excluded.')
    elif page=='Strategy Studio':
        title('Strategy Studio','EMA crossover research · long-only · next-open execution.')
        k=symbol('strategy_symbol'); a,b,c,d=st.columns(4); fast=a.number_input('Fast EMA',2,100,9); slow=b.number_input('Slow EMA',3,200,21); capital=c.number_input('Capital',1000,10000000,100000); fee=d.number_input('Cost per side (%)',0.,5.,0.15)
        if st.button('Run historical backtest'):
            if fast>=slow: st.error('Fast EMA must be smaller than slow EMA.')
            else:
                try:
                    df=history(k,'1d').sort_index(); df=df[(df.open>0)&(df.close>0)].dropna(subset=['open','close']);
                    if len(df)<slow+2: raise ValueError('Insufficient candles')
                    r=backtest(df,fast,slow,capital,fee/100); s['_s3_test']=r; s['_s3_test_label']=f'{k} · EMA {fast}/{slow} · {len(df)} daily candles'
                except Exception as e: st.error('Backtest unavailable: '+str(e)[:100])
        if '_s3_test' in s:
            r=s['_s3_test']; st.caption(s['_s3_test_label']); a,b=st.columns(2); a.metric('Ending equity',f'₹{r.Equity.iloc[-1]:,.2f}'); b.metric('Max drawdown',f'{r["Drawdown %"].min():.2f}%'); a.line_chart(r.Equity,height=240); b.line_chart(r['Drawdown %'],height=240)
        st.caption('Research only. No optimisation, out-of-sample validation or live execution. Open positions marked at last open.')
    elif page=='Journal':
        title('Journal','Session notes and simulated trades; export before signing out.')
        note=st.text_area('Trade reflection');
        if st.button('Save note') and note.strip(): s.setdefault('_s3_notes',[]).append({'Time':str(pd.Timestamp.now()),'Note':note})
        for label,key in [('Paper trades','_s3_trades'),('Notes','_s3_notes')]:
            f=pd.DataFrame(s.get(key,[])); st.dataframe(f,height=150); st.download_button('Export '+label,f.to_csv(index=False),label+'.csv',key=key+'export')
    elif page in ['Academy','Assistant']:
        title(page,'Plain-language educational help · not personalised advice or generative AI.')
        lessons={'Stocks':('A share represents part ownership of a company. Prices can fall.','பங்கு என்பது நிறுவனத்தின் ஒரு சிறிய உரிமைப் பகுதி.'),'Market order':('An order to trade at available prices; the final price can differ.','சந்தை விலையில் வாங்கும் அல்லது விற்கும் ஆணை.'),'Limit order':('Specify a maximum buy or minimum sell price; execution is not guaranteed.','குறிப்பிட்ட விலையில் மட்டுமே வர்த்தகம் செய்யும் ஆணை.'),'Stop loss':('An exit trigger intended to limit loss; gaps may cause larger losses.','இழப்பைக் கட்டுப்படுத்த உதவும் ஆணை.'),'Options':('Derivatives can involve substantial losses and leverage.','ஆபத்து அதிகமுள்ள வர்த்தக ஒப்பந்தங்கள்.'),'Backtesting':('Historical simulation does not predict future profits.','கடந்தகால தரவின் சோதனை எதிர்கால லாபத்தை உறுதி செய்யாது.')}
        topic=st.selectbox('Choose a topic',list(lessons)); st.info(lessons[topic][1 if s.get('_s3_lang')=='தமிழ்' else 0]); st.caption('Practise with virtual capital before considering real trades.')
