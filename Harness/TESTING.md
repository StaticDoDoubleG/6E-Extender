# 하네스 테스트 명령

저장소 루트의 PowerShell에서 실행한다. 단위 테스트와 오프라인 데모는 클러스터 없이 실행할 수 있다. YAML 모델 템플릿을 읽으려면 같은 Python 환경에 PyYAML이 필요하다(`python -m pip install PyYAML`). 통합 전 산출물은 `Harness/outputs/`에 둔다.

## 단위 테스트와 오프라인 데모

```powershell
# 단위 테스트를 발견해 실행한다. 마지막에 실행 건수와 OK를 확인한다.
python -m unittest discover -s Harness -v

$demo = "Harness/outputs/demo-$(Get-Date -Format yyyyMMdd-HHmmss)"

# 기본 시드 5개로 200회 실험 계획을 생성한다.
python Harness/harness.py plan --out $demo

# B1·P1·P2 각각에 대해 더미 Pod 8개의 제출 명세를 생성한다.
python Harness/harness.py render --out $demo

# 합성 S2 회차 25개를 기록한 뒤 같은 입력으로 재실행해 완료 회차를 건너뛰는지 확인한다.
python Harness/harness.py demo --out $demo
python Harness/harness.py demo --out $demo

# 합성 회차의 무결성을 확인하고 시드별 통계, 짝지은 차이, SVG를 생성한다.
python Harness/harness.py analyze --out $demo
```

## 로컬 k3d 클러스터

Docker의 Linux 엔진을 시작하고 k3d와 kubectl을 준비한다.

```powershell
$localCfg = 'Harness/run.k3d.example.json'

# 모의 GPU 클러스터를 준비한다.
python dev/k3d/k3d.py up

# 로컬 설정을 읽고, 이어서 API 접속·GPU 광고량·권한을 검사한다.
python Harness/harness.py show-config --run-config $localCfg
python Harness/harness.py preflight --run-config $localCfg

# 기본 스케줄러에서 더미 Pod 1개의 Ready·배정 노드·삭제를 확인한다.
python Harness/harness.py k3d-smoke --run-config $localCfg

# 더미 Pod 8개가 모두 Running·Ready가 되고 정리되는지 확인한다.
python Harness/harness.py k3d-deploy --run-config $localCfg

# 7개 Ready와 1개 Pending을 확인한다. 마지막 Pod의 PodScheduled 조건에 GPU 부족 사유가 있어야 통과한다.
python Harness/harness.py k3d-failure --run-config $localCfg

# 모의 HTTP 서버 2개로 S2 요청 일정·스트리밍 응답·측정 구간 집계·삭제를 확인한다.
python Harness/tests/k3d_s2_smoke.py
```

### 사용자 정의 스케줄러 검증

대상 스케줄러를 로컬 클러스터에 먼저 배포한다. B2·B3 시험에는 GPU 제품 라벨과 모의 VRAM 자원이 필요하다. P1·P2 축소 시험은 빈 `exp`와 extender 메트릭 접근이 필요하다.

```powershell
# 경량 Pod로 B2 분산 배치, B3 VRAM 배치와 초과 요청 거부를 확인한다.
python Harness/tests/k3d_baseline_placement.py

# 허용 노드 2대에 P1·P2 각각 7개 Ready, 스케줄러 이벤트, 삭제를 확인한다.
python Harness/tests/k3d_reduced_placement.py

# 같은 배치에서 HTTP 200·스트리밍·회차 집계를 검증한다. 여러 시드는 최초 시도 성공률도 비교한다.
python Harness/tests/k3d_reduced_placement.py --stream
python Harness/tests/k3d_reduced_placement.py --stream --seeds 1 2 3

# 실제 3B llama 템플릿을 구성별로 제출하고 manifest·배정·Ready를 확인한다.
# Ready까지 확인하려면 로컬 exp/model-store의 모델 파일과 이미지 실행 환경이 필요하다.
foreach ($baseline in 'b1','b2','b3') {
    python Harness/harness.py run-series --run-config $localCfg --settings Harness/round.k3d.llama.json --series-id "llama-$baseline" --configs $baseline --seeds 1 --out "Harness/outputs/k3d-llama/$baseline"
}

# 로컬 시험을 모두 마친 뒤 모의 클러스터를 삭제한다.
python dev/k3d/k3d.py down
```

