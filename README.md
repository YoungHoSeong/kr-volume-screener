# 초기 수급 스크리너 (kr-volume-screener)

국내 주식(KOSPI·KOSDAQ)을 매일 장 마감 후 스크리닝하고, 검증된 규칙으로 **매수 후보·진입 자리·손절·목표·살 수량**을 계산해 비밀번호로 잠근 대시보드에 보여주는 개인용 시스템입니다. 이 문서는 나중에 앱으로 옮길 때 기준 문서로 씁니다.

> 모든 결과는 규칙 기반 참고치이며 투자 권유가 아닙니다. 매매 판단은 사람이 합니다.

---

## 1. 한눈에 보기

```
           ┌──────────── GitHub Actions (스케줄) ────────────┐
 KRX(pykrx)│ 18:30 screener.py ─┬─ tracker.py (실전 추적)     │
 네이버 일봉│                    ├─ ai_brief.py (AI 브리핑)    │
 네이버 테마│                    └─ report.py                  │
 DART 공시 │ 07:35 morning.py  (보유 종목·오늘 진입 검토·AI)   │
 LLM 게이트│ 매월 1일 backtest.py (1년 검증·계좌 시뮬)          │
 웨이      └───────────────┬──────────────────────────────────┘
                           ▼
         results/ ──(AES-256-GCM)──▶ results.enc  (레포에 커밋, save_results.sh 가 동시 저장 병합)
                           ▼
         build_site.py → site/data.json ──(암호화)──▶ data.enc.json
                           ▼
         GitHub Pages 대시보드 (브라우저에서 비밀번호로 복호화)
```

| 화면 | 내용 |
|---|---|
| 내 계좌·아침 | 시장 국면, 보유 종목(국면별 손절·익절), 오늘 진입 검토, 아침 AI 체크포인트, 실전 추적 성과 |
| 스크리닝 결과 › 매수 후보 | 검증 통과 패턴 + 손익비 1.5:1 이상, 종목별로 합친 카드, 진입 자리·살 수량 |
| 스크리닝 결과 › 관찰 | 검증 미통과 패턴, 손익비 미달, 바닥 슈팅·바닥 패턴 |
| 스크리닝 결과 › 업종·테마·주도주 | 주도주(RS+트렌드 템플릿), 테마 강도·대장주, 업종 추세 |
| 스크리닝 결과 › 검증 | 전략별 백테스트, 국면별 계좌 비교, 고수 조건 워크포워드, 슈팅 진입 방식 비교 |

---

## 2. 데이터 소스

| 소스 | 용도 | 비고 |
|---|---|---|
| KRX 정보데이터시스템 (pykrx ≥1.2.10) | 전 종목 시세·거래대금·시가총액, 투자자별 순매수, 지수 OHLCV, 업종 지수 구성 | `KRX_ID`/`KRX_PW` 로그인 필요. 수급 확정치는 18시 이후 |
| 네이버 금융 일봉 (pykrx adjusted) | 수정주가 일봉 900일 | 장중 조회 시 오늘 봉 = 현재가 (아침·현재가 갱신에 사용) |
| 네이버 증권 테마 API | `m.stock.naver.com/api/stocks/theme` 테마 목록·소속 종목 | 비공식. 구조가 바뀌면 테마만 비고 나머지는 정상 |
| DART OpenAPI | 최근 공시 키워드(유상증자, CB/BW, 최대주주 변경, 감사의견, 관리종목 등) | `DART_API_KEY` |
| LLM 게이트웨이 | AI 브리핑·보유 종목 AI 판단 | `LLM_BASE_URL`·`LLM_API_KEY` 우선, 없으면 Anthropic API |

---

## 3. 모듈

