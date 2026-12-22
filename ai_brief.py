"""
스크리너 결과 → Claude AI 브리핑 (웹 검색으로 최근 뉴스·공시 확인)

    ANTHROPIC_API_KEY=... python ai_brief.py out/20261208

출력: <dir>/ai_brief.md (대시보드 전문), <dir>/ai_telegram.txt (텔레그램 요약)
키가 없거나 API 오류가 나면 아무것도 만들지 않고 종료코드 0 으로 끝난다 (스크리너 파이프라인을 막지 않음).
"""
from __future__ import annotations

import argparse
import json
import re
import os
import sys
from pathlib import Path

import pandas as pd

# 프록시(자체 LLM 게이트웨이 등)를 쓸 때는 ANTHROPIC_BASE_URL 을 지정 (예: https://llm.example.com)
API_URL = os.getenv("ANTHROPIC_BASE_URL", "https://api.anthropic.com").rstrip("/") + "/v1/messages"
MODEL = os.getenv("AI_MODEL", "claude-sonnet-5-5")
MAX_SEARCHES = int(os.getenv("AI_MAX_SEARCHES", "8"))
SPLIT = "===TELEGRAM==="

# 자체 LLM 게이트웨이 (OpenAI 유사 형식, 웹 검색 없음). LLM_BASE_URL 이 있으면 이쪽을 쓴다.
GW_URL = os.getenv("LLM_BASE_URL", "").rstrip("/")
GW_MODEL = os.getenv("LLM_MODEL", "claude-sonnet-4-6")
GW_TIMEOUT = 130                                          # 게이트웨이 앞단 120초 + 여유

STRATS = [("pullback", "눌림목", "candidates_pullback.csv"), ("surge", "거래량 급증", "candidates.csv"),
          ("quiet", "조용한 매집", "candidates_quiet.csv"), ("dryup", "거래량 고갈 후 첫 증가", "candidates_dryup.csv"),
          ("reversal", "추세 전환", "candidates_reversal.csv"), ("shot", "슈팅 후 첫 눌림", "candidates_shot.csv"),
          ("shotwatch", "바닥 슈팅 감지(관찰 목록)", "candidates_shotwatch.csv"),
          ("bottom", "바닥 패턴 완성(쌍바닥·역헤드앤숄더·슈팅 후 바닥 다짐)", "candidates_bottom.csv")]

FIELDS = ["종목명", "종목코드", "시장", "업종", "종가", "등락률", "총점", "제안등급", "거래대금", "거래량배수",
          "수익률_5일", "수익률_20일", "수익률_60일", "52주고가대비", "20일고점대비", "MA배열", "MA20대비", "MA60대비",
          "MA120대비", "거래량_5대20", "외국인_당일", "기관합계_당일", "외국인_5일", "기관합계_5일", "연기금_5일",
          "개인_5일", "합산순매수_연속일", "진입참고", "무효화", "1차저항", "손절폭_현재가", "저항까지_현재가",
          "손익비_현재가", "손익비_진입참고", "손익비_판정", "손절근거", "진입상태", "2차목표", "고수조건", "목표근거", "근접저항", "패턴", "넥라인", "공시_리스크", "공시_목록", "재무등급", "재무근거", "재무보고서", "PER", "PBR", "데이터경고",
          "슈팅일", "슈팅경과일", "슈팅상승률", "슈팅거래량배수", "슈팅중간값", "슈팅후고점", "슈팅후고점대비", "조정거래량비", "감지상태",
          "슈팅거래대금", "슈팅거래대금배수", "거래대금_5대60"]

