import unittest
import pandas as pd
from turbo53 import ReadCache, preview
class TurboTests(unittest.TestCase):
    def test_cache(self):
        t=[0]; c=ReadCache(2,lambda:t[0]); calls=[]
        def load(): calls.append(1); return {'price':10}
        c.get('a',load)['price']=99
        self.assertEqual(c.get('a',load)['price'],10); self.assertEqual(len(calls),1)
        t[0]=6; c.get('a',load); self.assertEqual(len(calls),2)
        c.get('b',load); c.get('c',load); self.assertNotIn('a',c.items)
    def test_preview(self):
        f=pd.DataFrame({'open':[100.],'high':[102.],'low':[99.],'close':[101.],'volume':[50.]},index=pd.to_datetime(['2026-12-11 09:15']))
        ts=pd.Timestamp('2026-12-11 09:16',tz='Asia/Kolkata').timestamp(); q={'ok':True,'price':104,'last_trade_time':ts}
        out=preview(f,q,'5m',ts+1); self.assertEqual(out.close.iloc[-1],104); self.assertEqual(f.close.iloc[-1],101); self.assertEqual(out.volume.iloc[-1],50)
        self.assertIs(preview(f,q,'5m',ts+11),f)
        self.assertIs(preview(f,q,'1d',ts+1),f)
    def test_no_cross_session(self):
        a=ReadCache(); b=ReadCache(); a.get('x',lambda:1); self.assertEqual(b.get('x',lambda:2),2)
