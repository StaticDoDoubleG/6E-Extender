# RTX 3070·3050 선행 구축 및 재현 측정 절차

하나의 PVE 호스트에 있는 RTX 3070 8GB와 RTX 3050 6GB로 GPU VM 2대를 만들고, k3s 2노드 클러스터에서 시분할을 켠 뒤 F1(VRAM 초과), F2(GPU 간 성능 차이), F3(동거 간섭)을 측정한다. 제안서의 구성(VM 1대 = GPU 1장 = k3s 노드 1개, 4 vCPU·8 GiB, 드라이버 R580, 시분할 replicas 4)을 그대로 따른다.

| 항목 | VM 201 | VM 202 |
|---|---|---|
| 호스트 이름(= 노드 이름) | `gpu-3070` | `gpu-3050` |
| GPU | RTX 3070 8GB | RTX 3050 6GB |
| 역할 | k3s server + GPU 노드 | k3s agent + GPU 노드 |
| 사양 | 4 vCPU, 8 GiB(벌루닝 끔), 디스크 60 GB | 동일 |
| OS | Ubuntu Server 24.04 LTS | 동일 |

아래에서 `<…>`는 실제 값으로 바꾼다. 같은 호스트 안이므로 이번에는 WireGuard 없이 PVE 브리지(vmbr0)의 사설 IP로 묶는다.

예상 소요: PVE 설정 30분, VM·OS 40분, 드라이버·k3s·플러그인 40분, 측정 40분.

---

## 1. PVE 호스트: IOMMU와 vfio

### 1.1 BIOS
VT-d(Intel) 또는 AMD-Vi/IOMMU, Above 4G Decoding을 켠다.

### 1.2 커널 인자
Intel은 `intel_iommu=on iommu=pt`, AMD는 `iommu=pt`를 넣는다.

```bash
# GRUB 부팅인 경우
sed -i 's/^GRUB_CMDLINE_LINUX_DEFAULT="\(.*\)"/GRUB_CMDLINE_LINUX_DEFAULT="\1 intel_iommu=on iommu=pt"/' /etc/default/grub
update-grub
# systemd-boot(ZFS 루트)인 경우: /etc/kernel/cmdline 줄 끝에 같은 인자를 붙이고
proxmox-boot-tool refresh
```

### 1.3 vfio 모듈과 GPU 바인딩

```bash
cat >> /etc/modules <<'EOF'
vfio
vfio_iommu_type1
vfio_pci
EOF

lspci -nn | grep -i nvidia
# 예: 01:00.0 VGA ... [10de:XXXX]   01:00.1 Audio ... [10de:YYYY]
#     02:00.0 VGA ... [10de:ZZZZ]   02:00.1 Audio ... [10de:WWWW]
```

두 GPU의 VGA·Audio 장치 ID를 모두 넣는다.

```bash
echo "options vfio-pci ids=10de:XXXX,10de:YYYY,10de:ZZZZ,10de:WWWW disable_vga=1" > /etc/modprobe.d/vfio.conf
cat > /etc/modprobe.d/blacklist-nvidia.conf <<'EOF'
blacklist nouveau
blacklist nvidia
blacklist nvidiafb
EOF
update-initramfs -u -k all
reboot
```

### 1.4 확인

```bash
dmesg | grep -iE "DMAR|IOMMU|AMD-Vi" | head
lspci -nnk | grep -iA3 nvidia            # Kernel driver in use: vfio-pci
for d in /sys/kernel/iommu_groups/*/devices/*; do g=${d#*/iommu_groups/}; g=${g%%/*}; printf 'group %s  ' "$g"; lspci -nns "${d##*/}"; done | grep -i nvidia
```

각 GPU가 자기 Audio 장치와만 같은 그룹에 있어야 한다. 다른 장치와 묶여 있으면 GPU를 다른 PCIe 슬롯으로 옮긴다. 호스트 화면 출력이 이 GPU 중 하나에 연결되어 있었다면, 바인딩 후에는 호스트 콘솔이 나오지 않는다. 관리는 웹 UI와 SSH로 한다.

---

## 2. VM 생성

Ubuntu 24.04 서버 ISO를 `local` 저장소의 ISO에 올린 뒤 실행한다. 저장소 이름(`local-lvm`)과 PCI 주소는 환경에 맞게 바꾼다.