## 실제 GPU 접속과 단일 모델 응답

WireGuard 연결 후 평가용 kubeconfig를 준비한다. 아래 포트 8080은 `Profiler/model-0.5b.yaml`의 llama 실행 인자와 readiness probe에 지정된 값이다.

```powershell
$cfg = 'Harness/run.remote.example.json'
$template = 'Profiler/model-0.5b.yaml'
$s1 = 'Harness/round.s1.reduced.json'
$s2 = 'Harness/round.example.json'
$out = "Harness/outputs/integration-$(Get-Date -Format yyyyMMdd-HHmmss)"

# 설정 파일과 kubeconfig 경로를 확인한 뒤 원격 API 신원·GPU 광고량·exp 권한을 검사한다.
python Harness/harness.py show-config --run-config $cfg
python Harness/harness.py preflight --run-config $cfg

# 선택 검사. 해당 Deployment의 상태를 조회한다. Forbidden이면 이 계정으로는 상태를 확인할 수 없다.
python Harness/harness.py preflight --run-config $cfg --scheduler-deployment team-sched/gpu-extender

# 선택 검사. 평가 PC에서 접근 가능한 기존 서버의 /health 및 /v1/models를 조회한다.
$serverUrl = Read-Host '기존 모델 서버 URL'
$modelId = Read-Host '서버가 제공하는 모델 ID'
python Harness/harness.py preflight --run-config $cfg --server-url $serverUrl --model $modelId

# 제출할 Pod의 이미지·인자·schedulerName을 로컬에서 확인한다.
python Harness/harness.py template-render --run-config $cfg --template $template

# 실제 Pod 한 개가 Ready가 되면 /completion 응답 상태·소요 시간을 기록하고 정리한다.
python Harness/harness.py template-deploy --run-config $cfg --template $template --http-port 8080 --out $out

# 별도 Pod에서 스트리밍 첫 출력 시간(ttft_raw_ms)과 서버 토큰 시간(tpot_ms)을 확인한다.
python Harness/harness.py template-deploy --run-config $cfg --template $template --http-port 8080 --stream --out $out
```

**RTT 보정 선택 시험**에는 노드 이름을 WireGuard IP에 대응시킨 JSON 파일이 필요하다. 평가 PC에서 배정된 노드로 보낸 ICMP 요청 5회 중 3회 이상 응답하면 중앙값으로 TTFT를 보정한다. 보정값을 얻지 못하면 `ttft_ms`는 `null`이다. 해당 회차·노드의 실측 중앙값을 이미 확보했다면 `--rtt-targets` 대신 `--rtt-median-ms`에 밀리초 값을 전달한다.

```powershell
$rtt = Read-Host '노드별 RTT 대상 JSON 파일 경로'
python Harness/harness.py template-deploy --run-config $cfg --template $template --http-port 8080 --stream --rtt-targets $rtt --out $out
```

## 실제 GPU S1·S2 및 결과 집계

앞 절의 변수를 사용한다. 회차 계획은 로컬에서 생성한다. `deploy-s1`, `run-s2`, `run-series`는 실제 `exp`에 Pod를 제출하므로 실행할 시험을 선택한다.

```powershell
# 축소 S1의 모델별 수량(2·2·3), 허용 노드 2대, 기본 구성 sched-p1을 확인한다.
python Harness/harness.py plan-round --run-config $cfg --settings $s1

# 단일 P1 회차를 배포해 배치·Ready·삭제 전 llama 로그와 OOM 증거를 확인한다.
python Harness/harness.py deploy-s1 --run-config $cfg --settings $s1 --out $out

# 같은 축소 조건에서 P1, P2를 순서대로 검증한다. P2만 독립 실행하려면 새 series-id와 --configs p2를 사용한다.
python Harness/harness.py run-series --run-config $cfg --settings $s1 --series-id reduced-s1 --configs p1 p2 --seeds 1 --out $out

# S2의 프로파일 기반 요청률을 확인한 뒤 스트리밍 요청 일정·응답·측정 구간 집계를 검증한다.
python Harness/harness.py plan-round --run-config $cfg --settings $s2
python Harness/harness.py run-s2 --run-config $cfg --settings $s2 --http-port 8080 --out $out

# S2를 구성·시드별로 반복한다. 보정 TTFT까지 검증하려면 위에서 준비한 --rtt-targets $rtt를 추가한다.
python Harness/harness.py run-series --run-config $cfg --settings $s2 --series-id pilot-s2 --configs b1 p1 p2 --seeds 1 2 3 --http-port 8080 --out $out

# 같은 출력 루트의 완료된 real_gpu S1·S2만 summary.csv에 집계한다.
python Harness/harness.py aggregate --out $out
```

