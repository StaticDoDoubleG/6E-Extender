# dev/k3d: 노트북용 가짜 GPU 클러스터

- 대상: 이도원(스케줄러), 조보연(평가). 프로파일러는 실제 클러스터를 쓰므로 필요 없음.
- 목적: 실제 GPU 없이 노트북에서 extender와 하네스를 개발한다.

---

## 0. 사전 정의 요소.
### 이 폴더에서 만드는 것
Docker 안에 쿠버네티스 노드 3개(RTX 3070 8GB / RTX 3050 6GB / GTX 1050 Ti 4GB 흉내)를 만들고, 각 노드에 실제 클러스터와 같은 **GPU 라벨과 `nvidia.com/gpu` 자원**을 붙인다.

| 노드 | 라벨 `nvidia.com/gpu.product` | `gpu.memory` | `nvidia.com/gpu` | `fdda.io/vram-mib` (B3용) |
|---|---|---|---|---|
| agent-0 | `NVIDIA-GeForce-RTX-3070-SHARED` | 8192 | 4 | 7936 |
| agent-1 | `NVIDIA-GeForce-RTX-3050-SHARED` | 6144 | 4 | 5888 |
| agent-2 | `NVIDIA-GeForce-GTX-1050-Ti-SHARED` | 4096 | 4 | 3840 |
- 실제 GPU 연산, 실제 모델 서버는 없음. 파드는 `sleep`하는 더미 이미지다. 배치와 스케줄링 흐름만 검증할 것.
- 제품 라벨 문자열은 **추정값**이다. 실제 클러스터의 값을 확인한 뒤 `gpus.json`에서 고칠 것.

---

## 1. 준비 (한 번만)

| 필요한 것 | 설명 | 모르겠으면 읽어라! |
|---|---|---|
| Docker | 실행 중이어야 함 (Windows는 Docker Desktop) | |
| k3d | Docker 안에 k3s 클러스터를 만드는 도구 | [k3d 문서](https://k3d.io/stable/) |
| kubectl 1.36.x | 고정한 k3s 1.36.5에 맞춤 (`--subresource` 사용) | [kubectl 설치](https://kubernetes.io/docs/tasks/tools/) |
| Python 3 | 추가 패키지는 필요 없음 | |

## 2. 사용법

```bash
cd dev/k3d
python k3d.py up        # 클러스터 생성 + 가짜 GPU 등록 (처음 1~2분)
python k3d.py status    # 노드별 GPU 칸 수와 라벨 확인
kubectl --context k3d-gpu-sim apply -f test-pod.yaml
kubectl --context k3d-gpu-sim get pods -o wide
python k3d.py down      # 클러스터 삭제
```

- 노드가 초기화됐거나 라벨이 사라졌으면 `python k3d.py fake`로 자원·라벨만 다시 등록할 것.
- Windows에서는 `python` 대신 `py`를 쓸 수도 있다.
- 클러스터는 k3s `v1.36.5-k3s1`, API 주소 `https://127.0.0.1:6550`을 사용한다. 포트가 사용 중이면 생성 전에 `k3d-config.yaml`에서 변경한다. 기존 클러스터에는 생성 옵션 변경이 적용되지 않는다.
- 별도의 `KUBECONFIG` 파일 경로를 환경 변수로 지정하면 개인 kubeconfig와 분리할 수 있다. 스크립트는 현재 context를 전환하지 않는다.
- 메모리가 제한된 환경에서는 `python k3d.py up --servers-memory 2g --agents-memory 768m`처럼 노드별 상한을 지정할 수 있다. Docker 전체 상한과 호스트 여유 메모리는 별도로 확보한다.
- 구형 Docker의 cgroup v1 때문에 kubelet이 기동을 거부할 때만 `--allow-cgroup-v1`을 추가한다. Kubernetes 1.36의 기본 거부를 **검증용 노드에 한해서** 해제하며 호스트 설정은 바꾸지 않는다. 일반 환경에서는 기본값을 사용한다. [Kubernetes cgroup 안내](https://v1-36.docs.kubernetes.io/docs/concepts/architecture/cgroups/)를 참고한다.

## 3. 안전 규칙
- 모든 kubectl 명령에 `--context k3d-gpu-sim`을 붙일 것. 스크립트는 항상 붙이지만, 직접 칠 때 빠뜨리면 **실제 GPU 클러스터에 명령이 갈 수 있다.**
- 실제 클러스터 kubeconfig는 이 폴더에 두지 말 것.

## 4. 이 클러스터로 할 수 있는 개발
- **이도원**: extender가 노드 라벨(`gpu.product`, `gpu.memory`)을 읽는지, Filter가 작은 VRAM 노드를 거르는지, 파드 8개 동시 생성 시 초과 배정이 없는지 확인. 보조 스케줄러는 별도 네임스페이스에 띄워 시험할 것.
- **조보연**: 배포기·하네스가 파드를 만들고 지우는 흐름, 스케줄러 이름 전환 확인. 파드는 `test-pod.yaml`처럼 더미로 대체할 것.
- 더미 파드의 `args`는 약속 A 형식을 그대로 넣을 것(extender가 `-m`, `-c`를 읽음).

## 5. 막혔을 때

| 증상 | 먼저 볼 것 |
|---|---|
| `k3d`/`kubectl`을 찾을 수 없음 | 설치 여부와 PATH |
| `cannot connect to the Docker daemon` | Docker Desktop이 실행 중인지 |
| `unknown flag: --subresource` | kubectl 버전이 1.24 미만. 업데이트할 것 |
| 파드가 `Pending` (`Insufficient nvidia.com/gpu`) | `python k3d.py status`로 자원 확인, 없으면 `python k3d.py fake` |
| 라벨이 안 보임 | `python k3d.py fake` 다시 실행 |

## 6. 한계
- 제품 라벨 문자열(`gpus.json`의 `product`)은 실제 GFD 값으로 확인이 필요함.
- 2026-11-10 Windows Docker Desktop에서 새 클러스터 생성부터 자원 등록·실제 파드 배치·삭제까지 실행했다. GPU allocatable의 비동기 반영을 기다린 뒤 준비 완료를 보고한다.
- P1 8개 제출·재시작 복구와 P2 3개 후보 점수·배치 결과는 [검증 기록](../../Extender/docs/VALIDATION.md#k3d-3개-가짜-gpu-노드-검증-2026-11-10)을 확인한다. 실제 GPU·device plugin·CUDA 성능은 검증하지 않는다.

## 7. 레퍼런스
- [k3d 설정 파일](https://k3d.io/stable/usage/configfile), [k3d 문서](https://k3d.io/stable/)
- [Advertise Extended Resources for a Node](https://kubernetes.io/docs/tasks/administer-cluster/extended-resource-node/) (가짜 자원 등록의 원리)