| 파일 | 역할 |
|---|---|
| `screener.py` | 하루치 스크리닝. 6개 전략 + 바닥 슈팅 감지 + 바닥 패턴, 레벨·손익비, 고수 조건 태그, 주도주·테마, 업종 추세, 시장 국면 → `out/<날짜>/` |
| `regime.py` | 시장 국면 판별(60·20일선 + ADX)과 국면별 대응 규칙, 매수 패턴 목록 `BUY_PATTERNS` |
| `levels.py` | 전문가 규칙 6종 기준선, 합의 손절·목표, 후보 레벨 재계산, **패턴별 진입 자리 `entry_plan`** |
| `patterns.py` | 쌍바닥·역헤드앤숄더·슈팅 후 바닥 다짐 감지, 측정 목표·넥라인 되돌림 진입 |
| `expert_rules.py` | 국내 고수 조건검색식(키움·시윤주식·하승훈·돈깡) 13개 조건의 일봉 버전 |
| `leaders.py` | RS 점수(오닐 방식), 미너비니 트렌드 템플릿, 테마 수집·강도 |
| `backtest.py` | 1년 패널 재구성 → 전략 신호 → 성과·워크포워드·계좌 시뮬레이션 (`--reanalyze` 로 재수집 없이 재계산) |
| `paper.py` | 가상 매매: 매수 후보를 1천만원 모의 계좌 2개(규칙대로 / 후보 전부)로 매매해 주문·장부·자산곡선 기록, 전략·국면·청산사유·월별 통계 |
| `tracker.py` | 실전 추적(포워드 테스트): 매일 후보를 기록하고 이후 시세로 체결·손절·목표·만료 채점 |
| `morning.py` | 아침 브리핑: 보유 종목 평가(장중 가격), 오늘 진입 검토, AI 코멘트 |
| `ai_brief.py` | 저녁 AI 브리핑 (게이트웨이/Anthropic) |
| `build_site.py` · `vault.py` | 대시보드 데이터 생성, AES-256-GCM 암·복호화 |
| `save_results.sh` | 암호화 결과 저장 시 다른 워크플로와 충돌하면 원격본을 풀어 병합 후 재푸시 |
| `site/index.html` | 단일 파일 대시보드 (로그인·복호화·렌더링·보유 종목 편집) |

---

## 4. 핵심 규칙 (현재 운영 기준)

### 4.1 시장 국면과 대응 (`regime.py`)

| 국면 | 판정 (지수 기준) | 대응 |
|---|---|---|
| 상승장 | 종가 > 60일선, 20일선 > 60일선, ADX(14) ≥ 20 | 추적 손절(보유 중 최고가 − 3×ATR), 고정 목표 없음, 최대 40일, 종목당 최대 20% |
| 횡보장 | 그 밖 | 1차 저항 익절, 손절 참고 이탈 시 정리, 최대 20일, 종목당 최대 15% |
| 하락장 | 종가 < 60일선, 20일선 < 60일선 | 신규 매수 중단 권장 (화면에서 숨기지 않고 경고만) |

종목의 국면은 소속 시장(코스피/코스닥) 지수 기준입니다. 국면은 하루치 판정이 아니라 20·60일선 배열로 본 중기(약 3개월) 추세이며, 화면에는 함께 표시합니다.
- 지속일: 같은 국면이 며칠째인지, 시작일
- 최근 120거래일 국면 막대와 국면별 일수
- 큰 흐름(200일선): 장기 상승(지수 > 200일선, 200일선 상승) / 장기 하락(반대) / 전환 구간(엇갈림), 52주 고점 대비 낙폭

큰 흐름은 참고 정보이며 매수·청산 규칙에는 쓰지 않습니다(검증 전).

### 4.2 패턴 분류

| 구분 | 패턴 | 상태 |
|---|---|---|
| 매수 후보 | 눌림목(`pullback`), 고갈 후 첫 증가(`dryup`) | 검증 통과 |
| 관찰 | 거래량 급증(`surge`), 조용한 매집(`quiet`), 추세 전환(`reversal`) | 효과 불분명 또는 미통과 |
| 관찰 | 슈팅 후 눌림(`shot`), 바닥 슈팅 감지(`shotwatch`) | 진입 방식 4가지 모두 손실 |
| 관찰 | 바닥 패턴(`bottom`: 쌍바닥·역H&S·슈팅 후 바닥 다짐) | 돌파·넥라인 눌림 진입 모두 손실, 관찰용 |

### 4.3 진입 → 손절 → 목표 (모든 계산은 진입 자리 기준)