```bash
ISO=local:iso/<ubuntu-24.04.x-live-server-amd64.iso>

mkvm() {   # VMID 이름 PCI주소
  qm create $1 --name $2 --ostype l26 --machine q35 --bios ovmf \
    --efidisk0 local-lvm:1,efitype=4m,pre-enrolled-keys=0 \
    --cpu host --cores 4 --memory 8192 --balloon 0 \
    --scsihw virtio-scsi-single --scsi0 local-lvm:60,iothread=1,discard=on \
    --net0 virtio,bridge=vmbr0 --ide2 $ISO,media=cdrom --boot 'order=scsi0;ide2' \
    --hostpci0 $3,pcie=1 --agent enabled=1
}
mkvm 201 gpu-3070 0000:<3070 버스>:00
mkvm 202 gpu-3050 0000:<3050 버스>:00
qm start 201 && qm start 202
```

- PCI 주소를 기능 번호 없이 주면(`01:00`) VGA와 Audio가 함께 넘어간다.
- `pre-enrolled-keys=0`은 Secure Boot 키를 넣지 않아 NVIDIA 드라이버 서명 문제를 피하기 위한 것이다.
- GPU 패스스루 VM은 메모리를 고정해야 하므로 벌루닝을 끈다.

Ubuntu를 설치할 때 정할 것:
- 호스트 이름은 `gpu-3070`, `gpu-3050`
- 고정 IP는 `<IP_3070>`, `<IP_3050>`
- OpenSSH 서버를 설치한다

---

## 3. 게스트 공통 설정 (두 VM 모두)

```bash
sudo apt update && sudo apt -y full-upgrade
sudo apt -y install qemu-guest-agent curl jq python3
sudo swapoff -a && sudo sed -i '/\sswap\s/ s/^/#/' /etc/fstab

lspci | grep -i nvidia                       # GPU가 보이는지

# 드라이버 R580
sudo ubuntu-drivers list --gpgpu | grep 580
sudo ubuntu-drivers install --gpgpu nvidia:580-server
sudo apt -y install nvidia-utils-580-server
sudo reboot
```

```bash
nvidia-smi                                   # 드라이버 580.x, GPU 이름과 메모리 확인
```

NVIDIA Container Toolkit은 k3s보다 먼저 설치해야 한다. k3s가 시작할 때 이를 감지해 containerd에 nvidia 런타임을 등록하기 때문이다.

```bash
curl -fsSL https://nvidia.github.io/libnvidia-container/gpgkey | sudo gpg --dearmor -o /usr/share/keyrings/nvidia-container-toolkit-keyring.gpg
curl -sL https://nvidia.github.io/libnvidia-container/stable/deb/nvidia-container-toolkit.list \
  | sed 's#deb https://#deb [signed-by=/usr/share/keyrings/nvidia-container-toolkit-keyring.gpg] https://#g' \
  | sudo tee /etc/apt/sources.list.d/nvidia-container-toolkit.list
sudo apt update && sudo apt -y install nvidia-container-toolkit
```

모델 파일을 두 VM 모두에 받아 둔다. 이번 측정에는 3B만 쓰고, 0.5B·1.5B는 이후 프로파일링용이다.

```bash
sudo mkdir -p /opt/models && cd /opt/models
for m in 0.5b 1.5b 3b; do
  M=$(echo $m | tr a-z A-Z)
  sudo curl -fLO https://huggingface.co/Qwen/Qwen2.5-${M}-Instruct-GGUF/resolve/main/qwen2.5-${m}-instruct-q4_k_m.gguf
done
ls -lh /opt/models
```

---

## 4. k3s

### 4.1 server (gpu-3070)

```bash
curl -sfL https://get.k3s.io | INSTALL_K3S_EXEC="server --node-ip <IP_3070> --default-runtime nvidia --disable traefik --write-kubeconfig-mode 600" sh -
sudo cat /var/lib/rancher/k3s/server/node-token
mkdir -p ~/.kube && sudo cp /etc/rancher/k3s/k3s.yaml ~/.kube/config && sudo chown $USER ~/.kube/config
```

### 4.2 agent (gpu-3050)

```bash
curl -sfL https://get.k3s.io | K3S_URL=https://<IP_3070>:6443 K3S_TOKEN=<토큰> \
  INSTALL_K3S_EXEC="agent --node-ip <IP_3050> --default-runtime nvidia" sh -
```

### 4.3 확인 (gpu-3070에서)

```bash
kubectl get nodes -o wide                    # 두 노드 Ready
k3s --version                                # 버전 기록
sudo grep -A2 nvidia /var/lib/rancher/k3s/agent/etc/containerd/config.toml   # 두 VM 모두에서 nvidia 런타임 존재
```

`--default-runtime nvidia`를 쓰므로 파드에 `runtimeClassName`을 따로 적지 않는다.

