# 구축 지시서: 격리 가상망(SDN VXLAN)과 VPN 전용 통신 환경

- 실행 주체: PVE 클러스터를 관제하는 Agent
- 승인자: 최준원(인프라)
- 범위: 네트워크(PVE SDN VXLAN, 게이트웨이, 방화벽, VPN 터널)와 제어 환경(관리 접근 경로, k3s 컨트롤 플레인 접속, 팀원 접근 통제)
- 범위 밖: GPU 패스스루, 드라이버, Container Toolkit, 디바이스 플러그인, 모델. RTX 3070·3050에서 이미 검증했으며 「RTX 3070·3050 선행 구축 및 재현 측정 절차」(`prebuild-repro.md`, 이하 「선행 구축」)를 그대로 따른다. 승인자가 운영하는 WireGuard VPN 서버의 설정도 Agent가 바꾸지 않는다(승인자 작업, 6.5).
- **세 번째 노드(VM 203)**: GTX 1050 Ti가 패스스루된다(2026-11-19 승인자가 1660 Super에서 교체, 10장). 구축 초기에 쓴 1660 Super는 클러스터 동작 확인용이었고 그 측정값은 프로파일 표에 넣지 않았다.
- 이 지시서는 「선행 구축」 4장의 "1050 Ti를 WireGuard로 붙일 때" 절차와 「클러스터 접근 구성 및 팀원 접근 안내」(`cluster-access.md`, 이하 「접근 안내」) 1.3의 WireGuard 구성을 대체한다.

## 0. Agent 실행 규칙

1. **정지점**: `[정지]` 단계는 실행 전에 할 일을 승인자에게 보고하고, 명시적 승인을 받은 뒤에만 진행한다.
2. **변경 범위**: PVE SDN에 이 문서의 존·VNet을 추가하고, VM 200, 201, 202, 203만 바꾼다. 호스트의 `/etc/network/interfaces`, 호스트 방화벽, 다른 VM·컨테이너, 저장소 설정(6.1의 snippets 허용 제외)은 건드리지 않는다.
3. **비밀값**: WireGuard 개인키, k3s 토큰, kubeconfig 토큰은 채팅이나 보고서에 출력하지 않는다. 파일로만 만들고 경로만 보고한다. 공개키는 보고해도 된다.
4. **백업**: VM 안의 설정 파일을 바꾸기 전에 `<파일>.bak-<날짜>`로 복사한다.
5. **실패 시**: 검증이 실패하면 다음 단계로 넘어가지 않고 출력과 함께 보고한다.
6. **값 추측 금지**: 2장의 확인 항목을 모르면 승인자에게 묻는다.

## 1. 목표 구성

```
                     [승인자의 WireGuard VPN 서버]  ← 팀원·관리자 피어 접속
                               ▲  인터넷 출구도 여기
                               │ wg-exit 터널(UDP, 집 LAN 위로 지나감)
 ──────────── 집 LAN (LAN_CIDR) ──┼──────────────────────────────
   │ PVE 노드 A                   │             │ PVE 노드 B
   │  VM 200 k3s-gw ── LAN 다리(터널 전송만)     │
   │        │ k3snet 다리                       │
 ══╪═══ SDN VXLAN VNet k3snet (K3S_NET), 호스트는 이 대역에 IP 없음 ══╪══
   │  VM 201 gpu-3070   VM 202 gpu-3050         │  VM 203 gpu-1050ti
   │                                            │  (GTX 1050 Ti 패스스루)
```

| 경로 | 규칙 |
|---|---|
| k3s VM ↔ k3s VM | 허용(k3snet 안의 L2 통신) |
| k3s VM → 인터넷 | **VPN 터널(wg-exit)로만** 허용. 터널이 끊기면 차단(우회 없음) |
| k3s VM → 집 LAN, VPN 대역의 다른 장비 | 차단 |
| 집 LAN → k3s VM | 차단. 호스트에 k3snet IP가 없고, 게이트웨이는 LAN에서 오는 연결을 받지 않음 |
| 팀원 VPN 피어 → k3s VM | API(`IP_3070`:6443)와 Grafana(`IP_3070`:`GRAFANA_PORT`)만 허용 |
| 관리자 VPN 피어 → k3s VM, 게이트웨이 | 전체 허용 |
| 게이트웨이 자신 → 집 LAN | VPN 서버로 가는 터널 패킷만 허용 |
| PVE 호스트 | 제약 없음(기존 그대로) |

