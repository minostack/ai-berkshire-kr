# daily-scanner 결과
- 상태: 부분 성공 (스캔 4종 중 3종 정상, oversold는 watchlist에 국내 종목이 없어 결과 없음, 스킬 3단계 `patterns` 명령은 도구에 없음)
- 실행 명령:
  - `python3 tools/daily_scanner.py check-market`
  - `python3 tools/daily_scanner.py check-broker`
  - `python3 tools/daily_scanner.py volume-surge --ratio 3.0 --min-cap 500 --market all`
  - `python3 tools/daily_scanner.py new-high --period 52w --market all`
  - `python3 tools/daily_scanner.py gap-up --min-gap 3.0 --market all`
  - `python3 tools/daily_scanner.py oversold --rsi-max 30 --days 5`
  - `python3 tools/daily_scanner.py indicators 060720 090710 372320 000150 222800 031980 402340 000660`
  - `python3 tools/daily_scanner.py patterns --help` (실패: invalid choice 'patterns')
  - `python3 tools/daily_scanner.py score 090710 000150 222800 031980 402340` (실패: score는 한 종목만 받음) → `score 090710`, `score 000150`, `score 222800`, `score 031980`, `score 402340` 각각 실행
- 기준일·데이터 기준:
  - 실행 시각 2026-11-24(화) 09:34~09:43, check-market "✅ 정규장 운영 중 (09:00~15:30)", KIS 연결 성공
  - new-high "판정 기준일: 2026-11-23 348종목 / 판정 불가(봉 부족) 3종목", indicators는 "당일 미완료 봉 제외"(지표 기준 = 11/23 종가)
  - volume-surge "장중 당일 거래량 기준 60개, KIS 일봉(기준 밖)으로 계산 54개", "🕐 = 장중 당일 누적 거래량 기준(완료 봉 아님)"
  - 경고 원문: "⚠️ [유니버스] KOSPI200/KOSDAQ150: 2026-11-24는 구성종목 이력(2026-11-20) 밖 — ... 2026-11-20 명단 사용(4일 차이)", "⚠️ 060720: 로컬 일봉이 2026-09-11까지 — `python cvdobv.py data-load daily`로 갱신 필요"(갱신 안 함, 규칙상 경고로만 남김)
  - 확정/잠정 근거: `data/manifests/data_load_state.json`의 `confirmed_through = "2026-11-23"`(last_final_run 2026-11-24 09:01:58, last_import 09:25:18). `read_standard_daily()`로 확인한 11/10~11/23 전 351종목 봉의 source가 `DERIVED_MINUTE_1M`(확정)이며 잠정 source `DERIVED_MINUTE_1M_PROVISIONAL`은 0건 → 11/23 일봉 **확정**. 단 402340의 11/23 봉은 `quality_status=PARTIAL`(MINUTE_REGULAR_VOLUME_GAP). 당일(11/24) 가격·거래량은 KIS 장중 미완료 수치
- 평가 종목 수 / 통과 종목 수: volume-surge 60 / 3, new-high 351(판정 348) / 0, gap-up 351 / 113, oversold 0 / 0. 지표 심층 평가 8종목 중 indicators "🟢 매수 신호" 1종목(휴림로봇)
- 검증 상태 경고:
  - 100점 score는 "검증 전 초기 가설 모델 — 매수 지시 아님"이며 5종목 모두 외국인·기관 수급 결측으로 INCOMPLETE
  - new-high·gap-up은 코스피200+코스닥150만, volume-surge는 KIS 순위 상위 60개만 본다(전체 시장 아님). 추정 매수/매도 압력은 실제 CVD가 아님
  - 장중 실행이라 거래량 배수·갭은 미완료 수치

