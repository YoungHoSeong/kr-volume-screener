import sys, json
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import numpy as np, pandas as pd
import screener as S

D = "20261208"
days = pd.bdate_range(end="2026-12-08", periods=280)
rng = np.random.default_rng(0)

def make(kind):
    n=len(days); c=np.full(n,10000.0); v=np.full(n,1_000_000.0)
    c = c*(1+rng.normal(0,0.005,n)).cumprod()
    if kind=="good":   # 횡보 + 당일 5배
        c[-60:] = 9000*(1+rng.normal(0,0.004,60)); c[:-60]=c[:-60]*1.3; v[-1]=5_000_000; c[-1]=c[-2]*1.01
    if kind=="ran":    # 20일 +15%
        c[-21:] = np.linspace(9000,10500,21); v[-1]=4_000_000
    if kind=="low_vol":
        c[-60:] = 9000; v[-1]=1_500_000
    if kind=="newhigh":
        c[-60:] = 9000; c[-1]=c[-2]*1.02; c[:-60]=7000; v[-1]=6_000_000
    df=pd.DataFrame({"시가":c,"고가":c*1.01,"저가":c*0.99,"종가":c,"거래량":v},index=days)
    return df

H={"000010":make("good"),"000020":make("ran"),"000030":make("low_vol"),"000040":make("newhigh"),"000050":make("good")}
NAMES={"000010":"좋은전자","000020":"오른바이오","000030":"조용화학","000040":"신고가","000050":"테스트스팩","000055":"좋은전자우"}

class Mock:
    def snapshot(self,d,m):
        rows=[]
        codes=["000010","000020","000030","000040"] if m=="KOSPI" else ["000050","000055"]
        for t in codes:
            h=H.get(t,H["000010"]); last=h.iloc[-1]; prev=h.iloc[-2]
            rows.append({"티커":t,"시가":last.시가,"고가":last.고가,"저가":last.저가,"종가":last.종가,
                         "거래량":last.거래량,"거래대금":last.종가*last.거래량*3,"등락률":(last.종가/prev.종가-1)*100})
        return pd.DataFrame(rows).set_index("티커")
    def market_cap(self,d,m):
        s=self.snapshot(d,m); return pd.DataFrame({"시가총액":s["종가"]*1e8,"상장주식수":1e8},index=s.index)
    def name(self,t): return NAMES[t]
    def history(self,a,b,t): return H[t]
    def net_purchase(self,a,b,m,inv):
        return pd.DataFrame({"순매수거래대금":[1_000_000_000 if inv in("외국인","기관합계") else -5]*5},index=list(H))
    def nearest_business_day(self,d): return D

out=Path("/tmp/scr_out")
S.run(D,out,S.Config(),Mock(),None)
c=pd.read_csv(out/"candidates.csv",dtype={"종목코드":str}); e=pd.read_csv(out/"excluded.csv",dtype={"종목코드":str})
print(c[["종목코드","종목명","거래량배수","수익률_5일","수익률_20일","총점","점수_거래량","점수_안정성","점수_수급","점수_유동성","점수_기술","제안등급","공시_리스크"]].to_string())
print(e.to_string())
print(json.loads((out/"meta.json").read_text())["시장_캘린더_경고"])
assert list(c.종목코드)==["000010"]
print("OK")
