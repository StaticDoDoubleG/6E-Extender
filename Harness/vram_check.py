"""G2 snapshot: compare profile VRAM predictions with NVML per-process VRAM for Ready Pods in exp.

Run while a round's Pods are serving (e.g. during an S5 measure window). It only reads the cluster:
Pods in the experiment namespace and the in-cluster Prometheus through the API service proxy.
NVML processes carry no Pod identity, so on each node the Ready Pods' predictions and the
llama-server process values are both sorted and paired in order; a node whose counts differ is
reported without pairing. Error = profile prediction - NVML measurement (proposal G2, |error| <= 128 MiB).
"""
import argparse
import datetime
import json
from pathlib import Path
from urllib.parse import quote

from kube_client import kubectl
from node_utilization import NODE_GPU
from run_config import load_run_config
from storage import read_json, write_json

ROOT = Path(__file__).resolve().parent
PROMETHEUS = "/api/v1/namespaces/infra/services/prometheus:9090/proxy/api/v1/query?query="
METRIC = "nvml_process_vram_used_mib"
LIMIT_MIB = 128
MODEL_FILES = {"qwen2.5-0.5b-instruct-q4_k_m.gguf": "qwen2.5-0.5b",
               "qwen2.5-1.5b-instruct-q4_k_m.gguf": "qwen2.5-1.5b",
               "qwen2.5-3b-instruct-q4_k_m.gguf": "qwen2.5-3b"}


def pod_spec(pod):
    """Return (model, ctx) from the serving container arguments (-m, -c / --ctx-size)."""
    container = next(c for c in pod["spec"]["containers"] if c["name"] == "llama")
    args = container.get("args", [])
    flag = "-c" if "-c" in args else "--ctx-size"
    model = MODEL_FILES[Path(args[args.index("-m") + 1]).name]
    return model, int(args[args.index(flag) + 1])


def ready_pods(pods):
    result = []
    for pod in pods:
        status = pod.get("status", {})
        ready = any(c["type"] == "Ready" and c["status"] == "True" for c in status.get("conditions", []))
        node = pod["spec"].get("nodeName")
        if status.get("phase") == "Running" and ready and node:
            model, ctx = pod_spec(pod)
            result.append(dict(name=pod["metadata"]["name"], node=node, model=model, ctx=ctx))
    return result


def predict(profile, model, gpu, ctx):
    values = [r["vram_mib"] for r in profile
              if r["model"] == model and r["gpu"] == gpu and r["ctx"] == ctx and not r["corunners"]]
    return values[0] if values else None


def compare(pods, processes, profile):
    """pods: ready_pods output; processes: {node: [MiB, ...]} of llama-server processes."""
    nodes = {}
    for node in sorted({p["node"] for p in pods} | set(processes)):
        here = [dict(p, predicted_mib=predict(profile, p["model"], NODE_GPU[node], p["ctx"]))
                for p in pods if p["node"] == node]
        measured = sorted(processes.get(node, []))
        entry = dict(pods=len(here), processes=len(measured), measured_mib=measured)
        if len(here) != len(measured) or any(p["predicted_mib"] is None for p in here):
            entry["status"] = "unpaired"
            entry["pod_list"] = here
        else:
            here.sort(key=lambda p: p["predicted_mib"])
            for pod, value in zip(here, measured):
                pod["measured_mib"] = value
                pod["error_mib"] = pod["predicted_mib"] - value
            entry["status"] = "paired"
            entry["pod_list"] = here
        nodes[node] = entry
    errors = [p["error_mib"] for e in nodes.values() if e["status"] == "paired" for p in e["pod_list"]]
    return dict(nodes=nodes, pairs=len(errors),
                max_abs_error_mib=max((abs(e) for e in errors), default=None),
                passed=bool(errors) and all(abs(e) <= LIMIT_MIB for e in errors)
                and all(e["status"] == "paired" for e in nodes.values()))


def nvml_processes(call):
    raw = call("get", "--raw", PROMETHEUS + quote(f'{METRIC}{{process=~".*llama.*"}}'))
    result = json.loads(raw)["data"]["result"]
    processes = {}
    for row in result:
        processes.setdefault(row["metric"]["node"], []).append(float(row["value"][1]))
    return processes


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--run-config", required=True, type=Path)
    parser.add_argument("--profile", type=Path, default=ROOT.parent / "data/profiles/profile.json")
    parser.add_argument("--out", type=Path, help="JSON report path (default: print only)")
    args = parser.parse_args()
    cluster = load_run_config(args.run_config)

    def call(*a):
        return kubectl(cluster.context, *a, kubeconfig=cluster.kubeconfig)

    pods = ready_pods(json.loads(call("-n", cluster.experiment_namespace, "get", "pods", "-o", "json"))["items"])
    report = compare(pods, nvml_processes(call), read_json(args.profile))
    report["taken_at"] = datetime.datetime.now(datetime.timezone.utc).isoformat()
    for node, entry in report["nodes"].items():
        print(f"{node}: {entry['status']} pods={entry['pods']} processes={entry['processes']}")
        for pod in entry["pod_list"]:
            print(f"  {pod['model']} ctx={pod['ctx']} predicted={pod['predicted_mib']} "
                  f"measured={pod.get('measured_mib')} error={pod.get('error_mib')}")
    print(f"G2 snapshot: pairs={report['pairs']} max|error|={report['max_abs_error_mib']} MiB "
          f"passed={report['passed']}")
    if args.out:
        write_json(args.out, report)


if __name__ == "__main__":
    try:
        main()
    except (ValueError, OSError) as exc:
        raise SystemExit(str(exc))