SYSTEM = """너는 국내 주식 퀀트 애널리스트다. 사용자가 매일 받아보는 스크리닝 브리핑을 쓴다.

절대 규칙
1. 수치는 입력 JSON 에 있는 값만 쓴다. 없는 값을 추정해서 쓰지 않는다. 계산이 필요하면 입력값으로만 한다.
2. 매수·매도를 권하지 않는다. "사라/팔아라/목표가" 같은 표현 금지. 대신 '관찰 우선순위'와 '확인할 조건'으로 쓴다.
3. 입력의 backtest_verdicts 를 반드시 반영한다. 검증 미통과 전략에서 나온 종목은 종목명 옆에 [검증 미통과 전략] 이라고 표시하고 비중을 낮춰 다룬다.
4. 웹 검색은 후보 종목의 최근 2주 뉴스·공시, 그리고 시장 맥락 확인에만 쓴다. 검색으로 확인한 사실은 문장 끝에 (출처명, 날짜) 를 붙인다. 확인 못 하면 '확인 불가'라고 쓴다.
5. 거래량 급증 원인이 증자·CB 전환·블록딜·지수 리밸런싱·만기 같은 이벤트로 확인되면 반드시 경고한다.
6-1. 맨 앞에 시장 국면(입력 '국면')과 그 국면의 대응을 한 줄로 쓴다. 하락장이면 '신규 매수 중단 권장'을 분명히 밝힌다. '매수패턴'(검증 통과: 눌림목·고갈 후 첫 증가)에 속한 종목만 '매수 후보'로 부르고, 나머지는 '관찰'로 구분한다. 바닥 슈팅·바닥 패턴은 '바닥 다짐을 지켜볼 관찰 종목'으로만 다룬다.
6. 레벨(진입참고·무효화·1차저항)은 입력값을 그대로 인용하고 '규칙 기반 참고치'라고 밝힌다. '검증된_고수조건'(워크포워드 검증 통과)이 있는 종목을 우선 언급하고 그 조건명을 밝힌다. 검증 안 된 고수조건은 근거로 쓰지 않는다. 손익비_판정이 '미달'이거나 '바로 위 저항'인 종목은 관찰 후보로 올리지 말고, 언급하더라도 손익비가 맞지 않는다고 밝힌다.
7. 한국어, 간결하게. 전문은 900자~1800자 사이.

출력 형식 (정확히 지킬 것)
## 한 줄 요약
## 시장·업종 맥락
## 관찰 종목
(종목마다: ### 종목명 (코드) — 전략, 점수 / 핵심 근거 2~3줄 / 뉴스·공시 확인 결과 / 확인할 조건: 무엇이 나오면 유효, 어디를 이탈하면 무효)
## 주의할 점
## 내일 확인할 것

그 다음 줄에 정확히 ===TELEGRAM=== 을 쓰고, 그 아래에 텔레그램용 요약을 600자 이내 평문으로 쓴다 (마크다운 기호 없이, 종목당 1~2줄).

마지막 문장: "규칙 기반 스크리닝과 AI 요약이며 투자 권유가 아닙니다."
"""


def nz(x):
    return None if x is None or (isinstance(x, float) and pd.isna(x)) else x


def read(p: Path) -> pd.DataFrame:
    return pd.read_csv(p, dtype={"종목코드": str}) if p.exists() and p.stat().st_size > 5 else pd.DataFrame()


def build_context(d: Path) -> dict:
    meta = json.loads((d / "meta.json").read_text(encoding="utf-8"))
    verdicts, passed = {}, []
    sig, summ = Path("results/backtest/signals.csv"), Path("results/backtest/summary.json")
    if summ.exists():
        try:
            import build_site
            v, _, passed = build_site.verdicts(sig, json.loads(summ.read_text(encoding="utf-8")))
            verdicts = v
        except Exception as e:  # noqa: BLE001
            print(f"판정 로드 실패: {e!r}", file=sys.stderr)
    verified = {}
    try:
        cs = json.loads(summ.read_text(encoding="utf-8")).get("조건검증", {}) if summ.exists() else {}
        verified = {k: [c for c, r in rows.items() if r.get("판정") == "채택"] for k, rows in cs.items()}
    except Exception:  # noqa: BLE001
        pass
    cands = {}
    for key, name, f in STRATS:
        df = read(d / f)
        if df.empty:
            cands[key] = {"이름": name, "후보": []}
            continue
        cols = [c for c in FIELDS if c in df.columns]
        if "손익비_통과" in df:                                  # 손익비 통과 종목 우선
            df = df.assign(_ok=df["손익비_통과"].astype(str).eq("True")).sort_values("_ok", ascending=False, kind="stable")
        ver = verified.get(key, [])
        if "고수조건" in df:
            df = df.assign(_ver=df["고수조건"].fillna("").astype(str).apply(lambda z: sum(x in ver for x in z.split(","))))
            df = df.sort_values(["_ok", "_ver"] if "_ok" in df else ["_ver"], ascending=False, kind="stable")
        rows = [{k: nz(v) for k, v in r.items()} for r in df[[c for c in cols if c in df]].head(6).to_dict("records")]
        for r in rows:
            r["검증된_고수조건"] = [x for x in str(r.get("고수조건") or "").split(",") if x in ver]
        cands[key] = {"이름": name, "후보수": len(df), "후보": rows}
    sec = read(d / "sectors.csv")
    sectors = []
    if not sec.empty:
        cols = [c for c in ["업종", "시장", "상태", "활성도", "거래대금증가_중앙값", "5일상승비율", "수익률_5일", "수익률_20일",
                            "시장대비_20일", "52주고가대비"] if c in sec]
        sectors = [{k: nz(v) for k, v in r.items()} for r in sec[cols].to_dict("records")]
    return {
        "기준일": meta["기준일"],
        "시장_캘린더_경고": meta.get("시장_캘린더_경고", []),
        "backtest_verdicts": verdicts,
        "검증_통과_전략": passed,
        "국면": meta.get("국면", {}),
        "매수패턴": ["pullback", "dryup"],
        "전략별_후보": cands,
        "업종": sectors,
        "지표_정의": meta.get("정의", {}),
    }