1. **진입 자리** (`levels.entry_plan`)
   - 눌림목: 현재가 아래 가장 가까운 지지(20일선·매물대·60일선). 지지 +2% 이내면 "지금 구간", 아니면 지지 +0.5% "눌림 대기".
   - 고갈 후 첫 증가: 수축 박스(20일) 상단 돌파 자리. 이미 3% 넘게 위면 박스 상단 +1% 되돌림 대기.
   - 바닥 패턴: 넥라인 +2% 되돌림 대기 (슈팅 후 바닥 다짐은 박스 상단 돌파).
2. **손절** (`levels.expert_levels` 합의선): 오닐 −8% 한도, 샹들리에(22일 고가 − 3×ATR22), 장대양봉 중심값, 와이코프 투매 저점, 피보나치 78.6%. ATR 1개 이상 아래의 구조 손절선 중 가장 가까운 값과 오닐 −8% 중 높은 값. 진입가에서 ATR보다 가까우면 진입가 − ATR까지 넓힘.
3. **목표**: 저항 후보(매물대, 20일 박스 상단, 60일 고가, 60·120일선, **20·60·120주선**, 와이코프 반등 고점, 슈팅 후 고점) 중 진입가 +3% 넘는 첫 값 = 1차 저항. +3% 이내 저항은 "바로 위 저항"으로 따로 표시. 그 위 +3% 넘는 다음 값 = 2차 저항(돌파 시나리오).
4. **손익비** = (1차 저항 − 진입) ÷ (진입 − 손절). 2.0↑ 양호, 1.5~2.0 보통, 1.5 미만 미달. 미달이거나 바로 위 저항이 있으면 매수 후보에서 제외.
5. **살 수량 (집중 운용, 최대 6종목)**: 시드 × 2% ÷ (진입 − 손절), 국면별 비중 상한(상승 20%·횡보 15%·하락 10%). 이전 분산 운용(10종목, 10·7%)은 백테스트 비교 시나리오로 남김. 내 시드는 대시보드 상단 '내 설정'에서 입력(이 기기 + Actions 변수 `SEED` 로 다른 기기와 공유). 가상 매매 계좌는 별도로 1천만원 고정.
6. **분할 매수·매도** (오닐·미너비니 피라미딩, 물타기 금지): 매수 ① 60% 진입 자리 → 매수 ② 40% 종가가 진입가 +3% 이상일 때, 손절을 본전으로. 매도 ① 1차 저항에서 절반 + 남은 물량 손절 본전 → 매도 ② 나머지는 추적 손절(상승장) 또는 2차 저항. 추가분이 2주·20만원 미만이면 분할하지 않고 한 번에 사고판다. 보유 종목에도 추가매수 가능 수량·분할 매도 수량을 표시. 백테스트 시나리오 `7-분할`·`8-분할`로 검증.
7. **단기 스윙 (검증 중)**: 손절 = 계획 손절과 체결가 − ATR 중 높은 값(체결일 저가로 한 번 더 좁힘), 5거래일째 수익이 없으면 정리. A: 5일 안 +1R 절반 익절 후 10일선 이탈 정리 / B: 1차 저항 전량. 백테스트 시나리오 16·17·16-7.

### 4.4 고수 조건검색식 (`expert_rules.py`)
키움 투자대회 우승자 분석 검색식, 시윤주식, 하승훈, 돈깡의 조건 13개를 일봉으로 옮겨 기존 전략에 **확인 조건**으로 붙입니다. 거래대금 절대 기준(300억·800억)은 대형주 편향이라 평소 대비 배수로 바꿨습니다. **워크포워드(6개월 학습 → 다음 1개월 검증, 한 달씩 이동)** 를 통과한 조건만 "검증됨"으로 표시하고 AI 브리핑 근거로 씁니다. 같은 기간으로 고르고 채점한 조건은 쓰지 않습니다.