k3s VM은 VM끼리와 VPN 터널을 통한 인·아웃바운드만 가능하다. 게이트웨이의 LAN 다리는 터널 패킷을 실어 나르는 용도로만 쓴다.

## 2. 변수

| 변수 | 뜻 | 기본값 |
|---|---|---|
| `LAN_CIDR`, `LAN_GW` | 집 LAN 대역, 공유기 IP | (확인) |
| `NODE_A`, `NODE_B` | PVE 노드 이름(`pvecm nodes`) | (확인) |
| `NODE_A_LAN_IP`, `NODE_B_LAN_IP` | 두 노드의 관리 IP(VXLAN 피어) | (확인) |
| `GW_LAN_IP` | 게이트웨이의 LAN 쪽 고정 IP(DHCP 범위 밖) | (확인) |
| `ADMIN_PUBKEY` | VM에 넣을 관리자 SSH 공개키 파일 | (확인, 두 노드에 같은 파일) |
| `SDN_ZONE`, `SDN_VNET`, `SDN_VNI` | SDN 존·VNet 이름, VXLAN ID | `k3sx`, `k3snet`, `5000` |
| `K3S_NET` / `GW_K3S_IP` | k3snet 대역 / 게이트웨이 IP | `10.77.50.0/24` / `10.77.50.1` |
| `IP_3070`, `IP_3050`, `IP_NODE3` | 노드 IP | `10.77.50.11`, `.12`, `.13` |
| `VPN_ENDPOINT_IP`, `VPN_PORT` | 승인자 VPN 서버의 주소(IP로)와 포트 | (확인) |
| `VPN_SERVER_PUBKEY` | VPN 서버 공개키 | (확인) |
| `VPN_NET` | VPN 서버의 피어 대역 | (확인) |
| `GW_VPN_IP` | VPN 서버가 게이트웨이에 줄 터널 IP | (확인, `VPN_NET` 안) |
| `VPN_ADMIN_IP` | 관리자(최준원) 피어 IP | (확인) |
| `VPN_TEAM_IPS` | 강윤원, 이도원, 조보연의 피어 IP | (확인) |
| `GRAFANA_PORT` | Grafana 서비스 포트 | `3000` |
| `K3S_VERSION` | 「선행 구축」에서 기록한 k3s 버전 | (기록에서 확인) |

`K3S_NET`은 `LAN_CIDR`, `VPN_NET`, k3s 기본 대역(10.42.0.0/16, 10.43.0.0/16)과 겹치면 안 된다. `VPN_ENDPOINT_IP`가 집 LAN 안에 있어도 이 구성은 그대로 동작한다.

## 3. 사전 점검 (읽기만 함)

```bash
pvecm status; pvecm nodes
pveversion -v | grep -E "pve-manager|libpve-network|ifupdown2"
cat /etc/pve/sdn/zones.cfg /etc/pve/sdn/vnets.cfg 2>/dev/null
grep -E "^source" /etc/network/interfaces        # 두 노드 모두. /etc/network/interfaces.d/* 포함 여부
pvesm status; sed -n '/^dir: local$/,/^$/p' /etc/pve/storage.cfg
command -v jq || echo "jq 없음"
qm list
```

노드 A에서 `qm config 201; qm config 202`로 NIC 설정과 MAC을 기록한다.

확인할 것:
- 두 노드가 같은 클러스터이고 quorum이 있는지
- `libpve-network-perl`과 `ifupdown2`가 설치되어 있는지. 없으면 보고하고 멈춘다.
- `/etc/network/interfaces` 끝에 `source /etc/network/interfaces.d/*`가 있는지. SDN은 이 줄로 설정을 불러온다. 없으면 보고하고 멈춘다(호스트 파일 변경은 승인자가 한다).
- `local` 저장소의 현재 `content` 값(6.1에서 씀)
- `jq`가 없으면 두 노드에 `apt -y install jq`(5장의 결과 해석에 씀)
- 승인자에게 2장의 VPN 관련 값을 받는다.

## 4. SDN VXLAN 존과 VNet `[정지]`

호스트의 기존 브리지는 바꾸지 않고 새 인터페이스만 추가하는 단계다. 정지 보고에 만들 존·VNet 이름과 피어 IP를 적는다. 한 노드에서 실행하면 클러스터 전체에 적용된다.