- **축소 S1 통과** — P1·P2 각각 `meta/<run_id>.json`에서 `measurements.pods_ready=7`, `cleanup=verified_absent`, `oom_evidence.complete=true`, `measurements.cuda_oom=0`을 확인한다. 미기동이나 로그 누락으로 생긴 `null`은 미측정이다.
- **S2 측정** — `raw/<run_id>/trace.json`의 일정과 `requests.jsonl`의 요청 결과를 대조한다. 예시 설정은 GPU 3종·Pod 8개·워밍업 120초·측정 600초다.
- **반복 실행 재개** — 실패하면 같은 `$out`, 입력, `--series-id`로 같은 명령을 다시 실행한다. 완료·정리를 확인한 회차를 건너뛰는지 `series/<series-id>.json`에서 확인한다.

## 본 실험 전 통합 테스트

WireGuard 연결 후 `capstone/exp` 사용 시간을 확보한다. 모델 파일이 있는 `exp/model-store`와 `sched-p1`·`sched-p2`를 준비한다.

통합 스크립트는 `--run-config` 설정이 없으면 [run.remote.example.json](run.remote.example.json)을 읽어 Pod를 제출한다. 이 하네스 실행 설정의 `backend`는 `real_gpu`, `context`는 `capstone`, `experiment_namespace`는 `exp`다. `kubeconfig` 값은 인증 파일의 경로다.

```json
{
  "backend": "real_gpu",
  "context": "capstone",
  "kubeconfig": "~/.kube/kubeconfig-*.yaml",
  "harness_namespace": "team-eval",
  "experiment_namespace": "exp"
}
```

```powershell
$cfg = Join-Path $env:USERPROFILE '.kube/run.*.json'
.\Harness\tests\real_gpu_reduced_s1.ps1 --run-config $cfg
```

| 순서 | 검증 범위와 통과 기준 |
|---|---|
| 1. 사전 점검 | 하네스의 원격 접속·권한 검사가 성공하고 `exp`의 기존 Pod가 0개다. |
| 2. 단일 모델 응답 | 0.5B llama Pod가 노드에 배정되어 Ready가 되고, `POST /completion` 응답과 Pod 삭제가 확인된다. |
| 3. P1 → P2 축소 S1 | 구성마다 시드 1로 Pod 7개를 제출한다. 7/7 Ready, 완전한 OOM 증거, `cuda_oom=0`, `cleanup=verified_absent`가 모두 필요하다. 각 회차 후 운영자와 extender 장부의 활성 점유가 없음을 확인하고 `clear`를 입력한다. |

실패하면 해당 단계에서 중단한다. 시작 시 출력된 `Harness/outputs/real-reduced-s1-<ID>/`의 `single`, `p1`, `p2` 중 해당 폴더에서 `meta`와 `raw`를 확인한다. 두 구성까지 통과한 뒤 아래 본 실험으로 진행한다.

## S1 본 실험 자동 실행

축소 통합 점검을 통과하고 `capstone/exp`와 GPU 노드를 예약한 뒤 실행한다.

```powershell
$cfg = Join-Path $env:USERPROFILE '.kube/run.*.json'
$out = 'data/results/s1-matrix-01'

# 클러스터 요청 없이 프로파일·템플릿으로 두 GPU 조건의 계획을 검사한다.
python Harness/run_s1_matrix.py --run-config $cfg --out $out
if ($LASTEXITCODE -ne 0) { throw 'S1 계획 확인 실패' }

# 실제 실행. 같은 입력과 출력 경로로 다시 실행하면 완료 회차부터 건너뛴다.
python Harness/run_s1_matrix.py --run-config $Cfg --out $out --execute
```

기본 행렬은 B1·B3·P1·P2·B2 순서로 각 구성마다 3 GPU 8 Pod와 2 GPU 7 Pod, 각각 시드 1~5를 실행한다. 일부만 시험할 때는 별도 출력 폴더와 `--configs b1 p1 p2 --seeds 1`처럼 대상을 지정한다.