이번 클러스터는 LAN IP를 노드 IP로 쓴다. 1050 Ti를 WireGuard로 붙일 때는 두 노드의 `--node-ip`/`--flannel-iface`를 WireGuard 기준으로 바꿔 k3s를 다시 설치한다. 모델·드라이버·Toolkit은 그대로 쓴다. (격리 가상망으로 구축하는 경우는 `network-build.md` 8장)

---

## 5. 디바이스 플러그인 시분할과 GPU Feature Discovery

gpu-3070에서 실행한다.

```bash
curl -fsSL https://raw.githubusercontent.com/helm/helm/main/scripts/get-helm-3 | bash
helm repo add nvdp https://nvidia.github.io/k8s-device-plugin && helm repo update
helm search repo nvdp/nvidia-device-plugin --versions | head -3      # 최신 안정 버전을 고르고 기록

cat > ts-4.yaml <<'EOF'
version: v1
flags:
  migStrategy: none
sharing:
  timeSlicing:
    renameByDefault: false
    resources:
    - name: nvidia.com/gpu
      replicas: 4
EOF

helm upgrade -i nvdp nvdp/nvidia-device-plugin -n nvidia-device-plugin --create-namespace \
  --version <버전> --set gfd.enabled=true --set-file config.map.config=ts-4.yaml
```

### 확인

```bash
kubectl -n nvidia-device-plugin get pods -o wide              # 노드마다 plugin, gfd가 Running
kubectl get nodes -o custom-columns=NAME:.metadata.name,GPU:.status.allocatable.nvidia\\.com/gpu
#   gpu-3070  4
#   gpu-3050  4
kubectl get nodes -L nvidia.com/gpu.product,nvidia.com/gpu.memory,nvidia.com/gpu.replicas
#   ...-SHARED, 메모리(MiB), 4
```

여기까지 되면 3050·3070 시분할 동작 확인(9주차 항목)이 끝난다. 위 두 출력은 캡처해 둔다.

---

## 6. 측정 준비

### 6.1 이미지 고정

```bash
IMG_TAG=ghcr.io/ggml-org/llama.cpp:server-cuda
sudo k3s crictl pull $IMG_TAG                                  # 두 VM 모두
sudo k3s crictl images --digests | grep llama.cpp              # 다이제스트 기록
export IMG=ghcr.io/ggml-org/llama.cpp@sha256:<다이제스트>
kubectl create namespace infra
```

### 6.2 파드 생성 함수

이 함수는 gpu-3070에서 쓴다. 인자 `fit`에 따라 서버 인자가 달라진다.
- `fit=off`: 약속 A 인자(`-ngl all --fit off`)로 띄운다.
- `fit=default`: `-ngl`과 `--fit`을 빼고 llama.cpp 기본값으로 띄운다.

```bash
mkpod() {   # 이름 노드 컨텍스트 fit(off|default)
  local gpuargs='"-ngl","all","--fit","off",'; [ "$4" = default ] && gpuargs=''
  kubectl apply -f - <<EOF
apiVersion: v1
kind: Pod
metadata: {name: $1, namespace: infra, labels: {app: repro}}
spec:
  restartPolicy: Never
  nodeSelector: {kubernetes.io/hostname: $2}
  containers:
  - name: llama
    image: $IMG
    args: ["-m","/models/qwen2.5-3b-instruct-q4_k_m.gguf","-c","$3","-np","4",$gpuargs"-fa","on","-ub","512","--metrics","--host","0.0.0.0","--port","8080"]
    resources:
      requests: {cpu: 500m, memory: 1Gi, nvidia.com/gpu: 1}
      limits: {memory: 2Gi, nvidia.com/gpu: 1}
    volumeMounts: [{name: models, mountPath: /models, readOnly: true}]
  volumes: [{name: models, hostPath: {path: /opt/models, type: Directory}}]
EOF
}
podip() { kubectl -n infra get pod $1 -o jsonpath='{.status.podIP}'; }
```

`restartPolicy: Never`는 실패한 파드가 재시작 없이 `Error`로 남게 해서 캡처를 쉽게 한다.

### 6.3 부하·측정 스크립트 `measure.py`

이 스크립트는 다음을 측정해 `results.csv`에 한 줄씩 추가한다.
- 동작: 지정한 파드마다 동시 요청 `conc`개(= 슬롯 4)를 `secs`초 동안 계속 보낸다.
- 파드별 처리량(tok/s)
- 요청당 TPOT P50·P95
- 프롬프트 처리 시간 P95
- 실패 수

