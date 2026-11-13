# 오프라인 스타터 검증 기록

- 날짜: 2026-11-09 (한국 시간)
- 브랜치: `harness/import-offline-starter`
- 환경: Windows, Python 3.14.7, 추가 패키지 없음
- 범위: 합성 데이터 기반 오프라인 실행. 실제 GPU·Kubernetes·HTTP 성능 검증은 포함하지 않음.

## 최종 실행 결과

본 프로젝트 최상위에서 실행했다. 이 실행 환경에서는 Python 실행 파일의 전체 경로를 사용했다.
일반 환경에서는 `python` 명령으로 동일하게 실행할 수 있다.

| 명령 | 결과 |
|---|---|
| `python -m unittest discover -s Harness -v` | 14개 테스트 통과 |
| `python Harness/harness.py plan` | 실행하지 않은 실험 계획 200회 생성 |
| `python Harness/harness.py render` | B1/P1/P2 더미 명세 각 8개 생성 |
| `python Harness/harness.py demo` | `completed=25, skipped=0, total=25` |
| `python Harness/harness.py analyze` | 회차 25개, 통계 15행, 짝지은 비교 12행, SVG 3개 |
| `python Harness/harness.py demo` 재실행 | `completed=0, skipped=25, total=25` |
| `git check-ignore -v Harness/outputs/demo/summary.csv` | `Harness/.gitignore`의 `/outputs/` 규칙 적용 확인 |
| `git diff --check` | 추적 파일의 공백 오류 없음 |

최종 결과는 `Harness/outputs/demo/`에 있다. 검증 중 발견한 Windows CSV 중복 줄바꿈을 수정했고,
수정 전 생성물은 `outputs/demo-before-csv-newline-fix/`에 보존한 뒤 최종 버전으로 기본 출력을 새로 생성했다.

## 테스트에서 확인한 동작

- 제안서의 시나리오별 실행 수, 축소 S2의 rho=0.9, B2 회차 마지막 묶음
- 잘못된 설정·중복 시드·실제 백엔드 요청 거부
- 계획된 전체 Pod 기준 요청률 보존, 동일 시드의 도착 일정 재현
- 워밍업 제외, 합성 RTT 보정, 실패 요청 포함 SLO 집계, 경계값 허용
- B1/P1/P2 더미 Pod 인자·자원·네임스페이스, 미구현 B2/B3 명세 거부
- 표본 표준편차와 t 신뢰구간, 결측값과 단일 관측값 처리, 시드 불일치 거부
- 저장소 내부 결과 저장과 완료 회차 건너뛰기, 구성 간 동일 합성 trace/결과
- 설정 변경 시 기존 결과 보존, 완료 회차 손상 시 재개·분석 중단
- 미완료 회차 분석 거부 및 재실행 복구, 동시 출력 잠금
- CLI plan/render 및 잘못된 분석 경로의 오류 종료
- SVG XML 파싱·합성 표시, Windows CSV의 중복 빈 줄 방지

## 해석 범위

동일 시드의 모든 구성에 같은 합성 결과를 사용하므로 P2와 비교군의 차이는 0이다.
이는 분석 파이프라인 동작 확인용이며 스케줄러 성능이 같다는 실험 결과가 아니다.
미측정 GPU 지표는 null로 남기며 G1~G9를 통과했다고 판정하지 않는다.