- **환경** — P1·P2는 본 실험 실행 계정에서 `team-sched/gpu-extender`의 서비스 프록시 메트릭을 읽을 수 있어야 한다. 각 회차 경계에서 빈 exp, 노드 자원 광고량, P1·P2의 준비 상태와 활성 장부 점유 해제를 검사한다.
- **인프라 전환** — B2 전후에 `Deploy/scripts/switch-timeslicing-mode.sh b2|b1`, B3 전후에 `Deploy/scripts/patch-b3-vram.sh apply|remove`를 호출한다. 기본 방식에는 Bash, kubectl, Helm과 해당 변경 권한이 필요하다. 운영자가 별도의 비대화형 전환 프로그램을 제공하면 `--mode-hook <경로>`로 지정한다. 호출 인자는 `b2 b2`, `b2 b1`, `b3 apply`, `b3 remove`이며 성공 시 0을 반환해야 한다.
- **판정** — 명시적인 GPU/VRAM 부족 또는 컨테이너 로그의 CUDA OOM으로 확인한 미배치는 메타에 `placement_outcome=observed_failure`로 남기고 다음 회차로 진행한다. 미측정 OOM은 빈칸으로 보존한다. 원인 불명 Pending, API·정리·장부 확인 오류는 중단한다.
- **재개** — `s1-matrix/state.json`은 구성 완료와 복구할 모드를, `series/*.json`은 시도별 run_id를 보존한다. 강제 종료 뒤에는 남은 Pod·장부와 실행 중인 프로세스를 확인하고, 프로세스가 사라진 경우에만 해당 출력의 남은 `.harness.lock`을 정리한다. exp에 Pod가 남으면 모드 복구가 중단되므로 소유 회차의 Pod 정리를 확인한 뒤 재개한다. 최종 표는 같은 경로의 `summary.csv`다.
## S2 본 실험 자동 실행

S1 본 실험과 같은 환경(관리자 kubeconfig, 빈 exp, model-store, sched-*·gpu-extender 준비)에서 사용한다. 회차 경계 검사, B2·B3 모드 전환과 복구, `--mode-hook`·`--bash-path`, 재개 방식은 S1과 같다.

```powershell
$out = 'data/results/s2-matrix-01'

# 클러스터 요청 없이 계획을 검사한다. 조건별 Pod 수와 총 요청률을 출력한다.
python Harness/run_s2_matrix.py --out $out --run-config <관리자 설정 JSON>

# 실제 실행. 같은 입력과 출력 경로로 다시 실행하면 완료 회차부터 건너뛴다.
python Harness/run_s2_matrix.py --out $out --run-config <관리자 설정 JSON> --execute
```

- **행렬** — 구성마다 3 GPU 8 Pod의 ρ 0.3·0.6·0.9와 축소 2 GPU 7 Pod의 ρ 0.9를 시드 1~5로 실행한다(제안서 8.2절, 총 100회). 회차마다 워밍업 120초·측정 600초이며 부하 시간만 약 20시간이다. 일부만 시험할 때는 별도 출력 폴더와 `--configs`, `--seeds`를 지정한다.
- **입력** — `round.s2.full.json`, `round.s2.reduced.json`. ρ는 실행기가 조건별로 덮어쓴다. 모델 서버 포트는 기본 8080(`--http-port`), RTT 보정은 `--rtt-targets`로 지정한다.
- **배치 템플릿** — S1 본 실험과 같이 B2는 분산·3B 노드 제한, B3는 `fdda.io/vram-mib` 선언을 적용한다.
- **Extender P95** — P1·P2 회차는 배포 전과 정리 후 `/metrics`를 저장하고 `extender_p95_ms`와 동사별 값(`extender_processing.by_verb`)을 기록한다. 부하 중에는 Filter·Bind 호출이 없으므로 값은 배치 구간의 처리 시간이다.
- **판정** — 준비 대기 120초 안에 Ready가 되지 않은 Pod는 요청을 `not_running`으로 기록하고 측정을 진행한다. API·정리·장부 확인 오류는 중단한다. `util_max_min_ratio`는 이 실행기에서 계산하지 않으며 `raw/<run_id>/requests.jsonl`로 사후 계산한다.
- **G6 이용률** — 실행이 끝난 뒤 `python Harness/node_utilization.py $out`을 실행하면 `<out>/utilization.csv`에 회차별 `util_max_min_ratio`와 GPU별 이용률(측정 구간 `ok` 요청의 출력 토큰 ÷ 측정 시간 ÷ 계획의 GPU 용량)을 쓴다. `summary.csv`와 메타데이터는 바꾸지 않는다. 완료 요청이 없는 GPU가 있으면 비율은 빈칸이다. 실행 중인 출력 폴더에는 돌리지 않는다.

