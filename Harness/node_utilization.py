"""Compute G6 node utilization balance for completed S2 rounds after the run.

Utilization of a node = measured-window throughput (tok/s) / the node's GPU capacity in the round plan.
Throughput counts output tokens of requests that completed with status ok during the measure stage.
The result is written to a separate CSV so summary.csv and round metadata stay untouched.
"""
import argparse
import csv
import json
from pathlib import Path

from core import plan_gpu_capacity

# Kubernetes node name -> profile GPU name used as the key of the plan's GPU capacity.
NODE_GPU = {"gpu-3070": "rtx3070", "gpu-3050": "rtx3050-6g", "gpu-1050ti": "gtx1050ti"}
FIELDS = ("run_id", "config", "seed", "rho", "gpu_set", "util_max_min_ratio",
          "util_rtx3070", "util_rtx3050-6g", "util_gtx1050ti")


def round_utilization(meta, plan, requests):
    capacity, unit = plan_gpu_capacity(plan)
    node_of = {name: state["node"] for name, state in meta["pods"].items() if state and state.get("node")}
    tokens = dict.fromkeys(capacity, 0)
    for row in requests:
        if row["stage"] != "measure" or row["status"] != "ok":
            continue
        gpu = NODE_GPU.get(node_of.get(row["actual_pod"]))
        if gpu not in tokens:
            raise ValueError(f"{meta['run_id']}: request served outside the planned GPUs: {row['actual_pod']}")
        # req/s plans count completed requests; older tok/s plans count output tokens.
        tokens[gpu] += 1 if unit == "req/s" else row["output_tokens"]
    util = {gpu: tokens[gpu] / plan["measure_s"] / capacity[gpu] for gpu in capacity}
    low = min(util.values())
    # A GPU with no completed request makes the ratio unbounded; leave it empty and keep per-GPU values.
    ratio = max(util.values()) / low if low > 0 else None
    return ratio, util


def collect(out):
    rows = []
    for path in sorted((out / "meta").glob("*.json")):
        meta = json.loads(path.read_text(encoding="utf-8"))
        if meta.get("scenario") != "S2" or meta.get("status") != "completed":
            continue
        raw = out / "raw" / meta["run_id"]
        plan = json.loads((raw / "plan.json").read_text(encoding="utf-8"))
        with (raw / "requests.jsonl").open(encoding="utf-8") as source:
            requests = [json.loads(line) for line in source if line.strip()]
        ratio, util = round_utilization(meta, plan, requests)
        row = dict(run_id=meta["run_id"], config=meta["config"], seed=meta["seed"], rho=meta["rho"],
                   gpu_set=f"{len(util)}gpu", util_max_min_ratio=ratio)
        row.update({f"util_{gpu}": value for gpu, value in util.items()})
        rows.append(row)
    return rows


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("out", type=Path, help="Result directory containing meta/ and raw/")
    parser.add_argument("--csv", type=Path, help="Output CSV (default: <out>/utilization.csv)")
    args = parser.parse_args()
    rows = collect(args.out)
    dest = args.csv or args.out / "utilization.csv"
    with dest.open("w", encoding="utf-8", newline="") as target:
        writer = csv.DictWriter(target, FIELDS)
        writer.writeheader()
        for row in rows:
            writer.writerow({k: "" if row.get(k) is None else row[k] for k in FIELDS})
    print(f"{len(rows)} S2 rounds -> {dest}")


if __name__ == "__main__":
    main()