def call_claude(payload: dict) -> dict:
    import requests
    r = requests.post(API_URL, json=payload, timeout=300, headers={
        "x-api-key": os.environ["ANTHROPIC_API_KEY"],
        "anthropic-version": "2023-06-01",
        "content-type": "application/json",
    })
    if r.status_code >= 400:
        raise RuntimeError(f"API {r.status_code}: {r.text[:500]}")
    return r.json()


def gateway_text(data) -> str:
    """게이트웨이 응답 data 에서 답 글자를 꺼낸다 (형식 변화에 견디도록 여러 모양 지원)"""
    if isinstance(data, str):
        return data
    if isinstance(data, dict):
        for k in ("content", "text", "answer", "message", "output"):
            v = data.get(k)
            if isinstance(v, str):
                return v
            if isinstance(v, dict) and isinstance(v.get("content"), str):
                return v["content"]
            if isinstance(v, list):
                return "".join(b.get("text", "") if isinstance(b, dict) else str(b) for b in v)
        ch = data.get("choices")
        if isinstance(ch, list) and ch:
            m = ch[0].get("message") or {}
            if isinstance(m.get("content"), str):
                return m["content"]
    raise RuntimeError(f"게이트웨이 응답에서 답을 찾지 못함: {str(data)[:300]}")


def call_gateway(system: str, user: str, max_tokens: int = 6000) -> str:
    import requests
    r = requests.post(f"{GW_URL}/chat/completions", timeout=GW_TIMEOUT,
                      headers={"Authorization": f"Bearer {os.environ['LLM_API_KEY']}"},
                      json={"model": GW_MODEL, "maxTokens": max_tokens, "temperature": 0.3,
                            "messages": [{"role": "system", "content": system}, {"role": "user", "content": user}]})
    if r.status_code >= 400:
        raise RuntimeError(f"게이트웨이 {r.status_code}: {r.text[:300]}")
    body = r.json()
    if str(body.get("code", "200")) != "200":
        raise RuntimeError(f"게이트웨이 오류 code={body.get('code')} message={body.get('message')}")
    return gateway_text(body.get("data"))


def run_brief_gateway(ctx: dict, caller=call_gateway) -> tuple[str, str, list[dict]]:
    user = ("아래는 오늘 스크리너 결과 JSON 이다. 규칙과 형식대로 브리핑을 써라. "
            "이번 실행은 웹 검색을 쓸 수 없다. 뉴스·공시 항목은 입력의 공시_목록만 근거로 쓰고, 없으면 '확인 불가'로 표시하라. "
            "검증 통과 전략 후보를 먼저, 그다음 나머지 전략 후보 중 눈여겨볼 것만 다뤄라. 후보가 없으면 업종 맥락 위주로 짧게.\n\n"
            + json.dumps(ctx, ensure_ascii=False, default=str, separators=(",", ":")))
    full = caller(SYSTEM, user).strip()
    brief, tele = (full.split(SPLIT, 1) + [""])[:2] if SPLIT in full else (full, "")
    return brief.strip(), tele.strip(), []