### 4.5 바닥 패턴 (`patterns.py`)
- 공통: 바닥 전 120봉 고점 대비 30%↑ 하락, 저점이 52주 최저가 +15% 이내, 첫 저점 때 종가 < 200일선 (상승 추세 중 조정은 제외), 7봉 피벗.
- 쌍바닥: 두 저점 ±4%, 간격 15~80봉, 넥라인이 바닥보다 12%↑, 두 번째 저점 거래량 감소, 거래량 1.5배 넥라인 종가 돌파.
- 역헤드앤숄더: 머리가 어깨보다 5%↑ 낮고 어깨끼리 ±6%, 오른어깨 거래량 < 머리, 넥라인 돌파.
- 슈팅 후 바닥 다짐: 40일 안 바닥 슈팅 뒤 10일↑ 중심값 유지, 최근 10일 박스폭 ≤12%, 거래량 ≤ 슈팅일 30%, 종가 > 20일선·20일선 상승.

### 4.6 주도주·테마 (`leaders.py`)
- RS = 0.4×3개월 + 0.2×6·9·12개월 수익률의 백분위(1~99).
- 트렌드 템플릿: 종가 > 50 > 150 > 200일선, 200일선 1개월 상승, 52주 저점 +30%↑, 52주 고점 −25% 이내.
- 주도주 = 템플릿 7개 충족 + RS 80↑. 검증 결과 매수 필터로 쓰면 성과가 떨어져 **참고 정보로만** 표시.
- 테마 점수 = 5일·20일 평균 수익률, 거래대금 5일/60일, 주도주 수. 대장주 = 테마 안 RS·거래대금 상위.

---

## 5. 검증 체계

| 단계 | 방법 | 위치 |
|---|---|---|
| 백테스트 | 1년 패널을 날짜별로 재구성해 그날까지의 데이터로만 신호·레벨 계산. 다음날 시가 진입(또는 진입 자리 지정가 10일 대기), 5/10/20일 성과, 같은 날 무작위 선택(거래대금 30억↑) 대비, 월별 일관성 | `backtest.py` → 검증 탭 |
| 워크포워드 | 조건 채택은 학습 구간과 검증 구간을 분리해 판단 | 검증 탭 "고수 검색식 조건 검증" |
| 계좌 시뮬레이션 | 1,000만원, 종목당 10%, 최대 10종목, 왕복 비용 0.3%. 코스피 고점 기준 상승장·하락장 두 구간에서 방식별 비교 | 검증 탭 상단 |
| 가상 매매 | 매수 후보를 다음 거래일부터 규칙대로 주문(시가 또는 진입가 지정가 10일), 수량 = 계좌 위험 2%·국면별 비중 상한, 국면별 청산, 왕복 0.3%. 주문 목록은 신호일에 고정하고 장부는 매번 처음부터 재계산(리플레이) | 내 계좌·아침 › 가상 매매, CSV 내려받기 |
| 실전 추적 | 매일 후보를 진입·손절·목표 고정으로 기록하고 이후 시세로 채점 (국면별 청산 규칙 동일). 종료 30건↑·지수 대비 +·평균 R + 이면 실전 통과 | 내 계좌·아침 하단 |

결과 수치는 암호화된 `results/backtest/summary.json`에 있고 대시보드 검증 탭에서 봅니다. 현재 운영 규칙(국면별 대응 + 검증 통과 패턴)은 상승장·하락장 두 구간 모두에서 플러스였던 방식입니다.

---

## 6. 산출물 스키마

`results/<YYYYMMDD>/`

| 파일 | 행 단위 | 주요 필드 |
|---|---|---|
| `candidates*.csv` | 전략별 후보 | 종목코드, 종목명, 시장, 업종, 종가, 등락률, 거래대금, 지표(MA·수익률·거래량 배수·BB폭 등), 수급(외국인·기관·개인), 공시_리스크, 점수, 제안등급, 진입참고, 진입근거, 진입상태, 무효화, 1차저항, 2차저항, 목표근거, 근접저항, 저항후보, 손익비_진입참고, 손익비_판정, 손익비_통과, 손절근거, 고수조건, RS, 주도주, 트렌드템플릿, TT_충족, 테마 |
| `candidates_bottom.csv` | 바닥 패턴 | 위 + 패턴, 패턴상세, 넥라인 |
| `leaders.csv` · `themes.csv` | 주도주 · 테마 | RS, 52주고점대비 / 테마, 종목수, 수익률_5·20일, 거래대금_5대60, 주도주수, 대장주 |
| `sectors.csv` · `sector_members.csv` | 업종 | 상태, 수익률, 시장 대비, 업종별 관심 종목 |
| `meta.json` | 하루 | 기준일, 출처, 지표 정의, 설정, 전략별 후보 수·제외 사유, **국면**(KOSPI·KOSDAQ: 국면, 종가, MA20, MA60, ADX, 대응) |
| `ai_brief.md` · `ai_telegram.txt` | AI 브리핑 | |

