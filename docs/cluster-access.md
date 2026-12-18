# 클러스터 접근 구성 및 팀원 접근 안내

- 인프라 담당: 최준원
- 서빙·프로파일러: 최준원 (`team-serving`) / 스케줄러: 이도원 (`team-sched`) / 평가: 조보연 (`team-eval`)
- 원칙: 클러스터는 외부에 공개하지 않는다. 팀원은 WireGuard로 들어와 쿠버네티스 API와 Grafana만 쓴다. PVE, 호스트, VM, SSH에는 접근하지 않는다.

---

# 1부. 인프라 담당 설정 체크리스트

## 1.1 팀원에게 주는 것

| 항목 | 내용 |
|---|---|
| WireGuard 설정 파일 | 팀원별 피어 키, 고정 VPN IP 1개 |
| kubeconfig | 팀원별 ServiceAccount 토큰(7일 만료), 자기 네임스페이스 권한 |
| Grafana 계정 | Viewer 권한 |

## 1.2 설정에 쓰는 값

| 이름 | 뜻 | 예 |
|---|---|---|
| `WG_TEAM_NET` | 팀원 피어에게 주는 VPN IP 대역 | WireGuard 대역 중 팀원 전용 소구간 |
| `K3S_API_WG_IP` | 컨트롤 플레인 노드의 WireGuard IP | |
| `GRAFANA_WG_IP` | Grafana가 열린 주소 | |
| `LAN_CIDRS` | 파드에서 막을 내부망(집 LAN, PVE 관리망, WireGuard 대역) | |

k3s 기본 대역(파드 10.42.0.0/16, 서비스 10.43.0.0/16)이 `LAN_CIDRS`와 겹치지 않는지 먼저 확인한다.

## 1.3 네트워크

1. **팀원 피어 발급**: 팀원마다 키 쌍을 만들고, 서버 쪽 피어 설정의 `AllowedIPs`를 그 팀원의 VPN IP 하나(/32)로 둔다.
2. **서버 방화벽 제한**: 팀원 대역에서 나가는 트래픽은 API 서버와 Grafana만 허용하고 나머지는 버린다. 팀원 기기 쪽 `AllowedIPs`는 신뢰하지 않고, 반드시 서버에서 막는다.

```
# nftables 예시 (WireGuard 서버, 포워딩 체인)
table inet wg_team {
  chain forward {
    type filter hook forward priority 0; policy accept;
    ip saddr $WG_TEAM_NET ip daddr $K3S_API_WG_IP tcp dport 6443 accept
    ip saddr $WG_TEAM_NET ip daddr $GRAFANA_WG_IP tcp dport 3000 accept
    ip saddr $WG_TEAM_NET drop
  }
}
```

3. **API 서버 인증서**: k3s 서버가 WireGuard IP로 접속받도록 `--tls-san $K3S_API_WG_IP`를 넣는다.
4. **VM 분리**: k3s VM은 PVE에서 다른 VM과 분리된 브리지 또는 VLAN에 둔다.
5. **노드 간 통신**: GPU 노드(RTX 3070, RTX 3050 6GB, GTX 1050 Ti)는 같은 LAN일 필요가 없다. 각 노드 k3s에 `--node-ip <WireGuard IP>`, `--flannel-iface wg0`을 지정하고, 노드끼리 TCP 6443(API), UDP 8472(flannel VXLAN), TCP 10250(kubelet)으로 서로 닿게 한다. 허브형 WireGuard라면 서버가 노드 피어 사이를 중계하도록 하고, 노드 피어 대역과 팀원 피어 대역을 나눠 위 팀원 제한 규칙이 노드 통신을 막지 않게 한다. WireGuard 위에 VXLAN이 겹치므로 flannel MTU가 WireGuard MTU(기본 1420)에서 VXLAN 오버헤드 50바이트를 뺀 값 이하인지 확인한다.
6. **실험 기간 전용**: 비교 실험 기간에는 세 GPU 노드를 실험 외 용도로 쓰지 않는다.

> 격리 가상망(SDN VXLAN)과 VPN 전용 통신으로 구축한 경우 위 1.3은 「네트워크 구축 지시서」(`network-build.md`) 6장으로 대체된다.

## 1.4 네임스페이스

