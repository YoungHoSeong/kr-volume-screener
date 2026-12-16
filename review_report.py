"""실전 추적 복기 집계 출력. 공개 저장소라 로그도 공개된다 → 종목명·코드·가격은 절대 출력하지 않고 전략별 집계만 낸다."""
import pandas as pd

p = pd.read_csv("results/tracking/picks.csv", dtype={"종목코드": str, "신호일": str, "청산일": str, "체결일": str})
d = p[(p["상태"] == "종료") & p["복기"].notna()].copy()
for c in ("수익률", "R", "지수수익률", "최대상승", "최대하락"):
    d[c] = pd.to_numeric(d[c], errors="coerce")
d["이유"] = d["복기"].str.split("(").str[0]
d["보유"] = (pd.to_datetime(d["청산일"]) - pd.to_datetime(d["체결일"])).dt.days
pc = lambda x: "-" if pd.isna(x) else f"{x * 100:+.1f}%"  # noqa: E731


def line(n, g):
    print(f"[집계] {n}: {len(g)}건 평균 {pc(g['수익률'].mean())} 지수 {pc(g['지수수익률'].mean())} 최대상승 {pc(g['최대상승'].median())} "
          f"최대하락 {pc(g['최대하락'].median())} 보유(중앙) {g['보유'].median():.0f}일 R {g['R'].mean():+.2f}")


for name, g in d.groupby("전략명"):
    line(f"■ {name}", g)
    for w, x in sorted(g.groupby("이유"), key=lambda z: -len(z[1])):
        line(f"   {w}", x)
    print(f"[집계]    신호일 {g['신호일'].nunique()}일에 몰림(최다 하루 {g['신호일'].value_counts().iloc[0]}건) · 지수보다 나은 매매 "
          f"{int((g['수익률'] > g['지수수익률']).sum())}/{int(g['지수수익률'].notna().sum())} · 복기확정 {int(g['복기확정'].astype(str).eq('True').sum())} · 당일 손절 {int((g['보유'] == 0).sum())}")
    print(f"[집계]    청산 {g['청산사유'].astype(str).str.split('(').str[0].value_counts().to_dict()}")
for name, g in p[p["상태"] == "보유"].groupby("전략명"):
    r = pd.to_numeric(g["수익률"], errors="coerce")
    print(f"[집계] 채점 중 {name}: {len(g)}건 평균 {pc(r.mean())} 플러스 {int((r > 0).sum())}건")
