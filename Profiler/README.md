# Profiler: 서빙·프로파일러 지시서

- 담당: **강윤원**
- 질문·접속 문제: 최준원 (인프라) / 약속(Contracts) 변경은 4명 합의
- 작업 위치: 클러스터 네임스페이스 `team-serving`, 이 폴더(`Profiler/`)
- 읽는 순서: 0 → 1 → 2 → 3(이번 주 항목) 순으로 읽고, 막히면 6장을 봅니다. **처음부터 끝까지 이해하고 시작할 필요는 없습니다.** 주차별로 필요한 부분만 읽으면 됩니다.

---

## 0. 한 장 요약

### 내가 만드는 것
**프로파일 표 1개**입니다. "모델 A를 GPU B에 올리면 VRAM을 몇 MiB 쓰고, 얼마나 빠르고, 다른 모델과 같이 돌면 얼마나 느려지는가"를 숫자로 적은 표입니다.

이 표가 있어야 이도원(스케줄러)이 "이 GPU에는 못 올린다 / 이 GPU가 더 빠르다"를 판단하고, 조보연(평가)이 실험 부하를 계산합니다. 즉 **팀 전체가 이 표를 기다립니다.**

### 내가 만들지 않는 것
- 스케줄러(이도원), 실험 자동화·그래프(조보연), 클러스터·VPN·모니터링 구축(최준원)
- 모델이 답을 잘하는지는 평가하지 않습니다. 오직 **메모리와 속도**만 잽니다.

### 내가 하는 일 3가지
1. **서버 설정**: llama.cpp 모델 서버를 팀이 정한 고정 인자로 파드로 띄우는 YAML을 만듭니다.
2. **측정 프로그램**: 서버를 띄우고, 부하를 걸고, VRAM과 속도를 재서 파일에 기록하는 Python 프로그램을 만듭니다.
3. **표 완성**: 측정 결과를 약속 B 형식으로 저장하고, 실제값과 맞는지 검증합니다.

### 일정과 완료 기준

| 주차 | 할 일 | 끝났다고 말할 수 있는 상태 |
|---|---|---|
| 9 | 모델 서버 1개를 GPU 파드로 띄우기 | `kubectl logs`에 "모든 레이어가 GPU에 올라감" 로그, `curl`로 응답 확인 |
| 10 | 프로파일 표 완성 (S4 측정, 약 10시간 자동 실행) | 약속 B의 모든 칸이 채워진 파일이 `data/profiles/`에 있음 |
| 11~13 | 실측과 표의 오차 확인, 표 보완 | VRAM 예측이 실제(`nvidia-smi`)와 **128 MiB 안으로** 일치 |

> **막히면 혼자 2시간 이상 붙잡지 않습니다.** 6장의 순서대로 확인한 뒤, 상태를 적어서 팀 채널에 올립니다.

---

## 1. 먼저 알아야 할 개념 (필요한 것만, 순서대로)

각 항목은 "무엇인지(한 줄) → 이 프로젝트에서 왜 필요한지 → 공식 문서에서 읽을 곳"입니다. **링크는 전체를 정독하지 않고, 괄호 안에 적은 부분만 읽으면 됩니다.**

