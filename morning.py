"""
아침 브리핑 (평일 08:00 KST): 전일 종가 기준
  1) 보유 종목 — 규칙 기반 손절·익절 참고 상태
  2) 미보유 — 스크리너 후보 중 주가가 '진입 참고' 가격대 근처인 종목
  3) AI 한 줄 체크포인트 (게이트웨이 또는 Anthropic API, 선택)

보유 종목은 Actions 변수 HOLDINGS (대시보드에서 편집, 커밋 없음). 시크릿 HOLDINGS 가 있으면 그쪽 우선,
둘 다 없으면 레포의 holdings.txt. 한 줄에 한 종목:
    종목코드,매수가[,수량][,메모]
    예) 475150,31200,50,SK이터닉스
결과: results/morning/<YYYYMMDD>.json, results/morning/latest.json (results 는 암호화 보관)
"""
from __future__ import annotations

import json
import os
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pandas as pd

import levels as L
import regime as RG
import screener as S

KST = timezone(timedelta(hours=9))
RESULTS = Path("results")
NEAR_BAND = 0.03          # 진입 참고가 ±3%
STRAT_FILES = [("pullback", "눌림목", "candidates_pullback.csv"), ("surge", "거래량 급증", "candidates.csv"),
               ("quiet", "조용한 매집", "candidates_quiet.csv"), ("dryup", "거래량 고갈 후 첫 증가", "candidates_dryup.csv"),
               ("reversal", "추세 전환", "candidates_reversal.csv"), ("shot", "슈팅 후 첫 눌림", "candidates_shot.csv")]


def log(*a):
    print(*a, file=sys.stderr, flush=True)


def nz(x):
    return None if x is None or (isinstance(x, float) and pd.isna(x)) else x


def parse_holdings(text: str) -> list[dict]:
    out = []
    for raw in (text or "").splitlines():
        line = raw.split("#", 1)[0].strip()
        if not line:
            continue
        parts = [p.strip() for p in line.split(",")]
        code = parts[0].zfill(6) if parts[0].isdigit() else parts[0]
        try:
            buy = float(parts[1].replace("_", ""))
        except (IndexError, ValueError):
            log(f"  보유 종목 형식 오류(무시): {line!r}")
            continue
        qty = None
        if len(parts) > 2 and parts[2]:
            try:
                qty = float(parts[2])
            except ValueError:
                qty = None
        out.append({"종목코드": code, "매수가": buy, "수량": qty, "메모": parts[3] if len(parts) > 3 else ""})
    return out


def holding_status(r: dict) -> tuple[str, str]:
    close, stop, tgt = r["종가"], r["무효화"], r.get("1차저항")
    if (r.get("전문가") or {}).get("오닐_한도초과"):
        return "stop", "매수가 -8% 한도 초과 — 오닐 규칙상 손절 검토"
    if close <= stop:
        return "stop", "손절 참고선 이탈 — 규칙상 손절 검토"
    if close <= stop * 1.03:
        return "near_stop", "손절 참고선 3% 이내 — 주의"
    if tgt and close >= tgt * 0.98:
        return "target", "1차 저항 도달 — 규칙상 익절·분할 검토"
    if r.get("MA배열") == "역배열" and close < (r.get("MA20") or close):
        return "weak", "역배열·MA20 아래 — 추세 약화"
    return "hold", "규칙상 보유 유지 구간"


