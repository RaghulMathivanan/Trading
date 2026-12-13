"""Session-only research and simulation. No broker order calls in this module."""
import streamlit as st
import pandas as pd
import numpy as np
import plotly.graph_objects as go
import plotly.express as px
from instruments import cash_pool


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
    def universe(tradable=False):
        f=cash_pool(master, tradable)
        if f.empty: return []
        f=f[f.exchange.eq('NSE')]
        keys=sorted(set(f.trading_symbol.astype(str)))
        return [x for x in ['NIFTY','BANKNIFTY','INDIAVIX'] if x in keys]+[x for x in keys if x not in ['NIFTY','BANKNIFTY','INDIAVIX']]
    def label(k):
        if master.empty: return k
        f=master[(master.exchange=='NSE') & (master.trading_symbol==k)]
        return f'{k} · {f.iloc[0]["name"]}' if not f.empty else k
    def symbol(key):
        u=universe()
        if not u: st.warning('No classified instruments available'); st.stop()
        return st.selectbox(tr('Instrument'),u,index=u.index('RELIANCE') if 'RELIANCE' in u else 0,key=key,format_func=label)
    def chart(df, kind='Line', indicators=False, level=0):
        fig=go.Figure()
        if kind=='Candles': fig.add_candlestick(x=df.index,open=df.open,high=df.high,low=df.low,close=df.close,increasing_line_color='#2dd4bf',decreasing_line_color='#fb7185')
        else: fig.add_scatter(x=df.index,y=df.close,line=dict(color='#7047eb'),name='Close')
        if indicators:
            for n in (9,21): fig.add_scatter(x=df.index,y=df.close.ewm(span=n,adjust=False).mean(),name=f'EMA {n}')
            avg=df.close.rolling(20).mean(); sd=df.close.rolling(20).std()
            for y,n in [(avg+2*sd,'Upper band'),(avg-2*sd,'Lower band')]: fig.add_scatter(x=df.index,y=y,name=n,line=dict(dash='dot'))
        if level>0: fig.add_hline(y=level,line_color='#22d3ee')
        fig.update_layout(template='plotly_white',paper_bgcolor='#ffffff',plot_bgcolor='#ffffff',height=330,margin=dict(l=10,r=10,t=10,b=10),xaxis_rangeslider_visible=False,dragmode='pan')
        st.plotly_chart(fig,use_container_width=True,config={'modeBarButtonsToAdd':['drawline','drawrect','eraseshape'],'displaylogo':False})
    if page=='Home':
        title('Welcome to SARA TRADE','Research · Analyse · Practise · Build strategies')
        if '_s3_home' not in s or st.button('Refresh market snapshot', key='ultimate_refresh'):
            s['_s3_home']={}
            for k in ['NIFTY','BANKNIFTY','BSE:SENSEX','INDIAVIX']:
                try: s['_s3_home'][k]=quote(k)
                except Exception as e: st.warning(f"{k}: {str(e)[:180]}")
        for col,k in zip(st.columns(4),['NIFTY','BANKNIFTY','BSE:SENSEX','INDIAVIX']):
            q=s['_s3_home'].get(k,{})
            col.metric(k,q.get('last_price','—'),q.get('day_change_perc'))
        left,right=st.columns([3,1],gap='medium')
        with left:
            with st.container(border=True):
                a,b=st.columns([3,1]); a.markdown('**Market overview**'); interval=b.selectbox('Interval',['5m','15m','1h','1d'],key='ultimate_home_interval')
                k=st.selectbox('Instrument',universe(),key='ultimate_home_symbol',format_func=label)
                try: chart(history(k,interval),'Candles',True)
                except Exception as e: st.warning('Historical candles unavailable: '+str(e)[:200])
        with right:
            with st.container(border=True):
                st.markdown('**Market snapshot**')
                st.caption('On-demand broker quotes · not a streaming panel')
                for k,q in s['_s3_home'].items(): st.write(k, q.get('last_price','—'))
                st.markdown('**Quick actions**')
                for p in ['Explore','Stock details','Watchlists','Market charts']:
                    if st.button(tr(p),key='ultimate_home_'+p,use_container_width=True): go_page(p)
        a,b=st.columns(2)
        with a:
            with st.container(border=True):
                st.markdown('**Practice safely**'); st.caption('Switch to Practice to use virtual money. No orders reach Groww.')
        with b:
            with st.container(border=True):
                st.markdown('**Research centre**'); st.caption('Switch to Strategies for historical downloads and backtesting.')
    elif page=='Stock details':
        title('Stock details','Price history, technical overlays and broker quote.')
        k=symbol('s3_stock'); a,b,c=st.columns(3); interval=a.selectbox('Interval',['1d','5m','15m','1h']); kind=b.radio('Chart',['Line','Candles'],horizontal=True); ind=c.checkbox('EMA + Bollinger bands')
        level=st.number_input('Horizontal price marker (0 = off)',min_value=0.0)
        try:
            df=history(k,interval); chart(df,kind,ind,level)
            try:
                q=quote(k); st.metric(k,q.get('last_price','—'),q.get('day_change_perc'))
            except Exception as e: st.caption('Quote unavailable: '+str(e)[:150])
        except Exception as e: st.warning('Price data unavailable: '+str(e)[:200])
        a,b=st.columns(2)
        a.caption('Live orders are available only in Live trading workspace.')
        b.caption('Switch to Practice for virtual orders.')
        st.caption('Company financials, news and shareholding require a separate licensed data source.')
    elif page=='Explore':
        title('Explore','Screen a selected basket using actual broker quotes; not an exchange-wide scan.')
        picks=st.multiselect('Instruments (up to 12)',universe(),default=[x for x in ['RELIANCE','TCS','INFY','SBIN'] if x in universe()],max_selections=12,format_func=label)
        if st.button('Scan selected instruments'):
            rows=[]
            for k in picks:
                try:
                    q=quote(k); rows.append({'Symbol':k,'Price':q.get('last_price'),'Change %':q.get('day_change_perc')})
                except Exception as e: st.warning(f"{k}: {str(e)[:180]}")
            s['_s3_scan']=pd.DataFrame(rows)
        f=s.get('_s3_scan',pd.DataFrame()).copy()
        if not f.empty:
            f['Change %']=pd.to_numeric(f['Change %'],errors='coerce'); f=f.dropna(subset=['Change %']); lo=st.number_input('Minimum change %',value=-100.0); f=f[f['Change %']>=lo]
            if not f.empty:
                f['Size']=1; st.plotly_chart(px.treemap(f,path=['Symbol'],values='Size',color='Change %',color_continuous_scale='RdYlGn',color_continuous_midpoint=0).update_layout(height=280,margin=dict(l=0,r=0,t=0,b=0)),use_container_width=True); st.dataframe(f.drop(columns='Size').sort_values('Change %',ascending=False),height=180,hide_index=True)
    elif page=='Multi-chart':
        title('Multi-chart','Compare two or four instruments using historical candles.')
        n=st.radio('Panels',[2,4],horizontal=True); picks=st.multiselect('Symbols',universe(),default=universe()[:n],max_selections=n,format_func=label,key=f'multi_{n}')
        if st.button('Load charts'): s['_s3_multi']=picks
        for i,k in enumerate(s.get('_s3_multi',picks)[:n]):
            if i%2==0: cols=st.columns(2)
            with cols[i%2]:
                st.write(k)
                try: chart(history(k,'1d'),'Candles')
                except Exception as e: st.warning(str(e)[:200])
    elif page=='Payoff':
        title('Payoff','Expiry-only hypothetical option payoff; excludes fees and margin.')
        spot=st.number_input('Reference underlying price',min_value=1.0,value=100.0); n=st.slider('Legs',1,4,2); x=np.linspace(spot*.5,spot*1.5,201); y=np.zeros_like(x)
        for i in range(n):
            a,b,c,d,e=st.columns(5); side=a.selectbox('Side',['Buy','Sell'],key=f'ps{i}'); typ=b.selectbox('Type',['Call','Put'],key=f'pt{i}'); strike=c.number_input('Strike',min_value=1.,value=spot,key=f'pk{i}'); premium=d.number_input('Premium',min_value=0.,value=5.,key=f'pp{i}'); qty=e.number_input('Units',min_value=1,value=1,key=f'pq{i}'); y+=(1 if side=='Buy' else -1)*qty*(np.maximum(x-strike if typ=='Call' else strike-x,0)-premium)
        st.line_chart(pd.DataFrame({'Expiry P&L':y},index=x),height=260)
    elif page=='Paper trading':
        title('Paper trading','Session-only virtual cash equity simulation. No live orders.')
        cash=s.setdefault('_s3_cash',100000.); holdings=s.setdefault('_s3_holdings',{}); log=s.setdefault('_s3_trades',[])
        st.metric('Virtual cash',f'₹{cash:,.2f}'); k=st.selectbox('Stock',universe(True),format_func=label); side=st.radio('Action',['Buy','Sell'],horizontal=True); qty=st.number_input('Shares',min_value=1,max_value=100000,value=1)
        a,b=st.columns(2); fee=a.number_input('Estimated fee per side (%)',0.,5.,0.05,key='paper_fee')/100; slip=b.number_input('Slippage (%)',0.,5.,0.05,key='paper_slip')/100
        if k is not None:
            iv=st.radio('Chart timeframe',['1m','3m','5m','15m','30m','45m','1h','2h','3h','4h','1d','1w'],index=2,horizontal=True,key='paper_chart_iv')
            @st.fragment(run_every=15.0)
            def paper_chart():
                try: chart(history(k,iv),'Candles')
                except Exception as e: st.warning('Chart unavailable: '+str(e)[:200])
            paper_chart()
            live=st.fragment(run_every=1.0)
            @live
            def paper_price():
                try:
                    q=quote(k); st.metric('Latest quote',f"₹{q['last_price']:,.2f}"); st.caption(f"{q['source']} · quote age {q['age']:.1f}s")
                except Exception: st.caption('Waiting for fresh timestamped quote; simulated fills blocked.')
            paper_price()
        if st.button('Simulate at latest available quote',disabled=k is None):
            try:
                p=float(quote(k)['last_price'])*(1+slip if side=='Buy' else 1-slip); cost=p*qty*(1+fee if side=='Buy' else 1-fee)
                if not np.isfinite(p) or p<=0: raise ValueError()
                if (side=='Buy' and cost>cash) or (side=='Sell' and qty>holdings.get(k,0)): st.error('Insufficient virtual cash or shares.')
                else:
                    sign=1 if side=='Buy' else -1; s['_s3_cash']=cash-sign*cost; holdings[k]=holdings.get(k,0)+sign*qty; log.append({'Symbol':k,'Side':side,'Qty':qty,'Price':p,'Fee':p*qty*fee,'Time':str(pd.Timestamp.now(tz='Asia/Kolkata'))}); st.rerun()
            except Exception: st.error('Quote unavailable; no simulated fill.')
        st.dataframe(pd.DataFrame(list(holdings.items()),columns=['Symbol','Shares']),height=140); st.dataframe(pd.DataFrame(log),height=160); st.download_button('Export simulated trades',pd.DataFrame(log).to_csv(index=False),'paper_trades.csv'); st.caption('Latest quote is not a guaranteed executable price. Configured estimated fees and slippage included. No actual broker order.')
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
