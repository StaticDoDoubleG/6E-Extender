#!/usr/bin/env python3
"""노트북용 가짜 GPU k3d 클러스터 관리 (표준 라이브러리만 사용).

  python k3d.py up        클러스터 생성 + 가짜 GPU 자원/라벨 등록
  python k3d.py fake      (클러스터가 이미 있을 때) 자원/라벨만 다시 등록
  python k3d.py status    노드별 GPU 자원과 라벨 출력
  python k3d.py down      클러스터 삭제

안전장치: 모든 kubectl 호출에 --context k3d-<이름>을 명시한다.
(실제 GPU 클러스터의 kubeconfig가 있어도 거기에는 아무것도 하지 않는다.)
필요: Docker 실행 중, k3d, kubectl 1.36.x (--subresource 사용)
"""
import argparse
import json
import shutil
import subprocess
import sys
import time
from pathlib import Path

HERE = Path(__file__).resolve().parent
CFG = json.loads((HERE / "gpus.json").read_text(encoding="utf-8"))
NAME = CFG["cluster"]
CTX = f"k3d-{NAME}"


def run(cmd, check=True, capture=False):
    print("$", " ".join(cmd))
    r = subprocess.run(cmd, check=False, text=True, capture_output=capture)
    if check and r.returncode != 0:
        if capture:
            sys.stderr.write((r.stdout or "") + (r.stderr or ""))
        sys.exit(f"실패(종료 코드 {r.returncode}): {' '.join(cmd)}")
    return r


def kubectl(*args, **kw):
    return run(["kubectl", "--context", CTX, *args], **kw)


def need(tool):
    if shutil.which(tool) is None:
        sys.exit(f"'{tool}'을(를) 찾을 수 없습니다. README.md의 준비 항목을 확인하세요.")


def cluster_exists():
    r = run(["k3d", "cluster", "list", "-o", "json"], check=False, capture=True)
    if r.returncode != 0:
        return False
    try:
        return any(c.get("name") == NAME for c in json.loads(r.stdout or "[]"))
    except json.JSONDecodeError:
        return False


def agent_names():
    r = kubectl("get", "nodes", "-o", "name", capture=True)
    names = [n.split("/", 1)[1] for n in r.stdout.split() if "agent" in n]
    return sorted(names)


def fake_gpus():
    nodes = CFG["nodes"]
    agents = agent_names()
    if len(agents) < len(nodes):
        sys.exit(f"에이전트 노드가 {len(agents)}개뿐입니다(필요 {len(nodes)}개).")
    for node, spec in zip(agents, nodes):
        mem, rep = spec["memory"], spec["replicas"]
        kubectl(
            "label", "node", node, "--overwrite",
            f"nvidia.com/gpu.product={spec['product']}",
            f"nvidia.com/gpu.memory={mem}",
            f"nvidia.com/gpu.replicas={rep}",
            f"sim/gpu={spec['gpu']}",
        )
        # 확장 자원은 status 서브리소스를 패치해 등록한다(allocatable은 자동 반영).
        # '/'는 JSON Pointer에서 '~1'로 쓴다.
        vram = mem - CFG["vram_mib_margin"]
        patch = json.dumps([
            {"op": "add", "path": "/status/capacity/nvidia.com~1gpu", "value": str(rep)},
            {"op": "add", "path": "/status/capacity/fdda.io~1vram-mib", "value": str(vram)},
        ])
        kubectl("patch", "node", node, "--subresource=status", "--type=json", "-p", patch)
        # Kubelet이 capacity를 allocatable에 비동기로 반영할 때까지 기다린다.
        # 스케줄러에 GPU 칸이 보이기 전에 준비 완료로 보고하지 않는다.
        deadline = time.monotonic() + 60
        while True:
            result = kubectl("get", "node", node, "-o", "json", capture=True)
            allocatable = json.loads(result.stdout)["status"].get("allocatable", {})
            if allocatable.get("nvidia.com/gpu") == str(rep) and allocatable.get("fdda.io/vram-mib") == str(vram):
                break
            if time.monotonic() >= deadline:
                sys.exit(f"{node}: GPU allocatable 반영이 지연됩니다. 노드 상태를 확인하세요.")
            time.sleep(1)
        print(f"  → {node}: {spec['gpu']} (VRAM {mem} MiB, 칸 {rep}, fdda.io/vram-mib {vram})")


def up(allow_cgroup_v1=False, servers_memory=None, agents_memory=None):
    need("docker"); need("k3d"); need("kubectl")
    if cluster_exists():
        print(f"클러스터 '{NAME}'가 이미 있습니다. 자원/라벨만 다시 등록합니다.")
    else:
        command = ["k3d", "cluster", "create", "--config", str(HERE / "k3d-config.yaml"),
                   "--kubeconfig-switch-context=false"]
        if allow_cgroup_v1:
            command.extend(["--k3s-arg", "--kubelet-arg=fail-cgroupv1=false@server:*",
                            "--k3s-arg", "--kubelet-arg=fail-cgroupv1=false@agent:*"])
        for flag, value in [("--servers-memory", servers_memory), ("--agents-memory", agents_memory)]:
            if value:
                command.extend([flag, value])
        run(command)
    kubectl("wait", "--for=condition=Ready", "node", "--all", "--timeout=180s")
    fake_gpus()
    status()


def status():
    need("kubectl")
    kubectl(
        "get", "nodes",
        "-L", "nvidia.com/gpu.product,nvidia.com/gpu.memory,sim/gpu",
        "-o", "wide",
    )
    kubectl(
        "get", "nodes", "-o",
        r"custom-columns=NAME:.metadata.name,GPU:.status.allocatable.nvidia\.com/gpu,"
        r"VRAM_MIB:.status.allocatable.fdda\.io/vram-mib",
    )


def down():
    need("k3d")
    run(["k3d", "cluster", "delete", NAME])


if __name__ == "__main__":
    cmds = {"up": up, "fake": fake_gpus, "status": status, "down": down}
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("command", choices=cmds)
    parser.add_argument("--allow-cgroup-v1", action="store_true", help="검증용 노드의 cgroup v1 호환 옵션")
    parser.add_argument("--servers-memory", help="서버 노드별 Docker 메모리 상한(예: 2g)")
    parser.add_argument("--agents-memory", help="에이전트 노드별 Docker 메모리 상한(예: 768m)")
    args = parser.parse_args()
    if args.command != "up" and (args.allow_cgroup_v1 or args.servers_memory or args.agents_memory):
        parser.error("클러스터 생성 옵션은 up에만 사용할 수 있습니다.")
    if args.command == "up":
        up(args.allow_cgroup_v1, args.servers_memory, args.agents_memory)
    else:
        cmds[args.command]()
