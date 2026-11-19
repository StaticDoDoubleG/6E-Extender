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

> **참고**: `model-store`는 각 노드의 로컬 디스크(`/var/lib/fdda-models`)를 가리키므로, 3개 노드에서 모두 동일한 모델을 쓰려면 초기화 Job/DaemonSet에서 `nodeSelector`(`gpu-3070`, `gpu-3050`, `gpu-1050ti`)로 각 노드의 `/models`에 모델 파일을 다운로드해 두면 됩니다.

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
| **노드별 Exporter 직접 조회** | `http://10.77.50.11:9400/metrics`<br>`http://10.77.50.12:9400/metrics`<br>`http://10.77.50.13:9400/metrics` | 15초 주기로 Prometheus가 스크레이프함 |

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