```bash
pvesh create /cluster/sdn/zones --zone <SDN_ZONE> --type vxlan \
  --peers <NODE_A_LAN_IP>,<NODE_B_LAN_IP> --mtu 1450
pvesh create /cluster/sdn/vnets --vnet <SDN_VNET> --zone <SDN_ZONE> --tag <SDN_VNI>
pvesh set /cluster/sdn                       # 적용
```

- VNet에 서브넷과 게이트웨이를 만들지 않는다. 호스트가 이 대역에 IP를 갖지 않게 하기 위해서다. 주소는 VM이 직접 가진다.
- VXLAN은 집 LAN 위로 UDP 4789를 쓴다. 스위치 설정과 무관하다.

확인(두 노드):

```bash
ip -d link show <SDN_VNET>                   # 브리지 존재, mtu 1450
ip -d link show | grep -A2 vxlan_<SDN_VNET>  # VXLAN 인터페이스, id <SDN_VNI>
ip -br addr show <SDN_VNET>                  # IP 없음
pvesh get /cluster/sdn/vnets
```

웹 UI(8006)와 SSH, 기존 VM의 네트워크가 그대로인지 승인자에게 확인받는다.

## 5. Agent의 VM 제어 방법

k3s VM은 집 LAN에서 닿지 않으므로 Agent는 네트워크가 아니라 QEMU 게스트 에이전트로 VM 안에서 명령을 실행한다. VM이 있는 노드에서 실행한다.

```bash
gx() {   # VMID 명령 [제한시간초]
  qm guest exec "$1" --timeout "${3:-600}" -- bash -lc "$2"
}
gx 201 'hostname; ip -br addr'
```

- 결과는 JSON(`out-data`, `err-data`, `exitcode`)으로 나온다. `exitcode`가 0이 아니면 실패로 본다.
- 10분을 넘는 작업은 VM 안에서 `nohup … > /root/job.log 2>&1 &`로 띄우고 `gx`로 로그를 확인한다.
- 다른 노드의 VM은 `ssh <그 노드> qm guest exec …` 또는 `pvesh create /nodes/<노드>/qemu/<VMID>/agent/exec`로 실행한다.
- 게스트 에이전트가 응답하지 않으면 웹 UI의 VM 콘솔이나 `qm terminal <VMID>`(시리얼 콘솔)를 쓴다.

VM 200, 203은 cloud-init으로 게스트 에이전트를 설치한다(6.1). VM 201, 202에는 「선행 구축」 3장에서 이미 설치했다. `qm config <VMID> | grep agent`가 `enabled=1`인지 확인한다.

## 6. 게이트웨이 VM 200 `k3s-gw` (노드 A)

### 6.1 생성

cloud-init snippet으로 게스트 에이전트를 설치한다. snippet을 저장하도록 `local` 저장소의 내용 유형에 `snippets`를 추가한다. 3장에서 확인한 기존 값은 그대로 두고 뒤에 붙인다.

```bash
pvesm set local --content <3장에서 확인한 기존 content 값>,snippets
mkdir -p /var/lib/vz/snippets
cat > /var/lib/vz/snippets/qga.yaml <<'EOF'
#cloud-config
packages: [qemu-guest-agent]
runcmd:
  - [systemctl, enable, --now, qemu-guest-agent]
EOF
```

예: 기존 값이 `iso,vztmpl,backup`이면 `--content iso,vztmpl,backup,snippets`. 노드 B에도 같은 `/var/lib/vz/snippets/qga.yaml`을 만든다(`local`은 노드별 저장소다).

```bash
cd /var/lib/vz/template && wget -N https://cloud.debian.org/images/cloud/bookworm/latest/debian-12-genericcloud-amd64.qcow2
qm create 200 --name k3s-gw --ostype l26 --cores 1 --memory 1024 --balloon 0 \
  --scsihw virtio-scsi-single --serial0 socket --vga serial0 --agent enabled=1 \
  --onboot 1 --startup order=1 \
  --net0 virtio,bridge=vmbr0 \
  --net1 virtio,bridge=<SDN_VNET>,mtu=1450
qm set 200 --scsi0 local-lvm:0,import-from=/var/lib/vz/template/debian-12-genericcloud-amd64.qcow2,discard=on
qm resize 200 scsi0 8G
qm set 200 --ide2 local-lvm:cloudinit --boot order=scsi0
qm set 200 --ciuser admin --sshkeys <ADMIN_PUBKEY> --cicustom vendor=local:snippets/qga.yaml \
  --ipconfig0 ip=<GW_LAN_IP>/<접두길이>,gw=<LAN_GW> \
  --ipconfig1 ip=<GW_K3S_IP>/24 \
  --nameserver 1.1.1.1
qm start 200
```

