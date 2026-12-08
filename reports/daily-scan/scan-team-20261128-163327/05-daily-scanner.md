# daily-scanner 결과
- 상태: 부분 성공 (모든 명령 rc=0. 과매도는 watchlist 국내 0종목이라 판정 대상 없음, 신고가는 0종목, `patterns` 하위 명령은 도구에 없어 실행 못 함 — 캔들 패턴은 indicators 출력으로 대체)
- 실행 명령 (작업 디렉토리 C:\a-ai\ai-berkshire-kr, `PYTHONIOENCODING=utf-8`, `python` = Python 3.14.2):
  - `python tools/daily_scanner.py check-market`
  - `python tools/daily_scanner.py check-broker`
  - `python tools/daily_scanner.py volume-surge --ratio 3.0 --min-cap 500 --market all`
  - `python tools/daily_scanner.py new-high --period 52w --market all`
  - `python tools/daily_scanner.py gap-up --min-gap 3.0 --market all`
  - `python tools/daily_scanner.py oversold --rsi-max 30 --days 5`
  - `python tools/daily_scanner.py indicators 466100 084670 036000 000650 475560 278470 069620 087010 108490 277810`
  - `python tools/daily_scanner.py score <코드>` × 5 (466100 084670 475560 278470 277810 — 여러 코드를 한 번에 주면 "unrecognized arguments" 오류라 종목별로 실행)
  - `python <scratchpad>/gap_full.py` — 읽기 전용 보조: gap-up 출력이 상위 20개로 잘려(26개 중) 로컬 기준 일봉으로 같은 공식(시가/전일종가−1 ≥ 3.0%)을 재계산해 전 종목 목록 저장. 코드 수정·적재 없음
  - (실행 안 함) `patterns` — 하위 명령 없음: `invalid choice: 'patterns'`
- 기준일·데이터 기준:
  - check-market: `2026-11-28 (토) 16:34:16 / 장 상태: ❌ 휴장 (주말)` — 판정 대상은 마지막 완료 거래일 2026-11-27
  - check-broker: `✅ KIS 연결 성공: 삼성전자 현재가 179,500원 (as_of 2026-11-28T16:34:17)`
  - volume-surge: `KIS 거래량순위 후보 풀 60개(coverage=rank_subset)`, `(데이터 부족으로 판정 불가 0개, 장중 당일 거래량 기준 0개, KIS 일봉(기준 밖)으로 계산 59개)`, 기준일 2026-11-27
  - new-high: `로컬 기준 일봉 — coverage=index_kospi200_kosdaq150 (351종목)`, `판정 기준일: 2026-11-27 348종목 / 판정 불가(봉 부족) 3종목`
  - gap-up: `대상 351종목 — 조회 성공 351, 실패 0, 조건충족 26` (KIS 현재가 경로 — 주말이라 장 시작 전 분기 아님, 11/27 시가·전일종가 사용)
  - 유니버스 경고(new-high·gap-up): `KOSPI200/KOSDAQ150: 2026-11-28는 구성종목 이력(2026-11-26) 밖 — 2026-11-26 명단 사용(2일 차이)`
  - **확정 여부: 11/27 로컬 일봉은 확정.** 근거 ① `data/manifests/data_load_state.json` `confirmed_through: "2026-11-27"`, `last_final_run: "2026-11-28 09:06:18"`, `last_import: bars_20261127_작업실_20261128162700 (16:31:36)` ② `read_standard_daily()`로 11/27 봉 351행 확인 — 전부 `source=DERIVED_MINUTE_1M`(잠정이면 `DERIVED_MINUTE_1M_PROVISIONAL`), `price_scope=REGULAR`, `PROVISIONAL_MINUTE_SUM_VOLUME` 플래그 0건. `quality_status=PARTIAL` 3종목(033780·323410·326030, 플래그 `MINUTE_REGULAR_VOLUME_GAP`)
  - 단, 거래량 급증 60종목 중 59종목은 로컬이 아닌 **KIS 일봉(기준 밖 — 거래량 애프터마켓 포함)**으로 계산됨. KIS 현재가도 주말엔 애프터마켓 최종가(예: 대웅제약 KIS 95,200 vs 로컬 종가 95,400)
- 평가 종목 수 / 통과 종목 수:
  - 거래량 급증: 60(후보 풀) / 16
  - 52주 신고가: 348(판정 가능, 351 중) / 0
  - 갭상승 ≥3%: 351 / 26
  - 과매도: 0(watchlist 국내 0종목) / 0
  - 합계(중복 제거): 통과 41종목 (클로봇이 거래량·갭 양쪽 중복)
- 검증 상태 경고:
  - score는 "검증 전 초기 가설 모델 — 매수 지시 아님". 관리종목·ETF 여부 미검증
  - 커버리지 제한: 거래량 급증은 KIS 순위 상위 60종목(전체 시장 아님), 신고가·갭은 코스피200+코스닥150만. 신고가 거래량 동반·갭 유지·볼린저 하단 조건은 미구현
  - "이 스캔 결과는 투자 권유가 아닙니다 — 후보는 /investment-team으로 검증 후 판단"