가상 매매 `results/paper/`: `orders.csv`(신호일에 고정된 주문 후보), `ledger.csv`(계좌·주문 1건당 1행: 상태, 사유, 주문방식, 체결일·가·수량, 청산일·가·사유, 보유일, 손익금액, 수익률, R, MFE·MAE, 지수수익률), `equity.csv`(계좌·날짜별 현금·주식평가·총자산), `summary.json`(계좌별 요약·통계).

기타: `results/morning/latest.json`(보유·오늘 진입 검토·국면·AI), `results/tracking/picks.csv`·`summary.json`, `results/backtest/summary.json`·`signals.csv`·`portfolio_trades.csv`.

---

## 7. 운영

```bash
pip install -r requirements.txt
export KRX_ID=... KRX_PW=... DART_API_KEY=... LLM_BASE_URL=... LLM_API_KEY=...
python screener.py --date 20261209          # 하루 스크리닝 (out/20261209)
python tracker.py --date 20261209           # 실전 추적 등록·채점
python morning.py                           # 아침 브리핑
python backtest.py --days 250               # 1년 검증 (약 1시간 반)
python backtest.py --reanalyze              # 저장된 신호로 조건 검증만 재계산
for t in tests/test_*.py; do SKIP_THEMES=1 python $t; done   # 오프라인 모의 데이터 테스트
DASHBOARD_PASSWORD=... python vault.py unpack results.enc results   # 로컬에서 결과 열기
```

| 워크플로 | 시각 (KST) | 내용 |
|---|---|---|
| `screener.yml` | 평일 18:30 | 스크리닝 → 실전 추적 → AI 브리핑 → 저장 → 대시보드 |
| `morning.yml` | 평일 07:35 | 아침 브리핑. 대시보드 "현재가 갱신" 버튼도 이걸 실행 |
| `backtest.yml` | 매월 1일 10:00 | 1년 재검증. 수동 실행 시 `reanalyze` 옵션 |
| `site.yml` | `site/**` 변경 시 | 대시보드만 재배포 |

### 비밀값 (GitHub Secrets / Variables)
`KRX_ID`, `KRX_PW`, `DART_API_KEY`, `DASHBOARD_PASSWORD`(8자↑), `DASHBOARD_GH_TOKEN`(보유 종목 편집용 fine-grained 토큰: Variables·Actions 쓰기), `LLM_BASE_URL`, `LLM_API_KEY`, (선택) `ANTHROPIC_API_KEY`, `TELEGRAM_*`. 보유 종목은 Variables `HOLDINGS`, 내 시드는 Variables `SEED`(대시보드에서 저장).

### 보안 원칙
- 레포가 공개라 결과·보유 종목은 평문으로 커밋하지 않습니다 (`results.enc`, Variables).
- Actions 로그·Step summary에는 건수·집계만 남기고 종목별 결과는 쓰지 않습니다. pykrx 로그인 ID 줄은 지웁니다.
- 키는 Secrets에만 둡니다. 코드·채팅·커밋에 넣지 않습니다.

---

## 8. 앱으로 옮길 때 (설계 메모)

**원칙**: 계산 엔진(Python, pandas)은 배치로 유지하고, 앱은 결과를 읽고 사람의 판단·기록을 받는 역할로 시작합니다. 엔진을 Java로 옮기는 건 검증 수치가 같은지 비교할 수 있을 때만 합니다.

### 경계(바운디드 컨텍스트) 제안

