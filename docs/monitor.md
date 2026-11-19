# 졸업프로젝트 1 — 3노드 GPU k3s 클러스터 팀원 사용 매뉴얼

이 문서는 WireGuard VPN을 통해 격리된 **3노드 GPU k3s 클러스터(`10.77.50.0/24`)**에 접속하여 실험 파드를 배포하고, `11`/`12`/`13`번 각 노드의 GPU를 선택·제어하며, Grafana 대시보드에서 실시간 GPU 상태를 모니터링하는 방법을 안내합니다.

---

## 1. 클러스터 구조 한눈에 보기 (자주 묻는 질문)

> **Q. 왜 접속 주소는 `10.77.50.11` 하나뿐인가요? `10.77.50.12`, `10.77.50.13` 노드는 어떻게 쓰나요?**
>
> 쿠버네티스(k3s) 클러스터는 **마스터 노드(`10.77.50.11`, `gpu-3070`)가 3개 노드 전체를 통합 제어하는 단일 창구(Control Plane)** 역할을 합니다.
> 1. **파드 실행/제어 (`10.77.50.11:6443`)**: 여러분이 `kubectl`로 명령을 내리면 `10.77.50.11`의 API 서버가 받아서 `gpu-3070`(`.11`), `gpu-3050`(`.12`), `gpu-1050ti`(`.13`) 중 원하는 노드에 파드를 띄우고, 로그 조회·쉘 접속(`exec`)·포트포워딩(`port-forward`)도 자동으로 해당 노드까지 연결해 줍니다. 따라서 `12`, `13`번 노드에 SSH로 직접 접속할 필요가 없습니다.
> 2. **GPU 모니터링 (`http://10.77.50.11:3000`)**: `11`, `12`, `13`번 노드마다 GPU 메트릭 수집기(`nvml-gpu-exporter`)가 실행 중이며, 클러스터 내부의 Prometheus가 3개 노드의 데이터를 모두 수집해 `10.77.50.11:3000`의 Grafana 한 화면에 통합 표시합니다.

### 노드 및 GPU 사양표

| 노드 이름 (`hostname`) | 내부 IP | 역할 | 장착 GPU | VRAM | Time-Slicing 슬라이스 수 (`nvidia.com/gpu`) | GFD 제품 라벨 (`nvidia.com/gpu.product`) |
|---|---|---|---|---|---|---|
| **`gpu-3070`** | `10.77.50.11` | Control-Plane + GPU 워커 | NVIDIA GeForce RTX 3070 | `8192 MiB` (8GB) | `4` | `NVIDIA-GeForce-RTX-3070-SHARED` |
| **`gpu-3050`** | `10.77.50.12` | GPU 워커 | NVIDIA GeForce RTX 3050 | `6144 MiB` (6GB) | `4` | `NVIDIA-GeForce-RTX-3050-SHARED` |
| **`gpu-1050ti`** | `10.77.50.13` | GPU 워커 | NVIDIA GeForce GTX 1050 Ti | `4096 MiB` (4GB) | `4` | `NVIDIA-GeForce-GTX-1050-Ti-SHARED` |

### 팀원별 할당 정보

| 이름 | 역할 | VPN 고정 IP | 전달받는 kubeconfig 파일 | 기본 네임스페이스 | 공용 실험 네임스페이스 | Grafana ID |
|---|---|---|---|---|---|---|
| **강윤원** | 추론 서빙 (`serving`) | `10.62.45.44` | `kubeconfig-serving.yaml` | `team-serving` | `exp` | `gang-yoonwon` |
| **이도원** | 스케줄링 (`sched`) | `10.62.45.42` | `kubeconfig-sched.yaml` | `team-sched` | `exp` | `lee-dowon` |
| **조보연** | 벤치마크/평가 (`eval`) | `10.62.45.43` | `kubeconfig-eval.yaml` | `team-eval` | `exp` | `jo-boyeon` |
| **최준원** | 클러스터 관리자 (`admin`) | `10.62.45.41` | `kubeconfig-admin.yaml` | `default` (전체) | `exp` | `admin` |

---

## 2. 초기 세팅 (`WireGuard VPN` + `kubectl`)

### 2.1 WireGuard VPN 연결
1. 본인에게 할당된 WireGuard VPN 프로필(`10.62.45.42~44`)을 활성화합니다.
2. 터미널(PowerShell, WSL, macOS/Linux 쉘)에서 API 서버 포트가 열리는지 확인합니다:
   ```bash
   curl -k https://10.77.50.11:6443/livez
   # 정상 출력: ok
   ```

