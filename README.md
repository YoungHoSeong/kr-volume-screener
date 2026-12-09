# kr_volume_screener

거래량이 급증했지만 주가는 아직 횡보 중인 국내 주식을 찾는 2단계 파이프라인.

1. `screener.py`: 정량 필터 + 점수 계산 (코드)
2. `analysis_prompt.md`: 결과 CSV를 LLM이 해석 (프롬프트)

## 설치

```bash
pip install "pykrx>=1.2.10" pandas numpy requests
```

## 실행

```bash
export KRX_ID=...        # data.krx.co.kr 계정 (pykrx 1.2.10+ 필수)
export KRX_PW=...
export DART_API_KEY=...  # 선택: opendart.fss.or.kr 무료 발급. 없으면 공시 = 확인 불가
python screener.py                 # 최근 영업일
python screener.py --date 20261208 # 특정일
```

- 투자자별 수급 확정치를 쓰려면 **장 마감 후 18시 이후**에 실행하세요.
- 1차 필터(거래대금 100억, 등락률 ±3%)를 통과한 종목마다 1년치 일봉을 받으므로 보통 2~5분 걸립니다.

## 출력 (`out/<기준일>/`)

| 파일 | 내용 |
|---|---|
| `candidates.csv` | 전체 조건 통과 종목, 지표, 수급, 공시, 점수, 제안등급 |
| `excluded.csv` | 이력 단계에서 제외된 종목과 사유 |
| `meta.json` | 기준일, 출처, 지표 정의, 설정, 캘린더 경고 |

## 조건 변경

`Config` dataclass에서만 바꾸세요. 점수 루브릭을 바꾸면 `analysis_prompt.md`의 표도 같이 고쳐야 합니다.

## 알려진 한계

- 관리종목, 투자경고 지정 여부는 KRX 목록 대신 DART 거래소 공시 키워드로만 확인합니다(키가 없으면 확인 불가).
- 블록딜, 시간외 대량매매, 공매도, 대차잔고는 수집하지 않습니다.
- 우선주는 종목코드 끝자리가 0이 아닌 것으로 걸러냅니다. 스팩, 리츠, 인프라펀드는 종목명 키워드로 걸러냅니다.
- 1차 필터에서 탈락한 종목(거래대금 미달 등)은 `excluded.csv`에 기록되지 않습니다.

## 대시보드 (GitHub Pages)

매일 실행이 끝나면 `deploy` 잡이 `results/`를 모아 `site/data.json`을 만들고 Pages에 배포합니다.

- 주소: https://younghoseong.github.io/kr-volume-screener/
- 특정일 바로가기: `?d=20261208`
- 최초 1회 설정: Settings → Pages → Source를 **GitHub Actions**로 지정 (무료 플랜은 레포가 public이어야 함)

## 전략 (5종) + 업종 추세

| 키 | 이름 | 핵심 조건 | 결과 파일 |
|---|---|---|---|
| surge | 거래량 급증 | 거래량 ≥ 20일 평균의 2.5배, 등락률 ±3%, 거래대금 100억↑ | `candidates.csv` |
| quiet | 조용한 매집 | 외국인+기관 합산 순매수 5일↑ 연속, 10일 누적 ≥ 시총 0.2%, 거래량 2.5배 미만, 20일 박스폭 ≤20%, 10일 수익률 ±5% | `candidates_quiet.csv` |
| dryup | 거래량 고갈 후 첫 증가 | 직전20일/120일 평균 거래량 ≤ 0.6, 전일 BB폭 120일 하위 20%, 당일 1.5~2.5배, 직전 10일 1.5배 이상 없음, 등락률 -2~+4% | `candidates_dryup.csv` |
| reversal | 추세 전환 | MA60 60일간 -5%↓ & 52주 고가 80%↓ (이전 하락) → 종가>MA20, MA20 5일 +0.5%↑, 저점 상승, 120일 저점 +5%↑, MA60×0.95 ≤ 종가 ≤ MA120×1.05 | `candidates_reversal.csv` |
| pullback | 눌림목 | MA20>MA60>MA120, MA60 상승, 60일 +15%↑ → 20일 고점 대비 -5~-15%, MA60 ≤ 종가 ≤ MA20×1.03, 5일 거래량/이전 20일 ≤ 0.9 | `candidates_pullback.csv` |

업종 추세(`sectors.csv`): KOSPI·KOSDAQ 업종 지수별로 상승 추세 / 상승 추세 눌림 / 하락→전환 시도 / 하락 추세 / 횡보·혼조를 판정하고, 후보 종목에 소속 업종을 붙입니다.

공통 제외: 20일 +10% 초과, 5일 내 +10% 급등일, 20일 내 +15% 급등일, 52주 고가 95% 이상. 조건값은 `Config`에서 조정합니다.

## AI 브리핑 (Claude)

`ai_brief.py`가 매일 스크리너 결과를 Claude API에 넘겨 브리핑을 만듭니다 (웹 검색으로 후보 종목 최근 2주 뉴스·공시 확인).

- 시크릿 `ANTHROPIC_API_KEY` 필요 (console.anthropic.com 발급, Claude 구독과 별도 과금). 자체 게이트웨이를 쓰면 `ANTHROPIC_BASE_URL`에 주소, `ANTHROPIC_API_KEY`에 게이트웨이 키
- 모델 변경: 환경변수 `AI_MODEL` (기본 `claude-sonnet-5-5`), 검색 횟수 `AI_MAX_SEARCHES` (기본 8)
- 결과: `results/<날짜>/ai_brief.md` → 대시보드 "AI 브리핑" 탭, 텔레그램 두 번째 메시지
- 실패해도 스크리너·대시보드는 정상 진행 (`continue-on-error`)
- 자체 게이트웨이 사용: 시크릿 `LLM_BASE_URL`(예: `https://llm.dogspurpose.net/api/v1`), `LLM_API_KEY` 등록 시 우선 사용. 모델은 `LLM_MODEL`(기본 `claude-sonnet-4-6`). 게이트웨이 경로는 웹 검색이 없어 뉴스는 DART 공시 목록만 근거로 씀

## 로그인·암호화

- 대시보드 데이터(`data.enc.json`)와 레포의 결과(`results.enc`)는 시크릿 `DASHBOARD_PASSWORD`로 AES-256-GCM 암호화됩니다 (PBKDF2-SHA256 60만 회). 비밀번호가 없으면 워크플로가 평문 배포를 막고 실패합니다.
- 브라우저는 입력한 비밀번호로 기기 안에서 복호화합니다. 서버로 비밀번호를 보내지 않습니다.
- 로컬에서 결과 보기: `DASHBOARD_PASSWORD=... python vault.py unpack results.enc results`

## 아침 브리핑 (평일 08:00 전후)

- `morning.yml`이 07:35 KST에 시작 → 전일 종가 기준 보유 종목 손절·익절 참고 상태 + 진입 참고가 ±3% 후보 + AI 체크포인트
- 보유 종목: 대시보드 아침 브리핑 탭 → 편집. Actions 변수 `HOLDINGS`에 저장(커밋 없음, 비공개). 최초 1회 fine-grained 토큰(이 레포, Variables·Actions 쓰기) 필요
- 보유 종목 편집용 토큰을 시크릿 `DASHBOARD_GH_TOKEN`에 넣으면 암호화된 대시보드 데이터에 포함돼, 로그인한 모든 기기에서 토큰 입력 없이 편집됩니다. 저장 시 아침 브리핑이 자동 재실행되고 화면이 자동 갱신됩니다.