| 네임스페이스 | 용도 | 쓰는 사람 |
|---|---|---|
| `infra` | GPU 지표 수집기, Prometheus, Grafana, 디바이스 플러그인 관련 | 인프라만 |
| `team-serving` | llama.cpp 서빙·프로파일러 개발 | 서빙·프로파일러 |
| `team-sched` | extender와 보조 스케줄러 | 스케줄러 |
| `team-eval` | 부하 생성기, 실험 하네스 | 평가 |
| `exp` | 비교 실험용 서빙 파드 (하네스가 생성) | 평가가 생성, 전원 조회 |

팀원 네임스페이스에는 Pod Security Admission `baseline`을 강제한다. privileged 컨테이너, hostPath, hostNetwork, hostPID가 막혀서 파드를 통해 VM으로 나갈 수 없다. GPU는 디바이스 플러그인으로 할당되므로 이 정책에서도 쓸 수 있다.

```bash
for ns in team-serving team-sched team-eval exp; do
  kubectl create namespace $ns
  kubectl label namespace $ns \
    pod-security.kubernetes.io/enforce=baseline \
    pod-security.kubernetes.io/warn=restricted
done
kubectl create namespace infra
```

## 1.5 팀원 권한 (RBAC)

각 팀원에게 ServiceAccount 하나를 만들고, 자기 네임스페이스와 `exp`에 내장 ClusterRole `edit`을 RoleBinding으로 묶는다. GPU 라벨을 보려면 노드 조회 권한도 필요하다.

```yaml
apiVersion: v1
kind: ServiceAccount
metadata: { name: member-serving, namespace: team-serving }
---
apiVersion: rbac.authorization.k8s.io/v1
kind: RoleBinding
metadata: { name: member-serving-edit, namespace: team-serving }
roleRef: { apiGroup: rbac.authorization.k8s.io, kind: ClusterRole, name: edit }
subjects: [{ kind: ServiceAccount, name: member-serving, namespace: team-serving }]
---
apiVersion: rbac.authorization.k8s.io/v1
kind: RoleBinding
metadata: { name: member-serving-exp, namespace: exp }
roleRef: { apiGroup: rbac.authorization.k8s.io, kind: ClusterRole, name: edit }
subjects: [{ kind: ServiceAccount, name: member-serving, namespace: team-serving }]
---
apiVersion: rbac.authorization.k8s.io/v1
kind: ClusterRole
metadata: { name: node-reader }
rules:
- apiGroups: [""]
  resources: ["nodes"]
  verbs: ["get", "list", "watch"]
---
apiVersion: rbac.authorization.k8s.io/v1
kind: ClusterRoleBinding
metadata: { name: member-serving-node-reader }
roleRef: { apiGroup: rbac.authorization.k8s.io, kind: ClusterRole, name: node-reader }
subjects: [{ kind: ServiceAccount, name: member-serving, namespace: team-serving }]
```

`member-sched`(team-sched), `member-eval`(team-eval)도 같은 방식으로 만든다. `infra`를 비롯한 다른 네임스페이스의 권한과 노드 수정 권한은 주지 않는다.

## 1.6 보조 스케줄러 권한

k3s 기본 스케줄러는 건드리지 않는다. 스케줄러 담당은 `team-sched`에 보조 kube-scheduler 3개(A: B1·B2·B3, B: P1, C: P2)와 extender를 Deployment로 띄우고, 실험 파드는 `schedulerName`으로 구성을 고른다. 구조는 「스케줄러 extender 설계서」(`extender-design.md`) 1절.

비교 구성을 위해 인프라가 맡는 노드 설정:
- B2: GPU별 시분할 replicas(3070 4, 3050 3, 1050 Ti 2)를 노드별 디바이스 플러그인 설정으로 전환하고 플러그인을 다시 띄운다. 평가 하네스가 B2 실험 전후에 호출할 수 있게 전환 스크립트를 제공한다.
- B3: 각 노드 상태에 `fdda.io/vram-mib` 확장 자원(`gpu.memory` − 256 MiB)을 B3 실행 때만 광고한다. `exp`가 빈 상태에서 `Deploy/scripts/patch-b3-vram.sh apply`로 켜고, B3가 끝나면 `remove`로 끈다(하네스가 B3 전후에 호출). 상태 패치는 kubelet 재시작·노드 재등록 시 사라질 수 있어 상시 광고하지 않는다.

