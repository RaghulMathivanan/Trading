import unittest
import pandas as pd
from algo60 import Rules,run
class AlgoTests(unittest.TestCase):
 def test_invalid(self):
  with self.assertRaises(ValueError): Rules(fast=21,slow=9)
 def test_no_future(self):
  f=pd.DataFrame({'close':[10,9,8,7,8,10,12,11,10,9]},index=pd.date_range('2025-01-01',periods=10)); f['open']=f.close; f['high']=f.close+.1; f['low']=f.close-.1
  r=Rules(2,3,1,.2,.3,1000); a,t=run(f,r); b,_=run(f.iloc[:8],r); pd.testing.assert_series_equal(a.iloc[:8],b)
 def test_no_cash(self):
  f=pd.DataFrame({'open':[100]*10,'high':[101]*10,'low':[99]*10,'close':[100]*10},index=pd.date_range('2025-01-01',periods=10)); a,t=run(f,Rules(),10); self.assertTrue(t.empty); self.assertEqual(a.iloc[-1],10)
