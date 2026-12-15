import unittest
from engine5 import candles,fill
from instruments import classify
import pandas as pd
class Tests(unittest.TestCase):
 def test_candles(self):
  f=candles([[1700000000000,10,12,9,11],[1700000000,10,12,9,11,100,20],['2024-01-01',10,8,9,11],['bad',1,2,1,2]])
  self.assertEqual(len(f),1); self.assertEqual(f.iloc[0].oi,20)
 def test_fill(self):
  c,h,_=fill(1000,{},'X','Buy',2,100,.01); self.assertEqual(c,798); self.assertEqual(h['X'],2)
  c,h,_=fill(c,h,'X','Sell',2,110,.01); self.assertAlmostEqual(c,1015.8); self.assertEqual(h['X'],0)
 def test_reject(self):
  for side,qty in [('Buy',20),('Sell',1),('Buy',0)]:
   with self.assertRaises(ValueError): fill(100,{},'X',side,qty,10)
 def test_classify(self):
  f=pd.DataFrame({'instrument_type':['EQ','EQ','INDEX'],'trading_symbol':['TCS','891NTPC33','NIFTY'],'name':['TCS','NTPC','Nifty']})
  self.assertEqual(classify(f).tolist(),['Stocks','Debt / other','Indices'])
if __name__=='__main__': unittest.main()