```python
#!/usr/bin/env python3
import argparse, csv, json, os, statistics, threading, time, urllib.request
ap = argparse.ArgumentParser()
ap.add_argument("--targets", required=True)          # 파드IP,파드IP
ap.add_argument("--label", required=True)
ap.add_argument("--conc", type=int, default=4)
ap.add_argument("--secs", type=int, default=60)
ap.add_argument("--n", type=int, default=128)
ap.add_argument("--out", default="results.csv")
a = ap.parse_args()
PROMPT = "Explain how GPU time-slicing works in Kubernetes, step by step."
rows, lock, stop = [], threading.Lock(), time.time() + a.secs

def worker(ip):
    url = f"http://{ip}:8080/completion"
    body = json.dumps({"prompt": PROMPT, "n_predict": a.n, "ignore_eos": True, "cache_prompt": False}).encode()
    while time.time() < stop:
        try:
            req = urllib.request.Request(url, body, {"Content-Type": "application/json"})
            t = json.load(urllib.request.urlopen(req, timeout=600))["timings"]
            rec = (ip, t["predicted_n"], t["predicted_per_token_ms"], t["prompt_ms"], None)
        except Exception as e:
            rec = (ip, 0, None, None, repr(e))
        with lock:
            rows.append(rec)

ths = [threading.Thread(target=worker, args=(ip,)) for ip in a.targets.split(",") for _ in range(a.conc)]
t0 = time.time(); [t.start() for t in ths]; [t.join() for t in ths]; wall = time.time() - t0

def p(xs, q):
    xs = sorted(xs); return round(xs[min(len(xs) - 1, int(q * len(xs)))], 1) if xs else None

new = not os.path.exists(a.out)
with open(a.out, "a", newline="") as f:
    w = csv.writer(f)
    if new:
        w.writerow(["label", "pod_ip", "requests", "errors", "tok_per_s", "tpot_p50_ms", "tpot_p95_ms", "prompt_p95_ms"])
    for ip in a.targets.split(","):
        r = [x for x in rows if x[0] == ip]; ok = [x for x in r if x[4] is None]
        row = [a.label, ip, len(r), len(r) - len(ok), round(sum(x[1] for x in ok) / wall, 1),
               p([x[2] for x in ok], .5), p([x[2] for x in ok], .95), p([x[3] for x in ok], .95)]
        w.writerow(row); print(row)
```

TPOT 기준값은 SLO의 100 ms이다. 이번 측정은 재현과 경향 확인이 목적이라 구간당 60초로 짧게 잡는다. 본 실험의 워밍업 2분, 측정 10분, 시드 5개 조건과는 별개다.

---

## 7. 측정

순서는 파드를 하나씩 늘려 가는 흐름이다. 각 단계에서 아래 두 명령으로 상태를 캡처한다. `nvidia-smi`는 해당 GPU의 VM에서 실행한다.

```bash
kubectl -n infra get pods -o wide
nvidia-smi --query-compute-apps=pid,used_memory --format=csv; nvidia-smi --query-gpu=memory.used,memory.total --format=csv
```

### 측정 1. 단독 VRAM (v 실측)

```bash
mkpod a70 gpu-3070 4096 off; mkpod a50 gpu-3050 4096 off
kubectl -n infra wait --for=condition=Ready pod/a70 pod/a50 --timeout=300s
kubectl -n infra logs a50 | grep -iE "offloaded|KV buffer|compute buffer"   # 37/37 레이어가 GPU에 올라감
kubectl top pod -n infra                                                    # 파드 호스트 메모리(2 GiB 한도 검증)
```

각 GPU에서 파드 프로세스의 `used_memory`를 v(3B, g, 4096)로 기록한다. 3050에 들어가는 개수를 미리 계산해 둔다.
- 계산식: N = ⌊(6144 − 256) / (v + 128)⌋
- 예상: 3B 4096 기준 v가 약 2.5–3 GiB이므로 N = 2

### 측정 2. F2: GPU 간 단독 성능 차이

```bash
python3 measure.py --label m2_3070_solo --targets $(podip a70)
python3 measure.py --label m2_3050_solo --targets $(podip a50)
```

같은 파드와 같은 부하에서 두 GPU의 tok/s와 TPOT를 비교한다. 칸 1개의 가치가 GPU마다 다르다는 근거가 된다.

### 측정 3. F3: 동거 간섭

```bash
mkpod b70 gpu-3070 4096 off; mkpod b50 gpu-3050 4096 off
kubectl -n infra wait --for=condition=Ready pod/b70 pod/b50 --timeout=300s
python3 measure.py --label m3_3070_x2 --targets $(podip a70),$(podip b70)
python3 measure.py --label m3_3050_x2 --targets $(podip a50),$(podip b50)
```

