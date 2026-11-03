# data: 프로파일 표와 실험 결과

- 이 폴더에는 **측정으로 만들어진 결과물**만 둔다. 코드와 설정은 각 역할 폴더에 둘 것.
- `*.example.*` 파일은 **형식 예시**다. 숫자는 전부 가짜이므로 보고서나 발표에 쓰지 말 것.

---

## 0. 이걸 꼭 보시오.

| 위치 | 내용 | 만드는 사람 | 쓰는 사람 |
|---|---|---|---|
| `profiles/profile.json` | 프로파일 표 (약속 B) | 강윤원 | 이도원, 조보연 |
| `profiles/profile.example.json` | 프로파일 표 형식 예시 | | 전원 |
| `results/summary.csv` | 회차별 결과 요약 (1회차 = 1행) | 조보연 | 전원 |
| `results/summary.example.csv` | 요약 형식 예시 | | 조보연 |
| `results/meta/<run_id>.json` | 회차별 실험 조건 기록 | 조보연 | 전원 |
| `results/meta.example.json` | 조건 기록 형식 예시 | | 조보연 |
| `results/raw/` | 요청 단위 원본 로그 | 조보연 | **git에 올리지 말 것** |

---

## 1. 프로파일 표 (`profiles/`)
- 형식: `Contracts/profile.schema.json`을 통과해야 한다.
- `profile.example.json`은 스키마 검증을 통과하는 예시다. 실제 표가 나오면 `profile.json`으로 저장하고 예시는 그대로 둘 것.
- 행의 두 종류
  - VRAM 행: `corunners=[]`, `ctx`를 바꿔 가며 측정. 속도 칸은 `ctx=4096`에서만 필수. 나머지는 `null`.
  - 속도 행: `ctx=4096`, 같이 도는 파드 구성(`corunners`)을 바꿔 가며 측정.
- `corunners`는 모델 이름을 **알파벳순으로 정렬**해 저장할 것.

## 2. 실험 결과 (`results/`)

### 2.1 `summary.csv` (회차별 요약)

| 열 | 뜻 |
|---|---|
| `run_id` | 회차 번호 (`R0001`…). `meta/`의 파일 이름과 같음 |
| `config` | 비교 구성: `b1`, `b2`, `b3`, `p1`, `p2` |
| `scenario` | `S1`~`S5` |
| `seed` | 시드 (구성끼리 같은 시드 집합을 공유) |
| `rho` | 부하 수준. 부하를 걸지 않는 S1은 빈칸 |
| `gpu_set` | `3gpu`(세 GPU 전체) 또는 `2gpu`(1050 Ti 제외 축소 구성) |
| `pods_planned` / `pods_running` | 계획한 파드 수 / 실제로 Running이 된 수 |
| `cuda_oom` | CUDA 메모리 할당 실패로 시작하지 못한 파드 수 |
| `restarts` | 컨테이너 재시작 횟수 |
| `requests` | 보낸 요청 수 (Running이 아닌 파드로 보낸 것도 포함) |
| `slo_violation_rate` | SLO 위반율 = (TTFT 또는 TPOT 위반 + Running이 아닌 파드로 향한 요청) / 전체 요청 |
| `ttft_p95_ms` / `tpot_p95_ms` | P95 TTFT / TPOT |
| `util_max_min_ratio` | 노드 이용률의 최대/최소 비율 (1에 가까울수록 균형) |
| `extender_p95_ms` | extender 요청 처리 시간 P95 (락 대기 제외). P1·P2만 해당 |

- 부하를 걸지 않는 회차(S1)는 요청·지연 관련 열을 비워 둔다.
- 값이 없으면 `0`이 아니라 **빈칸**으로 둘 것. 0과 "측정 안 함"은 다르다.

### 2.2 `meta/<run_id>.json` (실험 조건 기록)
- 회차마다 하나씩 저장한다. 예시: `meta.example.json`
- 반드시 남길 것: 스케줄러 이름, 시나리오·시드·ρ, 시작·종료 시각, 파드 목록과 배치된 노드, 이미지 다이제스트(extender, llama.cpp), 프로파일 표 버전, 드라이버·k3s 버전
- 이 기록이 없으면 결과를 다시 만들 수 없다.

### 2.3 원본 로그 (`results/raw/`)
- 요청 단위 원본은 크므로 git에 올리지 말 것(`.gitignore`로 제외됨).
- 분석에 필요한 값은 반드시 `summary.csv`로 요약해 둘 것.

---

## 3. 규칙
- 결과 파일은 **덮어쓰지 말 것.** 다시 돌리면 새 `run_id`를 받는다.
- 모든 판정은 이 폴더의 파일에서 자동으로 계산할 수 있어야 한다. 사람이 손으로 고친 숫자는 넣지 말 것.
- 예시 파일의 숫자를 실제 값처럼 인용하지 말 것.
