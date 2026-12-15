import streamlit as st
import plotly.graph_objects as go
from chart51 import CONFIG

def render_market_cards(history,quote,go):
    st.subheader('Explore markets')
    st.caption('Load actual broker candles on demand. No synthetic prices.')
    if st.button('Load / refresh market cards',key='cards60refresh'):
        result={}
        for symbol in ['NIFTY','BSE:SENSEX','BANKNIFTY','RELIANCE','TCS','INFY']:
            try:
                f=history(symbol,'15m').tail(24); q=quote(symbol); result[symbol]=(f,q,None)
            except Exception as e: result[symbol]=(None,{},str(e)[:180])
        st.session_state['_groww_cards60']=result
    data=st.session_state.get('_groww_cards60',{})
    for i,symbol in enumerate(['NIFTY','BSE:SENSEX','BANKNIFTY','RELIANCE','TCS','INFY']):
        if i%3==0: cols=st.columns(3)
        with cols[i%3]:
            with st.container(border=True):
                st.markdown('**'+symbol+'**'); f,q,error=data.get(symbol,(None,{},None))
                if f is not None and not f.empty:
                    fig=go.Figure(go.Candlestick(x=list(range(len(f))),open=f.open,high=f.high,low=f.low,close=f.close,increasing_line_color='#00a887',decreasing_line_color='#e25b45')); fig.update_layout(height=115,margin=dict(l=0,r=0,t=0,b=0),xaxis=dict(visible=False,rangeslider_visible=False),yaxis=dict(visible=False),paper_bgcolor='white',plot_bgcolor='white'); st.plotly_chart(fig,config={'displayModeBar':False},key='mini60'+symbol); st.metric('Snapshot',q.get('last_price','—'),q.get('day_change_perc')); st.caption(str(f.index[-1])+' IST candle')
                elif error: st.warning(error)
                else: st.caption('Market data not loaded')
                if st.button('Open chart',key='open60'+symbol):
                    st.session_state['_sara_selected']=symbol; go('Market charts')