### 1.1 컨테이너와 파드(Pod)
- 한 줄: 파드는 쿠버네티스가 띄우는 실행 단위입니다. 이 프로젝트에서는 **모델 서버 1개 = 파드 1개**입니다.
- 왜: 내가 만드는 모든 서버는 파드 YAML로 정의합니다.
- 읽을 곳: [Pods](https://kubernetes.io/docs/concepts/workloads/pods/) (What is a Pod?, Pod OS 부분은 건너뛰어도 됩니다)

### 1.2 kubectl 기본 명령
- 한 줄: 클러스터에 명령을 내리는 도구입니다.
- 왜: 파드 생성(`apply`), 상태(`get`), 로그(`logs`), 원인 확인(`describe`)을 매일 씁니다.
- 읽을 곳: [kubectl 빠른 참조](https://kubernetes.io/docs/reference/kubectl/quick-reference/) (Creating objects, Viewing and finding resources, Interacting with running Pods)
- 최소한 외울 5개:

```bash
kubectl apply -f pod.yaml               # 만들기
kubectl get pods -o wide                # 상태와 배치된 노드 보기
kubectl logs <파드>                     # 서버 로그
kubectl describe pod <파드>             # 왜 안 뜨는지(Events 맨 아래)
kubectl delete pod <파드>               # 지우기
```

### 1.3 네임스페이스와 kubeconfig
- 한 줄: 네임스페이스는 클러스터 안의 "내 방"이고, kubeconfig는 접속 정보 파일입니다.
- 왜: 나는 `team-serving` 방에서만 일합니다. 다른 방은 보거나 만들 수 없습니다.
- 읽을 곳: [Namespaces](https://kubernetes.io/docs/concepts/overview/working-with-objects/namespaces/) (앞부분 개요만), [kubeconfig로 클러스터 접근 구성](https://kubernetes.io/docs/concepts/configuration/organize-cluster-access-kubeconfig/)
- **kubeconfig 파일과 WireGuard 설정 파일은 절대 git에 올리지 않습니다.** (최준원에게 개인 메시지로 받습니다.)

### 1.4 리소스 requests/limits와 "확장 자원"(GPU)
- 한 줄: 파드가 필요한 CPU·메모리·GPU 양을 선언하는 칸입니다. GPU는 `nvidia.com/gpu`라는 "확장 자원"으로 요청합니다.
- 왜: 우리 서빙 파드는 CPU 500m, 메모리 요청 1GiB·한도 2GiB, `nvidia.com/gpu: 1`로 **고정**합니다(제안서 7.1절).
- 읽을 곳: [Resource Management for Pods and Containers](https://kubernetes.io/docs/concepts/configuration/manage-resources-containers/) (Requests and limits, Extended resources)
- 주의: 쿠버네티스는 **VRAM을 모릅니다.** `nvidia.com/gpu: 1`은 "GPU 한 칸"이지 "메모리 얼마"가 아닙니다. 이것이 이 프로젝트가 존재하는 이유입니다.

### 1.5 GPU 시분할(time-slicing)
- 한 줄: GPU 한 장을 `replicas`개의 가상 칸으로 광고해서 파드 여러 개가 번갈아 쓰게 하는 기능입니다. **메모리는 나눠 주지 않습니다.**
- 왜: 같은 GPU에 파드가 여러 개 올라가는 모든 상황의 전제입니다. VRAM 합이 넘치면 나중 파드가 죽습니다.
- 읽을 곳: [NVIDIA k8s-device-plugin](https://github.com/NVIDIA/k8s-device-plugin) README의 "Shared Access to GPUs" 중 time-slicing 설명
- 설정은 최준원이 합니다. 나는 개념만 알면 됩니다.

### 1.6 llama.cpp 서버 (가장 중요)
- 한 줄: GGUF 모델 파일을 읽어 HTTP로 문장을 생성해 주는 서버(`llama-server`)입니다.
- 왜: 내가 측정하는 대상 그 자체입니다.
- 읽을 곳: [llama.cpp 서버 README](https://github.com/ggml-org/llama.cpp/blob/master/tools/server/README.md)
  - 읽을 부분: 옵션 목록(`-m`, `-c`, `-np`, `-ngl`, `-fa`, `-ub`, `--metrics`), `POST /completion`과 응답의 `timings` 필드, `GET /health`, `GET /metrics`
- **팀이 정한 고정 인자 (약속 A, 바꾸지 않습니다)**

```
llama-server -m <모델> -c <컨텍스트> -np 4 -ngl all --fit off -fa on -ub 512 --metrics
```

| 인자 | 뜻 | 왜 고정하나 |
|---|---|---|
| `-m` | 모델 파일 | 모델 3종 중 선택 |
| `-c` | 컨텍스트 길이(L). 기본 4096 | VRAM에 영향(KV 캐시) |
| `-np 4` | 동시 처리 슬롯 4개 | 파드 하나가 요청 4개를 동시에 처리 |
| `-ngl all` | 모든 레이어를 GPU에 올림 | 일부만 올리면 속도가 달라져 비교가 깨짐 |
| `--fit off` | 메모리 모자랄 때 자동으로 CPU에 일부 넘기는 기능 끔 | 켜 두면 "죽는 것"이 "느린 것"으로 숨음 |
| `-fa on`, `-ub 512` | 계산 버퍼 크기 결정 | 모든 GPU에서 같은 값 |
| `--metrics` | 지표 엔드포인트 켬 | 측정에 사용 |

### 1.7 모델 파일(GGUF)과 양자화
- 한 줄: GGUF는 llama.cpp용 모델 파일 형식이고, Q4_K_M은 숫자를 4비트 근처로 줄여 용량을 줄인 방식입니다.
- 왜: 우리 모델은 Qwen2.5 **0.5B / 1.5B / 3B**, 전부 `Q4_K_M`입니다. 모델 파일은 각 VM의 `/opt/models`에 있습니다.
- 받는 곳: [Qwen/Qwen2.5-3B-Instruct-GGUF (Hugging Face)](https://huggingface.co/Qwen/Qwen2.5-3B-Instruct-GGUF) (0.5B, 1.5B도 같은 이름 규칙)

### 1.8 VRAM이 어떻게 정해지는가
파드 하나의 VRAM은 **네 가지의 합**입니다.

```
VRAM = 모델 가중치 + KV 캐시 + 계산 버퍼 + CUDA 컨텍스트(프로세스마다 생기는 고정 비용)
```

KV 캐시는 컨텍스트 길이 L에 비례하고, 계산식은 다음과 같습니다.

```
토큰당 KV 크기(바이트) = 층 수 × KV 헤드 수 × 헤드 차원 × 2(K와 V) × 2바이트(f16)
KV 총량 = 토큰당 KV 크기 × L
```

| 모델 | 층 | KV 헤드 | 헤드 차원 | L=4096 | L=32768 |
|---|---|---|---|---|---|
| 0.5B | 24 | 2 | 64 | 48 MiB | 384 MiB |
| 1.5B | 28 | 2 | 128 | 112 MiB | 896 MiB |
| 3B | 36 | 2 | 128 | 144 MiB | 1,152 MiB |

이 계산식은 **L이 측정하지 않은 값일 때 사이를 채우는(보간) 용도**입니다. 실제 VRAM은 반드시 측정합니다(아래 3장).

### 1.9 TTFT와 TPOT
- **TTFT**: 요청을 보낸 뒤 첫 글자(토큰)가 나오기까지 시간
- **TPOT**: 글자(토큰) 하나를 만드는 데 걸리는 시간. 우리 기준(SLO)은 **100 ms 이하**
- **P95**: 100번 중 95번째로 느린 값(대부분의 사용자가 겪는 "나쁜 쪽" 값). 평균이 아니라 P95를 씁니다.
- 약속 B의 `tpot_ms`는 서버가 응답에 직접 담아 주는 `timings.predicted_per_token_ms`의 P95입니다. **`1/tok_per_s`로 계산하지 않습니다.** 파드가 요청 4개를 동시에 처리하므로 `tok_per_s`는 4개의 합이어서 요청 하나의 속도와 다릅니다.

### 1.10 GPU 메모리 읽는 법
- `nvidia-smi`는 **GPU가 있는 VM 안에서**만 쓸 수 있습니다. 팀원은 VM에 접속하지 못합니다.
- 그래서 프로세스별 VRAM은 최준원이 클러스터에 설치하는 **GPU 지표 수집기**가 Prometheus로 내보내고, 나는 Prometheus에서 읽습니다.
- 읽을 곳
  - [nvidia-smi 문서](https://docs.nvidia.com/deploy/nvidia%2Dsmi/index.html) (`--query-compute-apps`, `--query-gpu`, `--format=csv`가 무슨 뜻인지 정도)
  - [Prometheus 쿼리 API](https://prometheus.io/docs/prometheus/latest/querying/api/) (`/api/v1/query`: 값 한 번 읽기)
  - [PromQL 기초](https://prometheus.io/docs/prometheus/latest/querying/basics/) (Instant vector selectors)
- 수집기의 **지표 이름**은 최준원이 정합니다. 설치되면 이름을 받아 `Profiler/config.yaml`에 적습니다(미정 = 아래 7장 "지금 정해야 하는 것").

### 1.11 Python (측정 프로그램용)
이미 `Contracts`와 참고 구현에 있는 만큼만 쓰면 됩니다.
- HTTP 요청: [`urllib.request`](https://docs.python.org/3/library/urllib.request.html)
- 동시 요청: [`threading`](https://docs.python.org/3/library/threading.html)
- 인자 받기: [`argparse`](https://docs.python.org/3/library/argparse.html)
- 파일 저장: [`json`](https://docs.python.org/3/library/json.html), [`csv`](https://docs.python.org/3/library/csv.html)
- 백분위: 직접 정렬해 계산(참고 구현의 `p()`)하거나 [`statistics.quantiles`](https://docs.python.org/3/library/statistics.html)

---

## 2. 산출물: 프로파일 표 (약속 B)

### 2.1 필드

| 필드 | 뜻 | 예 |
|---|---|---|
| `model` | 모델 이름 | `qwen2.5-3b` |
| `gpu` | GPU 종류 | `rtx3070`, `rtx3050-6g`, `gtx1050ti` |
| `ctx` | 컨텍스트 길이 | `4096` |
| `vram_mib` | 파드 하나의 VRAM(MiB) | `2244` |
| `corunners` | 같은 GPU에서 함께 도는 **다른** 파드들의 모델 목록(혼자면 `[]`) | `["qwen2.5-0.5b"]` |
| `tok_per_s` | 이 파드의 초당 생성 토큰 수(동시 요청 4개 합계) | `437.0` |
| `tpot_ms` | 요청당 TPOT의 P95(서버 `timings` 기준) | `9.1` |
| `ttft_ms` | 첫 토큰까지 시간 | |

> **제안(합의 필요)**: 파일은 `data/profiles/profile.json` 하나로, 행의 배열로 저장합니다. 형식 정의는 `Contracts/profile.schema.json`, 가짜 숫자 예시는 `Contracts/sample_profile.json`입니다. 아직 합의 전이므로 10주차 시작 전에 4명이 확정합니다.

### 2.2 행의 두 종류
- **VRAM 행**: `corunners=[]`, `ctx`를 {2048, 4096, 8192, 16384, 32768}로 바꿔 가며 측정(모델 3 × GPU 3 × L 5 = 최대 45행). 속도 칸은 `ctx=4096`일 때만 필수.
- **속도 행**: `ctx=4096`, 같이 도는 파드 구성(`corunners`)을 바꿔 가며 측정. VRAM에 들어가는 모든 구성이 대상입니다(GPU당 파드 최대 4개 → 동거 최대 3개).

### 2.3 이 표를 누가 어떻게 쓰나
- **이도원(스케줄러)**: `vram_mib`로 "이 GPU에 들어가는가" 판단(Filter), `tpot_ms`와 `tok_per_s`로 점수(Prioritize). 표에 없는 구성은 "같은 GPU·같은 파드 수에서 가장 나쁜 값"으로 대체하므로, **빠진 칸이 없을수록 좋습니다.**
- **조보연(평가)**: 부하 수준(ρ) 계산에 `tok_per_s`를 씁니다.

---

## 3. 주차별 작업 순서

### 9주차: 서버 1개 띄우기
목표: 클러스터에 llama.cpp 파드 하나가 GPU에서 뜨고, 응답이 옵니다.

1. 접속 확인: 최준원에게 받은 WireGuard·kubeconfig로 아래가 되는지 확인합니다.
   ```bash
   kubectl auth whoami
   kubectl get nodes --show-labels      # GPU 라벨 보임
   ```
2. 파드 YAML 작성: **팀 브리핑·선행구축 문서의 `mkpod` 함수**(`3070_3050_선행구축및재현측정.md` 6.2절)를 참고해 `Profiler/pod-template.yaml`을 만듭니다.
   - 모델·컨텍스트·노드만 바뀌게 틀(템플릿)로 만듭니다.
   - 필수: 약속 A 인자 전부, `resources`는 고정값(CPU 500m, 메모리 요청 1Gi/한도 2Gi, `nvidia.com/gpu: 1`), `restartPolicy: Never`(실패한 파드를 `Error`로 남겨 원인을 보기 위해).
   - 네임스페이스는 `team-serving`. (`hostPath`는 팀원 네임스페이스에서 **막혀 있습니다.** 모델 파일 접근 방법은 아래 7장 "지금 정해야 하는 것" 1번.)
3. 띄우고 확인:
   ```bash
   kubectl apply -f pod.yaml
   kubectl get pods -o wide
   kubectl logs <파드> | grep -iE "offloaded|KV buffer|compute buffer"
   ```
   로그에 `37/37` 처럼 **모든 레이어가 GPU**에 올랐다는 줄이 나와야 합니다.
4. 응답 확인(클러스터 안에서, 파드 IP로):
   ```bash
   curl http://<파드IP>:8080/health
   curl http://<파드IP>:8080/completion -d '{"prompt":"Hello","n_predict":16}'
   ```
   응답 JSON에 `timings`가 들어 있어야 합니다.

**9주차 완료 기준**: 3의 로그 캡처 + 4의 응답 JSON을 팀 채널에 공유.

### 10주차: 측정 프로그램과 프로파일 표
목표: 사람이 손으로 하지 않아도 표가 자동으로 만들어집니다.

1. **측정 도구 먼저 재현**: `3070_3050_선행구축및재현측정.md` 6.3절의 `measure.py`를 `Profiler/measure.py`로 가져와 단독 파드 1개에서 돌려 봅니다. 출력 숫자가 제안서 3.5절 값(3070 3B 단독 약 437 tok/s, TPOT P95 약 9 ms)과 **비슷한 크기**인지 확인합니다. 크게 다르면 인자 오타·`-ngl`·`--fit` 설정부터 의심합니다.
2. **VRAM 측정**: 모델 3 × GPU 3 × L 5 조합마다
   - 파드를 띄우고(Ready 대기) → Prometheus 지표에서 그 파드 프로세스의 VRAM 읽기 → 파드 삭제.
   - 한 번에 하나씩, 앞 파드를 지운 뒤 측정합니다(다른 파드의 VRAM이 섞이지 않게).
3. **속도 측정**: 같은 GPU에 올릴 파드 구성(동거 목록)마다
   - 모든 파드를 띄우고 Ready 대기 → 파드마다 동시 요청 4개로 60초 → 파드별 `tok_per_s`, `tpot_ms`(P95), `ttft_ms` 기록 → 정리. 구성마다 **5회 반복**.
   - 구성 목록은 코드가 만듭니다: 모델 3종에서 중복 허용으로 최대 4개를 고르되, VRAM 합(`vram_mib` + 오차 128 MiB씩)이 GPU 용량 − 256 MiB를 넘는 조합은 건너뜁니다.
4. **저장**: 모든 행을 약속 B 형식으로 `data/profiles/profile.json`에 씁니다. 중간에 끊겨도 이어서 할 수 있게, 측정이 끝난 구성은 따로 기록해 둡니다.
5. 소요 시간 약 10시간(3 GPU). **밤에 돌리도록** 프로그램을 먼저 완성하고, 낮에는 1~2개 조합으로만 시험합니다.

**10주차 완료 기준**: `profile.json`이 `Contracts/profile.schema.json` 검증을 통과하고, 3개 GPU × 3개 모델 단독 행이 모두 있음.

### 11~13주차: 정확도 확인과 보완
- 이도원이 표로 계산한 VRAM 합과 실제 `nvidia-smi` 값을 비교한 결과를 받아, 오차가 **128 MiB를 넘는 조합**을 찾아 다시 측정합니다.
- 조보연이 실험 중 "표에 없는 구성"이 몇 번 조회됐는지 알려 주면, 그 구성을 우선 채웁니다.
- 새 L이나 모델이 추가되면 해당 칸만 다시 측정해 표를 갱신합니다.

---

## 4. 폴더 구성 (권장)

```
Profiler/
  README.md            # 이 문서
  pod-template.yaml    # 서버 파드 틀 (약속 A 인자 고정)
  measure.py           # 부하·측정 (참고 구현에서 시작)
  sweep.py             # 모델×GPU×L / 동거 구성을 돌며 전체 측정
  config.yaml          # Prometheus 주소, 지표 이름, 모델 경로 매핑
  tests/               # 저장된 JSON이 스키마에 맞는지 검사
```

산출물(`profile.json`, 원본 측정 로그)은 `data/profiles/`에 둡니다. **큰 원본 로그는 git에 올리지 않습니다**(`.gitignore`).

---

## 5. 검증 체크리스트 (제출 전에 스스로)

- [ ] 모든 파드가 약속 A 인자와 동일한 인자로 실행됨 (`kubectl get pod -o yaml`로 확인)
- [ ] 모든 레이어가 GPU에 올라간 로그가 있음 (`-ngl all`, `--fit off`)
- [ ] 측정 시점에 같은 GPU에 **의도하지 않은 다른 파드가 없음**
- [ ] 같은 조건을 5회 반복했고, 값이 크게 흔들리지 않음 (흔들리면 원인 기록)
- [ ] 측정 중 요청 실패(`errors`)가 0, 아니면 이유를 기록
- [ ] `tpot_ms`는 `timings.predicted_per_token_ms`의 P95이고 `1/tok_per_s`가 아님
- [ ] 같은 조건에서 `nvidia-smi` 값과 Prometheus 값이 128 MiB 안으로 일치
- [ ] `profile.json`이 스키마 검증을 통과
- [ ] 이미지 다이제스트, llama.cpp 빌드 정보, 드라이버 버전을 같이 기록

---

## 6. 막혔을 때: 이 순서로 확인

| 증상 | 먼저 볼 것 |
|---|---|
| 파드가 `Pending` | `kubectl describe pod`의 Events. GPU 칸 부족(`Insufficient nvidia.com/gpu`)인지, 노드 선택이 틀렸는지 |
| `Running`인데 응답이 없음 | `kubectl logs`. 모델 로딩 중이면 `/health`가 아직 안 됨. 기다린 뒤 재시도 |
| `Error`로 종료 | 로그에서 `out of memory`, `failed to allocate`. **VRAM이 모자란 것**이면 정상 신호이므로 그 조합은 "들어가지 않음"으로 기록 |
| `OOMKilled` | GPU가 아니라 **호스트 메모리 한도 2Gi** 초과. `kubectl top pod` 확인 후 팀에 알림 |
| 속도가 기대보다 매우 낮음 | `-ngl all`/`--fit off`가 빠졌는지, 같은 GPU에 다른 파드가 있는지 |
| 같은 조건인데 값이 매번 크게 다름 | 워밍업이 부족한지(첫 요청 몇 개는 느림), 다른 사람 실험과 겹쳤는지 |
| 접속이 안 됨 / 토큰 만료 | 최준원에게 연락(토큰은 매주 재발급) |

질문할 때는 이 네 가지를 같이 적습니다: **① 하려던 것 ② 실행한 명령 ③ 나온 메시지(전체) ④ 이미 시도한 것.**

---

## 7. 지금 정해야 하는 것 (미정, 인프라/팀과 합의)

1. **모델 파일을 파드에 넣는 방법**: 팀원 네임스페이스는 `hostPath`가 막혀 있습니다. 선행구축 문서의 `mkpod`는 `hostPath`를 쓰므로 그대로는 못 씁니다. 후보는 (a) 인프라가 읽기 전용 PVC/볼륨을 제공, (b) 이미지에 모델을 포함, (c) 파드 시작 시 내려받기. → **최준원과 9주차 첫날 결정**
2. **GPU 지표 수집기의 지표 이름과 Prometheus 주소**: → 최준원이 설치 후 알려 줌
3. **`profile.json` 정확한 형식**: 위 2.1의 제안안으로 갈지 → 10주차 전 합의
4. **B2·B3용 추가 정보**가 필요한지 → 조보연/이도원 요청 시 반영

---

## 8. 레퍼런스 모음 (공식 문서 중심)

**쿠버네티스**
- [Pods](https://kubernetes.io/docs/concepts/workloads/pods/)
- [Resource Management for Pods and Containers](https://kubernetes.io/docs/concepts/configuration/manage-resources-containers/)
- [kubectl Quick Reference](https://kubernetes.io/docs/reference/kubectl/quick-reference/)
- [Namespaces](https://kubernetes.io/docs/concepts/overview/working-with-objects/namespaces/)
- [Organizing Cluster Access Using kubeconfig](https://kubernetes.io/docs/concepts/configuration/organize-cluster-access-kubeconfig/)
- [Advertise Extended Resources for a Node](https://kubernetes.io/docs/tasks/administer-cluster/extended-resource-node/) (B3 비교 구성이 쓰는 방식을 이해하기 위해)

**GPU / 서빙**
- [NVIDIA k8s-device-plugin (시분할)](https://github.com/NVIDIA/k8s-device-plugin)
- [llama.cpp 서버 README](https://github.com/ggml-org/llama.cpp/blob/master/tools/server/README.md)
- [llama.cpp 저장소](https://github.com/ggml-org/llama.cpp)
- [Qwen2.5-3B-Instruct-GGUF](https://huggingface.co/Qwen/Qwen2.5-3B-Instruct-GGUF)
- [nvidia-smi](https://docs.nvidia.com/deploy/nvidia%2Dsmi/index.html)

**지표**
- [Prometheus HTTP API](https://prometheus.io/docs/prometheus/latest/querying/api/)
- [PromQL 기초](https://prometheus.io/docs/prometheus/latest/querying/basics/)

**Python**
- [urllib.request](https://docs.python.org/3/library/urllib.request.html), [threading](https://docs.python.org/3/library/threading.html), [argparse](https://docs.python.org/3/library/argparse.html), [json](https://docs.python.org/3/library/json.html), [csv](https://docs.python.org/3/library/csv.html), [statistics](https://docs.python.org/3/library/statistics.html)

**이 저장소 안의 문서**
- 팀 브리핑(요약·업무 분담), 제안서(3.5절 사전 측정값, 6장 구성요소 중 프로파일러), 선행구축 및 재현 측정(6~7장), 클러스터 접근 안내(2부)

> 링크는 2026-11-03에 정리했습니다. 문서 구조는 바뀔 수 있으니 열리지 않으면 사이트 검색으로 같은 제목을 찾습니다.