`--onboot 1 --startup order=1`로 노드 A가 재부팅되면 게이트웨이가 가장 먼저 뜬다.

첫 부팅 때만 게이트웨이는 LAN을 통해 패키지를 받는다. 6.6에서 방화벽을 켠 뒤로는 LAN으로 터널 패킷만 나간다.

`gx 200 'ip -br link'`의 MAC으로 net0, net1을 대조해 `IF_LAN`, `IF_K3S`로 기록한다.

### 6.2 패키지와 커널 설정

```bash
gx 200 'apt update && apt -y install nftables wireguard dnsmasq'
gx 200 'cat > /etc/sysctl.d/90-gw.conf <<EOF
net.ipv4.ip_forward=1
net.ipv6.conf.all.forwarding=0
net.ipv6.conf.all.accept_ra=0
net.ipv6.conf.all.disable_ipv6=1
EOF
sysctl --system'
```

### 6.3 VPN 클라이언트 키

```bash
gx 200 'umask 077; wg genkey | tee /etc/wireguard/exit.key | wg pubkey > /etc/wireguard/exit.pub; cat /etc/wireguard/exit.pub'
```

출력된 **공개키**를 승인자에게 보고한다(6.5에서 서버에 등록).

### 6.4 터널 `/etc/wireguard/wg-exit.conf`

```
[Interface]
Address = <GW_VPN_IP>/32
PrivateKey = <exit.key 내용>
MTU = 1420

[Peer]
PublicKey = <VPN_SERVER_PUBKEY>
Endpoint = <VPN_ENDPOINT_IP>:<VPN_PORT>
AllowedIPs = 0.0.0.0/0
PersistentKeepalive = 25
```

- `AllowedIPs = 0.0.0.0/0`이므로 wg-quick이 기본 경로를 터널로 바꾸고, 서버로 가는 터널 패킷만 원래 경로(LAN)로 보낸다.
- 키 값은 셸에서 파일 내용으로 채우고 출력하지 않는다.
- 아직 켜지 않는다. 6.5가 끝난 뒤 6.6에서 켠다.

### 6.5 VPN 서버 등록 `[정지]` (승인자 작업)

Agent는 아래 내용을 승인자에게 전달하고 완료 보고를 기다린다.

1. 게이트웨이 피어 추가:

```
[Peer]
# k3s-gw
PublicKey = <6.3의 공개키>
AllowedIPs = <GW_VPN_IP>/32, <K3S_NET>
```

`K3S_NET`을 넣어야 서버가 팀원·관리자 피어의 `K3S_NET` 행 패킷을 게이트웨이로 보낸다.

2. 서버가 지켜야 할 것:
   - 게이트웨이 피어(`GW_VPN_IP`)에서 오는 패킷을 인터넷으로 NAT해 내보낸다(다른 클라이언트와 같은 방식).
   - 피어 사이 전달(팀원·관리자 피어 ↔ 게이트웨이 피어)을 허용한다.
3. 팀원·관리자 클라이언트 설정의 `AllowedIPs`에 다음을 넣는다.
   - 팀원: `<IP_3070>/32`
   - 관리자: `<K3S_NET>`
4. 승인자는 `VPN_ADMIN_IP`, `VPN_TEAM_IPS`를 Agent에게 알려 준다. 게이트웨이의 접근 통제는 이 출발지 IP로 한다.

### 6.6 방화벽과 터널 켜기 `/etc/nftables.conf`

