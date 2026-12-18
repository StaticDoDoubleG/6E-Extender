# Deploy: 인프라 지시서

- 담당: **최준원** (팀장)
- 질문·접속 문제는 팀원 전원이 팀장에게 연락. 약속(Contracts) 변경은 관련 담당자 합의
- 작업 위치: PVE 호스트·VM·클러스터 전체. 이 폴더에는 **매니페스트와 스크립트만** 둘 것.
- 기준 문서: 「클러스터 접근 구성 및 팀원 안내」 1부(체크리스트), 「3070·3050 선행 구축 및 재현 측정」

---

## 0. 사전 정의 요소
### 만드는 것
GPU 3장(RTX 3070 8GB, RTX 3050 6GB, GTX 1050 Ti 4GB)을 하나의 k3s 클러스터로 묶고, 시분할을 켜고, 팀원이 안전하게 쓰게 하는 환경. 팀 전체가 이 위에서 일하므로 **가장 먼저 끝나야 하는 일**이다.

### 일정과 완료 기준

| 주차 | 할 일 | 끝났다고 말할 수 있는 상태 |
|---|---|---|
| 9 | PVE 패스스루, VM 3대, 드라이버 R580, WireGuard, k3s, 시분할, GFD, 네임스페이스·권한, 팀원 접속 | 팀원이 받은 설정으로 접속해 자기 공간에 GPU 파드를 띄울 수 있음 |
| 10 | 모니터링(Prometheus·Grafana), GPU 지표 수집기 | 프로세스별 VRAM이 Prometheus에서 읽힘 |
| 11 | B2 전환 스크립트, B3 자원 광고 | 평가 하네스가 호출해 전환 가능 |
| 12~13 | 실험 기간 운영(노드를 실험 전용으로 유지), 장애 대응 | 야간 자동 실험이 끊기지 않음 |

---

## 1. 받는 것과 주는 것

| 주는 것 | 받는 사람 | 시점 |
|---|---|---|
| WireGuard 설정, kubeconfig, Grafana 계정 | 팀원 각자 (**개인 메시지로만**) | 9주차 초 |
| 모델 파일을 파드에 넣는 방법(볼륨 등) | 최준원(서빙·프로파일러) | 9주차 첫날 |
| GPU 지표 수집기와 지표 이름, Prometheus 주소 | 최준원(서빙·프로파일러) | 9주차 |
| 보조 스케줄러용 ServiceAccount, 네임스페이스 | 이도원 | 9주차 |
| B2 노드 설정 전환 스크립트, B3 `fdda.io/vram-mib` 광고 | 조보연 | 11주차 전 |

| 받는 것 | 주는 사람 |
|---|---|
| 각 역할의 배포 요구사항 | 이도원, 조보연 |

---

## 2. 폴더 구성 (권장)

```
Deploy/
  README.md
  namespaces/      # 네임스페이스, Pod Security 라벨
  rbac/            # ServiceAccount, RoleBinding, 보조 스케줄러 권한
  network/         # NetworkPolicy, nftables 예시
  device-plugin/   # 시분할 설정(replicas 4 / B2용 3070 4·3050 3·1050Ti 2)
  monitoring/      # Prometheus, Grafana, GPU 지표 수집기
  storage/         # 모델 볼륨(model-store), extender 장부 PV, 모델 볼륨 명세
  scripts/         # kubeconfig 발급, B2 전환, B3 fdda.io/vram-mib 패치
```

**비밀 정보(kubeconfig, WireGuard 키, Grafana 비밀번호, 토큰)는 이 폴더에 두지 말 것.**

---

