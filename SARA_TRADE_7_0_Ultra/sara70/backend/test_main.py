import os,time,statistics
os.environ['SARA_DEMO']='1'
from main import app,history,sessions
from fastapi.testclient import TestClient
c=TestClient(app)
a=c.post('/api/session',json={}).json()['token'];h={'Authorization':'Bearer '+a}
assert c.get('/api/history').status_code==401
assert len(c.get('/api/history',headers=h).json())==160
assert c.get('/api/history?interval=bad',headers=h).status_code==400
order=dict(symbol='NSE:RELIANCE',side='Buy',quantity=1,request_id='one')
assert c.post('/api/paper',headers=h,json=order).status_code==200
assert c.post('/api/paper',headers=h,json=order).status_code==409
b=c.post('/api/session',json={}).json()['token'];assert c.get('/api/paper',headers={'Authorization':'Bearer '+b}).json()['cash']==100000
assert c.post('/api/live').status_code==403
with c.websocket_connect('/api/feed') as w:
    w.send_json({'token':a,'symbol':'NSE:RELIANCE'});assert w.receive_json()['source']=='simulation'
print('8 API assertions passed (demo only)')
t=[]
for _ in range(1000):
    start=time.perf_counter_ns();history(sessions[a],'NSE:RELIANCE','5m');t.append((time.perf_counter_ns()-start)/1000)
print(f'1000 warm in-process history cache calls: median {statistics.median(t):.3f} microseconds; p95 {sorted(t)[949]:.3f} microseconds')