보조 스케줄러와 extender가 쓰는 ServiceAccount에만 스케줄러 권한을 준다(팀원 개인 토큰에는 주지 않음). 리더 선출은 끈다(`leaderElection.leaderElect: false`).

```yaml
apiVersion: v1
kind: ServiceAccount
metadata: { name: exp-scheduler, namespace: team-sched }
---
apiVersion: rbac.authorization.k8s.io/v1
kind: ClusterRoleBinding
metadata: { name: exp-scheduler-as-kube-scheduler }
roleRef: { apiGroup: rbac.authorization.k8s.io, kind: ClusterRole, name: system:kube-scheduler }
subjects: [{ kind: ServiceAccount, name: exp-scheduler, namespace: team-sched }]
---
apiVersion: rbac.authorization.k8s.io/v1
kind: ClusterRoleBinding
metadata: { name: exp-scheduler-as-volume-scheduler }
roleRef: { apiGroup: rbac.authorization.k8s.io, kind: ClusterRole, name: system:volume-scheduler }
subjects: [{ kind: ServiceAccount, name: exp-scheduler, namespace: team-sched }]
---
apiVersion: rbac.authorization.k8s.io/v1
kind: RoleBinding
metadata: { name: exp-scheduler-auth-reader, namespace: kube-system }
roleRef: { apiGroup: rbac.authorization.k8s.io, kind: Role, name: extension-apiserver-authentication-reader }
subjects: [{ kind: ServiceAccount, name: exp-scheduler, namespace: team-sched }]
```

`team-sched`에 `edit`을 가진 사람은 이 ServiceAccount로 파드를 띄울 수 있으므로, 스케줄러 담당은 사실상 클러스터 전체의 파드 조회·바인딩 권한을 갖는다. 노드나 호스트를 제어하는 권한은 아니며, 실험 구조상 필요한 범위다.

## 1.7 파드의 내부망 접근 차단

팀원 네임스페이스와 `exp`에 NetworkPolicy를 걸어, 클러스터 내부와 인터넷(모델·이미지 다운로드)은 허용하고 `LAN_CIDRS`로 나가는 것은 막는다. k3s에는 네트워크 정책 컨트롤러가 기본 포함되어 있다. 적용 후 팀원 파드에서 PVE 관리 IP로 접속이 막히는지 직접 확인한다.

```yaml
apiVersion: networking.k8s.io/v1
kind: NetworkPolicy
metadata: { name: block-lan, namespace: team-serving }
spec:
  podSelector: {}
  policyTypes: ["Egress"]
  egress:
  - to:
    - ipBlock:
        cidr: 0.0.0.0/0
        except: [ "<LAN_CIDRS 각각>" ]
```

## 1.8 GPU 지표

팀원 네임스페이스는 hostPID를 쓸 수 없어서, 컨테이너 안에서는 다른 파드의 GPU 프로세스별 메모리를 볼 수 없다. 프로세스별 VRAM과 GPU 사용률은 인프라가 `infra` 네임스페이스에 GPU 지표 수집기(DaemonSet, hostPID 허용)를 띄워 Prometheus로 내보낸다. 프로파일러는 이 지표를 Prometheus에서 읽는다.

## 1.9 kubeconfig 발급

```bash
# 7일짜리 토큰
TOKEN=$(kubectl -n team-serving create token member-serving --duration=168h)
# CA는 컨트롤 플레인의 /etc/rancher/k3s/k3s.yaml 의 certificate-authority-data 값
```

```yaml
apiVersion: v1
kind: Config
clusters:
- name: capstone
  cluster:
    server: https://<K3S_API_WG_IP>:6443
    certificate-authority-data: <CA>
users:
- name: member-serving
  user: { token: <TOKEN> }
contexts:
- name: capstone
  context: { cluster: capstone, user: member-serving, namespace: team-serving }
current-context: capstone
```

토큰이 실제로 만료되는 시점은 API 서버의 최대 토큰 수명 설정에 따라 줄어들 수 있으므로, 발급 후 `kubectl auth whoami`로 확인한다. 토큰은 매주 다시 발급한다.