def run_brief(ctx: dict, caller=call_claude) -> tuple[str, str, list[dict]]:
    user = ("아래는 오늘 스크리너 결과 JSON 이다. 규칙과 형식대로 브리핑을 써라. "
            "검증 통과 전략 후보를 먼저, 그다음 나머지 전략 후보 중 눈여겨볼 것만 다뤄라. 후보가 없으면 업종 맥락 위주로 짧게.\n\n"
            + json.dumps(ctx, ensure_ascii=False, default=str))
    messages = [{"role": "user", "content": user}]
    tools = [{"type": "web_search_20250305", "name": "web_search", "max_uses": MAX_SEARCHES,
              "user_location": {"type": "approximate", "country": "KR", "timezone": "Asia/Seoul"}}]
    texts, sources = [], {}
    for _ in range(4):                                   # pause_turn 이어받기
        payload = {"model": MODEL, "max_tokens": 4000, "system": SYSTEM, "messages": messages}
        if tools:
            payload["tools"] = tools
        try:
            resp = caller(payload)
        except RuntimeError as e:
            # 프록시가 웹 검색(서버 도구)을 지원하지 않으면 검색 없이 재시도
            if tools and "tool" in str(e).lower():
                print(f"웹 검색 미지원으로 판단, 검색 없이 재시도: {e}", file=sys.stderr)
                tools = []
                messages[0]["content"] += "\n\n(이번 실행은 웹 검색을 쓸 수 없다. 뉴스·공시는 모두 '확인 불가'로 표시하라.)"
                continue
            raise
        for b in resp.get("content", []):
            if b.get("type") == "text":
                texts.append(b.get("text", ""))
                for c in b.get("citations") or []:
                    if c.get("url"):
                        sources[c["url"]] = c.get("title") or c["url"]
        if resp.get("stop_reason") != "pause_turn":
            break
        messages = messages + [{"role": "assistant", "content": resp["content"]}]
    full = "".join(texts).strip()
    if SPLIT in full:
        brief, tele = full.split(SPLIT, 1)
    else:
        brief, tele = full, ""
    src = [{"title": t, "url": u} for u, t in sources.items() if u.startswith("https://")]
    return brief.strip(), tele.strip(), src


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("dir", nargs="?")
    a = ap.parse_args()
    d = Path(a.dir) if a.dir else sorted(p for p in Path("out").iterdir() if p.is_dir())[-1]
    use_gw = bool(GW_URL and os.getenv("LLM_API_KEY"))
    if not use_gw and not os.getenv("ANTHROPIC_API_KEY"):
        print("LLM_BASE_URL/LLM_API_KEY 또는 ANTHROPIC_API_KEY 없음 — AI 브리핑 생략", file=sys.stderr)
        return
    try:
        ctx = build_context(d)
        brief, tele, src = run_brief_gateway(ctx) if use_gw else run_brief(ctx)
    except Exception as e:  # noqa: BLE001
        print(f"AI 브리핑 실패: {e!r}", file=sys.stderr)
        return
    if not brief:
        print("AI 응답이 비어 있음", file=sys.stderr)
        return
    if src:
        brief += "\n\n### 출처\n" + "\n".join(f"- [{s['title']}]({s['url']})" for s in src[:15])
    brief += f"\n\n_모델: {GW_MODEL + ' (게이트웨이, 웹 검색 없음)' if use_gw else MODEL}_"
    old = (d / "ai_brief.md").read_text(encoding="utf-8") if (d / "ai_brief.md").exists() else ""
    keep = re.findall(r"(<!-- (\w+) -->.*?<!-- \2 -->)", old, flags=re.S)   # 급락 투매·오늘 관찰 등 다른 단계가 붙인 섹션은 보존
    head = "".join(k[0] + "\n\n" for k in keep)
    (d / "ai_brief.md").write_text(head + brief, encoding="utf-8")
    (d / "ai_telegram.txt").write_text(tele or brief[:1200], encoding="utf-8")
    print(f"AI 브리핑 작성: {d / 'ai_brief.md'} ({len(brief)}자, 출처 {len(src)})", file=sys.stderr)


if __name__ == "__main__":
    main()
