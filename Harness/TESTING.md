# 테스트 진행 내용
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


## 한 회차 실행 계획 확인

저장소 루트에서 실제 프로파일과 모델별 템플릿 경로를 채운 뒤 실행한다. 경로는 회차 설정 파일 기준이다.

```powershell
python Harness/harness.py plan-round --run-config Harness/run.remote.example.json --settings Harness/round.example.json
```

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

## S1 다중 Pod 배포

`round.example.json`을 같은 폴더에 `round.s1.local.json`으로 복사한 뒤 scenario를 S1, rho를 null로 설정한다. 실제 프로파일·모델 템플릿 경로와 GPU 구성을 입력한다. 스케줄러와 볼륨은 대상 클러스터에 준비한다. 2 GPU 실험의 노드 범위 및 B2/B3 전용 배치 규칙·자원 요청은 제출할 템플릿과 인프라 설정에 반영한다.

```powershell
$cluster = "Harness/run.remote.example.json"
$round = "Harness/round.s1.local.json"
python Harness/harness.py plan-round --run-config $cluster --settings $round
python Harness/harness.py deploy-s1 --run-config $cluster --settings $round
```

두 번째 명령은 실제 Pod를 생성한다. 기본 출력은 data/results이며, raw/<run_id> 아래 plan.json, manifest.json, pods.json, events.json과 meta/<run_id>.json을 확인한다. events.json은 관측한 Pod UID로 수집한다. 120초 안에 전부 Running·Ready 상태로 관측되지 않으면 마지막 관측을 저장하고 실패로 종료한다. 일부만 생성되거나 대기가 중단돼도 회차 라벨로 삭제한 뒤 잔여 Pod를 조회한다. cleanup 값이 verified_absent이면 정리를 확인한 것이다.

## S2 부하 회차 실행

S2 설정의 프로파일과 템플릿 경로를 채운 뒤 평가 PC에서 실행한다. 포트는 실제 모델 서버 포트로 바꾼다.

```powershell
python Harness/harness.py run-s2 --run-config Harness/run.remote.example.json --settings Harness/round.example.json --http-port 8080 --rtt-targets .\rtt-targets.json
```

회차 시작 시 Ready인 Pod별로 포트 포워딩을 열고 평가 PC에서 요청한다. RTT 매핑을 생략하거나 측정이 실패하면 보정 TTFT는 null이다. raw/<run_id>/trace.json은 예정 일정, requests.jsonl은 워밍업과 측정 요청의 실제 결과다. request_id로 두 기록을 연결한다. 시작 시 준비되지 않은 Pod의 요청도 not_running으로 기록한다. 측정 구간에 예정된 요청만 요약하며, 워커 64개가 모두 사용 중이면 client_overload로 기록한다. 측정 요청 중 성공 요청의 지연값이 누락되면 SLO 위반율은 null이다.

## S1·S2 회차 집계

```powershell
python Harness/harness.py aggregate
# 다른 결과 폴더에서 실행한 경우
python Harness/harness.py aggregate --out .\my-results
```

결과 폴더의 meta/*.json에서 완료된 real_gpu S1·S2를 읽어 summary.csv에 추가한다. 기존 행과 같은 회차는 건너뛰고 값이 충돌하면 파일을 보존하고 종료한다. incomplete에 표시된 실패·진행 중 회차는 별도 확인한다. S2는 측정 구간 요청만 집계하며 S1의 요청·지연 열과 미측정 값은 빈칸이다. 이전 회차의 GPU 구성은 raw/<run_id>/plan.json에 보존된 GPU 수로 복원하며 정보가 없으면 빈칸이다.

## 구성·시드 반복 실행과 재개

같은 S1 또는 S2 설정을 공유하는 구성만 한 묶음으로 실행한다. 구성 목록 순서대로 각 시드를 실행하며, 회차 설정의 config와 seed는 명령 값으로 대체한다. 여러 스케줄러를 비교할 때는 클러스터 접속 설정에서 scheduler_name을 생략한다. B2·B3처럼 템플릿이나 노드 준비 조건이 다른 구성은 해당 설정을 준비한 뒤 별도 묶음으로 실행한다.

```powershell
# S1 · 실제 배포
python Harness/harness.py run-series --run-config Harness/run.remote.example.json --settings Harness/round.s1.local.json --series-id pilot-s1 --configs b1 p1 p2 --seeds 1 2 3
# S2 · 실제 배포 및 부하
python Harness/harness.py run-series --run-config Harness/run.remote.example.json --settings Harness/round.s2.local.json --series-id pilot-s2 --configs b1 p1 p2 --seeds 1 2 3 --http-port 8080 --rtt-targets .\rtt-targets.json
```

회차마다 제출 전 series/<series-id>.json에 run_id를 기록한다. 실패하면 같은 명령을 다시 실행한다. 완료 및 정리 확인된 회차는 건너뛰며, 정리가 확인되지 않은 마지막 시도는 해당 run_id의 Pod만 정리한 후 새 run_id로 재시도한다. 결과 루트가 같아야 이전 기록을 찾는다. 입력·시드 순서를 변경하거나 독립 반복 측정을 할 때는 새 series-id를 사용한다. 마지막 회차가 끝나면 summary.csv를 집계한다. 프로세스 강제 종료로 series/.harness.lock이 남았다면 같은 결과 폴더에서 실행 중인 반복 실행기가 없는지 확인한 후 잠금 파일만 제거하고 재개한다.