## 후보
| 순위 | 종목코드 | 종목명 | 유형/신호 | 점수·핵심 수치 | 비고 |
|---|---|---|---|---|---|
| 1 | 466100 | 클로봇 | 거래량급증 + 갭상승 (유일한 중복) | score 55/100 중립, 신호강도 4/9, 거래량 18.3배(KIS)/9.8배(로컬), 갭 +9.1%, 등락 +29.9%, RSI 68.2, MACD 골든크로스, %B 1.42 | 뉴스 원인 확인 안 됨. MA120 아래(역배열), BB 상단 이탈 |
| 2 | 277810 | 레인보우로보틱스 | 갭상승 | score 56/100 중립, 갭 +4.3%, 종가 531,000(전일 467,000 대비 +13.7% 계산), 거래량 3.2배(로컬), RSI 72.3 과매수 | 로봇주 동반 강세(로보티즈·유진로봇·로보스타·휴림로봇·현대무벡스도 갭 목록). 당일 뉴스 특정 못 함 |
| 3 | 084670 | 동양고속 | 거래량급증 | score 50/100 중립, 34.7배(KIS, 기준 밖), 등락 +6.9%, 시총 1,034억, RSI 67.8 | 지수 밖 — 로컬 기준 일봉 없음. 천일고속(23.2배)과 동반. 과거 터미널 재개발 테마 이력, 11/27 연결은 미확인 |
| 4 | 475560 | 더본코리아 | 거래량급증 | score 65/100(참고용), 17.3배(KIS), 등락 +14.5%, RSI 65.3 | score 1차 필터 미통과(거래대금 39억 < 50억) — 점수 비교 불가. 뉴스 확인 안 됨 |
| 5 | 278470 | 에이피알 | 갭상승 | score 34/100 우선순위 낮음, 갭 +7.9%, 시가 322,000 → 종가 299,500(로컬), 거래량 2.0배 | 갭 유지 실패(시가 대비 −7.0%) |
| 참고 | 036000 | 예림당 | 거래량급증 | 33.7배(KIS), 등락 +0.2%, 신호강도 6/9 | 가격 반응 없음, 도지·교수형, MACD 데드크로스 |
| 참고 | 087010 | 펩트론 | 갭상승 | 갭 +5.6%, 종가 97,500(전일 대비 +15.7% 계산), RSI 52.7 | 거래량 2.2배 |

전체 목록: 거래량 급증 16종목은 `05-raw-volume-surge.txt`, 갭상승 26종목 전체는 `05-raw-gap-up-full-local.txt`(도구 출력 `05-raw-gap-up.txt`는 상위 20개만).

## 경고·실패 사유
- 주말 실행: 판정 데이터는 2026-11-27(금) 완료봉. 스킬은 "스캔 전 갱신"을 따로 요구하지 않으며, 지시대로 적재·갱신 명령은 실행하지 않음. 유니버스 이력이 11/26까지라 11/26 명단 사용(2일 차이) — `universe refresh`는 실행하지 않고 경고로만 남김
- 거래량 급증 59/60종목이 KIS 일봉(봉 기준 bars-1.0 밖)으로 계산: 같은 종목도 정의 차이 큼(클로봇 KIS 18.3배 vs 로컬 indicators 9.8배). 지수 안 종목인 클로봇도 KIS로 계산된 것으로 보이나 원인은 확인 안 함
- gap-up 출력이 상위 20개로 잘림(코드상 `matched[:20]`) — 나머지 6개(케이엠더블유·케어젠·차바이오텍·달바글로벌·휴림로봇·원익홀딩스)는 읽기 전용 보조 계산으로 보완, 도구 출력과 상위 20개 일치 확인
- `score`는 여러 종목 동시 입력 불가(rc=2, unrecognized arguments) → 종목별 실행으로 해결
- `patterns` 하위 명령은 도구에 없음(스킬 3단계 문서와 불일치) — indicators의 캔들 패턴으로 대체
- 과매도: `data/watchlist.json` 국내(6자리) 종목 0개 — 판정 대상 없음
- 뉴스(상위 5종목 WebSearch): 5종목 모두 2026-11-27 당일 급등 원인을 특정하는 기사 찾지 못함(검색 결과의 날짜·수치가 서로 맞지 않음) → 스킬 분류상 "뉴스 없음 + 거래량 급증 = 추가 관찰"
- KOSPI/KOSDAQ 등락률, 외국인·기관 시장 전체 수급은 조회하지 않음(데이터 부족)

## 스캐너 원본 저장 파일 경로
- C:\a-ai\ai-berkshire-kr\reports\daily-scan\daily-scan-20261128.md (스킬 7단계 기본 저장 리포트)
- C:\a-ai\ai-berkshire-kr\reports\daily-scan\scan-team-20261128-163327\05-raw-check-market.txt
- C:\a-ai\ai-berkshire-kr\reports\daily-scan\scan-team-20261128-163327\05-raw-check-broker.txt
- C:\a-ai\ai-berkshire-kr\reports\daily-scan\scan-team-20261128-163327\05-raw-volume-surge.txt
- C:\a-ai\ai-berkshire-kr\reports\daily-scan\scan-team-20261128-163327\05-raw-new-high.txt
- C:\a-ai\ai-berkshire-kr\reports\daily-scan\scan-team-20261128-163327\05-raw-gap-up.txt
- C:\a-ai\ai-berkshire-kr\reports\daily-scan\scan-team-20261128-163327\05-raw-gap-up-full-local.txt
- C:\a-ai\ai-berkshire-kr\reports\daily-scan\scan-team-20261128-163327\05-raw-oversold.txt
- C:\a-ai\ai-berkshire-kr\reports\daily-scan\scan-team-20261128-163327\05-raw-indicators.txt
- C:\a-ai\ai-berkshire-kr\reports\daily-scan\scan-team-20261128-163327\05-raw-score.txt
- 도구가 별도 JSON/CSV 스냅샷을 남기지 않음(daily_scanner는 표준출력만)
