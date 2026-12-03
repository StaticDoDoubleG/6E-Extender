# 모델 볼륨(PVC) 및 GPU 모니터링 명세서 (Serving / Harness / Scheduler 공통)

본 문서는 `team-serving`, `team-eval`, `exp` 네임스페이스에서 추론 파드(`llama.cpp`)에 모델 파일(`.gguf`)을 마운트하는 방법과, 클러스터 내부 Prometheus에서 GPU/프로세스별 VRAM 지표를 조회하는 방법을 명세합니다.

---

## 1. 모델 파일을 파드에 넣는 방법 (볼륨 / PVC 명세)

클러스터의 모든 작업 네임스페이스(`team-*`, `exp`)에는 Pod Security Admission `baseline` 정책이 적용되어 있어 파드 스펙에 직접 `hostPath`를 선언하면 거부(`Forbidden`)됩니다. 대신 아래 **두 가지 PVC 방식 중 하나**를 사용하여 모델 볼륨을 마운트합니다.

### 방식 A: 사전 프로비저닝된 공용 PVC (`model-store`) 사용 — **권장 (`exp`, `team-serving`, `team-eval` 공통)**

인프라에서 `exp`, `team-serving`, `team-eval` 3개 네임스페이스에 **`model-store`** PVC(`Bound`, `30Gi`, `ReadWriteMany`)를 미리 생성해 두었습니다.
- **기반 호스트 경로**: 각 노드의 `/var/lib/fdda-models` (소유권 `65532:65532`, 권한 `0777`)
- **특징**:
  1. `exp`, `team-serving`, `team-eval` 어디서나 동일한 PVC 이름(`model-store`)으로 즉시 마운트 가능합니다.
  2. 특정 노드에 귀속(`nodeAffinity`)되지 않으므로, 스케줄러/Extender가 `gpu-3070`(`.11`), `gpu-3050`(`.12`), `gpu-1050ti`(`.13`) 중 어느 노드에 파드를 배치하든 마운트됩니다.

| 항목 | 확정값 |
|---|---|
| **대상 네임스페이스** | `exp`, `team-serving`, `team-eval` |
| **PVC 이름 (`claimName`)** | `model-store` |
| **용량 / 접근 모드** | `30Gi` / `ReadWriteMany` (`STATUS: Bound`) |
| **권장 마운트 경로 (`mountPath`)** | `/models` |
| **노드 내 실제 디렉터리** | `/var/lib/fdda-models` (`UID/GID 65532` 쓰기 가능) |

#### 파드 / Job 마운트 예시 (`exp` 또는 `team-serving`)
```yaml
apiVersion: v1
kind: Pod
metadata:
  name: llama-serving-example
  namespace: exp
spec:
  containers:
  - name: llama-server
    image: ghcr.io/ggml-org/llama.cpp:server-cuda
    args:
    - "-m"
    - "/models/qwen2.5-1.5b-instruct-q4_k_m.gguf"
    - "--host"
    - "0.0.0.0"
    - "--port"
    - "8080"
    resources:
      limits:
        nvidia.com/gpu: 1
    volumeMounts:
    - name: model-vol
      mountPath: /models
  volumes:
  - name: model-vol
    persistentVolumeClaim:
      claimName: model-store
```

> **참고**: `model-store`는 각 노드의 로컬 디스크(`/var/lib/fdda-models`)를 가리킵니다. 노드마다 같은 파일이 따로 있어야 하므로 아래 1.1의 공급·확인 절차를 따릅니다.

#### 1.1 모델 파일 공급과 해시 확인
- **담당: 인프라(최준원).** 세 노드의 `model-store`에 아래 파일을 채우고 sha256을 확인한다. 팀원은 읽기만 하며, 파일을 추가·교체하지 않는다.
- **확정 파일** (마운트 경로 `/models` 기준, 소유 `65532:65532`):

| 파일 | 크기(B) | sha256 |
|---|---|---|
| `qwen2.5-0.5b-instruct-q4_k_m.gguf` | 491400032 | `74a4da8c9fdbcd15bd1f6d01d621410d31c6fc00986f5eb687824e7b93d7a9db` |
| `qwen2.5-1.5b-instruct-q4_k_m.gguf` | 1117320736 | `6a1a2eb6d15622bf3c96857206351ba97e1af16c30d7a74ee38970e434e9407e` |
| `qwen2.5-3b-instruct-q4_k_m.gguf` | 2104932768 | `626b4a6678b86442240e33df819e00132d3ba7dddfe1cdc4fbb18e0a9615c62d` |

- **확인 기록**: 2026-11-17 세 노드에 복사 후 sha256 일치. 2026-11-19 1050 Ti 교체 후 `gpu-3070`·`gpu-1050ti`에서 재확인, 일치. 2026-11-21 `gpu-3050` 재확인, 일치(크기·소유 `65532:65532` 동일).
- **확인 방법**: 노드마다 `nodeSelector`로 고정한 busybox 파드에 `model-store`를 `readOnly: true`로 마운트한 뒤 `sha256sum /models/*.gguf`를 실행하고, 위 표와 비교한다. 확인이 끝나면 파드를 지운다.
- 모델을 추가하거나 바꾸면 이 표를 먼저 고치고, 세 노드 모두 다시 확인한다.