## 3. 참조 요소
- Proxmox GPU 패스스루: [PCI Passthrough](https://pve.proxmox.com/wiki/PCI_Passthrough)
- NVIDIA 컨테이너 툴킷: [Installation Guide](https://docs.nvidia.com/datacenter/cloud-native/container-toolkit/latest/install-guide.html)
- k3s: [Requirements](https://docs.k3s.io/installation/requirements), [문서 홈](https://docs.k3s.io/)
- 시분할·GFD: [NVIDIA k8s-device-plugin](https://github.com/NVIDIA/k8s-device-plugin), [GPU Feature Discovery](https://github.com/NVIDIA/k8s-device-plugin/tree/main/docs/gpu-feature-discovery)
- 접근 제어: [RBAC](https://kubernetes.io/docs/reference/access-authn-authz/rbac/), [Pod Security Admission](https://kubernetes.io/docs/concepts/security/pod-security-admission/), [Network Policies](https://kubernetes.io/docs/concepts/services-networking/network-policies/)
- VPN: [WireGuard Quick Start](https://www.wireguard.com/quickstart/)
- 확장 자원 광고(B3): [Advertise Extended Resources for a Node](https://kubernetes.io/docs/tasks/administer-cluster/extended-resource-node/)
- 모니터링: [Prometheus](https://prometheus.io/docs/), [Grafana](https://grafana.com/docs/grafana/latest/), [DCGM Exporter](https://github.com/NVIDIA/dcgm-exporter), [Helm](https://helm.sh/docs/intro/using_helm/)

---


## 4. 구성 현황 (클러스터 적용본)


| 경로 | 파일 | 설명 |
|---|---|---|
| `namespaces/` | `namespaces.yaml` | `team-serving`, `team-sched`, `team-eval`, `exp` (PSA `enforce=baseline`, `warn=restricted`) 및 `infra` 네임스페이스 |
| `rbac/` | `team-rbac.yaml` | 팀원별 ServiceAccount(`member-serving`, `member-sched`, `member-eval`), 본인 `team-*` 및 `exp` `edit` RoleBinding, `node-reader` ClusterRoleBinding |
| `rbac/` | `scheduler-rbac.yaml` | 보조 스케줄러 전용 ServiceAccount(`team-sched/exp-scheduler`) 및 `system:kube-scheduler`, `system:volume-scheduler`, `extension-apiserver-authentication-reader` 바인딩 |
| `network/` | `block-lan-netpol.yaml` | 4개 작업 네임스페이스(`team-*`, `exp`)에서 학내 LAN(`<LAN_CIDR>`) 및 VPN 피어 대역(`10.62.45.0/24`) Egress 차단 NetworkPolicy |
| `network/` | `nftables-gateway.conf` | 게이트웨이 VM (`fdda-gw`, VM 220)의 `/etc/nftables.conf` 킬스위치 및 VPN 인바운드 포트 제한 설정 |
| `device-plugin/` | `values-b1-uniform.yaml` | **B1 (기본)**: 전 노드 균등 Time-Slicing (`replicas: 4`, `renameByDefault: false`, GFD 활성화) |
| `device-plugin/` | `values-b2-proportional.yaml` | **B2 (VRAM 비례)**: 노드별 차등 Time-Slicing (`gpu-3070=4`, `gpu-3050=3`, `node3(1050 Ti)=2`) |
| `monitoring/` | `monitoring-stack.yaml` | `infra` 네임스페이스 내 `nvml-gpu-exporter` DaemonSet(`:9400`), `prometheus` (`:9090`), `grafana` (`LoadBalancer` `10.77.50.11:3000`) |
| `storage/` | `model-store-pv.yaml` | `exp`·`team-serving`·`team-eval`의 `model-store` PVC와 PV(각 노드 `/var/lib/fdda-models`, 30Gi RWX). 사용법은 `MODEL_STORAGE_SPEC.md` |
| `storage/` | `ledger-pv.yaml` | extender 장부용 PV(`team-sched/gpu-extender-ledger`) |
| `scripts/` | `generate-kubeconfigs.sh` | 팀원 3인용 1년(`8760h`) 만료 `kubeconfig-*.yaml` 발급 스크립트 |
| `scripts/` | `switch-timeslicing-mode.sh` | B1(`4/4/4`) ↔ B2(`4/3/2`) Time-Slicing 설정 즉시 전환 스크립트 |
| `scripts/` | `patch-b3-vram.sh` | **B3**: 노드 Status에 `fdda.io/vram-mib` (`7936`, `5888`, `3840`: gpu.memory − 256) 확장 자원 패치/제거 스크립트 |

### 클러스터 주요 엔드포인트 및 메트릭 요약

- **k3s API Server**: `https://10.77.50.11:6443`
- **Grafana**: `http://10.77.50.11:3000` (기본 홈 대시보드: `FDDA k3s 3-Node GPU Cluster Overview`)
- **Prometheus (클러스터 내부 DNS)**: `http://prometheus.infra.svc.cluster.local:9090`
- **노드별 NVML Exporter**: `http://10.77.50.11:9400/metrics`, `http://10.77.50.12:9400/metrics`, `http://10.77.50.13:9400/metrics`
  - 노출 메트릭:
    - `nvml_gpu_utilization_ratio{node, gpu, product}`
    - `nvml_memory_used_mib{node, gpu, product}`
    - `nvml_memory_total_mib{node, gpu, product}`
    - `nvml_process_vram_used_mib{node, pid, process}`

- 노드 3: GTX 1050 Ti(4 GiB). 노드·호스트 이름은 `gpu-1050ti`. 스크립트는 `NODE3` 환경변수로 이름을 바꿀 수 있다.
