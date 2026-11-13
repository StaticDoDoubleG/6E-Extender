# Harness: 평가 지시서

- 담당: **조보연**
- 질문·접속 문제: 최준원 (인프라) / 약속(Contracts) 변경은 관련 담당자 합의
- 작업 위치: 클러스터 네임스페이스 `team-eval`(실험 파드는 `exp`), 이 폴더(`Harness/`), 개발은 노트북의 k3d(`dev/k3d/`)
- 기준 문서: 제안서 8장(평가 방법), 팀 브리핑 2부

---

## 0. 사전 정의 요소

### 만드는 것
5가지 방식(B1, B2, B3, P1, P2)을 **같은 조건에서 자동으로** 돌리고, 누가 얼마나 나은지 숫자로 보여 주는 도구. **버튼 하나로 정해진 실험 전체가 돌고 결과 표가 나오는 것**이 목표다.
- 모델이 답을 잘하는지는 평가하지 않음. 시스템 지표만 볼 것.

### 할 일
1. **배포기**: 시나리오(S1~S5)대로 `exp`에 파드를 띄우고 지운다. 구성별 파드 템플릿(B1·P1·P2는 `schedulerName`만, B2는 배치 규칙, B3는 `vram-mib` 요청)이 필요하다.
2. **부하 생성기**: 포아송 도착, 입력 128~512 토큰, 출력 256 토큰(`n_predict` 256, `ignore_eos`), 시드 고정. TTFT와 TPOT를 기록한다.
3. **실행 순서 관리**: **한 번에 한 구성만** 실행하고 회차 사이에 `exp`를 비운다. B2 실험은 한데 묶어 실행하고 노드 설정 전환 단계를 앞뒤에 넣는다.
4. **하네스**: 구성 5 × 시나리오 × 시드 5개를 밤새 자동 반복하고 결과를 수집한다.
5. **분석**: 평균, 표준편차, 95% 신뢰구간, SLO 위반율, 그래프. 부하 수준 ρ는 프로파일 표의 `tok_per_s`로 계산(제안서 8.3).

### 일정과 완료 기준

| 주차 | 할 일 | 끝났다고 말할 수 있는 상태 |
|---|---|---|
| 9~10 | 부하 생성기, 배포기, 구성별 파드 템플릿 | k3d에서 더미 서버로 S1을 B1·P1 두 구성으로 끝까지 돌림 |
| 11 | 첫 실험 S1 (세 GPU·축소 구성 50회, 약 4시간) | 결과 표가 자동 생성됨 |
| 12~13 | S2·S3·S5 야간 자동 실험 (전체 약 43시간 분량) | 실패한 회차 재시도, 중간 저장이 동작함 |
| 14~15 | 분석, 테스트 계획서·결과서, 시연 영상 | G1~G9 판정표 완성 |

## 1. 받는 것과 주는 것

| 받는 것 | 주는 사람 | 개발 중에는 |
|---|---|---|
| 스케줄러 이름 5개 (약속 C) | 이도원 | 이름만 있으면 되므로 바로 사용 |
| 프로파일 표 (약속 B) | 강윤원 | `Contracts/sample_profile.json` |
| B2 노드 설정 전환 스크립트, B3 `vram-mib` 광고 | 최준원 | 가짜 호출(아무 일도 안 하는 함수)로 대체 |

| 주는 것 | 받는 사람 |
|---|---|
| 결과 표·그래프, 실험 로그 | 팀 전체 (중간보고서, 최종 시연) |

---

