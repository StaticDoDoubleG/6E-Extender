"""Live B2 spread and B3 VRAM checks on the local GPU simulator."""
import json
from pathlib import Path
import sys
import time
from uuid import uuid4

HARNESS = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(HARNESS))

from kube_client import delete_run_pods, kubectl
from pod_template import load_pod_template
from round_plan import plan_round
from run_config import load_run_config
from s1_deploy import deploy_s1
from storage import read_json, write_json


def main():
    cluster = load_run_config(HARNESS / "run.k3d.example.json")
    if (cluster.backend, cluster.context, cluster.experiment_namespace) != ("k3d", "k3d-gpu-sim", "exp"):
        raise ValueError("This test requires k3d-gpu-sim/exp")

    def call(*args, **kwargs):
        return kubectl(cluster.context, *args, kubeconfig=cluster.kubeconfig, **kwargs)

    scope = ("-n", cluster.experiment_namespace)
    out = HARNESS / "outputs/k3d-placement" / uuid4().hex
    out.mkdir(parents=True)
    nodes = json.loads(call("get", "nodes", "-o", "json"))["items"]
    key = "fdda.io/vram-mib"
    products = {n["metadata"]["name"]: n["metadata"]["labels"].get("sim/gpu") for n in nodes}
    oversized = 1 + max(int(n["status"]["allocatable"].get(key, 0)) for n in nodes)
    fixture = load_pod_template(HARNESS.parent / "dev/k3d/test-pod.yaml", "exp", "preview")
    fixture["metadata"]["labels"]["model"] = "qwen2.5-3b"
    fixture["spec"]["terminationGracePeriodSeconds"] = 1
    template = out / "fixture.json"
    write_json(template, fixture)
    for baseline in ("b2", "b3"):
        plan = plan_round(cluster, HARNESS / "round.k3d.llama.json", config_override=baseline)
        pod, = plan["pods"]
        pod["template"] = str(template)
        if baseline == "b2":
            plan["pods"].append(dict(pod, name="qwen2.5-3b-2"))
        meta = deploy_s1(out, cluster, plan)
        folder = out / "raw" / meta["run_id"]
        observed = read_json(folder / "pods.json")
        placements = [products[p["spec"]["nodeName"]] for p in observed]
        events = read_json(folder / "events.json")
        scheduled = {e["involvedObject"]["uid"] for e in events if e["reason"] == "Scheduled"
                     and e.get("reportingComponent") == plan["scheduler_name"]}
        if scheduled != {p["metadata"]["uid"] for p in observed}:
            raise ValueError(f"Missing scheduling evidence in {folder}")
        if baseline == "b2" and sorted(placements) != ["rtx3050-6g", "rtx3070"]:
            raise ValueError(f"Unexpected B2 placement: {placements}")
        print(baseline, placements)

    # Reuse the submitted B3 spec, changing only identity and the VRAM quantity.
    manifest, = read_json(folder / "manifest.json")["items"]
    name = "b3-over-" + uuid4().hex
    manifest["metadata"]["name"] = manifest["metadata"]["labels"]["harness-run"] = name
    resources = manifest["spec"]["containers"][0]["resources"]
    print("B3 VRAM request (MiB):", resources["requests"][key], "oversized:", oversized)
    for field in ("requests", "limits"):
        resources[field][key] = str(oversized)
    path = out / "oversized.json"
    write_json(path, manifest)
    try:
        call(*scope, "create", "-f", str(path))
        deadline = time.monotonic() + 60
        while True:
            pod = json.loads(call(*scope, "get", "pod", name, "-o", "json"))
            events = json.loads(call(*scope, "get", "events", "--field-selector",
                                     "involvedObject.uid=" + pod["metadata"]["uid"], "-o", "json"))
            write_json(out / "oversized-pod.json", pod)
            write_json(out / "oversized-events.json", events)
            if pod["spec"].get("nodeName"):
                raise ValueError("Oversized B3 Pod was assigned")
            if any(e["reason"] == "FailedScheduling" and e.get("reportingComponent") == "sched-b3"
                   and "Insufficient " + key in e["message"] for e in events["items"]):
                break
            if time.monotonic() >= deadline:
                raise ValueError("No VRAM rejection event")
            time.sleep(1)
    finally:
        delete_run_pods(call, scope, ("-l", "harness-run=" + name))
    print("PASS", out)


if __name__ == "__main__":
    main()