## 후보
| 순위 | 종목코드 | 종목명 | 유형/신호 | 점수·핵심 수치 | 비고 |
|------|---------|--------|----------|--------------|------|
| 1 | 090710 | 휴림로봇 | 핵심 후보: 거래량급증+갭상승+MACD 골든크로스+상승장악형 | 거래량 9.7배🕐, +23.8%, 갭 +11.5%, RSI 61.7, 지표 5/10 "매수 신호", score 확인 50/80(INCOMPLETE) | %B 1.22 과열. 11/24 급등 뉴스 미확인(11/17 MOU 보도만) |
| 2 | 060720 | KH바텍 | 관심: 거래량급증 | 거래량 19.9배🕐, +30.0%, 시총 2,886억 | 로컬 일봉 9/11에서 끊김 → 지표 1/9는 낡은 데이터 기준. 뉴스 미확인 |
| 3 | 000150 | 두산 | 관심: 갭상승 | 갭 +18.7%, 지표 4/9, score 16/80(INCOMPLETE) | 뉴스 미확인 |
| 4 | 222800 | 심텍 | 관심: 갭상승 | 갭 +14.5%, 지표 4/9, MACD 데드크로스, score 15/80(INCOMPLETE) | 뉴스 미확인(11월 초 3Q 어닝 서프라이즈 보도) |
| 5 | 402340 | SK스퀘어 | 관심: 갭상승 | 갭 +12.5%, RSI 37.6, 지표 4/9, score 10/80(INCOMPLETE) | 11/23 봉 PARTIAL. 뉴스 미확인 |
| 6 | 031980 | 피에스케이홀딩스 | 관심: 갭상승 | 갭 +12.7%, 지표 4/9, score 0/80(INCOMPLETE) | 뉴스 확인 안 함(상위 5 밖) |
| 7 | 000660 | SK하이닉스 | 관심: 갭상승 | 갭 +11.7%, RSI 36.5, 지표 3/9 | 뉴스 확인 안 함 |
| 제외 | 372320 | 큐로셀 | 거래량급증 | 3.3배🕐, -6.7%, 지표 2/9 | 하락 동반 거래량 급증, 일봉 KIS(기준 밖) |

## 경고·실패 사유
- 스킬 3단계 `patterns` 서브명령이 도구에 없음(`invalid choice: 'patterns'`) — 코드 수정 없이 indicators의 캔들 패턴으로 대체
- `score`는 여러 종목 동시 입력 불가(`unrecognized arguments`) — 종목별 재실행으로 해결
- oversold: `data/watchlist.json`에 국내 6자리 종목 0개 → 판정 대상 없음
- 구성종목 이력이 11/20까지(4일 차이) — `universe refresh`·`update_index.py`는 규칙상 실행 안 함
- KH바텍 로컬 일봉 9/11에서 끊김 — data-load 권고가 나왔으나 실행 안 함
- gap-up 113종목 충족, 반도체 업종 중심 광범위 갭 → 개별 신호의 변별력 낮음(추정)
- 시장 요약(지수 등락률·상한가 수·수급)은 도구에 해당 명령이 없어 "데이터 부족"
- 뉴스 교차 확인(상위 5종목): 11/24 당일 원인 기사를 한 건도 확인하지 못함

## 스캐너 원본 저장 파일 경로
- 스킬 기본 리포트: `C:\a-ai\ai-berkshire-kr\reports\daily-scan\daily-scan-20261124.md`
- 도구 자체는 파일을 저장하지 않음(stdout만) → 원본 출력을 아래에 저장
  - `C:\a-ai\ai-berkshire-kr\reports\daily-scan\scan-team-20261124-093340\05-raw-volume-surge.txt`
  - `C:\a-ai\ai-berkshire-kr\reports\daily-scan\scan-team-20261124-093340\05-raw-new-high.txt`
  - `C:\a-ai\ai-berkshire-kr\reports\daily-scan\scan-team-20261124-093340\05-raw-gap-up.txt`
  - `C:\a-ai\ai-berkshire-kr\reports\daily-scan\scan-team-20261124-093340\05-raw-oversold.txt`
  - `C:\a-ai\ai-berkshire-kr\reports\daily-scan\scan-team-20261124-093340\05-raw-indicators.txt`
  - `C:\a-ai\ai-berkshire-kr\reports\daily-scan\scan-team-20261124-093340\05-raw-score.txt`