```
#!/usr/sbin/nft -f
flush ruleset

define IF_LAN  = "<IF_LAN>"
define IF_K3S  = "<IF_K3S>"
define IF_VPN  = "wg-exit"
define K3S     = <K3S_NET>
define VPN_EP  = <VPN_ENDPOINT_IP>
define ADMIN   = <VPN_ADMIN_IP>
define TEAM    = { <VPN_TEAM_IPS 쉼표로> }
define API     = <IP_3070>
define PRIV    = { 10.0.0.0/8, 172.16.0.0/12, 192.168.0.0/16, 100.64.0.0/10, 169.254.0.0/16 }

table inet fw {
  chain input {
    type filter hook input priority 0; policy drop;
    ct state established,related accept
    ct state invalid drop
    iif lo accept
    iifname $IF_K3S ip saddr $K3S meta l4proto { tcp, udp } th dport 53 accept
    iifname $IF_K3S ip saddr $K3S icmp type echo-request accept
    iifname $IF_VPN ip saddr $ADMIN accept
  }

  chain forward {
    type filter hook forward priority 0; policy drop;
    tcp flags syn tcp option maxseg size set rt mtu
    ct state established,related accept
    ct state invalid drop
    # k3s VM → 인터넷: 터널로만, 사설 대역 금지
    iifname $IF_K3S ip saddr != $K3S drop
    iifname $IF_K3S oifname $IF_VPN ip daddr != $PRIV accept
    # 관리자 피어 → k3s VM 전체
    iifname $IF_VPN oifname $IF_K3S ip saddr $ADMIN accept
    # 팀원 피어 → API와 Grafana만
    iifname $IF_VPN oifname $IF_K3S ip saddr $TEAM ip daddr $API tcp dport { 6443, <GRAFANA_PORT> } accept
  }

  chain output {
    type filter hook output priority 0; policy accept;
    # 게이트웨이 자신도 LAN으로는 VPN 서버행 터널 패킷만
    oifname $IF_LAN ip daddr $VPN_EP udp dport <VPN_PORT> accept
    oifname $IF_LAN drop
  }
}

table ip nat {
  chain postrouting {
    type nat hook postrouting priority 100;
    oifname $IF_VPN ip saddr $K3S ip daddr != $PRIV masquerade
  }
}
```

- k3s VM에서 집 LAN(`IF_LAN`)으로 나가는 규칙이 없으므로 터널이 끊겨도 LAN으로 새지 않는다.
- 인터넷행만 게이트웨이의 터널 IP로 NAT한다. 팀원·관리자 피어로 돌아가는 응답은 NAT하지 않는다.
- `maxseg` 줄은 VXLAN(1450)과 터널(1420)의 MTU 차이로 생기는 TCP 정체를 막는다.

```bash
gx 200 'nft -c -f /etc/nftables.conf && systemctl enable --now nftables'
gx 200 'systemctl enable --now wg-quick@wg-exit && wg show wg-exit latest-handshakes'
gx 200 'curl -s -m5 https://ifconfig.me; echo'        # VPN 서버의 공인 IP가 나와야 함
```

### 6.7 DNS

k3s VM의 DNS는 게이트웨이가 받아 공개 DNS로 전달한다. 게이트웨이의 기본 경로가 터널이므로 DNS 질의도 터널로 나간다.

```bash
gx 200 'cat > /etc/dnsmasq.d/k3s.conf <<EOF
interface=<IF_K3S>
bind-interfaces
no-resolv
server=1.1.1.1
server=8.8.8.8
no-dhcp-interface=<IF_K3S>
EOF
systemctl restart dnsmasq'
```

## 7. 제어 환경

### 7.1 관리 접근 경로

| 주체 | 대상 | 경로 |
|---|---|---|
| Agent | k3s VM, 게이트웨이 | 해당 노드에서 `qm guest exec`(5장). 네트워크를 쓰지 않음 |
| 관리자 | k3s VM | 관리자 VPN 피어에서 `ssh <사용자>@<노드 IP>` |
| 관리자 | 게이트웨이 | 관리자 VPN 피어에서 `ssh admin@<GW_K3S_IP>` |
| 관리자 | PVE 노드 | 집 LAN에서 SSH·웹 UI(기존 그대로) |
| 모두 | 네트워크 장애 시 | 웹 UI의 VM 콘솔 또는 `qm terminal <VMID>` |

- 집 LAN에서 k3s VM이나 게이트웨이로 들어가는 네트워크 경로는 없다. 의도된 동작이다.
- 세 번째 노드는 GPU가 바뀌어도 VMID 203과 `IP_NODE3`를 그대로 쓴다.

### 7.2 k3s 컨트롤 플레인 접속