### 2.2 `kubeconfig` 등록
관리자에게 전달받은 본인의 `kubeconfig-<역할>.yaml` 파일을 기본 경로(`~/.kube/config`)에 복사합니다.

- **Linux / macOS / WSL**:
  ```bash
  mkdir -p ~/.kube
  cp kubeconfig-serving.yaml ~/.kube/config   # 본인 파일명으로 변경
  chmod 600 ~/.kube/config
  ```
- **Windows PowerShell**:
  ```powershell
  New-Item -ItemType Directory -Force -Path "$HOME\.kube" | Out-Null
  Copy-Item .\kubeconfig-serving.yaml "$HOME\.kube\config"   # 본인 파일명으로 변경
  ```

### 2.3 연결 및 노드 확인
```bash
# 1. 내 계정 확인
kubectl auth whoami

# 2. 3개 GPU 노드 상태 및 라벨 확인
kubectl get nodes -L nvidia.com/gpu.product,nvidia.com/gpu.memory,nvidia.com/gpu.replicas
```
정상 출력 예시:
```text
NAME        STATUS   ROLES           AGE   VERSION        GPU.PRODUCT                            GPU.MEMORY   GPU.REPLICAS
gpu-1050ti   Ready    <none>          1d    v1.36.5+k3s1   NVIDIA-GeForce-GTX-1050-Ti-SHARED      4096         4
gpu-3050    Ready    <none>          1d    v1.36.5+k3s1   NVIDIA-GeForce-RTX-3050-SHARED         6144         4
gpu-3070    Ready    control-plane   1d    v1.36.5+k3s1   NVIDIA-GeForce-RTX-3070-SHARED         8192         4
```

---

## 3. 원하는 GPU 노드(`11`, `12`, `13`)를 지정하여 파드 띄우기

여러분은 **본인 전용 네임스페이스(`team-serving`, `team-sched`, `team-eval`)**와 **공용 실험 네임스페이스(`exp`)** 두 곳에 자유롭게 파드/디플로이먼트/잡을 생성할 수 있습니다.
- `-n` 옵션을 생략하면 자동으로 본인 전용 네임스페이스(`team-*`)에 생성됩니다.
- 팀 공동 실험 시에는 `-n exp`를 붙입니다.

### 3.1 특정 노드(`gpu-3070`, `gpu-3050`, `gpu-1050ti`) 지정 방법
파드 `spec`에 `nodeSelector`를 추가하면 원하는 노드에 정확히 배치됩니다.

#### 방법 A: 노드 호스트네임(`kubernetes.io/hostname`)으로 직접 지정 (가장 간단)
- `10.77.50.11` (RTX 3070): `kubernetes.io/hostname: gpu-3070`
- `10.77.50.12` (RTX 3050): `kubernetes.io/hostname: gpu-3050`
- `10.77.50.13` (GTX 1050 Ti): `kubernetes.io/hostname: gpu-1050ti`

#### 방법 B: GPU 모델명 라벨(`nvidia.com/gpu.product`)로 지정
- RTX 3070: `nvidia.com/gpu.product: NVIDIA-GeForce-RTX-3070-SHARED`
- RTX 3050: `nvidia.com/gpu.product: NVIDIA-GeForce-RTX-3050-SHARED`
- GTX 1050 Ti: `nvidia.com/gpu.product: NVIDIA-GeForce-GTX-1050-Ti-SHARED`

### 3.2 실전 예제: `12`번 노드(`gpu-3050`)에 GPU 테스트 파드 띄우기

`gpu-test-3050.yaml` 파일을 작성합니다:
```yaml
apiVersion: v1
kind: Pod
metadata:
  name: gpu-test-3050
spec:
  restartPolicy: Never
  nodeSelector:
    kubernetes.io/hostname: gpu-3050   # gpu-3070, gpu-3050, gpu-1050ti 중 택1
  containers:
  - name: cuda
    image: ghcr.io/ggml-org/llama.cpp:server-cuda
    command: ["nvidia-smi"]
    resources:
      limits:
        nvidia.com/gpu: 1              # Time-Slicing 슬라이스 1개 요청 (노드당 최대 4개)
```

실행 및 결과 확인:
```bash
# 파드 생성 (본인 기본 네임스페이스)
kubectl apply -f gpu-test-3050.yaml

# 어느 노드에 배치되었는지 확인 (-o wide)
kubectl get pods -o wide

# 출력 로그(nvidia-smi 결과) 확인
kubectl logs gpu-test-3050

# 확인 후 삭제
kubectl delete pod gpu-test-3050
```

---

## 4. `12`, `13`번 노드에 떠 있는 파드에 접속하고 포트 연결하기