### P1·P2 Filter 거부 사유에 대한 추가 사항

Extender의 `FailedNodes[node]` 메시지 형식은 `[fdda:<code>] <설명>`으로 맞춘다. 제안하는 코드는 아래와 같다. 하네스는 스케줄러가 여러 노드 사유를 합친 `PodScheduled` 메시지에서도 대괄호 전체를 식별자로 읽는다.

| 코드 | 의미 | 준비 대기 시간 초과 시 판정 |
|---|---|---|
| `[fdda:capacity]` | 여유분을 포함한 VRAM 요구량이 노드 예산을 초과 | `Unschedulable`이면 관측된 배치 실패로 보존 |
| `[fdda:gpu_slots]` | Filter의 GPU 슬롯 가용성 검사 거부 | 위와 동일 |
| `[fdda:reservation]`, `[fdda:performance_profile]` | 기존 예약 제한 또는 성능 프로파일 누락 | 실행 중단 |

하네스는 기존 Extender의 VRAM 예산·슬롯 거부 문구도 인식한다. 예약 제한·프로파일 누락과 자원 부족이 한 메시지에 섞이거나 알 수 없는 코드가 포함되면 중단한다. 이 판정은 S1 본 실험에만 적용된다.


## S3·S5

저장소 루트에서 실행한다. 계획 모드는 Kubernetes 연결 없이 동작한다. S3은 시드별 이벤트 시각과 파드 이름, S5는 B3 선언으로 가능한 배치 중 프로파일상 물리 VRAM이 초과되는 예를 출력한다.

```powershell
python Harness/run_s3_matrix.py --out Harness/outputs/s3-preview
python Harness/run_s5_matrix.py --out Harness/outputs/s5-preview
```

Worker1에서 `$cfg`를 실행자의 run-config 경로로, `$rtt`를 노드 이름과 WireGuard IP를 연결한 JSON 경로로 설정한다. 부하 생성기 동시 요청 한도는 `s2_load.concurrency_limit()`를 공유한다. 기본값은 회차 총 요청률 × 30초 타임아웃 × 2(최소 64)로, S2 본 실험에서 `client_overload` 0건을 확인한 값이다. `HARNESS_LOAD_WORKERS`를 지정하면 그 값으로 고정한다.

```powershell
python Harness/run_s3_matrix.py --execute --run-config $cfg --rtt-targets $rtt --configs b2 p2 --seeds 1 --out data/results/s3-pilot
python Harness/run_s5_matrix.py --execute --run-config $cfg --rtt-targets $rtt --configs b3 p2 --seeds 1 --out data/results/s5-pilot
```