## 2. 참고 자료
- 파드·Job 개념: [Pods](https://kubernetes.io/docs/concepts/workloads/pods/), [Jobs](https://kubernetes.io/docs/concepts/workloads/controllers/job/)
- 라벨·노드 선택·분산 규칙(B2 템플릿): [Assigning Pods to Nodes](https://kubernetes.io/docs/concepts/scheduling-eviction/assign-pod-node/), [Pod Topology Spread Constraints](https://kubernetes.io/docs/concepts/scheduling-eviction/topology-spread-constraints/)
- 확장 자원 요청(B3 템플릿): [Resource Management for Pods and Containers](https://kubernetes.io/docs/concepts/configuration/manage-resources-containers/)
- 파이썬에서 클러스터 조작: [kubernetes-client/python](https://github.com/kubernetes-client/python)
- 지수분포 간격(포아송 도착): [`random.expovariate`](https://docs.python.org/3/library/random.html#random.expovariate)
- 통계: [`scipy.stats.t`](https://docs.scipy.org/doc/scipy/reference/generated/scipy.stats.t.html)(신뢰구간), [pandas](https://pandas.pydata.org/docs/user_guide/10min.html), [matplotlib](https://matplotlib.org/stable/tutorials/pyplot.html)

---

## 3. 주의
- 판정은 사람이 아니라 **측정값**으로 자동으로 낼 것.
- 모든 구성이 **같은 시드 집합**을 공유한다.
- Running이 아닌 파드로 향한 요청도 그대로 보내 **SLO 위반으로 센다**(제안서 8.3).
- TTFT는 부하 생성기에서 잰 값에서 노드별 WireGuard RTT 중앙값을 뺀다.
- 실험 중 다른 팀원이 `exp`나 GPU 노드를 쓰지 않도록 시간표를 팀 채널에 공지할 것.

---

## 4. 완료 판정
- [ ] 명령 하나로 구성×시나리오×시드가 자동 실행되고 결과 표가 생성된다
- [ ] 중간에 끊겨도 완료된 회차를 건너뛰고 이어서 실행된다
- [ ] 결과 표에 평균, 표준편차, 95% 신뢰구간이 있다
- [ ] 실험 조건(스케줄러 버전, 이미지 다이제스트, 프로파일 표 버전)이 결과와 함께 저장된다

---

# 진행 상황

## k3d 환경 테스트

### 01-1. 오프라인 스타터 실행

오프라인 명령은 합성 데이터로 기록·통계·재개 동작을 검증한다. k3d 명령은 Kubernetes에 접속해 더미 Pod의 배치와 정리를 확인한다.
실제 모델 추론, HTTP 부하, GPU 성능 측정은 마지막 절의 후속 작업에 해당한다.

Python 3.10 이상과 표준 라이브러리만 사용한다. 본 프로젝트 최상위에서 실행한다.

```powershell
python -m unittest discover -s Harness -v
python Harness/harness.py plan
python Harness/harness.py render
python Harness/harness.py demo
python Harness/harness.py analyze
python Harness/harness.py demo
```

`Harness` 폴더 안에서는 `python harness.py demo`처럼 실행할 수도 있다.
기본 출력은 현재 터미널 위치와 관계없이 **`Harness/outputs/demo/`**다.

| 명령 | 구현 범위 |
|---|---|
| `plan` | 기본 시드 5개로 200회 계획 생성: S1 50, S2 100, S3 25, S5 25. S4 제외, 실행하지 않음 |
| `render` | B1/P1/P2 각각 초기 8개 더미 Pod JSON 생성. kubectl 호출하지 않음 |
| `demo` | S2·3 GPU·설정의 rho로 5개 구성 × 시드 수만큼 합성 회차 실행. 기본 25회 |
| `analyze` | 완결되고 무결성이 확인된 합성 회차만 분석. 기본 통계 15행, 짝지은 차이 12행, SVG 3개 |

`--settings`는 plan/demo에 적용하며 기본값은 이 폴더의 `settings.demo.json`이다.
plan은 설정의 시드만 사용하고, 부하 수준과 시나리오는 제안서의 전체 행렬을 사용한다.
analyze는 결과에 저장된 설정을 사용한다. render에는 별도 설정이 필요 없다.
데모의 120초 워밍업·600초 측정은 가상 타임라인으로, 실제 12분을 기다리지 않는다.
입력 토큰 수는 정수 표식이며 실제 프롬프트 토큰화는 아직 구현하지 않았다.

### 01-2. 출력과 재실행

| 파일 | 내용 |
|---|---|
| `plan.json` | 아직 실행하지 않은 전체 계획과 준비 조건 |
| `dummy-b1.json`, `dummy-p1.json`, `dummy-p2.json` | BusyBox sleep Pod 명세 |
| `experiment.json` | 합성 표시, 설정, Python 버전, 실행 코드 SHA-256 지문 |
| `mock-<구성>-s2-<시드>/meta.json` | 실행 상태·시각·합성 Pod 생성 순서·파일 체크섬 |
| 같은 회차의 `trace.json` | 워밍업 포함 도착 일정, 모든 구성에서 같은 시드에 같은 일정 |
| 같은 회차의 `requests.jsonl` | 워밍업 제외 합성 요청 결과 |
| 같은 회차의 `summary.json` | 회차별 집계 |
| `summary.csv` | 회차별 요약. 기본 25행 |
| `statistics.csv` | 시드별 지표의 평균·표본 표준편차·95% t 신뢰구간 |
| `paired_differences.csv` | 같은 시드를 짝지은 P2 − B1/B2/B3/P1 차이 |
| `*.svg` | SLO 위반율·회차별 P95 TTFT·회차별 P95 TPOT 그래프 |

같은 코드·Python·설정으로 demo를 재실행하면 체크섬이 맞는 완료 회차를 건너뛴다.
미완료 회차는 다시 생성한다. 완료 회차가 손상되었으면 덮어쓰지 않고 오류를 낸다.
설정이나 실행 코드(harness/core/storage/analysis)를 바꾸면 새 출력 폴더를 지정한다.
문서와 테스트 파일 수정은 실행 코드 지문에 포함하지 않는다.

```powershell
# 본 프로젝트 최상위에서 실행할 때
python Harness/harness.py demo --out Harness/outputs/demo-v2
python Harness/harness.py analyze --out Harness/outputs/demo-v2
```

`--out`의 상대 경로는 터미널의 현재 폴더 기준이다. `Harness/` 안에서는 `--out outputs/demo-v2`를 쓴다.
분석은 현재 소스 지문과의 일치를 요구하지 않아 이전 결과도 읽을 수 있지만, 저장된 결과의 체크섬은 검사한다.
동시 쓰기는 `.harness.lock`으로 차단한다. 비정상 강제 종료 후 잠금이 남으면 실행 중인 프로세스가 없는지 확인한 뒤 해당 잠금 파일만 제거한다.

### 01-3. 합성 데이터와 통계 해석

- 가상 용량과 모델 속도는 설정의 `mock_*` 값이다. 불완전한 `Contracts/sample_profile.json`에서 실제 클러스터 용량을 추정하지 않는다.
- **동일 시드의 모든 구성에는 요청 일정과 합성 결과를 동일하게 부여한다.** 스케줄러를 구현하거나 우열을 꾸며내지 않는다. 따라서 짝지은 차이 0은 정상이고 성능 동등성의 증거가 아니다.
- 제공 부하는 계획한 전체 Pod 목록 기준이다. `not_running` 등 실패 요청도 SLO 위반율 분모·분자에 포함한다.
- SLO 위반은 실패 또는 TTFT > 3000 ms 또는 TPOT > 100 ms다. 경계값은 허용한다. 데모 RTT 10 ms도 합성 값이다.
- P95는 유효한 성공 요청만으로 회차마다 계산한다. SLO 위반율을 함께 봐야 한다. 전체 요청을 합쳐 구한 P95와 구분한다.
- 통계 단위는 요청이 아닌 시드/회차다. 표본 표준편차와 Student t 95% CI를 사용하며, 기본 n=5의 t값은 약 2.776445다.
- 시드는 1~30개를 지원한다. 유효 관측값 1개면 표준편차·CI는 비워 둔다. 요청이 없거나 P95가 없으면 null/빈 CSV 셀로 보존하고 n/missing을 표시한다.
- CI는 원래 계산값을 보존하므로 비율의 구간이 [0, 1]을 벗어날 수도 있다. 비율 차이 0.02는 2%p다.
- CUDA OOM·재시작·GPU 이용률·extender 시간은 측정하지 않아 null로 둔다. 0건 또는 성공으로 보고하지 않는다.
- 분석은 계획된 모든 데모 회차가 완료되어야 하며, 손상·누락·다른 형식의 결과를 섞어 분석하지 않는다.

### 02-1. k3d에서 더미 Pod 한 개 테스트하기

Docker Desktop의 Linux 엔진을 켠 뒤 저장소 루트에서 실행한다.

```powershell
python dev/k3d/k3d.py up
python Harness/harness.py k3d-smoke
```

하네스는 `dev/k3d/gpus.json`에 지정된 클러스터의 컨텍스트를 모든 kubectl 호출에 명시한다.
노드가 Ready이고 각 모의 GPU의 슬롯 수가 allocatable에 반영되면 `exp` 네임스페이스를 확보한다.
이후 `default-scheduler`와 GPU 슬롯 1개를 지정한 BusyBox Pod를 생성하고 Ready를 최대 120초 기다린다.
Pod의 상태와 이벤트를 수집한 뒤 해당 회차의 Pod를 삭제하고 다시 조회해 정리를 확인한다.

실행 시 출력되는 `data/results/meta/smoke-<ID>.json`에서 `status`, `phase`, `ready`, `node`, `cleanup`, `errors`를 확인한다.
성공 기준은 `status=completed`, `phase=Running`, `ready=true`, 노드 이름 기록, `cleanup=verified_absent`이다.
`data/results/raw/smoke-<ID>/`에는 제출할 명세(manifest.json), 노드 상태(nodes.json), 삭제 직전 Pod(pods.json), 해당 UID의 이벤트(events.json)를 단계별로 저장한다.
실패하면 종료 코드 1을 반환한다. 도달하지 못한 단계의 파일은 없을 수 있다.
`cleanup=unverified`이면 `kubectl --context k3d-gpu-sim -n exp get pods -l harness-run=<run_id>`로 남은 Pod를 확인한다.

같은 명령을 반복하면 새 ID로 저장한다. 이 테스트는 배포 경로만 확인하므로 성능 실험용 summary.csv에 행을 추가하지 않는다.
출력 루트는 `--out`으로 바꿀 수 있다. 클러스터를 이용한 작업이 모두 끝나면 `python dev/k3d/k3d.py down`을 실행한다.

### 02-2. 초기 Pod 8개 배포 및 실패 검증

기존 단일 Pod 실행 기록에는 Running, Ready, agent-1 배치와 삭제 완료가 기록돼 있다. 8개 배포의 정상·실패 조건은 모의 kubectl을 포함한 자동 테스트 24개로 검증했다. 이번 실행 환경에서 k3d API 연결이 끊겨 실제 8개 배포 확인은 남아 있다. k3d 클러스터를 켠 상태에서 저장소 루트에서 두 회차를 실행한다.

```powershell
python Harness/harness.py k3d-deploy
python Harness/harness.py k3d-failure
```

| 명령 | 제출 명세와 완료 조건 |
|---|---|
| `k3d-deploy` | 0.5B 3개, 1.5B 2개, 3B 3개의 BusyBox Pod가 각각 GPU 슬롯 1개를 요청한다. 같은 조회에서 8개 모두 노드 배치, Running, Ready여야 한다. |
| `k3d-failure` | 같은 목록의 마지막 3B Pod만 노드당 최대 슬롯보다 하나 더 요청한다(현재 5개). 7개가 정상이고 마지막 Pod가 미배치 Pending이며 PodScheduled=False, Unschedulable, Insufficient nvidia.com/gpu 사유가 관측되어야 한다. |

두 명령 모두 default-scheduler를 사용한다. 준비 지연, 이미지 오류 또는 단순 시간 초과는 의도한 실패의 증거가 될 수 없다. 기대한 조합을 관측하고 회차 라벨로 삭제와 부재 확인까지 마치면 종료 코드 0이다. 부분 생성, 조회 오류, 시간 초과, 정리 실패는 코드 1이며 메타의 errors에서 원인을 확인한다. 두 회차가 끝나면 `python dev/k3d/k3d.py down`으로 클러스터를 정리할 수 있다.

### 02-3. 배포 결과 읽기

기본 경로는 `data/results/meta/deploy-<ID>.json`과 `data/results/raw/deploy-<ID>/`이다. 재실행하면 새 ID가 생긴다. raw에는 제출한 manifest.json, 준비 상태 nodes.json, 최근 조회한 pods.json, 관측한 UID별 이벤트를 모은 events.json이 단계별로 남는다.

| 메타 필드 | 해석 |
|---|---|
| schema_version, result_kind, backend, gpu, workload, case | 형식 버전 1, deployment_validation, k3d, simulated, busybox 및 검증 조건 |
| pods_planned, expected | 계획한 수와 각 이름별 기대 결과 |
| observed_at, pods | 마지막 성공한 조회 시각과 이름별 UID·노드·phase·Ready·스케줄링 사유·재시작 횟수. 관측되지 않은 Pod는 null |
| measurements.pods_seen / pods_running / pods_ready | 조회에서 반환된 수, Running 수, Ready=True 수. 조회 전에는 null, 조회 결과가 비어 있으면 0 |
| measurements.restarts | 8개 모두 컨테이너 상태를 제공할 때만 합산. 0은 관측한 재시작이 0회라는 뜻 |
| 기타 measurements 필드 | HTTP 요청·SLO·TTFT·TPOT, CUDA OOM, GPU 이용률 비율, extender 지연은 수집하지 않아 null |
| status, cleanup, errors | 검증 회차 판정과 정리 결과. 실패 검증에서 completed는 예상한 배치 실패를 관측했다는 뜻 |

현재 mock 분석기는 experiment.json의 backend=mock, synthetic=true, 설정 지문을 검사하고, 모든 구성·시드에 대해 trace.json, requests.jsonl, summary.json의 체크섬을 확인한다. k3d에는 배포 관찰 기록만 있으므로 분석 입력 구조와 통계 단위가 다르다.

배포 회차만 확인하려면 PowerShell에서 다음과 같이 메타데이터를 필터링한다.

```powershell
Get-ChildItem data/results/meta/*.json | ForEach-Object {
    Get-Content -Raw $_.FullName | ConvertFrom-Json
} | Where-Object { $_.result_kind -eq 'deployment_validation' -and $_.backend -eq 'k3d' } |
    Select-Object run_id, case, status, cleanup, @{n='ready';e={$_.measurements.pods_ready}}
```

기존 단일 Pod 기록은 backend=k3d, gpu=simulated, workload=busybox로 식별한다. 실제 GPU 분석기에는 result_kind=performance_experiment, backend=real_gpu, gpu=physical, status=completed를 모두 명시한 회차만 포함하는 방식을 제안한다. 필드가 없는 과거 기록은 자동으로 실측으로 분류하지 않는다. k3d 회차는 성능 summary.csv에 추가하지 않는다.

### 03-1. 외부 실행 설정

클러스터 접속 조건은 JSON 파일과 `--run-config`로 지정한다. 저장소 루트에서 다음 명령으로 유효한 설정을 확인하고 k3d 배포에 적용할 수 있다.

```powershell
python Harness/harness.py show-config --run-config Harness/run.k3d.example.json
python Harness/harness.py k3d-smoke --run-config Harness/run.k3d.example.json
```

`k3d-deploy`와 `k3d-failure`도 같은 옵션을 받는다. 생략하면 기존 k3d 컨텍스트와 `exp`를 사용한다. 외부 설정을 적용하면 모든 kubectl 호출에 선택한 context를 전달하고 Pod 명세, 관찰, 삭제에는 같은 experiment_namespace를 사용한다.

| JSON 키 | 적용 범위 |
|---|---|
| backend | 로컬 검증은 k3d, 원격 GPU 설정은 real_gpu |
| context | kubeconfig에 등록된 컨텍스트 이름 |
| kubeconfig | 파일 경로. 상대 경로는 JSON 파일 위치를 기준으로 해석하며 `~`도 지원한다. k3d에서 생략하면 kubectl의 기본 설정을 사용한다. |
| experiment_namespace | 실험 Pod를 생성하고 정리할 위치 |
| scheduler_name | 선택 항목. template-render와 template-deploy에서 사용할 Kubernetes 프로파일 이름(예: sched-b1, sched-p1) |
| harness_namespace | 향후 클러스터 내부 부하 생성기를 실행할 위치. 현재는 실행 조건에 기록한다. |

원격 준비에는 `run.remote.example.json`을 복사해 인프라가 발급한 파일 경로와 실제 context를 입력한다. `show-config`는 로컬에서 JSON 필드와 지정한 파일의 존재를 확인한다. 토큰은 kubeconfig에 보관한다.

### 03-2. 실행 전 준비 상태 검사

`preflight`는 지정한 context에서 인증 신원, Ready 노드의 GPU 광고량, 실험 Pod 생성·조회·관찰·삭제 및 이벤트 조회 권한을 검사한다. GPU 광고량은 현재 비어 있는 슬롯 수와 다를 수 있다. 원격에서는 WireGuard 연결 후 실행한다.

팀원이 배포한 스케줄러의 `namespace/Deployment이름`을 지정하면 해당 Deployment의 롤아웃을 확인한다. 이 검사는 schedulerName 프로파일의 실제 배치 성공까지 보장하지 않는다. 하네스를 실행하는 위치에서 도달 가능한 llama-server 기본 URL과 모델 ID를 지정하면 `/health`와 `/v1/models`도 조회한다. 모델 ID는 서버가 노출하는 이름이다.

결과 JSON에서 passed/failed/skipped를 확인한다. 생략한 대상은 skipped이며, 요청한 검사에 실패하면 종료 코드는 1이다. 종료 코드 0은 수행한 검사들이 통과했다는 의미다.

# 다음 구현 범위

## 현재 설정의 의미와 실제 데이터 입력

현재 `settings.demo.json`은 저장소에 포함된 수동 작성 예제 설정이며, 실행 중 자동 생성되는 설정이 아니다.
`harness.py`가 이를 읽고, 재현을 위해 사용한 설정을 결과의 `experiment.json`에 함께 기록한다.
오프라인 실행은 데모 설정을 사용하고, k3d 명령은 dev/k3d/gpus.json을 읽는다. 실제 프로파일 입력은 후속 단계다.

| 정보 | 현재 오프라인 구현 | 실제 실험으로 전환할 방향 |
|---|---|---|
| 시드·rho·워밍업·측정 시간 | `Harness/settings.demo.json`에서 읽음 | 하네스 실행 설정으로 유지. 실제용 설정 파일명은 구현 시 정하며 데모 설정과 구분 |
| 클러스터 용량·모델별 단독 처리량 | 설정의 `mock_capacity_tok_s`, `mock_solo_tok_s` 사용 | `data/profiles/profile.json`을 읽어 제안서 8.3에 따라 계산. 하네스가 가짜 값을 생성하거나 누락값을 임의 보충하지 않음 |
| VRAM·동거 구성별 처리량 | 실제 측정 표를 사용하지 않음 | `Contracts/profile.schema.json`으로 형식을 검증하고 필요한 GPU·모델·컨텍스트·동거 조합의 완전성도 별도로 검사 |
| 프로파일 형식 예시 | `Contracts/sample_profile.json`, `data/profiles/profile.example.json` | 개발·입력 검증에만 사용. 실제 표가 없으면 실제 측정 실행은 명확한 오류로 중단 |
| 모델 서버 이미지·실행 인자 | BusyBox sleep과 약속 A 형태의 더미 인자 | Profiler/Deploy 담당자가 제공하는 배포 명세·이미지 다이제스트·모델 경로를 입력으로 받아 검증. 파일 경로는 해당 배포물이 정해진 뒤 연결 |
| 스케줄러·노드 설정 | 이름만 명세에 넣고 실행하지 않음 | Extender/Deploy의 배포물과 준비 상태를 확인. B2 전환·복구, B3 자원 키도 제공된 설정과 일치시킴 |
| 클러스터 접속 정보 | 사용하지 않음 | 외부 kubeconfig와 명시적인 context/namespace로 연결. 비밀정보 원문을 소스나 결과 메타데이터에 복사하지 않음 |

`--settings`는 현재 예제와 같은 스키마의 설정 파일을 다른 경로에서 읽을 수 있다.
그러나 `backend`를 바꾸거나 실제 프로파일 경로를 적는 것만으로 실제 실험 기능이 생기지는 않는다.
프로파일 입력 옵션·로더와 실제 백엔드는 후속 구현 대상이다.

## 결과 저장 경로와 형식의 전환 계획

현재 `Harness/outputs/`는 **합성 데이터 검증용 임시 출력 위치**다.
실제 측정 결과는 팀에서 합의한 `data/results/` 구조를 사용하도록 저장·분석 코드를 수정한다.
현재 demo에 `--out data/results`만 지정하는 것은 이 전환을 완료하는 방법이 아니다.
합성 결과를 실제 결과 영역에 섞지 않으며, 다음 경로·필드·재실행 정책을 함께 구현해야 한다.

| 항목 | 현재 구현 | 실제 측정 결과의 저장 방향 |
|---|---|---|
| 회차 요약 | `Harness/outputs/demo/summary.csv` | `data/results/summary.csv`: `summary.example.csv`의 합의된 열에 맞춤 |
| 회차 메타데이터 | `mock-<구성>-s2-<시드>/meta.json` | `data/results/meta/<run_id>.json`: 요약의 run_id와 일치시키고 `meta.example.json`을 기준으로 작성 |
| 요청 원본·도착 일정 | 회차 폴더의 `requests.jsonl`, `trace.json` | `data/results/raw/` 아래 회차별 보관. 하위 파일명은 후속 구현에서 정하고 메타데이터로 연결 |
| 통계·그래프 | 출력 폴더의 `statistics.csv`, `paired_differences.csv`, SVG | `data/results/` 아래에서 생성. 세부 하위 경로·공유 대상은 팀과 정하고 실험 묶음별로 구분 |
| 가상 실험 결과 | `backend=mock`, `synthetic=true` | 계속 검증용 영역에 보관. 실제 데이터 형식으로 표시만 바꾸거나 실제 성능 수치로 재사용하지 않음 |

현재 요약의 `gpu_utilization`, `extender_ms`는 미측정 null 자리표시자다.
실제 형식의 `util_max_min_ratio`, `extender_p95_ms`와 직접 호환되지 않으며,
단순히 열 이름을 바꾸는 대신 실제 이용률·extender 처리 시간으로 해당 지표를 계산해야 한다.
실제 메타데이터에는 파드 목록·배치 노드, 시작·종료 시각, 이미지 다이제스트,
프로파일 표 버전/해시, 드라이버·k3s 버전과 재현에 필요한 실행 조건을 남긴다.

`data/README.md`의 **기존 결과 보존·새 run_id 발급 규칙**을 따른다.
완료된 회차는 변경하지 않고 새 측정에는 충돌하지 않는 새 run_id를 발급하며,
공유 `summary.csv`에는 기존 행을 보존하고 신규 회차를 추가한다.
중단된 같은 실행을 이어가는 재개와 새로운 측정을 구분하고, 시드만으로 회차 ID를 재사용하지 않는다.
현재의 `mock-<구성>-s2-<시드>` ID와 출력 폴더별 지문 방식은 데모 전용이다.

구현 시 변경할 지점은 다음과 같다.

1. `harness.py`: Harness 경로와 저장소 루트 경로를 구분해 기본 입력·출력을 결정한다. 실제 입력 프로파일 검증과 백엔드 선택을 추가한다.
2. `core.py`: 가상 속도 대신 완전한 프로파일에서 실제 부하를 계산하고, 측정 데이터를 시나리오·배치 조건과 연결한다.
3. `storage.py`: 요약·meta·raw를 합의된 위치에 저장하고, 새 run_id 발급·기존 결과 보존·중복 기록 방지·무결성 검사를 구현한다.
4. `analysis.py`: 현재 mock 전용 검사를 확장해 실제 결과 형식을 읽는다. 실험 묶음·시나리오·GPU 구성·rho·시드를 기준으로 비교하고 합성/실측 데이터를 혼합하지 않는다.
5. ignore 규칙: `data/results/raw/`의 기존 제외 규칙을 유지한다. `data/results/` 전체를 무시해 공유할 summary와 meta까지 빠뜨리지 않는다. 큰 그래프·추가 산출물은 별도 정책을 정한다.
6. 테스트·문서: 실행 위치가 달라도 기본 경로가 일치하는지, 누락 프로파일·ID 충돌·기존 결과 손상·형식 불일치를 거부하는지 확인하고 실행 예시와 검증 기록을 갱신한다.

이 절은 향후 실제 실험 연동을 위한 변경 계획이다. 현재 기본 입력·출력과 오프라인 동작은 위의 실행 안내를 따른다.

## k3d 및 실제 GPU 연동

더미 JSON의 `schedulerName`은 `sched-b1`, `sched-p1`, `sched-p2`다. 해당 스케줄러와 `exp`가 준비되지 않으면 적용해도 정상 실행되지 않는다.
현재 컨테이너는 `sleep`만 실행하고 HTTP 응답을 하지 않는다. 실제 모델 파일도 읽지 않는다.
B2/B3 명세는 노드 설정 전환·정확한 GPU 라벨·확장 자원 키 확정 후 구현한다.
3 GPU의 초기 Pod 목록(0.5B×3, 1.5B×2, 3B×3)은 제안서 초기안이다. 실제 배치 가능성과 2 GPU 목록은 완전한 프로파일로 검증해야 한다.

외부 템플릿은 JSON 또는 단일 문서 YAML 형식의 v1 Pod와 apps/v1 Deployment를 지원한다. YAML 입력에는 PyYAML이 필요하다. Deployment에서는 spec.template을 꺼내 실험 네임스페이스에 Pod 하나를 생성한다. 이미지, 모델 인자, 볼륨, 자원 요청, 준비 프로브는 제공된 명세를 따른다. 이름과 harness-run 라벨은 매 실행 새로 부여한다. 기존 앱 라벨도 유지되므로 실험 네임스페이스에서 같은 라벨을 선택하는 서비스와 컨트롤러를 확인한다.

같은 템플릿으로 B1과 P1을 비교하려면 실행 설정의 `scheduler_name`을 각각 `sched-b1`, `sched-p1`로 지정한다. 설정을 생략하면 템플릿의 `spec.schedulerName`을 사용하며 둘 다 생략하면 `default-scheduler`를 명시한다. 미리보기와 제출 명세는 같은 규칙을 사용한다. 각 회차의 raw/<run_id>/manifest.json에 기록된 spec.schedulerName과 meta/<run_id>.json의 scheduler_name으로 선택 결과를 확인한다. 실제 배치에는 선택한 프로파일이 클러스터에 준비돼 있어야 한다.

template-render는 최종 명세를 콘솔에 표시한다. template-deploy는 해당 Pod의 Ready를 최대 120초 기다리고 상태·이벤트를 저장한 뒤 회차 라벨로 정리한다. data/results/meta의 result_kind는 deployment_validation이다. 모델 파일·PVC·Secret은 인프라가 실험 네임스페이스에 준비하며, 템플릿에는 비밀 참조만 넣는다. 제출한 명세는 data/results/raw에 저장된다.

`template-deploy --http-port <Pod 포트>`는 Ready 확인 후 해당 Pod에 localhost 전용 kubectl port-forward를 열고 llama-server의 `POST /completion`에 비스트리밍 요청 한 건을 보낸다(prompt=Hello, n_predict=1). 실행 계정에 실험 네임스페이스의 `pods/portforward` 생성 권한이 필요하다. 터널 준비 제한은 15초, HTTP 소켓 타임아웃은 30초다.

회차 메타의 `http_request`에서 status, http_status, elapsed_ms, error를 확인한다. elapsed_ms는 터널 준비 후 요청 전송부터 응답 처리까지의 경과 시간이다. Ready 이전 실패는 not_attempted, 터널 실패는 failed로 기록하며 두 경우 HTTP 코드와 시간은 null이다. 요청에 실패해도 하네스는 Pod 관찰과 정리를 시도한다.

`--stream`을 추가하면 같은 /completion 경로로 최대 16개 출력 토큰을 요청한다. `ttft_raw_ms`는 요청 전송 직전부터 첫 번째 비어 있지 않은 content 이벤트를 읽기까지의 시간이다. `--rtt-median-ms`에 이번 회차의 배치 노드에서 측정한 RTT 중앙값을 전달하면 `ttft_ms`에 차이를 기록한다. RTT가 없거나 원시 TTFT보다 크면 보정값은 null이다. `tpot_ms`는 종료 이벤트의 timings.predicted_per_token_ms이며 유효한 값이 없으면 null이다. 스트림이 중간에 끊기면 요청은 실패로 기록하고 이미 관측된 첫 출력 시간은 보존한다.

# 테스트 명령 모음 (저장소 루트 · PowerShell)

**자동 테스트와 오프라인 실행**

```powershell
python -m unittest discover -s Harness -v
python Harness/harness.py plan
python Harness/harness.py render
$demoOut = "Harness/outputs/demo-$(Get-Date -Format yyyyMMdd-HHmmss)"
python Harness/harness.py demo --out $demoOut
python Harness/harness.py analyze --out $demoOut
```

**로컬 k3d**

```powershell
$cfg = "Harness/run.k3d.example.json"
python dev/k3d/k3d.py up
python Harness/harness.py show-config --run-config $cfg
python Harness/harness.py preflight --run-config $cfg
# 종료 코드가 0이면 배포 검증 진행
python Harness/harness.py k3d-smoke --run-config $cfg
python Harness/harness.py k3d-deploy --run-config $cfg
python Harness/harness.py k3d-failure --run-config $cfg
python dev/k3d/k3d.py down
```

**원격 클러스터 (WireGuard 연결 후)**

```powershell
$cfg = "Harness/run.remote.example.json"  # 실제 접속 설정을 작성한 파일 경로
python Harness/harness.py preflight --run-config $cfg
# 아래 세 값은 배포 담당자가 제공한 값으로 교체
python Harness/harness.py preflight --run-config $cfg --scheduler-deployment "team-sched/DEPLOYMENT" --server-url "http://SERVER:PORT" --model "MODEL_ID"
```

**팀 배포 템플릿으로 Pod 한 개 검증**

```powershell
$cfg = "Harness/run.remote.example.json"  # 실제 실행 설정으로 교체
$podTemplate = "팀에서 받은 Pod 또는 Deployment 파일 경로"
# YAML 사용 시 최초 1회: python -m pip install PyYAML
python Harness/harness.py template-render --run-config $cfg --template $podTemplate
python Harness/harness.py preflight --run-config $cfg
if ($LASTEXITCODE -eq 0) {
    python Harness/harness.py template-deploy --run-config $cfg --template $podTemplate --http-port 8080  # 실제 모델 서버 포트로 교체
}
```

**스트리밍 TTFT·TPOT 수집**

```powershell
python Harness/harness.py template-deploy --run-config $cfg --template $podTemplate --http-port 8080 --stream
# 해당 노드의 실측 RTT 중앙값을 확보한 경우 위 명령 끝에 --rtt-median-ms <밀리초> 추가
```

**배치 노드의 RTT 자동 측정**

```powershell
# JSON 예시 {"gpu-node-a":"192.0.2.1","gpu-node-b":"192.0.2.2"} (실제 노드 이름·WireGuard IP로 교체)
python Harness/harness.py template-deploy --run-config $cfg --template $podTemplate --http-port 8080 --stream --rtt-targets .\rtt-targets.json
```

Ready 직후 실제 Pod의 spec.nodeName을 조회하여 해당 주소에 이번 회차의 ICMP 요청을 5회 보낸다. 3개 이상 응답하면 중앙값을 적용한다. http_request.rtt_measurement에는 노드·측정 시각·표본·중앙값·실패 사유가 남는다. 노드 매핑 누락이나 ICMP 차단 시 원시 TTFT와 TPOT 수집은 계속하며 보정 TTFT는 null이다. 이 RTT는 실행 PC와 노드 사이의 왕복 시간이며 kubectl 포트 포워딩 전체 지연과 경로가 다를 수 있다.
