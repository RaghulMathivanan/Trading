import os, sys, time, asyncio, secrets, math, io, threading
from pathlib import Path
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo
from fastapi import FastAPI, HTTPException, Header, WebSocket, WebSocketDisconnect
from pydantic import BaseModel, Field
import requests, pandas as pd
sys.path.insert(0,str(Path(__file__).resolve().parents[1]/'legacy'))
from engine5 import candles, fill
from algo60 import Rules, run
app=FastAPI(title='SARA TRADE 7.0')
sessions={}
order_lock=threading.Lock()
DEMO=os.getenv('SARA_DEMO','0')=='1'
def session(authorization):
    key=(authorization or '').removeprefix('Bearer ')
    s=sessions.get(key)
    if not s or s['expires']<time.time(): raise HTTPException(401,'Session expired')
    return s
class Login(BaseModel):
    access_token:str=''
@app.post('/api/session')
def login(body:Login):
    if not DEMO:
        try:
            r=requests.get(os.environ['SUPABASE_URL'].rstrip('/')+'/auth/v1/user',headers={'apikey':os.environ['SUPABASE_ANON_KEY'],'Authorization':'Bearer '+body.access_token},timeout=8)
            if r.status_code!=200: raise ValueError()
        except Exception: raise HTTPException(401,'Supabase verification failed')
    key=secrets.token_urlsafe(32); sessions[key]={'expires':time.time()+1800,'cash':100000.,'holdings':{},'broker':None,'cache':{},'orders':[]}; return {'token':key,'demo':DEMO}
class Broker(BaseModel):
    token:str
@app.post('/api/broker')
def connect(b:Broker,authorization:str=Header('')):
    s=session(authorization)
    if DEMO: raise HTTPException(400,'Demo cannot connect broker')
    try:
        from growwapi import GrowwAPI
        s['broker']=GrowwAPI(b.token); s['cache'].clear()
    except Exception: raise HTTPException(502,'Broker initialization failed')
    return {'initialized':True,'verified':False}
def history(s,symbol,interval):
    key=(symbol,interval); now=time.monotonic(); old=s['cache'].get(key)
    if old and now-old[0]<30:return old[1]
    if interval not in ('1m','5m','15m','30m','1H','1D'):raise HTTPException(400,'Unsupported interval')
    mins={'1m':1,'5m':5,'15m':15,'30m':30,'1H':60,'1D':1440}[interval]
    if DEMO:
        end=int(time.time())//(mins*60)*(mins*60); data=[]
        for i in range(160):
            p=100+math.sin(i*.24)*4+i*.05; c=p+math.sin(i)*.7
            data.append(dict(time=end-(159-i)*mins*60,open=p,high=max(p,c)+.4,low=min(p,c)-.4,close=c))
    else:
        g=s['broker'];
        if not g:raise HTTPException(409,'Connect Groww first')
        try:
            ex,sy=symbol.split(':',1); end=datetime.now(ZoneInfo('Asia/Kolkata')); start=end-timedelta(days=7 if mins<1440 else 180)
            r=g.get_historical_candle_data(trading_symbol=sy,exchange=ex,segment='CASH',start_time=start.strftime('%Y-%m-%d %H:%M:%S'),end_time=end.strftime('%Y-%m-%d %H:%M:%S'),interval_in_minutes=mins)
            f=candles(r.get('payload',r).get('candles',[])); data=[dict(time=int(t.tz_localize('Asia/Kolkata').timestamp()),**{k:float(row[k]) for k in ['open','high','low','close']}) for t,row in f.iterrows()]
        except Exception:raise HTTPException(502,'Historical request failed; check symbol, SDK and entitlement')
    s['cache'][key]=(now,data);return data
@app.get('/api/history')
def get_history(symbol:str='NSE:RELIANCE',interval:str='5m',authorization:str=Header('')):return history(session(authorization),symbol,interval)
@app.websocket('/api/feed')
async def feed(ws:WebSocket):
    await ws.accept()
    try:
        msg=await asyncio.wait_for(ws.receive_json(),10);s=session('Bearer '+msg['token']);symbol=msg['symbol'];ex,sy=symbol.split(':',1)
        while s['expires']>time.time():
            if DEMO:p=108+math.sin(time.time()/4)*2
            else:
                if not s['broker']:break
                r=await asyncio.to_thread(s['broker'].get_ltp,segment='CASH',exchange_trading_symbols=f'{ex}_{sy}');p=r.get('payload',r)[f'{ex}_{sy}'];p=float(p.get('ltp',p.get('last_price'))) if isinstance(p,dict) else float(p)
            await ws.send_json({'symbol':symbol,'price':p,'received_at':time.time(),'source':'simulation' if DEMO else 'REST relay','exchange_timestamp':None});await asyncio.sleep(2)
    except (WebSocketDisconnect,Exception):pass
    finally:
        try:await ws.close()
        except Exception:pass
class Order(BaseModel):
    symbol:str; side:str; quantity:int=Field(gt=0,le=10000); request_id:str
@app.post('/api/paper')
def paper(o:Order,authorization:str=Header('')):
    s=session(authorization)
    if not DEMO:raise HTTPException(409,'Paper fills disabled until exchange timestamp validation is implemented')
    with order_lock:
        if any(x['id']==o.request_id for x in s['orders']):raise HTTPException(409,'Duplicate order')
        try:s['cash'],s['holdings'],trade=fill(s['cash'],s['holdings'],o.symbol,o.side,o.quantity,108+math.sin(time.time()/4)*2,.001,.0005)
        except ValueError as e:raise HTTPException(400,str(e))
        s['orders'].append(dict(id=o.request_id,**trade));return {'cash':s['cash'],'holdings':s['holdings'],'orders':s['orders']}
@app.get('/api/paper')
def portfolio(authorization:str=Header('')):
    s=session(authorization);return {k:s[k] for k in ('cash','holdings','orders')}
class Backtest(BaseModel):
    csv:str=Field(max_length=2000000);fast:int=9;slow:int=21
@app.post('/api/backtest')
def backtest(b:Backtest,authorization:str=Header('')):
    session(authorization)
    try:
        f=pd.read_csv(io.StringIO(b.csv));f=f.set_index('time');equity,trades=run(f,Rules(fast=b.fast,slow=b.slow));return {'equity':[float(x) for x in equity],'trades':trades.to_json(orient='records',date_format='iso')}
    except Exception:raise HTTPException(400,'Invalid CSV or strategy parameters')
@app.post('/api/live')
def live():raise HTTPException(403,'Live execution locked in migration build; use validated legacy workflow')