#### 1.2 프로파일 표와의 연결
- 프로파일 표 `data/profiles/profile.json`은 위 1.1의 파일 3개(같은 sha256)로 실측했다. 측정 파드는 모두 `model-store`를 `/models`에 읽기 전용으로 마운트했다.
- 모델 이름(약속 B) → 파일: `qwen2.5-0.5b` → `qwen2.5-0.5b-instruct-q4_k_m.gguf`, `qwen2.5-1.5b` → `qwen2.5-1.5b-instruct-q4_k_m.gguf`, `qwen2.5-3b` → `qwen2.5-3b-instruct-q4_k_m.gguf`
- 같은 표의 고정 조건: 이미지 `ghcr.io/ggml-org/llama.cpp@sha256:d5ffba7d096ab0236c65dc147d797b4b7658a7e5425634593373635d661bccda`(빌드 b12063), 드라이버 580.178.04, 약속 A 인자 + `--cache-ram 0`
- 같은 표의 부하 조건(속도 행, 2026-12-03 재측정): 컨텍스트 4096, 파드마다 동시 요청 4개로 60초(폐루프), 요청은 실험 하네스와 같은 형태(입력 128~512개 토큰 ID 균등분포, 각 ID 1000~9999, `n_predict` 256, `ignore_eos`, `cache_prompt` false, 요청마다 시드로 새로 뽑음), 워밍업 요청 2개, 구성마다 5회 반복(파드는 반복 사이 유지). `cap_rps`는 이 조건의 초당 성공 요청 수. 이전 조건(고정 프롬프트, `n_predict` 128)의 표는 `data/profiles/profile-v1.json`.
- 측정일: 3070·3050은 2026-11-18, 1050 Ti(`gpu-1050ti`)는 2026-11-19. 파일 해시는 측정 전(11-17)과 측정 사이(11-19)에 확인했고 변하지 않았다. 속도 행은 2026-12-03에 세 GPU 모두 다시 쟀다(VRAM 행은 그대로).
- **파일·이미지·인자·부하 조건 중 하나라도 바꾸면 표를 다시 실측해야 한다.**

---

### 방식 B: 동적 프로비저닝 (`storageClassName: local-path`) 사용 (노드별 개별 PVC 생성 시)

강윤원 님의 프로파일러(`profiler-models-3070` 등)처럼 팀원이 직접 노드별 PVC를 동적으로 생성해 사용하는 방식도 그대로 지원됩니다.
- **StorageClass 이름**: `local-path` (기본 StorageClass)
- **접근 모드**: `ReadWriteOnce`
- **동작 방식**: `WaitForFirstConsumer`로 동작하므로, 해당 PVC를 마운트하는 첫 번째 파드의 `nodeSelector`에 지정된 노드의 `/var/lib/rancher/k3s/storage/` 하위에 볼륨이 생성되고 해당 노드에 고정됩니다.

---

## 2. GPU 지표 이름 및 Prometheus 주소 명세

### 2.1 엔드포인트 주소
| 구분 | 주소 | 비고 |
|---|---|---|
| **Prometheus (클러스터 내부 DNS)** | `http://prometheus.infra.svc.cluster.local:9090` | 파드(Harness, Extender 등) 내부에서 HTTP API (`/api/v1/query`, `/api/v1/query_range`) 호출 시 사용 |
| **Grafana (VPN 외부 접속)** | `http://10.77.50.11:3000` | 웹 브라우저 접속용 (`FDDA k3s 3-Node GPU Cluster Overview` 대시보드 기본 설정됨) |
| **노드별 Exporter 직접 조회** | `http://10.77.50.11:9400/metrics`<br>`http://10.77.50.12:9400/metrics`<br>`http://10.77.50.13:9400/metrics` | 5초 주기로 Prometheus가 스크레이프함(job `nvml-gpu-exporter`) |

### 2.2 노출되는 GPU 메트릭(지표) 이름 4종
| 메트릭 이름 | 타입 | 단위 / 범위 | 라벨(Labels) | 설명 |
|---|---|---|---|---|
| `nvml_gpu_utilization_ratio` | Gauge | `0.0` ~ `1.0` | `node`, `gpu`, `product` | GPU 코어 사용률 비율 (백분율 환산 시 `* 100`) |
| `nvml_memory_used_mib` | Gauge | `MiB` | `node`, `gpu`, `product` | 노드 GPU의 현재 전체 사용 중인 VRAM 용량 |
| `nvml_memory_total_mib` | Gauge | `MiB` | `node`, `gpu`, `product` | 노드 GPU의 총 물리 VRAM 용량 (`8192.0` / `6144.0` / `4096.0`) |
| `nvml_process_vram_used_mib` | Gauge | `MiB` | `node`, `pid`, `process` | GPU 위에서 실행 중인 개별 컴퓨트 프로세스별 VRAM 점유량 |

### 2.3 노드별 라벨 값 대조표
| 노드 (`node` 라벨 / `kubernetes.io/hostname`) | IP | `product` 라벨 (Prometheus) | `nvidia.com/gpu.product` (Node Label) | `nvidia.com/gpu.memory` |
|---|---|---|---|---|
| `gpu-3070` | `10.77.50.11` | `NVIDIA GeForce RTX 3070` | `NVIDIA-GeForce-RTX-3070-SHARED` | `8192` |
| `gpu-3050` | `10.77.50.12` | `NVIDIA GeForce RTX 3050` | `NVIDIA-GeForce-RTX-3050-SHARED` | `6144` |
| `gpu-1050ti` | `10.77.50.13` | `NVIDIA GeForce GTX 1050 Ti` | `NVIDIA-GeForce-GTX-1050-Ti-SHARED` | `4096` |