def evaluate_holdings(hold: list[dict], md: S.MarketData, base: str, cfg: S.Config,
                      regimes: dict | None = None, markets: dict | None = None) -> list[dict]:
    out = []
    start = (datetime.strptime(base, "%Y%m%d") - timedelta(days=900)).strftime("%Y%m%d")
    for h in hold:
        t = h["종목코드"]
        row = dict(h)
        try:
            row["종목명"] = md.name(t) or h.get("메모") or t
        except Exception:  # noqa: BLE001
            row["종목명"] = h.get("메모") or t
        try:
            hist = S.sanitize(md.history(start, base, t))
            if len(hist) < cfg.min_history:
                raise ValueError(f"이력 {len(hist)}일")
            m = S.compute_metrics(hist, cfg)
            tm = S.trend_metrics(hist)
            close = float(hist["종가"].iloc[-1])
            r = {"종가": close, **m, **tm}
            lv = S.price_levels(r)
            ex = L.expert_levels(hist, h["매수가"], cfg)
            if ex["합의_손절"]:
                lv["무효화"] = ex["합의_손절"]
            row["1차목표근거"] = L.target_basis(ex.get("합의_목표_규칙")) if ex["합의_목표"] else "단기 저항"
            lv["1차저항"] = ex["합의_목표"] or lv["1차저항"]
            row.update(L.volume_resistance(hist, close))
            lv["저항까지_현재가"] = round(lv["1차저항"] / close - 1, 4) if lv["1차저항"] else None
            row["전문가"] = ex
            mk = (markets or {}).get(t)
            rg = ((regimes or {}).get(mk) or {}).get("국면")
            row["시장"], row["국면"] = mk, rg
            row["대응"] = RG.PLAYBOOK_TEXT.get(rg) if rg else None
            # 운영 청산 = 단기 스윙 A: 손절 = 구조 손절과 (매수가 − ATR22) 중 높은 값, +1R 절반 익절 → 10일선 이탈 정리
            a22 = ex.get("ATR22") or 0
            buy = float(h["매수가"])
            sw = max(float(lv["무효화"]), buy - a22) if a22 else float(lv["무효화"])
            if sw >= buy:                                        # 구조 손절이 이미 매수가 위(수익 중 상향)면 그대로
                sw = float(lv["무효화"])
            lv["무효화"] = round(sw)
            row["익절1R"] = round(buy + (buy - sw)) if buy > sw else None
            row["MA10"] = round(float(hist["종가"].tail(10).mean()))
            tn_ = RG.trail_ma(rg)                                 # 절반 익절 뒤 정리선: 상승장 20일선, 그 밖 10일선 (18-F)
            row["정리선일"], row["정리선"] = tn_, round(float(hist["종가"].tail(tn_).mean()))
            try:
                import charts as CH
                row["차트"] = CH.series(hist)
            except Exception:  # noqa: BLE001
                pass
            row["ATR"] = round(a22) if a22 else None
            row["익절방식"] = "단기 스윙 A"
            # 오르는 중인 보유 종목의 단기 손절: +1R 도달 후에는 매수가와 '돌파한 옛 고점·매물대' 지지 중 높은 값(지지 아래 −0.3ATR)
            trail_stop, trail_why = (lv["무효화"] if lv["무효화"] < close else None), "진입가−ATR"
            if row.get("익절1R") and close >= row["익절1R"]:
                sp_, sn_ = L.support_stop(hist, close, a22, 0) if a22 else (None, "")
                cand_ = [(buy * 1.003, "본전(매수가+왕복비용 0.3%)")] + ([(sp_, sn_)] if sp_ and sp_ < close else [])   # 10일선은 '종가 이탈 시 정리' 규칙으로 따로
                cand_ = [x for x in cand_ if x[0] < close]
                if cand_:
                    trail_stop, trail_why = max(cand_, key=lambda x: x[0])
                    trail_why = f"{trail_why} (+1R 도달 후 올린 손절)"
            row["추적손절"], row["추적손절근거"] = (round(trail_stop) if trail_stop else None), trail_why
            # 알림용 두 손절: 장중(미리 걸어두는 스탑) · 종가(+1R 뒤 남은 물량은 종가가 10일선 아래면 정리)
            moved_ = bool(row.get("익절1R") and close >= row["익절1R"])
            intra = (row["추적손절"] or buy * 1.003) if moved_ else lv["무효화"]
            row["장중손절"] = round(intra)
            row["종가손절"] = row["정리선"] if moved_ and intra < row["정리선"] < close else None
            row["종가손절근거"] = f"{tn_}일선 종가 이탈" if row["종가손절"] else ("5거래일째 종가가 매수가 이하면 정리" if not moved_ else None)
            try:
                import groups as G
                row.update(G.horizons(hist["종가"]))
                row.update(L.horizon_levels(hist, {"진입참고": close, "종가": close, "1차저항": row.get("1차저항"),
                                                   "2차저항": lv.get("2차저항"), "2차근거": lv.get("2차근거"),
                                                   "무효화": float(ex.get("합의_손절") or lv["무효화"]) if (ex.get("합의_손절") or 0) < close else None,
                                                   # 단기: +1R 을 넘긴 보유 종목은 규칙상 손절이 매수가(본전)·10일선으로 올라감
                                                   "스윙손절": trail_stop, "스윙손절근거": trail_why, "ATR": a22 or None}))
            except Exception:  # noqa: BLE001
                pass
            row.update({
                "기준일": hist.index[-1].strftime("%Y%m%d"), "종가": round(close),
                "전일대비": round(close / float(hist["종가"].iloc[-2]) - 1, 4),
                "수익률": round(close / h["매수가"] - 1, 4),
                "평가손익": round((close - h["매수가"]) * h["수량"]) if h.get("수량") else None,
                "무효화": lv["무효화"], "1차저항": lv["1차저항"], "진입참고": lv["진입참고"],
                "손절까지": round(lv["무효화"] / close - 1, 4),
                "저항까지": lv["저항까지_현재가"],
                "MA배열": m["MA배열"], "MA20": m["MA20"], "MA60": m["MA60"],
                "20일고점대비": tm.get("20일고점대비"), "수익률_5일": m["수익률_5일"], "수익률_20일": m["수익률_20일"],
            })
            row["MA10"] = row.get("MA10")
            row["상태"], row["상태설명"] = holding_status(row)
            r1 = row.get("익절1R")
            if row["상태"] in ("hold", "target", "weak") and r1:
                if close >= r1:
                    tn_ = row.get("정리선일") or 10
                    row["상태"], row["상태설명"] = "target", f"+1R 도달 — 절반 익절, 남은 물량 손절을 매수가로 · 나머지는 {tn_}일선 이탈 시 정리"
                    if close < (row.get("정리선") or row["MA10"]):
                        row["상태설명"] = f"+1R 위지만 {tn_}일선 아래 — 절반 익절했다면 나머지 정리 검토"
                elif row["상태"] == "target":
                    row["상태"], row["상태설명"] = "hold", f"1차 저항 근처 · 단기 스윙 기준 +1R({r1:,}원) 전이라 보유"
            if rg == "하락장" and row["상태"] == "hold":
                row["상태설명"] += " · 하락장: 반등 시 비중 축소 검토"
        except Exception as e:  # noqa: BLE001
            row["상태"], row["상태설명"] = "error", f"데이터 확인 불가 ({e})"
        out.append(row)
    order = {"stop": 0, "near_stop": 1, "target": 2, "weak": 3, "hold": 4, "error": 5}
    return sorted(out, key=lambda x: order.get(x["상태"], 9))


