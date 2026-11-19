#!/usr/bin/env bash
# Switch cluster GPU sharing mode between B1 (uniform replicas=4) and B2 (VRAM-proportional 4/3/2)
# Usage: ./switch-timeslicing-mode.sh b1|b2
# 노드 3 이름이 바뀌면 NODE3 환경변수로 넘긴다: NODE3=<노드 이름> ./switch-timeslicing-mode.sh b2
# 실험 파드가 남아 있으면 전환 중 배치가 꼬이므로 exp가 비어 있을 때만 실행한다.
set -euo pipefail

MODE="${1:-}"
NODE3="${NODE3:-gpu-1050ti}"
SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
NODES=(gpu-3070 gpu-3050 "$NODE3")
NS="nvidia-device-plugin"        # helm release nvdp 설치 네임스페이스
CHART_VERSION="0.20.1"          # 클러스터 설치본과 같은 버전으로 고정

case "$MODE" in
  b1) VALUES="values-b1-uniform.yaml";      EXPECT=(4 4 4) ;;
  b2) VALUES="values-b2-proportional.yaml"; EXPECT=(4 3 2) ;;
  *)  echo "Usage: $0 b1|b2" >&2; exit 1 ;;
esac

for n in "${NODES[@]}"; do kubectl get node "$n" >/dev/null; done

left=$(kubectl -n exp get pods --no-headers 2>/dev/null | wc -l)
if [[ "$left" -ne 0 ]]; then
  echo "exp 네임스페이스에 파드 ${left}개가 남아 있음. 비운 뒤 다시 실행할 것." >&2
  exit 1
fi

if [[ "$MODE" == "b1" ]]; then
  echo "[B1] uniform Time-Slicing (all nodes replicas=4)"
  kubectl label node "${NODES[@]}" nvidia.com/device-plugin.config- 2>/dev/null || true
else
  echo "[B2] VRAM-proportional Time-Slicing (3070=4, 3050=3, node3=2)"
  kubectl label node gpu-3070 nvidia.com/device-plugin.config=rtx3070-4 --overwrite
  kubectl label node gpu-3050 nvidia.com/device-plugin.config=rtx3050-3 --overwrite
  kubectl label node "$NODE3" nvidia.com/device-plugin.config=node3-2 --overwrite
fi

helm repo list 2>/dev/null | grep -q "^nvdp" || helm repo add nvdp https://nvidia.github.io/k8s-device-plugin >/dev/null
helm upgrade -i nvdp nvdp/nvidia-device-plugin -n "$NS" --version "$CHART_VERSION" -f "$SCRIPT_DIR/../device-plugin/$VALUES"
kubectl -n "$NS" rollout status ds/nvdp-nvidia-device-plugin --timeout=120s

# 플러그인이 새 replicas를 kubelet에 다시 등록할 때까지 기다리며 확인 (최대 60초)
for _ in $(seq 1 12); do
  ok=1
  for i in "${!NODES[@]}"; do
    got=$(kubectl get node "${NODES[$i]}" -o jsonpath='{.status.allocatable.nvidia\.com/gpu}')
    [[ "$got" == "${EXPECT[$i]}" ]] || ok=0
  done
  [[ "$ok" -eq 1 ]] && break
  sleep 5
done

kubectl get nodes -o custom-columns="NAME:.metadata.name,PRODUCT:.metadata.labels.nvidia\.com/gpu\.product,REPLICAS_LABEL:.metadata.labels.nvidia\.com/gpu\.replicas,GPU_ALLOC:.status.allocatable.nvidia\.com/gpu"
if [[ "$ok" -ne 1 ]]; then
  echo "allocatable nvidia.com/gpu가 기대값(${EXPECT[*]})과 다름" >&2
  exit 1
fi
echo "[$MODE] 전환 완료"