- API 서버는 `https://<IP_3070>:6443`이다. 노드 IP가 인증서에 기본 포함되므로 `--tls-san`은 필요 없다.
- 관리자 kubeconfig: `gx 201 'cat /etc/rancher/k3s/k3s.yaml'`의 내용을 `server: https://<IP_3070>:6443`으로 바꿔 노드 A의 `/root/kubeconfig-admin.yaml`(권한 600)에 저장하고 경로만 보고한다. 관리자 권한이므로 팀원에게 주지 않는다.
- Agent가 클러스터 명령을 실행할 때는 `gx 201 'kubectl …'`을 쓴다.
- Grafana는 `infra` 네임스페이스에 `type: LoadBalancer`, 포트 `<GRAFANA_PORT>`로 연다(k3s servicelb). 팀원은 `http://<IP_3070>:<GRAFANA_PORT>`로 접속한다.

### 7.3 팀원 접근 통제

8장 이후 「접근 안내」 1.4~1.10(네임스페이스, PSA, RBAC, NetworkPolicy, GPU 지표 수집기, kubeconfig, Grafana)을 다시 실행한다. 다음만 바꾼다.

| 「접근 안내」 항목 | 변경 |
|---|---|
| 1.1 WireGuard 설정 파일 | 승인자의 VPN 서버가 발급한다(Agent 범위 밖) |
| 1.2 `K3S_API_WG_IP`, `GRAFANA_WG_IP` | 둘 다 `<IP_3070>` |
| 1.3 | 이 지시서 6장으로 대체 |
| 1.7 NetworkPolicy `except` | `<LAN_CIDR>`, `<VPN_NET>`(게이트웨이가 이미 막지만 이중으로 둠) |
| 1.9 kubeconfig `server` | `https://<IP_3070>:6443` |

팀원 kubeconfig는 노드 A의 `/root/kubeconfig-<이름>.yaml`(권한 600)에 저장하고 경로만 보고한다. 전달은 승인자가 개인 메시지로 한다.

## 8. 노드를 k3snet에 연결 `[정지]`

기존 클러스터가 지워진다. 네임스페이스, RBAC, Helm 릴리스, 이미지 캐시가 사라지고 진행 중인 측정이 끊긴다. 드라이버, Toolkit, `/opt/models`는 남는다. 정지 보고에 "강윤원의 측정 중단 여부 확인"을 넣는다.

### 8.1 VM 201, 202 이동

1) k3s를 지운다. 202를 먼저 지운다.

```bash
gx 202 'sudo /usr/local/bin/k3s-agent-uninstall.sh'
gx 201 'sudo /usr/local/bin/k3s-uninstall.sh'
```

2) 각 VM의 netplan을 k3snet 주소로 바꾼다. 설치 때 만들어진 cloud-init 네트워크 설정이 부팅 때 덮어쓰지 않도록 막는다.

```bash
gx <VMID> 'echo "network: {config: disabled}" > /etc/cloud/cloud.cfg.d/99-disable-network-config.cfg
mkdir -p /root/netplan.bak && mv /etc/netplan/*.yaml /root/netplan.bak/
cat > /etc/netplan/60-k3s.yaml <<EOF
network:
  version: 2
  ethernets:
    k3s0:
      match: {macaddress: "<이 VM의 MAC>"}
      set-name: k3s0
      mtu: 1450
      addresses: [<IP_3070 또는 IP_3050>/24]
      routes: [{to: default, via: <GW_K3S_IP>}]
      nameservers: {addresses: [<GW_K3S_IP>]}
EOF
chmod 600 /etc/netplan/60-k3s.yaml'
qm shutdown <VMID>
```

3) MAC을 유지한 채 NIC를 k3snet으로 옮기고 켠다.

```bash
qm set 201 --net0 virtio=<201 MAC>,bridge=<SDN_VNET>,mtu=1450
qm set 202 --net0 virtio=<202 MAC>,bridge=<SDN_VNET>,mtu=1450
qm start 201 && qm start 202
gx 201 'ip -br addr; ping -c2 <GW_K3S_IP>; curl -s -m5 https://ifconfig.me; echo'
```

마지막 출력이 VPN 서버의 공인 IP여야 한다. 안 되면 웹 콘솔에서 netplan을 고친다.

### 8.2 VM 203 `gpu-1050ti` (노드 B, GTX 1050 Ti 패스스루)