def near_entry(day_dir: Path, held: set[str], passed: list[str], verdicts: dict, md=None, base=None, cfg=None,
               today: str | None = None, regimes: dict | None = None) -> list[dict]:
    rows = []
    dropped = 0
    for key, name, f in STRAT_FILES:
        if key not in RG.BUY_PATTERNS:                       # 검증 통과 매수 패턴만 (나머지는 관찰)
            continue
        p = day_dir / f
        if not p.exists() or p.stat().st_size <= 5:
            continue
        df = pd.read_csv(p, dtype={"종목코드": str})
        if "진입참고" not in df:
            continue
        for _, r in df.iterrows():
            close, entry, stop = r["종가"], nz(r.get("진입참고")), nz(r.get("무효화"))
            if r["종목코드"] in held or entry is None or stop is None:
                continue
            if abs(close / entry - 1) > NEAR_BAND * 3:          # 스크리너 종가 기준으로 너무 먼 종목은 조회 생략
                continue
            # 현재가: 오늘까지 조회하면 장중엔 네이버 일봉의 오늘 봉(현재가)이 포함된다
            now_px, prev_px, px_date, hist = float(close), None, base, None
            if md is not None:
                try:
                    st = (datetime.strptime(base, "%Y%m%d") - timedelta(days=900)).strftime("%Y%m%d")
                    hist = S.sanitize(md.history(st, today or base, r["종목코드"]))
                    now_px, px_date = float(hist["종가"].iloc[-1]), hist.index[-1].strftime("%Y%m%d")
                    prev_px = float(hist["종가"].iloc[-2]) if len(hist) > 1 else None
                except Exception as e:  # noqa: BLE001
                    log(f"  현재가 조회 실패 {r['종목코드']}: {type(e).__name__}")
            if now_px <= stop:
                continue
            gap = now_px / entry - 1
            if abs(gap) <= NEAR_BAND:
                lv = {"진입참고": entry, "1차저항": nz(r.get("1차저항")), "손익비_진입참고": nz(r.get("손익비_진입참고")),
                      "종가": close}
                if key != "shot" and hist is not None:        # 전문가 규칙 기준으로 손절·목표 재계산 (스크리너 기준일까지)
                    try:
                        lv.update(L.candidate_levels(hist.loc[:pd.Timestamp(base)], dict(lv), cfg))
                        stop = lv["무효화"]
                    except Exception as e:  # noqa: BLE001
                        log(f"  레벨 재계산 실패 {r['종목코드']}: {type(e).__name__}")
                rr = lv.get("손익비_진입참고")
                ok = lv.get("손익비_통과", bool(rr and rr >= L.MIN_RR))
                if not ok:
                    dropped += 1
                    continue
                rows.append({
                    "전략": key, "전략명": name, "검증통과": key in passed, "판정": verdicts.get(key, ""),
                    "종목코드": r["종목코드"], "종목명": r["종목명"], "시장": r["시장"], "업종": nz(r.get("업종")),
                    "종가": int(close), "현재가": int(now_px), "현재가_등락률": round(now_px / prev_px - 1, 4) if prev_px else None,
                    "가격일": px_date, "진입참고": int(entry), "진입참고대비": round(gap, 4), "무효화": int(stop),
                    "1차저항": nz(lv.get("1차저항")), "손익비_진입참고": nz(lv.get("손익비_진입참고")),
                    "손익비_판정": lv.get("손익비_판정"), "손절근거": lv.get("손절근거"),
                    "총점": int(r["총점"]), "공시_리스크": nz(r.get("공시_리스크")),
                    "고수조건": nz(r.get("고수조건")), "목표근거": lv.get("목표근거"),
                    "진입근거": nz(r.get("진입근거")), "진입상태": nz(r.get("진입상태")),
                    "테마": nz(r.get("테마")), "업종추세": nz(r.get("업종추세")),
                    "단기추세": nz(r.get("단기추세")), "중기추세": nz(r.get("중기추세")), "장기추세": nz(r.get("장기추세")),
                    **{f"{a}_{b}": nz(r.get(f"{a}_{b}")) for a in ("단기", "중기", "장기") for b in ("목표", "손절", "손익비", "근거")}, "상승테마": nz(r.get("상승테마")),
                    "섹터테마_통과": nz(r.get("섹터테마_통과")),
                    **{k: nz(r.get(k)) for k in ("재무등급", "재무근거", "재무보고서", "PER", "PBR")},
                    "ATR": nz(lv.get("ATR") or r.get("ATR")), "스윙손절": nz(lv.get("스윙손절") or r.get("스윙손절")),
                    "스윙1R": nz(lv.get("스윙1R") or r.get("스윙1R")),
                    "국면": ((regimes or {}).get(r["시장"]) or {}).get("국면"),
                    "대응": RG.PLAYBOOK_TEXT.get(((regimes or {}).get(r["시장"]) or {}).get("국면"), None),
                })
    rows.sort(key=lambda x: (not x["검증통과"], -(x["손익비_진입참고"] or 0)))
    log(f"  진입 참고 근처: 손익비 {L.MIN_RR}:1 이상 {len(rows)}건 표시, 미달·저항 직하 {dropped}건 제외")
    return rows


