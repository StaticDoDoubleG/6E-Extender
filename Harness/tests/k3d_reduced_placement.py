"""Exercise reduced placement or streaming load with both extender profiles on k3d."""
import argparse
from collections import Counter
from itertools import product
import json
from pathlib import Path
import sys
from uuid import uuid4

HARNESS = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(HARNESS))

from core import validate_seeds
from kube_client import kubectl
from pod_template import load_pod_template
from round_plan import plan_round
from run_config import load_run_config
from s1_deploy import deploy_s1
from s2_load import run_s2
from storage import read_json, write_json


def check_requests(folder, meta):
    trace = read_json(folder / "trace.json")
    rows = [json.loads(line) for line in (folder / "requests.jsonl").read_text().splitlines()]
    if sorted(r["request_id"] for r in rows) != list(range(len(trace))):
        raise ValueError("Saved responses do not cover the arrival trace")
    for row in rows:
        planned = meta["planned_pods"].get(row["actual_pod"], {})
        if (planned.get("name") != row["pod"] or trace[row["request_id"]]["pod"] != row["pod"]
                or row["status"] != "ok" or row["http_status"] != 200 or row["ttft_raw_ms"] is None
                or row["tpot_ms"] != 1):
            raise ValueError(f"Unexpected endpoint or response for request {row['request_id']}")
    per_pod = Counter(r["actual_pod"] for r in rows if r["stage"] == "measure")
    measured = sum(per_pod.values())
    if (set(per_pod) != set(meta["planned_pods"]) or measured != meta["measurements"]["requests"]
            or measured == len(rows)):
        raise ValueError("Measured requests do not cover every Pod or match the round summary")
    return dict(total=len(rows), warmup=len(rows)-measured, measured=measured, measured_per_pod=dict(per_pod))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--stream", action="store_true", help="Run the short S2 streaming workload")
    parser.add_argument("--configs", nargs="+", choices=("p1", "p2"), default=["p1", "p2"])
    parser.add_argument("--seeds", nargs="+", type=int, help="Distinct seeds, one attempt per scheduler and seed")
    args = parser.parse_args()
    if len(set(args.configs)) != len(args.configs):
        parser.error("Duplicate configurations")
    stream = args.stream
    cluster = load_run_config(HARNESS / "run.k3d.example.json")
    if (cluster.backend, cluster.context, cluster.experiment_namespace) != ("k3d", "k3d-gpu-sim", "exp"):
        raise ValueError("Expected k3d-gpu-sim/exp")

    def call(*args):
        return kubectl(cluster.context, *args, kubeconfig=cluster.kubeconfig)

    suite = "k3d-reduced-stream" if stream else "k3d-reduced-placement"
    out = HARNESS / "outputs" / suite / uuid4().hex
    out.mkdir(parents=True)
    settings = read_json(HARNESS / "round.s1.reduced.json")
    seeds = validate_seeds(args.seeds or [settings["seed"]])
    nodes = json.loads(call("get", "nodes", "-o", "json"))["items"]
    settings["backend"] = "k3d"
    if stream:
        settings.update(scenario="S2", warmup_s=2, measure_s=30, rho=0.8)
    settings["allowed_nodes"] = []
    for gpu in settings["gpus"]:
        name, = [n["metadata"]["name"] for n in nodes if n["metadata"]["labels"].get("sim/gpu") == gpu]
        settings["allowed_nodes"].append(name)
    settings["profile"] = str((HARNESS / settings["profile"]).resolve())
    for model, spec in settings["models"].items():
        fixture = load_pod_template(HARNESS.parent / "dev/k3d/test-pod.yaml", "exp", "preview")
        source = load_pod_template(HARNESS / spec["template"], "exp", "preview")
        if stream:
            server = load_pod_template(Path(__file__).with_name("k3d_s2_server.yaml"), "exp", "preview")
            container = fixture["spec"]["containers"][0]
            http = server["spec"]["containers"][0]
            container.update(image=http["image"], readinessProbe=http["readinessProbe"],
                             command=http["command"] + http["args"])
        fixture["spec"]["containers"][0]["args"] = source["spec"]["containers"][0]["args"]
        fixture["metadata"]["labels"]["model"] = model
        fixture["spec"]["terminationGracePeriodSeconds"] = 1
        spec["template"] = model + ".json"
        write_json(out / spec["template"], fixture)
    path = out / "round.json"
    write_json(path, settings)
    metrics = "/api/v1/namespaces/team-sched/services/gpu-extender:http/proxy/metrics"
    summary = {}
    for seed, config in product(seeds, args.configs):
        key = f"{config}-seed-{seed}" if args.seeds else config
        if call("-n", "exp", "get", "pods", "-o", "name"):
            raise ValueError("Reduced placement trial requires an empty exp namespace")
        plan = plan_round(cluster, path, config_override=config, seed_override=seed)
        (out / f"{key}-before.txt").write_text(call("get", "--raw", metrics))
        run_id = config + "-" + uuid4().hex
        try:
            if stream:
                meta = run_s2(out, cluster, plan, 8080, run_id=run_id)
            else:
                meta = deploy_s1(out, cluster, plan, run_id=run_id)
            placements = Counter(p["node"] for p in meta["pods"].values())
            events = read_json(out / "raw" / run_id / "events.json")
            uids = {e["involvedObject"]["uid"] for e in events if e["reason"] == "Scheduled"
                    and e.get("reportingComponent") == plan["scheduler_name"]}
            ready = meta["measurements"]["pods_ready"]
            if ready != 7:
                raise ValueError(f"{ready}/7 Pods Ready; see raw/{run_id}/events.json")
            if (set(placements) - set(settings["allowed_nodes"])
                    or uids != {p["uid"] for p in meta["pods"].values()} or meta["cleanup"] != "verified_absent"):
                raise ValueError("Placement, scheduler events or cleanup did not match the reduced round")
            summary[key] = dict(run_id=run_id, status="passed", placements=dict(placements))
            if stream:
                summary[key]["requests"] = check_requests(out / "raw" / run_id, meta)
        except ValueError as exc:
            summary[key] = dict(run_id=run_id, status="failed", error=str(exc))
        saved = read_json(out / "meta" / (run_id + ".json"))
        row = summary[key]
        row.update(config=config, seed=seed, ready=saved["measurements"]["pods_ready"], cleanup=saved["cleanup"])
        pending = {name for name, pod in saved["pods"].items() if pod and not pod["node"]}
        event_file = out / "raw" / run_id / "events.json"
        row["unassigned"] = {name: sorted({e["message"] for e in read_json(event_file)
                                          if e["involvedObject"]["name"] == name and e["reason"] == "FailedScheduling"})
                             if event_file.exists() else [] for name in sorted(pending)}
        (out / f"{key}-after.txt").write_text(call("get", "--raw", metrics))
        write_json(out / "summary.json", summary)
        print(f"{key}: {row['ready']}/7 Ready, {row['status']}, {row['cleanup']}", flush=True)
    rates = {}
    for config in args.configs:
        trials = [row for row in summary.values() if row["config"] == config]
        placed = sum(row["ready"] == 7 for row in trials)
        rates[config] = dict(attempts=len(trials), all_ready=placed, all_ready_rate=placed / len(trials),
                             passed=sum(row["status"] == "passed" for row in trials))
    write_json(out / "first-attempts.json", rates)
    print(json.dumps(summary, indent=2))
    return int(any(row["status"] != "passed" for row in summary.values()))


if __name__ == "__main__":
    sys.exit(main())
