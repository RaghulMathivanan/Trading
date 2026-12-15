"""Shared interactive price chart, using native Plotly (no external CDN)."""
import pandas as pd
import plotly.graph_objects as go
from plotly.subplots import make_subplots

CONFIG={'displaylogo':False,'scrollZoom':True,'doubleClick':'reset+autosize','displayModeBar':True,'responsive':True,'modeBarButtonsToAdd':['drawline','drawrect','drawopenpath','eraseshape']}

def enhance(fig, revision='price', height=550):
    fig.update_layout(height=height,template='plotly_white',margin=dict(l=8,r=12,t=24,b=12),dragmode='pan',uirevision=revision,hovermode='closest',hoverdistance=30,spikedistance=-1,newshape=dict(line=dict(color='#7047eb',width=2)),modebar=dict(orientation='h'),plot_bgcolor='#ffffff',paper_bgcolor='#ffffff')
    fig.update_xaxes(rangeslider_visible=False,showspikes=True,spikemode='across',spikesnap='cursor',spikedash='dot',spikecolor='#8b819f',spikethickness=1,gridcolor='#f0edf7',fixedrange=False)
    fig.update_yaxes(side='right',showspikes=True,spikemode='across',spikesnap='cursor',spikedash='dot',spikecolor='#8b819f',spikethickness=1,gridcolor='#f0edf7',fixedrange=False,tickformat=',.2f')
    return fig

def figure(frame, kind='Candles', volume=False, levels=None, revision='price', height=550, indicators=False, log=False):
    f=frame.copy().sort_index(); f=f[~f.index.duplicated(keep='last')].dropna(subset=['open','high','low','close'])
    if f.empty: raise ValueError('No complete OHLC candles available')
    volume=volume and 'volume' in f
    fig=make_subplots(rows=2 if volume else 1,cols=1,shared_xaxes=True,row_heights=[.8,.2] if volume else [1],vertical_spacing=.03)
    if kind=='Candles': fig.add_trace(go.Candlestick(x=f.index,open=f.open,high=f.high,low=f.low,close=f.close,name='Price',increasing_line_color='#159b78',decreasing_line_color='#e05270'),row=1,col=1)
    else: fig.add_trace(go.Scatter(x=f.index,y=f.close,name='Price',line=dict(color='#7047eb'),fill='tozeroy' if kind=='Area' and not log else None),row=1,col=1)
    if indicators:
        for n,c in [(9,'#2563eb'),(21,'#f59e0b')]: fig.add_trace(go.Scatter(x=f.index,y=f.close.ewm(span=n,adjust=False).mean(),name=f'EMA {n}',line=dict(color=c,width=1)),row=1,col=1)
    if volume: fig.add_trace(go.Bar(x=f.index,y=f.volume,marker_color=['#159b78' if c>=o else '#e05270' for o,c in zip(f.open,f.close)],name='Volume'),row=2,col=1)
    for name,p in (levels or {}).items():
        if p>0: fig.add_hline(y=p,annotation_text=name,line_dash='dot',row=1,col=1)
    fig.add_hline(y=float(f.close.iloc[-1]),line_dash='dot',line_color='#7047eb',annotation_text=f'Last candle {f.close.iloc[-1]:,.2f}',annotation_position='top right',row=1,col=1)
    fig.update_layout(showlegend=indicators)
    fig.update_yaxes(type='log' if log else 'linear',row=1,col=1)
    return enhance(fig,revision,height)

def render(frame, key, volume=False, kind='Candles', indicators=False, levels=None):
    import streamlit as st
    a,b,c,d=st.columns([2,1,1,1])
    kind=a.selectbox('Chart type',['Candles','Line','Area'],index=['Candles','Line','Area'].index(kind) if kind in ['Candles','Line','Area'] else 0,key=key+'_kind')
    volume=b.checkbox('Volume',value=volume,key=key+'_vol')
    log=c.checkbox('Log scale',key=key+'_log')
    large=d.checkbox('Expand',key=key+'_large')
    st.plotly_chart(figure(frame,kind,volume,levels,revision=key,height=760 if large else 550,indicators=indicators,log=log),use_container_width=True,config=CONFIG,key=key+'_plot')
    st.caption('Drag to pan · scroll to zoom · double-click to reset · toolbar for drawing and fullscreen-style expansion. Last candle is historical, not a live quote.')