def ai_comment(payload: dict) -> str | None:
    try:
        import ai_brief as A
    except Exception:  # noqa: BLE001
        return None
    system = ("너는 국내 주식 브리핑 보조다. 입력 JSON 의 수치만 써서 장 시작 전 체크포인트를 한국어 평문 5줄 이내로 쓴다. "
              "매수·매도를 권하지 말고 '확인할 것' 위주로. 보유 종목 중 손절·익절 참고 상태가 있으면 먼저 언급. "
              "검증 미통과 전략 종목은 그렇다고 밝힌다. 시장 국면(상승/횡보/하락)과 그 국면의 대응 규칙을 첫 줄에 쓰고, 하락장이면 신규 매수 중단 권장을 분명히 밝힌다. "
              "미장이 있으면 둘째 줄에 어젯밤 미국 지수와 크게 움직인 섹터, 그와 연결된 국내 업종·테마를 쓰고, 진입 검토 종목 중 미장연결이 강세·약세인 종목을 짚는다(참고 정보이며 아직 규칙에 반영되지 않았다고 밝힌다). "
              "업종추세·상승테마가 있으면 지수가 하락장이어도 섹터·테마가 상승 흐름인 종목을 구분해 쓴다. 마지막 줄: 규칙 기반 참고이며 투자 권유가 아닙니다.")
    user = json.dumps(payload, ensure_ascii=False, default=str, separators=(",", ":"))
    try:
        if A.GW_URL and os.getenv("LLM_API_KEY"):
            return A.call_gateway(system, user, max_tokens=1200).strip()
        if os.getenv("ANTHROPIC_API_KEY"):
            resp = A.call_claude({"model": A.MODEL, "max_tokens": 1200, "system": system,
                                  "messages": [{"role": "user", "content": user}]})
            return "".join(b.get("text", "") for b in resp.get("content", []) if b.get("type") == "text").strip()
    except Exception as e:  # noqa: BLE001
        log(f"  AI 코멘트 실패: {e!r}")
    return None


