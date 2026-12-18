# 분석 알고리즘 실측 스크립트

기능 A(성과 변동 기여도 분해)·B(계절성 보정 이상 탐지)를 **구현하기 전에** 계산식과 판정 기준을 실데이터로 검증하는 스크립트입니다. 제품 코드가 아니며, 계산 함수는 원형(prototype)입니다. 제품 구현은 `app/services/insight/`에 새로 만들고 테스트로 고정합니다.

- 기획·결과: [docs/분석알고리즘-개발기획-누적.md](../../../docs/분석알고리즘-개발기획-누적.md)
- 할 일: [docs/분석알고리즘-개발할일.md](../../../docs/분석알고리즘-개발할일.md)

## 실행

모두 `back/`에서 실행합니다. DB 조회는 전부 **읽기 전용 트랜잭션**(`SET TRANSACTION READ ONLY` 확인 후 조회, 끝나면 롤백)입니다.

| 스크립트 | 하는 일 | DB |
|---|---|---|
| `synthetic_check.py` | 가상 수치로 분해 항등식·ROAS 분해·하락 탐지 지연·자동 허용 오차 확인 | 불필요 |
| `data_profile.py` | 일 단위 여부, 매체별 채움 비율, 매출 미수집 의심 달, 순위 스냅샷 수 (T0-1~4) | dev / prod |
| `decompose_real.py` | 실제 두 달로 기여도 분해 — 매체×요인, 두 묶음, 끌어내린/받쳐 준 요인, ROAS 분해 | dev / prod |
| `anomaly_backtest.py` | 이상 탐지 규칙별 과거 전체 사건 수, 최근 사건 목록 | dev / prod |
| `product_backtest.py` | **제품 코드 그대로** 리포트 한 달씩 판정 — 지표별 새 사건 수, 상승/하락, D8 기준 통과 여부 (B4). `app` 을 import 한다 | dev / prod |
| `ratio_backtest.py` | 비율 지표(CTR·전환율·ROAS)를 7일 합계 비율로 판정했을 때 월 사건 수와 D8 기준 통과 여부 (B9). `--synthetic`은 가상 계열로 탐지 지연·헛판정 | dev / prod · `--synthetic`은 불필요 |
| `prod_compare.py` | 개발·운영 DB 배율 대조, 한 매체의 운영 주간 추이 | dev + prod |

```powershell
cd back
uv run python scripts/insight/synthetic_check.py
uv run python scripts/insight/data_profile.py
uv run python scripts/insight/decompose_real.py --prev 2026-09 --curr 2026-10
uv run python scripts/insight/anomaly_backtest.py
uv run python scripts/insight/ratio_backtest.py
uv run python scripts/insight/product_backtest.py
uv run python scripts/insight/ratio_backtest.py --synthetic
uv run python scripts/insight/prod_compare.py --trend 구글DA --trend-from 2026-09-14 --trend-to 2026-10-11
```

한글이 깨지면 먼저 `$env:PYTHONIOENCODING = "utf-8"`을 설정합니다.

## 접속 설정

- `--db dev`(기본): `back/.env`(없으면 `back/env`)의 `DATABASE_URL`
- `--db prod`: `back/.env.bak-20261130-prod`의 `DATABASE_URL`, 그 파일이 없으면 개발 env의 `PROD_DATABASE_URL`
- 다른 PC에서 파일 이름이 다르면 `--env-file <경로>` (`prod_compare.py`는 `--dev-env` / `--prod-env`)
- `product_backtest.py` 외에는 `app` 패키지를 import하지 않으므로 다른 비밀값 없이 `DATABASE_URL` 하나로 돕니다. `product_backtest.py`도 계산 함수만 쓰고 DB는 같은 읽기 전용 접속으로 읽습니다(SECRET_KEY 경고는 무시해도 됨).
- Supabase가 잠들어 있으면 깨운 직후 몇 분간 "tenant/user not found"가 납니다. 복원 중이니 잠시 뒤 다시 실행합니다.

## 주의

- **개발 DB는 운영 값을 일괄 0.67배로 줄인 사본입니다**(2026-12-19 전 기간 확인, `_common.DEV_SCALE`). `marketing_data` 7,867행 전부·모든 지표가 `round(운영 × 0.67)`이고 월별 매체 예산도 0.67배입니다. 비율·z 점수·분해 비중은 운영과 같지만 원 단위 금액은 다릅니다.
  - `decompose_real.py`는 dev로 돌리면 **모든 금액을 운영 기준으로 환산해** 출력합니다(`_common.amount_scale`). 금액을 새로 출력하는 스크립트도 이 함수를 씁니다.
  - 표본 적음(클릭 30·전환 10 미만) 판정은 줄어든 건수로 하므로, 작은 매체가 개발 DB에서만 "표본 적음"이 될 수 있습니다.
  - `prod_compare.py`는 배율이 `DEV_SCALE`과 달라지면(±0.002 밖) 경고합니다. 개발 DB를 다시 복사했다면 먼저 돌려 봅니다.
- 이상 탐지 판정 규칙은 7일 평균 · |z|≥3 3일로 확정했습니다(할 일 문서 D8, 2026-12-16). `anomaly_backtest.py`의 다른 규칙들은 비교용 후보입니다.