| 컨텍스트 | 책임 | 지금 대응 |
|---|---|---|
| 시세 수집 | KRX·네이버·DART·테마 수집, 수정주가 | `screener.MarketData`, `leaders.fetch_themes` |
| 시장 국면 | 지수 국면·대응 규칙 | `regime.py` |
| 스크리닝 | 패턴 감지, 진입 자리, 레벨, 손익비 | `screener.py`, `levels.py`, `patterns.py`, `expert_rules.py` |
| 검증 | 백테스트, 워크포워드, 계좌 시뮬 | `backtest.py` |
| 포트폴리오 | 보유 종목, 실전 추적, 살 수량 | `morning.py`, `tracker.py`, 대시보드 편집기 |
| 브리핑·알림 | AI 브리핑, 아침 알림, 손절 근접 알림 | `ai_brief.py`, `morning.py` |

### 권장 구조 (Spring Boot + MySQL + Flutter)
- **배치 엔진**: 지금 Python 그대로 컨테이너로 실행(EC2 또는 Actions) → 결과를 MySQL에 적재(CSV 대신).
- **API (Spring Boot)**: 읽기 위주 REST. `/regimes/today`, `/candidates?date=&group=buy|watch`, `/candidates/{code}`, `/leaders`, `/themes`, `/holdings`(CRUD), `/tracking/summary`, `/backtest/latest`. 인증은 기기 로그인 + JWT.
- **앱 (Flutter)**: 탭 = 내 계좌·아침 / 매수 후보 / 관찰 / 업종·테마·주도주 / 검증. 카드 구조와 문구는 `site/index.html` 을 그대로 기준으로 씁니다.
- **실시간**: 키움 REST API(WebSocket) 연결 시 보유 종목 손절·목표 근접 푸시, 오늘 진입 검토 종목의 진입 자리 도달 알림. 앱키는 서버에만 둡니다.

### 테이블 초안 (MySQL)

| 테이블 | 키 | 주요 컬럼 |
|---|---|---|
| `market_regime` | (trade_date, market) | regime, close, ma20, ma60, adx, playbook |
| `candidate` | (trade_date, stock_code, strategy) | group(buy/watch), score, entry_price, entry_reason, entry_state, stop_price, target1, target2, rr, rr_pass, stop_basis, target_basis, expert_tags(JSON), rs, is_leader, themes(JSON), metrics(JSON) |
| `bottom_pattern` | (trade_date, stock_code, pattern) | neckline, lows(JSON), breakout_date, measured_target |
| `theme` / `theme_member` | theme_id / (theme_id, stock_code) | name, score, ret_5d, ret_20d, value_ratio, leaders |
| `holding` | id | user_id, stock_code, buy_price, qty, memo |
| `paper_order` | (signal_date, stock_code, strategy) | regime, signal_close, entry, stop, target, rr, entry_reason, entry_state, expert_tags, score |
| `paper_trade` | (account, order_id) | status, reason, order_type, fill_date, fill_price, qty, exit_date, exit_price, exit_reason, hold_days, pnl, return, r, mfe, mae, index_return |
| `paper_equity` | (account, trade_date) | cash, stock_value, total, positions, pending |
| `tracking_pick` | id | signal_date, strategy, group, regime, exit_mode, entry, stop, target, status, fill_date, fill_price, exit_date, exit_price, exit_reason, return, r |
| `backtest_run` / `backtest_result` | run_id | period, method(JSON) / scenario, window, final_equity, return, win_rate, trades, mdd, pf |

`metrics(JSON)` 에는 CSV의 지표 열을 그대로 넣어, 엔진에 지표가 늘어도 스키마를 바꾸지 않게 합니다.

---

## 9. 알려진 한계와 다음 할 일

- 국면별 대응의 하락장 구간 매매 수가 적습니다(수십 건 미만). 실전 추적으로 계속 확인해야 합니다.
- 바닥 패턴은 규칙만으로는 수익이 나지 않았습니다. 사람이 차트를 보고 고르는 관찰 목록으로만 씁니다.
- 테마는 네이버 비공식 API에 의존합니다.
- 수수료·세금은 계좌 시뮬레이션에만 반영(왕복 0.3% 가정)하고, 전략별 백테스트 표에는 빠져 있습니다.
- 다음 후보: 키움 REST API 실시간 시세, 손절·목표 근접 푸시 알림, 텔레그램 알림, 검증 탭 표의 모바일 카드형 전환.