def ai_holdings(holdings: list[dict]) -> dict:
    """보유 종목별 AI 종합 판단 {종목코드: 문장}"""
    items = [{"종목코드": h["종목코드"], "종목명": h.get("종목명"), "매수가": h["매수가"], "현재가": h.get("종가"),
              "가격기준": h.get("가격기준"), "수익률": h.get("수익률"), "MA배열": h.get("MA배열"),
              "MA20": h.get("MA20"), "MA60": h.get("MA60"), "수익률_5일": h.get("수익률_5일"), "수익률_20일": h.get("수익률_20일"),
              "장중손절": h.get("장중손절"), "종가손절": h.get("종가손절"), "종가손절근거": h.get("종가손절근거"),
              "전문가규칙": h.get("전문가")} for h in holdings if h.get("전문가")]
    if not items:
        return {}
    try:
        import ai_brief as A
    except Exception:  # noqa: BLE001
        return {}
    system = ("너는 국내 주식 기술적 분석 보조다. 각 보유 종목마다 입력된 전문가 규칙 기준선(오닐, 샹들리에, 장대양봉 중심값, "
              "와이코프, 피보나치, 앵커드 VWAP)과 합의선을 읽고 종합 판단을 한국어 3~4문장으로 쓴다. "
              "반드시: (1) 지금 차트가 어느 패턴에 가장 가까운지, (2) 손절 기준선들이 어디에 모여 있는지(밀집 구간), "
              "(3) 어떤 가격을 지키면 유효하고 어디를 이탈하면 무효인지, (4) 위쪽 저항: 근접저항(현재가 +3% 이내)이 있으면 "
              "'바로 위 근접 저항'으로, 합의_목표는 '그 위 목표선'으로 구분해 둘 다 쓴다. "
              "운영 진입 규칙은 진입가 지정가 매수다(다음날 시가 추격 매수 금지, 진입가까지 내려올 때만 체결, 10거래일 대기). 운영 청산 규칙은 단기 스윙 A다: 손절은 입력의 무효화(매수가 − ATR 기준), +1R(익절1R)에서 절반 익절, 나머지는 종가손절(상승장 20일선, 그 밖 10일선) 이탈 시 정리. 이 기준으로 지금 위치를 설명한다. 손절은 반드시 두 가지로 쓴다: 장중손절(미리 걸어두는 가격)과 종가손절(값이 있으면 '종가가 그 아래 마감 시 정리', 없으면 종가손절근거). "
              "입력 수치만 쓰고, 매수·매도·비중을 지시하지 말고 '참고선'으로 표현한다. "
              "출력은 JSON 객체 하나만: {\"종목코드\": \"판단 문장\", ...}. 다른 텍스트 금지.")
    user = json.dumps(items, ensure_ascii=False, default=str, separators=(",", ":"))
    try:
        if A.GW_URL and os.getenv("LLM_API_KEY"):
            txt = A.call_gateway(system, user, max_tokens=2500)
        elif os.getenv("ANTHROPIC_API_KEY"):
            resp = A.call_claude({"model": A.MODEL, "max_tokens": 2500, "system": system,
                                  "messages": [{"role": "user", "content": user}]})
            txt = "".join(b.get("text", "") for b in resp.get("content", []) if b.get("type") == "text")
        else:
            return {}
        i, j = txt.find("{"), txt.rfind("}")
        data = json.loads(txt[i:j + 1]) if i >= 0 and j > i else {}
        return {str(k).zfill(6): str(v) for k, v in data.items() if isinstance(v, str)}
    except Exception as e:  # noqa: BLE001
        log(f"  보유 종목 AI 판단 실패: {e!r}")
        return {}