## 1.10 Grafana
- 익명 접근을 끄고, 팀원별 계정을 Viewer 역할로 만든다.
- 실험 대시보드는 인프라가 만들고 팀원은 조회만 한다.

## 1.11 회수와 교체

| 상황 | 조치 |
|---|---|
| 팀원 이탈·키 유출 | WireGuard 서버에서 그 피어 삭제, 해당 ServiceAccount 삭제(발급한 토큰이 모두 무효), Grafana 계정 비활성화 |
| 주간 갱신 | 새 토큰을 발급해 전달, 이전 토큰은 만료로 소멸 |
| 학기 종료 | 팀원 피어·ServiceAccount·Grafana 계정 일괄 삭제 |

## 1.12 확인 체크리스트
- [x] 팀원 VPN IP에서 6443, 3000 외 포트(8006, 22 등)가 막힌다
- [x] 팀원 kubeconfig로 `kubectl get pods -n infra`가 거부된다
- [x] 팀원 네임스페이스에서 privileged·hostPath 파드 생성이 거부된다
- [x] 팀원 파드에서 PVE 관리 IP로 접속이 막힌다
- [x] 팀원 kubeconfig로 `kubectl get nodes --show-labels`에서 GPU 라벨이 보인다
- [x] 보조 스케줄러로 `exp`에 파드를 배치·바인딩할 수 있다
- [x] 피어 삭제 후 해당 기기에서 접속이 끊긴다

---

# 2부. 팀원 접근 안내

## 2.1 받는 것
- WireGuard 설정 파일 1개
- kubeconfig 1개 (7일마다 갱신)
- Grafana 계정

이 파일들은 개인 메시지로만 받고, 단톡방이나 저장소에 올리지 않는다. 다른 사람과 공유하지 않는다.

## 2.2 준비
1. WireGuard 클라이언트를 설치하고 받은 설정 파일을 가져온다.
2. kubectl을 설치하고 kubeconfig를 `~/.kube/config`에 두거나 `KUBECONFIG`로 지정한다.
3. 연결 확인

```bash
kubectl auth whoami
kubectl get nodes --show-labels
kubectl get pods
```

## 2.3 쓸 수 있는 것과 없는 것

| 할 수 있음 | 할 수 없음 |
|---|---|
| 자기 네임스페이스와 `exp`에서 파드·Job·Deployment 생성, 로그 조회, exec | PVE, 호스트, VM 접속(SSH 포함) |
| 노드와 GPU 라벨 조회 | `infra` 등 다른 네임스페이스 조작, 노드 변경 |
| Grafana 대시보드 조회 | privileged 컨테이너, hostPath, hostNetwork 사용 |
| GPU 파드 실행(`nvidia.com/gpu: 1`) | 파드에서 집·관리망 접속 |

## 2.4 역할별 작업 위치

| 담당 | 네임스페이스 | 비고 |
|---|---|---|
| 서빙·프로파일러 | `team-serving` | 프로세스별 VRAM은 Prometheus의 GPU 지표로 읽는다 |
| 스케줄러 | `team-sched` | 보조 스케줄러와 extender를 여기에 배포, 실험 파드는 `schedulerName`으로 선택 |
| 평가 | `team-eval`, `exp` | 하네스가 `exp`에 실험 파드를 만들고 지운다 |

## 2.5 개발은 로컬 k3d에서
- extender, 프로파일러 로직, 부하 생성기는 각자 노트북의 k3d에서 개발한다. 노드에 가상 `nvidia.com/gpu` 확장 자원과 GPU 종류·VRAM 라벨을 등록해 쓴다. (`dev/k3d/` 참고)
- 실제 GPU 클러스터는 통합과 실험 때 쓴다. 비교 실험은 평가 하네스가 야간에 자동 실행한다. 하네스는 관리자 PC에서 관리자 kubeconfig로 돌린다(B2·B3 전환 스크립트가 노드 라벨·상태와 디바이스 플러그인을 바꾸며, 팀원 계정에는 이 권한을 주지 않는다).

## 2.6 문제가 생기면
- 접속 불가, 권한 부족, 토큰 만료: 인프라 담당(최준원)에게 연락
- 키나 kubeconfig를 잃어버렸거나 노출된 것 같으면 즉시 알린다. 해당 키를 끊고 새로 발급한다.
