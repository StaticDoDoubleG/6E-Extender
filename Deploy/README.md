# Deploy: 인프라 지시서

- 담당: **최준원** (팀장)
- 질문·접속 문제는 팀원 전원이 팀장에게 연락. 약속(Contracts) 변경은 관련 담당자 합의
- 작업 위치: PVE 호스트·VM·클러스터 전체. 이 폴더에는 **매니페스트와 스크립트만** 둘 것.
- 기준 문서: 「클러스터 접근 구성 및 팀원 안내」 1부(체크리스트), 「3070·3050 선행 구축 및 재현 측정」

---

## 0. 이걸 꼭 보시오.

### 최준원이 만드는 것
GPU 3장(RTX 3070 8GB, RTX 3050 6GB, GTX 1050 Ti 4GB)을 하나의 k3s 클러스터로 묶고, 시분할을 켜고, 팀원이 안전하게 쓰게 하는 환경. 팀 전체가 이 위에서 일하므로 **가장 먼저 끝나야 하는 일**이다.

### 최준원이 만들지 않는 것
- 서버 설정·프로파일 표(강윤원), extender(이도원), 실험 자동화(조보연)
- 각자의 배포 요구사항은 받아서 도와줄 것.

### 일정과 완료 기준

| 주차 | 할 일 | 끝났다고 말할 수 있는 상태 |
|---|---|---|
| 9 | PVE 패스스루, VM 3대, 드라이버 R580, WireGuard, k3s, 시분할, GFD, 네임스페이스·권한, 팀원 접속 | 팀원이 받은 설정으로 접속해 자기 공간에 GPU 파드를 띄울 수 있음 |
| 10 | 모니터링(Prometheus·Grafana), GPU 지표 수집기 | 프로세스별 VRAM이 Prometheus에서 읽힘 |
| 11 | B2 전환 스크립트, B3 자원 광고 | 평가 하네스가 호출해 전환 가능 |
| 12~13 | 실험 기간 운영(노드를 실험 전용으로 유지), 장애 대응 | 야간 자동 실험이 끊기지 않음 |

> **막히면 혼자 2시간 이상 붙잡지 말 것.** 상태를 적어서 팀 채널에 공유할 것.

---

## 1. 받는 것과 주는 것

| 주는 것 | 받는 사람 | 시점 |
|---|---|---|
| WireGuard 설정, kubeconfig, Grafana 계정 | 팀원 각자 (**개인 메시지로만**) | 9주차 초 |
| 모델 파일을 파드에 넣는 방법(볼륨 등) | 강윤원 | 9주차 첫날 |
| GPU 지표 수집기와 지표 이름, Prometheus 주소 | 강윤원 | 9주차 |
| 보조 스케줄러용 ServiceAccount, 네임스페이스 | 이도원 | 9주차 |
| B2 노드 설정 전환 스크립트, B3 `vram-mib` 광고 | 조보연 | 11주차 전 |

| 받는 것 | 주는 사람 |
|---|---|
| 각 역할의 배포 요구사항 | 강윤원, 이도원, 조보연 |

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
  scripts/         # kubeconfig 발급, B2 전환, B3 vram-mib 패치
```

**비밀 정보(kubeconfig, WireGuard 키, Grafana 비밀번호, 토큰)는 이 폴더에 두지 말 것.**

---

## 3. 모르겠으면 읽어라! (공식 문서)
- Proxmox GPU 패스스루: [PCI Passthrough](https://pve.proxmox.com/wiki/PCI_Passthrough)
- NVIDIA 컨테이너 툴킷: [Installation Guide](https://docs.nvidia.com/datacenter/cloud-native/container-toolkit/latest/install-guide.html)
- k3s: [Requirements](https://docs.k3s.io/installation/requirements), [문서 홈](https://docs.k3s.io/)
- 시분할·GFD: [NVIDIA k8s-device-plugin](https://github.com/NVIDIA/k8s-device-plugin), [GPU Feature Discovery](https://github.com/NVIDIA/k8s-device-plugin/tree/main/docs/gpu-feature-discovery)
- 접근 제어: [RBAC](https://kubernetes.io/docs/reference/access-authn-authz/rbac/), [Pod Security Admission](https://kubernetes.io/docs/concepts/security/pod-security-admission/), [Network Policies](https://kubernetes.io/docs/concepts/services-networking/network-policies/)
- VPN: [WireGuard Quick Start](https://www.wireguard.com/quickstart/)
- 확장 자원 광고(B3): [Advertise Extended Resources for a Node](https://kubernetes.io/docs/tasks/administer-cluster/extended-resource-node/)
- 모니터링: [Prometheus](https://prometheus.io/docs/), [Grafana](https://grafana.com/docs/grafana/latest/), [DCGM Exporter](https://github.com/NVIDIA/dcgm-exporter), [Helm](https://helm.sh/docs/intro/using_helm/)

---

## 4. 반드시 지킬 것
- 클러스터는 외부에 공개하지 않는다. 팀원은 WireGuard로 들어와 **API(6443)와 Grafana(3000)만** 쓴다. 차단은 서버 방화벽에서 할 것.
- 팀원 네임스페이스는 Pod Security `baseline`이라 `hostPath`·privileged가 막힌다. 이 때문에 모델 파일 전달 방법을 팀장이 제공해야 한다.
- 토큰은 7일마다 재발급할 것.
- 실험 기간에는 세 GPU 노드를 실험 외 용도로 쓰지 말 것.

---

## 5. 완료 판정
「클러스터 접근 안내」 1.12의 확인 체크리스트 7개를 모두 통과할 것.