def latest_day_dir() -> Path | None:
    days = sorted(p for p in RESULTS.iterdir() if p.is_dir() and p.name.isdigit() and len(p.name) == 8)
    return days[-1] if days else None


def telegram_text(out: dict) -> str:
    """장 시작 전 확인용 짧은 요약 (텔레그램 4,096자 한도 안)"""
    P = lambda x: "-" if x is None else f"{x * 100:+.1f}%"  # noqa: E731
    L_ = [f"🌅 아침 브리핑 {out['작성일'][4:6]}/{out['작성일'][6:]} (기준 {out['기준일'][4:6]}/{out['기준일'][6:]})"]
    for m, r in (out.get("국면") or {}).items():
        L_.append(f"• {('코스피' if m == 'KOSPI' else '코스닥')} {r.get('국면')}{(' ' + str(r.get('지속일')) + '일째') if r.get('지속일') else ''}"
                  f"{(' · 큰 흐름 ' + r['큰흐름']) if r.get('큰흐름') else ''}")
    us = out.get("미장")
    if us:
        idx = " · ".join(f"{x['이름']} {x['등락']:+.2f}%p" if x["단위"] == "%p" else f"{x['이름']} {P(x['등락'])}" for x in us.get("지수", [])[:3])
        L_.append(f"🇺🇸 어젯밤 미국: {idx}")
        mv = [x for x in us.get("섹터", []) if abs(x["등락"]) >= 0.015]
        if mv:
            L_.append("  섹터: " + " · ".join(f"{x['그룹']} {P(x['등락'])}" for x in mv[:5]))
    bp = RESULTS / str(out.get("기준일")) / "bnf_candidates.csv"           # 운영 규칙 B: 하락장 급락 투매 후보
    if bp.exists():
        try:
            bc = pd.read_csv(bp, dtype={"종목코드": str})
        except Exception:  # noqa: BLE001
            bc = pd.DataFrame()
        if len(bc):
            L_.append(f"🔻 급락 투매 후보 {len(bc)} (오늘 시가 · 종목당 1/12 · 손절 −15% · 25일선 복귀 시 매도)")
            for _, r in bc.head(6).iterrows():
                L_.append(f"   {r['종목명']} 종가 {float(r['신호종가']):,.0f} · {r['진입근거']} · 25일선 {float(r['목표']):,.0f}")
    hs = out.get("보유") or []
    if hs:
        L_.append("📌 보유 종목 (손절선 · 현재)")
        for h in hs:
            flag = {"stop": "⛔", "near_stop": "⚠️", "target": "🎯"}.get(h.get("상태"), "·")
            us_ = h.get("미장연결")
            st_ = f"장중 손절 {h.get('장중손절') or h.get('무효화'):,}" + (f" · 종가 손절 {h['종가손절']:,}({h.get('정리선일') or 10}일선)" if h.get("종가손절") else "")
            L_.append(f"{flag} {h.get('종목명')} {st_} · 현재 {h.get('종가'):,} ({P(h.get('수익률'))})"
                      f"{(' · +1R ' + format(h['익절1R'], ',')) if h.get('익절1R') else ''}"
                      f"{(' · 미국 ' + us_['그룹'] + ' ' + P(us_['등락'])) if us_ and us_.get('판정') != '보통' else ''}")
            if h.get("상태") in ("stop", "near_stop", "target"):
                L_.append(f"   → {h.get('상태설명')}")
        L_.append("   장중 손절은 스탑 주문으로 미리 · 종가 손절은 15:20쯤 현재가가 그 아래면 매도 · 시가가 장중 손절 아래로 열리면 시가 정리")
    near = out.get("진입참고_근처") or []
    if near:
        L_.append(f"🔎 오늘 진입 검토 {len(near)}건: " + ", ".join(n["종목명"] for n in near[:5]))
    if out.get("AI"):
        L_.append("🤖 " + str(out["AI"]).strip().splitlines()[0][:300])
    L_.append("규칙 기반 참고이며 투자 권유가 아닙니다.")
    return "\n".join(L_)[:3900]