이 VM에는 GTX 1050 Ti를 패스스루한다(구축 초기에는 1660 Super를 썼고 2026-11-19 교체, 10장). 패스스루와 IOMMU는 「선행 구축」 1장을 노드 B에서 1050 Ti의 장치 ID로 실행한다(재부팅이 필요하므로 `[정지]`). 1050 Ti가 자기 Audio(그리고 있으면 USB) 장치와만 같은 IOMMU 그룹에 있어야 한다.

노드 B에서:

```bash
cd /var/lib/vz/template && wget -N https://cloud-images.ubuntu.com/noble/current/noble-server-cloudimg-amd64.img
qm create 203 --name gpu-1050ti --ostype l26 --machine q35 --bios ovmf \
  --efidisk0 local-lvm:1,efitype=4m,pre-enrolled-keys=0 \
  --cpu host --cores 4 --memory 8192 --balloon 0 \
  --scsihw virtio-scsi-single --serial0 socket --vga std --agent enabled=1 \
  --net0 virtio,bridge=<SDN_VNET>,mtu=1450 \
  --hostpci0 0000:<1050 Ti 버스>:00,pcie=1
qm set 203 --scsi0 local-lvm:0,import-from=/var/lib/vz/template/noble-server-cloudimg-amd64.img,iothread=1,discard=on
qm resize 203 scsi0 60G
qm set 203 --ide2 local-lvm:cloudinit --boot order=scsi0
qm set 203 --ciuser ubuntu --sshkeys <ADMIN_PUBKEY> --cicustom vendor=local:snippets/qga.yaml \
  --ipconfig0 ip=<IP_NODE3>/24,gw=<GW_K3S_IP> --nameserver <GW_K3S_IP>
qm start 203
gx 203 'hostname; ping -c2 <GW_K3S_IP>; ping -c2 <IP_3070>; curl -s -m5 https://ifconfig.me; echo'
```

- 첫 부팅의 패키지 설치(게스트 에이전트)는 게이트웨이 터널을 통한다. 그래서 게이트웨이(6장)가 먼저 끝나 있어야 한다.
- `ping <IP_3070>`이 노드 간 VXLAN 연결 확인이다.
- 호스트 이름은 cloud-init이 VM 이름(`gpu-1050ti`)으로 정한다. 게스트 설정(드라이버, Toolkit, 모델)은 「선행 구축」 3장을 따른다.

### 8.3 k3s 재설치

노드 IP가 바뀌므로 다시 설치한다. 설치 인자 중 네트워크 관련 부분만 바뀐다.

```bash
# gpu-3070 (server)
gx 201 'curl -sfL https://get.k3s.io | INSTALL_K3S_VERSION=<K3S_VERSION> INSTALL_K3S_EXEC="server --node-ip <IP_3070> --default-runtime nvidia --disable traefik --write-kubeconfig-mode 600" sh -'
gx 201 'cat /var/lib/rancher/k3s/server/node-token > /root/k3s-token; chmod 600 /root/k3s-token'

# gpu-3050, gpu-1050ti (agent). 토큰은 출력하지 않고 셸 변수로 넘긴다(노드 A에서).
TOKEN=$(qm guest exec 201 -- cat /root/k3s-token | jq -r '."out-data"' | tr -d '\n')
gx 202 "curl -sfL https://get.k3s.io | INSTALL_K3S_VERSION=<K3S_VERSION> K3S_URL=https://<IP_3070>:6443 K3S_TOKEN=$TOKEN INSTALL_K3S_EXEC=\"agent --node-ip <IP_3050> --default-runtime nvidia\" sh -"
ssh <NODE_B> "qm guest exec 203 --timeout 600 -- bash -lc 'curl -sfL https://get.k3s.io | INSTALL_K3S_VERSION=<K3S_VERSION> K3S_URL=https://<IP_3070>:6443 K3S_TOKEN=$TOKEN INSTALL_K3S_EXEC=\"agent --node-ip <IP_NODE3> --default-runtime nvidia\" sh -'"
unset TOKEN
```

- `--flannel-iface`는 쓰지 않는다. 노드에 NIC가 하나뿐이다. flannel은 NIC MTU 1450에서 50을 뺀 1400을 쓴다.
- servicelb는 Grafana LoadBalancer에 쓰므로 끄지 않는다.
- 디바이스 플러그인, GFD, 이미지 고정은 「선행 구축」 5장과 6.1을 같은 버전으로 다시 실행한다(`gx 201`로).

## 9. 검증

모든 항목의 명령과 출력을 보고서에 남긴다.

