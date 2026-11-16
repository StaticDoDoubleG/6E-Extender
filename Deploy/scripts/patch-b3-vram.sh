#!/usr/bin/env bash
# Patch or remove B3 extended resource (vram-mib) on GPU nodes
# 값은 gpu.memory - 256 MiB (docs/extender-design.md 1장), 키는 Contracts의 vram-mib
# Usage:
#   ./patch-b3-vram.sh apply  [RESOURCE_KEY]   # default RESOURCE_KEY: vram-mib
#   ./patch-b3-vram.sh remove [RESOURCE_KEY]
# 노드 3 이름이 바뀌면 NODE3 환경변수로 넘긴다: NODE3=gpu-1050ti ./patch-b3-vram.sh apply
set -euo pipefail

ACTION="${1:-}"
RES_KEY="${2:-vram-mib}"
NODE3="${NODE3:-gpu-1660s}"
MARGIN_MIB=256
# JSON Pointer escaping: '~' -> '~0', '/' -> '~1'
ESCAPED_KEY="${RES_KEY//\~/~0}"
ESCAPED_KEY="${ESCAPED_KEY//\//~1}"

declare -A NODE_MEM=(
  ["gpu-3070"]="8192"
  ["gpu-3050"]="6144"
  ["$NODE3"]="4096"   # GTX 1050 Ti
)

case "$ACTION" in
  apply|remove) ;;
  *) echo "Usage: $0 apply|remove [RESOURCE_KEY]" >&2; exit 1 ;;
esac

for node in "${!NODE_MEM[@]}"; do
  kubectl get node "$node" >/dev/null   # 없는 노드면 여기서 중단
  if [[ "$ACTION" == "apply" ]]; then
    vram=$(( NODE_MEM[$node] - MARGIN_MIB ))
    echo "Patching $node with $RES_KEY=$vram ..."
    kubectl patch node "$node" --subresource=status --type=json -p "[
      {\"op\": \"add\", \"path\": \"/status/capacity/$ESCAPED_KEY\", \"value\": \"$vram\"}
    ]"
  else
    if kubectl get node "$node" -o json | grep -q "\"$RES_KEY\""; then
      echo "Removing $RES_KEY from $node ..."
      kubectl patch node "$node" --subresource=status --type=json -p "[
        {\"op\": \"remove\", \"path\": \"/status/capacity/$ESCAPED_KEY\"}
      ]"
    else
      echo "$node: $RES_KEY not present, skip"
    fi
  fi
done

# kubelet이 capacity를 allocatable로 반영할 때까지 잠시 걸릴 수 있다
sleep 3
kubectl get nodes -o custom-columns="NAME:.metadata.name,GPU:.status.allocatable.nvidia\.com/gpu,VRAM_EXT:.status.allocatable.${RES_KEY//./\\.}"