def main():
    now = datetime.now(KST)
    day_dir = latest_day_dir()
    if day_dir is None:
        raise SystemExit("results/ 에 스크리너 결과가 없습니다.")
    base = day_dir.name
    cfg = S.Config()
    text = os.getenv("HOLDINGS") or (Path("holdings.txt").read_text(encoding="utf-8")
                                       if Path("holdings.txt").exists() else "")
    hold = parse_holdings(text)
    log(f"[1] 기준일 {base} · 보유 {len(hold)}종목")

    verdicts, passed = {}, []
    try:
        import build_site
        summ = RESULTS / "backtest" / "summary.json"
        if summ.exists():
            verdicts, _, passed = build_site.verdicts(RESULTS / "backtest" / "signals.csv",
                                                      json.loads(summ.read_text(encoding="utf-8")))
    except Exception as e:  # noqa: BLE001
        log(f"  판정 로드 실패: {e!r}")

    meta0 = json.loads((day_dir / "meta.json").read_text(encoding="utf-8"))
    regimes = meta0.get("국면") or {}
    markets = {}
    tk = day_dir / "tickers.csv"
    if tk.exists():
        tdf = pd.read_csv(tk, dtype={"종목코드": str})
        markets = dict(zip(tdf["종목코드"], tdf["시장"]))
    holdings = []
    try:
        md = S.MarketData(cfg.request_sleep)
    except Exception as e:  # noqa: BLE001
        md = None
        log(f"  시세 연결 실패: {e!r}")
    if hold and md is not None:
        # 보유 종목은 오늘까지 조회: 장중이면 네이버 일봉의 오늘 봉(현재가)이 포함된다
        holdings = evaluate_holdings(hold, md, now.strftime("%Y%m%d"), cfg, regimes, markets)
        for h in holdings:
            if h.get("기준일") == now.strftime("%Y%m%d"):
                h["가격기준"] = f"{now:%m/%d %H:%M} 장중" if now.hour * 60 + now.minute < 15 * 60 + 30 else f"{now:%m/%d} 종가"
            elif h.get("기준일"):
                h["가격기준"] = f"{h['기준일'][4:6]}/{h['기준일'][6:]} 종가"
    if holdings:
        judged = ai_holdings(holdings)
        for h in holdings:
            h["AI판단"] = judged.get(h["종목코드"])
        log(f"  보유 종목 AI 판단 {len(judged)}건")
    near = near_entry(day_dir, {h["종목코드"] for h in hold}, passed, verdicts, md=md, base=day_dir.name, cfg=cfg, today=now.strftime("%Y%m%d"), regimes=regimes)
    for n in near:
        if n.get("가격일") == now.strftime("%Y%m%d"):
            n["가격기준"] = f"{now:%m/%d %H:%M} 장중" if now.hour * 60 + now.minute < 15 * 60 + 30 else f"{now:%m/%d} 종가"
        elif n.get("가격일"):
            n["가격기준"] = f"{n['가격일'][4:6]}/{n['가격일'][6:]} 종가"
    log(f"[2] 진입 참고가 근처 {len(near)}종목")

    meta = json.loads((day_dir / "meta.json").read_text(encoding="utf-8"))
    brief_head = None
    ai = day_dir / "ai_brief.md"
    if ai.exists():
        lines = [ln for ln in ai.read_text(encoding="utf-8").splitlines() if ln.strip() and not ln.startswith("#")]
        brief_head = lines[0] if lines else None

    out = {
        "작성시각": now.isoformat(timespec="seconds"), "작성일": now.strftime("%Y%m%d"), "기준일": base,
        "시장_캘린더_경고": meta.get("시장_캘린더_경고", []),
        "전일_브리핑_요약": brief_head,
        "보유": holdings, "진입참고_근처": near,
        "국면": regimes, "매수패턴": list(RG.BUY_PATTERNS),
        "검증통과_전략": passed,
        "규칙": {"손절 참고": "단기 스윙 A: 전문가 규칙 합의선과 (매수가 − ATR22) 중 가까운 쪽", "익절 참고": "+1R(손절폭만큼 상승)에서 절반 익절 → 나머지는 10일선(상승장 20일선) 이탈 시 정리, 5거래일 무반응이면 정리",
                 "진입 참고 근처": f"검증 통과 패턴(눌림목·고갈 후 첫 증가), 현재가가 진입 참고가 ±{int(NEAR_BAND * 100)}% 이내, 손익비 1.5:1 이상"},
    }
    # 어젯밤 미국장: 지수와 섹터 → 국내 업종·테마 연결 (참고 정보, 규칙 반영은 백테스트 검증 후)
    try:
        import groups as G
        us = {} if os.getenv("SKIP_THEMES") else G.fetch_us((now - timedelta(days=12)).strftime("%Y%m%d"))
        if us:
            ref_s = us.get("^GSPC") if us.get("^GSPC") is not None else next(iter(us.values()))
            last = ref_s.index[-1]                                  # 기준일 = 미국 주식 세션 (환율은 24시간이라 제외)
            mv = G.us_group_moves(us, last)
            out["미장"] = {"기준일": last.strftime("%Y%m%d"), "지수": G.us_index_moves(us),
                         "섹터": sorted(({"그룹": g, "등락": v, "국내": ", ".join(k for gg, _, ks in G.US_LINKS if gg == g for k in ks[:4]),
                                        "지표": ", ".join(t for gg, ts, _ in G.US_LINKS if gg == g for t in ts)} for g, v in mv.items()),
                                       key=lambda x: -abs(x["등락"]))}
            for n in near + holdings:
                links = G.link_groups([n.get("업종") or "", n.get("테마") or "", n.get("상승테마") or ""])
                hit = [(g, mv[g]) for g in links if g in mv]
                if hit:
                    g, v = max(hit, key=lambda x: abs(x[1]))
                    n["미장연결"] = {"그룹": g, "등락": v,
                                   "판정": "강세" if v >= G.US_STRONG else "약세" if v <= G.US_WEAK else "보통"}
            log(f"[3] 미국장 {out['미장']['기준일']} 지표 {len(us)}개 · 섹터 {len(mv)}개")
    except Exception as e:  # noqa: BLE001
        log(f"  미국장 실패: {type(e).__name__}")
    out["AI"] = ai_comment({k: out[k] for k in ("기준일", "시장_캘린더_경고", "전일_브리핑_요약", "검증통과_전략", "국면")}
                           | {"미장": out.get("미장")}
                           | {"보유": [{k: h.get(k) for k in ("종목명", "수익률", "상태설명", "손절까지", "저항까지")}
                                       for h in holdings],
                              "진입참고_근처": [{k: n.get(k) for k in ("종목명", "전략명", "검증통과", "진입참고대비",
                                                                "손익비_진입참고", "업종추세", "상승테마", "미장연결", "재무등급", "재무근거")} for n in near[:8]]})
    d = RESULTS / "morning"
    d.mkdir(parents=True, exist_ok=True)
    tg = telegram_text(out)
    if tg:                                         # 장 시작 전 푸시 (텔레그램 비밀값이 있을 때만 워크플로가 보냄, 로그에 내용 안 남김)
        Path("/tmp/morning_telegram.txt").write_text(tg, encoding="utf-8")
    try:
        import provenance as PV
        out["_meta"] = PV.meta("morning", str(out.get("기준일") or out["작성일"]))   # 숫자의 출처(기준일·규칙 버전·코드)
    except Exception:  # noqa: BLE001
        pass
    txt = json.dumps(out, ensure_ascii=False, indent=1, default=str)
    (d / f"{out['작성일']}.json").write_text(txt, encoding="utf-8")
    (d / "latest.json").write_text(txt, encoding="utf-8")
    log(f"[완료] {d / 'latest.json'}")


if __name__ == "__main__":
    main()