측정 2와 비교해 파드당 tok/s가 얼마나 떨어지고 TPOT P95가 얼마나 늘었는지 본다. t(m,g,c)와 p(m,g,c)가 동거 구성에 따라 달라진다는 근거가 된다.

### 측정 4. F1: 칸은 남았는데 VRAM 초과

```bash
mkpod c50 gpu-3050 4096 off
kubectl -n infra get pod c50 -w                   # Running 후 Error
kubectl -n infra logs c50 | grep -iE "out of memory|failed to allocate|alloc"
kubectl -n infra describe pod c50 | grep -E "Node:|Reason|Exit Code"
kubectl describe node gpu-3050 | grep -A8 "Allocated resources" | grep nvidia   # nvidia.com/gpu 3/4 사용
```

캡처할 것은 네 가지다.
- 파드가 기본 스케줄러에 의해 gpu-3050에 배치된 사실(`Node:`)
- 노드의 논리 장치가 아직 남아 있는 상태
- CUDA 메모리 할당 실패 로그
- `nvidia-smi`의 메모리 사용량

종료 이유가 `OOMKilled`라면 GPU가 아니라 호스트 메모리 한도(2 GiB)에 걸린 것이다. 이때는 `kubectl top pod`를 확인한다.

측정 1에서 계산한 N이 3 이상이면, 실패가 나올 때까지 같은 방식으로 파드를 하나씩 더 만든다(`d50` …).

### 측정 5. 기본 설정에서는 실패가 성능 저하로 숨는다

```bash
kubectl -n infra delete pod c50
mkpod c50 gpu-3050 4096 default
kubectl -n infra wait --for=condition=Ready pod/c50 --timeout=300s
kubectl -n infra logs c50 | grep -iE "offloaded|fit"          # 37개 중 일부만 GPU
python3 measure.py --label m5_3050_default_offload --targets $(podip c50)
```

이 파드는 OOM 없이 Running 상태가 되지만, 처리량이 측정 2의 3050 단독보다 크게 낮다. "기본 설정에서는 배치가 성공한 것처럼 보이고 성능만 떨어진다"는 근거가 된다.

### 측정 6. 컨텍스트만 바꿔도 초과 (선언값 노후화, S5)

```bash
kubectl -n infra delete pod -l app=repro
mkpod e50 gpu-3050 32768 off; kubectl -n infra wait --for=condition=Ready pod/e50 --timeout=300s
mkpod f50 gpu-3050 32768 off; kubectl -n infra get pod f50 -w
kubectl -n infra logs f50 | grep -iE "out of memory|failed to allocate"
```

측정 1에서 3050에 2개가 들어갔던 3B 파드가 컨텍스트 32768에서는 2개째부터 실패하는지 본다. KV는 약 1 GiB 늘어난다.
- 실패하면: 같은 모델이라도 실행 설정에 따라 VRAM이 달라지므로, 4096 기준으로 선언한 값으로는 배치를 막지 못한다는 근거가 된다.
- 2개가 모두 뜨면: 측정 1의 v와 비교해 늘어난 양을 기록한다. 이 값이 S5 파드 목록을 정하는 기초 자료가 된다.

### 정리

```bash
kubectl -n infra delete pod -l app=repro
```

---

## 8. 결과 정리표

| 측정 | 구성 | 결과 | 발표 근거 |
|---|---|---|---|
| 1 | 3B 단독, 4096 | v(3070) = ___ MiB, v(3050) = ___ MiB, 파드 호스트 메모리 = ___ MiB | 프로파일 v |
| 2 | 3B 단독 | 3070 ___ tok/s·TPOT P95 ___ ms / 3050 ___ tok/s·___ ms | F2 |
| 3 | 3B 2개 동거 | 3070 파드당 ___ tok/s·___ ms / 3050 ___ tok/s·___ ms | F3 |
| 4 | 3050에 3B 3개 | 3번째 파드 CUDA OOM, 논리 장치 3/4 사용 | F1 |
| 5 | 3번째를 기본 설정으로 | GPU 레이어 ___/37, ___ tok/s | 기본 설정의 한계 |
| 6 | 3B 컨텍스트 32768 | 2번째 파드 OOM 여부, v = ___ MiB | 선언 방식의 한계 |

`results.csv`, 캡처, 이미지 다이제스트, k3s·드라이버·플러그인 버전은 인프라 기록에 남긴다. 측정 결과 파일은 `data/`에 둔다(`data/README.md` 참고).