- **S3**는 S1 전체 구성 8개로 시작한다. 120초 워밍업 이후 평균 60초 지수 간격으로 삭제와 생성을 번갈아 10회씩 수행한다. 생성 모델은 S1 모델 목록을 시드별로 섞어 한 묶음씩 뽑는다. 마지막 이벤트 뒤 한 평균 간격을 더 관측한다. `plan.json`의 목표 시각과 `lifecycle.json`의 실제 변경 시각을 대조한다. 실제 구성 변경 때마다 ρ 0.6 요청률을 재분배하고 준비되지 않은 대상 요청도 분모에 포함한다.
- **배치·OOM**은 `meta/<run_id>.json`의 `pods`, `ever_running`, `ever_ready`, `oom_evidence`와 `raw/<run_id>/oom/evidence.json`에서 확인한다. S3 삭제 전 상태·이벤트·로그는 `event-*/`에 보존된다. P1·P2에서 배정된 파드를 삭제하면 해당 노드의 남은 파드 프로파일 합과 Extender 장부의 MiB가 일치하는지 확인한다. S3 CSV의 `pods_running`은 회차 중 한 번이라도 Running으로 관찰된 고유 파드 수다. 정확한 OOM 수는 증거가 완전할 때만 기록한다.
- **S3의 G1 판정**은 회차 메타의 `g1.status`와 `g1.reasons`에서 확인한다. P1·P2에서 확인된 시작 실패 또는 CUDA OOM이 있으면 `failed`, 계획한 모든 Pod의 Running과 완전한 OOM 0건을 확인하면 완료 회차에 `passed`를 기록한다. 나머지는 `inconclusive`, B1·B2·B3는 `not_applicable`이다. `g1.pods`에서 Pod별 UID, 시작 결과, OOM 증거의 완전성을 확인한다. `deleted_before_running_observed`는 예정된 삭제 전까지 Running을 관측하지 못한 경우다. 재개는 기존 실행·정리 상태를 기준으로 하므로 재측정할 때는 새 출력 경로를 사용한다.
- **S5**는 3B의 모델 서버 인자만 32K로 설정한다. B3 자원 요청과 제한은 계속 4K 단독 최대 VRAM + 128 MiB다. `plan.json`의 `b3_overflow_example`은 사전 계산이고, 회차 메타의 `observed_b3_placement`는 실제 배정 노드에 같은 프로파일을 적용한 결과다. 늦게 Ready가 된 Pod는 `requests.jsonl`에서 같은 `actual_pod`의 전환 전후 요청 상태를 비교한다.
- **S5의 G3 판정**은 회차 메타의 `g3.observation`에서 확인한다. 서빙 컨테이너의 CUDA OOM 로그나 시작 실패가 확인되면 `failure_observed`, 모든 Pod의 Ready와 완전한 0건 증거가 있으면 `zero_confirmed`, 나머지는 `inconclusive`다. `g3.pods`에서 UID·시작 실패 사유를 확인하고 해당 Pod의 `oom/evidence.json` 항목과 대조한다. 매트릭스 종료 후 `<out>/s5-matrix/g3.json`에 시드 1~5의 최신 시도별 관측값이 모인다. B3에서 한 번 이상 실패가 관측되고 P1·P2 전체 10회가 0건이어야 본 실험이 통과한다. 파일럿에서도 P1·P2의 확정 실패는 드러나며, 일부 시드만 실행한 결과로 본 실험 통과를 판정하지 않는다.
- **G2 VRAM 스냅샷**은 S5 회차의 측정 구간(모든 Pod Ready)에 별도 터미널에서 실행한다. 클러스터를 읽기만 하므로 실행 중인 회차에 영향이 없다. `python Harness/vram_check.py --run-config $cfg --out data/results/s5-pilot/g2-<config>-seed<N>.json`. exp의 Ready Pod 인자(`-m`, `-c`)로 프로파일 단독 VRAM을 예측하고, Prometheus의 `nvml_process_vram_used_mib`(llama 프로세스)와 노드별로 크기 순 짝지어 오차(예측 − 실측)를 기록한다. Pod 수와 프로세스 수가 다른 노드는 `unpaired`로 남긴다. B3처럼 VRAM 초과로 실패한 Pod가 있는 회차보다 P1·P2 회차에서 찍는다.
- **부하·정리**는 `requests.jsonl`의 측정 구간, 실제 파드 이름·노드·RTT·TTFT·TPOT·요청 상태, 회차 메타의 `cleanup=verified_absent`를 확인한다. 성공 응답이 토큰 수를 제공하면 `generated_tokens`에 기록한다. P1·P2는 전후 `.prom`, 동사별 P95, CSV를 대조한다. G5 비교에는 B2·P2의 동일 시드 측정 결과를 사용한다.

파일럿 통과 후 전용 출력 폴더에서 각각 5개 구성 × 시드 1~5를 실행한다. 중단 시 같은 입력·동시 요청 한도·출력 경로로 재개한다. 강제 종료 뒤 잠금 파일이나 Pod가 남은 경우 위 S1 재개 절차를 따른다.

```powershell
python Harness/run_s3_matrix.py --execute --run-config $cfg --rtt-targets $rtt --out data/results/s3-matrix-01
python Harness/run_s5_matrix.py --execute --run-config $cfg --rtt-targets $rtt --out data/results/s5-matrix-01
```
