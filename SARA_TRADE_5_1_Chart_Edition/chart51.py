"""Native Plotly chart; no external chart CDN or custom component handshake."""
import pandas as pd
import plotly.graph_objects as go
from plotly.subplots import make_subplots

def figure(frame, kind='Candles', volume=False, levels=None):
    f=frame.copy().sort_index(); f=f[~f.index.duplicated(keep='last')]
    f=f.dropna(subset=['open','high','low','close'])
    if f.empty: raise ValueError('No complete OHLC candles available')
    fig=make_subplots(rows=2 if volume else 1,cols=1,shared_xaxes=True,row_heights=[.8,.2] if volume else [1],vertical_spacing=.03)
    if kind=='Candles': fig.add_trace(go.Candlestick(x=f.index,open=f.open,high=f.high,low=f.low,close=f.close,name='Price',increasing_line_color='#159b78',decreasing_line_color='#e05270'),row=1,col=1)
    else: fig.add_trace(go.Scatter(x=f.index,y=f.close,name='Price',line=dict(color='#7047eb'),fill='tozeroy' if kind=='Area' else None),row=1,col=1)
    if volume and 'volume' in f: fig.add_trace(go.Bar(x=f.index,y=f.volume,name='Volume'),row=2,col=1)
    for name,p in (levels or {}).items():
        if p>0: fig.add_hline(y=p,annotation_text=name,line_dash='dot',row=1,col=1)
    fig.update_layout(height=510,template='plotly_white',margin=dict(l=10,r=10,t=20,b=10),dragmode='pan',uirevision='price',showlegend=False)
    fig.update_xaxes(rangeslider_visible=False); fig.update_yaxes(side='right',row=1,col=1)
    return fig
