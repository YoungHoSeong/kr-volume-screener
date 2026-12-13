"""오늘 지정가로 기다릴 만한 후보 (규칙 밖 관찰 목록) + AI 분석

운영 규칙은 하락장에 신규 매수를 쉬지만, 사용자가 직접 판단할 수 있도록 '규칙 밖'에서 볼 만한 자리를 따로 정리한다.
최근 스크리너 결과(조건 통과 종목 전체)를 국면 관문 없이 다시 거르고, 검증에서 나온 교훈을 적용한다.

  - 진입은 18-A: 진입참고가에 지정가 (추격 금지). 진입가가 종가보다 10% 넘게 아래면 제외(너무 먼 자리)
  - 손익비 = (1차 저항 − 진입) ÷ (진입 − 손절) ≥ 1.5
  - 5일 +30% 이상 급등 종목 제외 (검증: 20일 뒤 중앙값 −10%)
  - 재무 '주의', 악재 공시 리스크 있는 종목 제외
  - 점수: 손익비 + 외국인·기관 5일 순매수(둘 다 +면 가점) + 총점

출력: <dir>/ai_brief.md 맨 앞에 '오늘 지정가로 기다릴 만한 후보' 섹션을 붙인다(대시보드 AI 브리핑에 보임).
로그에는 개수만 남긴다(공개 저장소).
사용: python today_pick.py results/20261211
"""
from __future__ import annotations

import json
import os
import sys
from pathlib import Path

import numpy as np
import pandas as pd

import ai_brief as AB

MARK = "<!-- today_pick -->"
SYSTEM = """너는 국내 주식 스윙 트레이딩 전문가다. 사용자는 숫자 표보다 쉬운 말과 한 줄 결론을 원한다.
아래 원칙은 우리가 9년치 데이터로 검증해서 얻은 것이니 반드시 지킨다.
- 추격 매수 금지: 진입가에 지정가로 걸고 내려올 때만 산다(7년 검증: 시초가 추격 −15%, 지정가 +25%).
- 5일 +30% 급등주는 이후 20일 중앙값 −10%라 피한다.
- 지금 코스피·코스닥은 하락장이라 운영 규칙은 신규 매수를 쉰다. 이 목록은 '규칙 밖 관찰'이므로 비중은 평소의 절반 이하, 손절은 반드시 지킨다고 안내한다.
- 숫자는 입력에 있는 값만 쓴다. 지어내지 않는다. 뉴스·공시는 입력의 공시_목록만 근거로 하고 없으면 언급하지 않는다.
형식: 마크다운. 맨 위 한 줄 결론. 그다음 종목마다 '### 종목명(코드)' 아래 3~4줄: 왜 볼 만한지(패턴·수급·재무 중 입력 근거), 지정가·손절·1차 목표(100만 원 넣으면 손절 시 얼마 잃고 목표 시 얼마 버는지), 조심할 점.
마지막에 '오늘 장에서 확인할 것' 3줄. 전체 1,500자 이내."""


def num(x):
    try:
        v = float(x)
        return v if np.isfinite(v) else None
    except (TypeError, ValueError):
        return None


def shortlist(d: Path, top: int = 6) -> pd.DataFrame:
    parts = []
    for f in sorted(d.glob("candidates*.csv")):
        try:
            x = pd.read_csv(f, dtype={"종목코드": str})
        except Exception:  # noqa: BLE001
            continue
        if x.empty:
            continue
        x["_전략파일"] = f.stem.replace("candidates", "").strip("_") or "기본"
        parts.append(x)
    if not parts:
        return pd.DataFrame()
    c = pd.concat(parts, ignore_index=True)
    c["종목코드"] = c["종목코드"].astype(str).str.zfill(6)
    rows = []
    for t, g in c.groupby("종목코드"):
        r = g.iloc[0].to_dict()
        r["걸린전략"] = ",".join(sorted(set(g["_전략파일"])))
        e, s, tp, cl = num(r.get("진입참고")), num(r.get("무효화")), num(r.get("1차저항")), num(r.get("종가"))
        if not (e and s and tp and cl) or e <= s or tp <= e:
            continue
        rr = (tp - e) / (e - s)
        r5 = num(r.get("수익률_5일")) or 0
        if rr < 1.5 or e < cl * 0.90 or r5 >= 0.30:
            continue
        if str(r.get("재무등급") or "") == "주의" or str(r.get("공시_리스크") or "").strip() not in ("", "nan", "None"):
            continue
        f5, i5 = num(r.get("외국인_5일")) or 0, num(r.get("기관합계_5일")) or 0
        score = rr + (1.0 if f5 > 0 and i5 > 0 else 0.4 if f5 > 0 or i5 > 0 else 0) + (num(r.get("총점")) or 0) / 100
        r.update(손익비_지정가=round(rr, 2), 진입까지=round(e / cl - 1, 4), 손절폭=round(s / e - 1, 4),
                 목표폭=round(tp / e - 1, 4), _점수=round(score, 3),
                 손실_100만=round((s / e - 1) * 1e6), 수익_100만=round((tp / e - 1) * 1e6))
        rows.append(r)
    out = pd.DataFrame(rows)
    if out.empty:
        return out
    return out.sort_values("_점수", ascending=False).head(top)