| # | 위치 | 확인 | 기대 결과 |
|---|---|---|---|
| 1 | 두 PVE 노드 | `ip -br addr \| grep 10.77.50` | 출력 없음 |
| 2 | 각 k3s VM | `curl -s -m5 https://ifconfig.me`, `getent hosts ghcr.io` | VPN 서버의 공인 IP, 이름 풀림 |
| 3 | 각 k3s VM | `ping -c2 -W2 <LAN_GW>`, `curl -m3 -k https://<NODE_A_LAN_IP>:8006`, 노드 B 같은 방식, `ping -c2 -W2 <VPN_NET의 다른 피어>` | 모두 실패 |
| 4 | 각 k3s VM | 다른 두 노드 IP로 `ping` | 성공 |
| 5 | `team-serving`의 임시 파드 | 2·3과 같은 시험 | 2 성공, 3 실패 |
| 6 | 노드 A와 LAN의 다른 기기 | `ping -c2 -W2 <IP_3070>`, `nc -zw3 <IP_3070> 6443`, `nc -zw3 <GW_LAN_IP> 22` | 모두 실패 |
| 7 | 게이트웨이 | `wg-quick down wg-exit` 후 각 k3s VM에서 2·3 재시험, 끝나면 `wg-quick up wg-exit` | 2·3 모두 실패(LAN으로 새지 않음) |
| 8 | 게이트웨이 | `curl -m3 http://<LAN_GW>` | 실패 |
| 9 | 팀원 피어 | `kubectl auth whoami`, Grafana 접속 | 성공 |
| 10 | 팀원 피어 | `nc -zw3` 로 `<IP_3070>` 22·10250, `<IP_3050>` 6443, `<GW_K3S_IP>` 22 | 모두 실패 |
| 11 | 관리자 피어 | `ssh <사용자>@<IP_3050>`, `ssh admin@<GW_K3S_IP>`, 관리자 kubeconfig로 `kubectl get nodes` | 성공 |
| 12 | 관리자 kubeconfig | `kubectl get nodes -o wide` | 3노드 Ready, INTERNAL-IP가 `K3S_NET` |
| 13 | 관리자 kubeconfig | `kubectl get nodes -L nvidia.com/gpu.product,nvidia.com/gpu.memory` 와 allocatable | 노드마다 `nvidia.com/gpu` 4, `gpu-1050ti`는 GTX 1050 Ti(`NVIDIA-GeForce-GTX-1050-Ti-SHARED`, 4096) |
| 14 | 게이트웨이 | 재부팅 후 2·9·11 재시험 | nftables, wg-exit, dnsmasq 유지 |
| 15 | 노드 A | 재부팅 후 VM 200이 먼저 뜨고 2·9 재시험 | 성공 |

「접근 안내」 1.12 체크리스트도 통과해야 한다.

## 10. GTX 1050 Ti 교체 (승인자 작업, 2026-11-19 완료)

- 승인자가 VM 203의 GPU를 GTX 1660 Super에서 GTX 1050 Ti로 바꾸고, 호스트·k3s 노드 이름을 `gpu-1050ti`로 정했다. Agent는 VM 203의 GPU, 호스트 이름, k3s 노드 등록을 바꾸지 않는다.
- 교체 후 모델 파일 해시(`Deploy/storage/MODEL_STORAGE_SPEC.md` 1.1)와 B2·B3 전환을 다시 확인했다.
- 교체 후에도 네트워크는 그대로 쓴다. VM 203의 NIC·MAC·`IP_NODE3`, k3snet, 게이트웨이 규칙은 바꿀 필요가 없다. 1050 Ti를 다른 PVE 노드에 꽂으면 그 노드를 4장의 `--peers`에 추가해야 한다.
- 승인자가 교체를 마치고 요청하면, Agent는 9장의 2·3·4·12·13을 다시 실행해 보고한다.

## 11. 보고서

노드 A의 `/root/k3s-net-report-<날짜>.md`에 남기고 경로를 보고한다.

- 2장 변수의 실제 값(키·토큰 제외)
- SDN 존·VNet 설정(`pvesh get /cluster/sdn/zones`, `/vnets`)
- 게이트웨이 공개키(6.3), k3s 버전
- 9장 검증 결과 전체
- 관리자·팀원 kubeconfig 파일 위치. 파일 내용은 넣지 않는다
- 이 지시서와 다르게 한 것과 그 이유