파드가 `gpu-3050`(`10.77.50.12`)이나 `gpu-1050ti`(`10.77.50.13`)에서 실행 중이더라도, **내 PC에서 `kubectl` 명령 하나로 직접 파드 내부에 들어가거나 포트를 내 PC로 당겨올 수 있습니다.**

### 4.1 파드 내부 터미널(bash) 접속 (`kubectl exec`)
```bash
kubectl exec -it <파드이름> -- bash
```

### 4.2 파드 실시간 로그 확인 (`kubectl logs`)
```bash
kubectl logs -f <파드이름>
```

### 4.3 파드 포트를 내 PC(`localhost`)로 연결 (`kubectl port-forward`)
예를 들어 `gpu-1050ti`(`13`번 노드)에 `llama.cpp` 서버 파드(`llama-1050ti`)를 `8080` 포트로 띄웠다면:
```bash
kubectl port-forward pod/llama-1050ti 8080:8080
```
이제 내 PC에서 브라우저나 `curl`, Python 스크립트로 `http://localhost:8080/v1/chat/completions`를 호출하면 `13`번 노드의 `llama.cpp` 서버와 직접 통신됩니다.

---

## 5. Grafana GPU 실시간 모니터링 (`http://10.77.50.11:3000`)

1. VPN이 켜진 상태에서 웹 브라우저로 **`http://10.77.50.11:3000`** 에 접속합니다.
2. 전달받은 본인의 Grafana ID(`gang-yoonwon`, `lee-dowon`, `jo-boyeon`)와 비밀번호로 로그인합니다.
3. 로그인 즉시 홈 화면에 **`FDDA k3s 3-Node GPU Cluster Overview (3070 / 3050 / 1050 Ti)`** 대시보드가 자동으로 표시됩니다.
   - **상단 게이지/상태 패널**: 3개 노드(`gpu-3070`, `gpu-3050`, `gpu-1050ti`)의 실시간 GPU 사용률(%) 및 VRAM 사용량/총량(MiB)
   - **중단 시계열 그래프**: 3개 노드의 시간대별 GPU 사용률 추이 및 VRAM 사용량 추이 (15초 주기 자동 갱신)
   - **하단 프로세스 패널**: 현재 GPU에서 돌아가고 있는 프로세스(PID 및 프로세스명)별 VRAM 점유량

### Prometheus 주요 메트릭 (Explore 탭에서 직접 쿼리할 때)
| 메트릭 이름 | 설명 | 라벨 예시 |
|---|---|---|
| `nvml_gpu_utilization_ratio` | GPU 코어 사용률 (`0.0` ~ `1.0`) | `node="gpu-3070"`, `product="NVIDIA GeForce RTX 3070"` |
| `nvml_memory_used_mib` | 사용 중인 GPU VRAM (`MiB`) | `node="gpu-3050"`, `product="NVIDIA GeForce RTX 3050"` |
| `nvml_memory_total_mib` | 전체 GPU VRAM 용량 (`8192` / `6144` / `4096` MiB) | `node="gpu-1050ti"`, `product="NVIDIA GeForce GTX 1050 Ti"` |
| `nvml_process_vram_used_mib` | 개별 프로세스별 VRAM 사용량 (`MiB`) | `node="gpu-3070"`, `pid="12345"`, `process="llama-server"` |

---

## 6. 보안 및 주의사항 (필독)

1. **권한 격리 (Pod Security Standard `baseline`)**:
   - 모든 작업 네임스페이스(`team-*`, `exp`)에는 `baseline` 보안 정책이 강제되어 있습니다.
   - `privileged: true`, `hostNetwork: true`, `hostPID: true`, `hostPath` 볼륨 마운트를 사용하는 파드는 생성이 거부(`Forbidden`)됩니다. 모델 파일이나 데이터 저장이 필요할 때는 쿠버네티스 `PersistentVolumeClaim`(`local-path` 스토리지 클래스 기본 제공) 또는 `emptyDir`을 사용하세요.
2. **네트워크 격리**:
   - 클러스터 내부 파드에서 외부 인터넷(HuggingFace, GitHub, PyPI, `ghcr.io` 등) 다운로드는 VPN 출구를 통해 정상 동작합니다.
   - 단, 학내 LAN 및 VPN 내 다른 팀원 PC(`10.62.45.0/24`)로의 접근은 방화벽과 NetworkPolicy에 의해 차단되어 있습니다.
3. **사전 캐싱된 컨테이너 이미지**:
   - 3개 노드 모두에 `ghcr.io/ggml-org/llama.cpp:server-cuda` (2.6GB) 이미지가 미리 풀링되어 있으므로 즉시 기동됩니다.