KEEP = ["종목코드", "종목명", "시장", "종가", "진입참고", "무효화", "1차저항", "손익비_지정가", "진입까지", "손절폭", "목표폭",
        "손실_100만", "수익_100만", "수익률_5일", "외국인_5일", "기관합계_5일", "재무등급", "재무근거", "패턴", "걸린전략",
        "업종추세", "상승테마", "매물대저항", "진입상태", "공시_목록", "총점"]


def main():
    d = Path(sys.argv[1]) if len(sys.argv) > 1 else sorted(p for p in Path("results").iterdir() if p.name.isdigit())[-1]
    sl = shortlist(d)
    print(f"[오늘 관찰 후보] {d.name} 기준 {len(sl)}종목", file=sys.stderr)
    if sl.empty:
        body = "## 오늘 지정가로 기다릴 만한 후보 (규칙 밖 관찰)\n\n손익비 1.5 이상이면서 진입가가 가까운 종목이 없습니다. 오늘은 현금으로 기다리는 날입니다.\n"
    else:
        rows = sl[[k for k in KEEP if k in sl.columns]].replace({np.nan: None}).to_dict("records")
        user = (f"기준일 {d.name} 종가 기준 후보 JSON이다. 위 원칙과 형식대로 '오늘 지정가로 기다릴 만한 후보'를 써라. "
                "후보를 점수순으로 다루되, 원칙에 비춰 약한 종목은 '이번엔 보류'로 분명히 말해라.\n\n"
                + json.dumps(rows, ensure_ascii=False, default=str))
        try:
            if os.getenv("LLM_BASE_URL") and os.getenv("LLM_API_KEY"):
                txt = AB.call_gateway(SYSTEM, user, max_tokens=3000)
            elif os.getenv("ANTHROPIC_API_KEY"):
                res = AB.call_claude({"model": AB.MODEL, "max_tokens": 3000, "system": SYSTEM,
                                      "messages": [{"role": "user", "content": user}]})
                txt = "".join(b.get("text", "") for b in res.get("content", []) if b.get("type") == "text")
            else:
                raise RuntimeError("LLM 키 없음")
        except Exception as e:  # noqa: BLE001
            print(f"  AI 실패 {type(e).__name__} — 표만 씀", file=sys.stderr)
            lines = [f"- {r['종목명']}({r['종목코드']}): 지정가 {r['진입참고']:,.0f} · 손절 {r['무효화']:,.0f} · 1차 목표 {r['1차저항']:,.0f} · "
                     f"손익비 {r['손익비_지정가']}" for r in rows]
            txt = "\n".join(lines)
        body = "## 오늘 지정가로 기다릴 만한 후보 (규칙 밖 관찰)\n\n" + txt.strip() + "\n"
    p = d / "ai_brief.md"
    old = p.read_text(encoding="utf-8") if p.exists() else ""
    if MARK in old:
        old = old.split(MARK, 2)[-1]
    p.write_text(f"{MARK}\n{body}\n{MARK}\n\n{old.lstrip()}", encoding="utf-8")
    print("  ai_brief.md 맨 앞에 추가", file=sys.stderr)


if __name__ == "__main__":
    main()
