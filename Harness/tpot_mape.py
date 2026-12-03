"""Compute G8 for completed S2 rounds after the run.

1. Profile TPOT prediction error: for every Running Pod, the predicted per-request TPOT p(m,g,C)
   (C = models of the other Pods on the same node) is compared with the measured P95 TPOT of its
   measure-stage ok requests. MAPE = mean(|measured - predicted| / measured) per configuration x rho.
   A co-run set missing from the profile uses the proposal fallback: the largest TPOT among valid rows
   with the same model, GPU and number of co-runners.
2. P2 improvement per rho: (B1 violation rate - P2 violation rate) / B1 violation rate on seed means.
Results go to <out>/tpot_mape.csv; summary.csv and metadata are untouched.
"""
import argparse
import collections
import csv
import json
import statistics
from pathlib import Path

from core import plan_gpu_capacity

from node_utilization import NODE_GPU


def p95(values):
    ordered = sorted(values)
    rank = 0.95 * (len(ordered) - 1)
    low = int(rank)
    high = min(low + 1, len(ordered) - 1)
    return ordered[low] + (ordered[high] - ordered[low]) * (rank - low)


def predicted_tpot(rows, model, gpu, corunners, ctx=4096):
    key = sorted(corunners)
    valid = [r for r in rows if r["model"] == model and r["gpu"] == gpu and r["ctx"] == ctx
             and r["tpot_ms"] is not None]
    exact = [r["tpot_ms"] for r in valid if sorted(r["corunners"]) == key]
    if exact:
        return statistics.mean(exact), False
    fallback = [r["tpot_ms"] for r in valid if len(r["corunners"]) == len(key)]
    return (max(fallback), True) if fallback else (None, True)


def round_errors(meta, requests, rows):
    """Return one (pod, predicted, measured, fallback) tuple per Running Pod with measured requests."""
    running = {name: state["node"] for name, state in meta["pods"].items()
               if state and state.get("phase") == "Running" and state.get("node")}
    model_of = {name: meta["planned_pods"][name]["model"] for name in running}
    tpot = collections.defaultdict(list)
    for row in requests:
        if row["stage"] == "measure" and row["status"] == "ok" and row["tpot_ms"] is not None:
            tpot[row["actual_pod"]].append(row["tpot_ms"])
    result = []
    for name, node in running.items():
        if not tpot[name]:
            continue
        others = [model_of[o] for o, n in running.items() if n == node and o != name]
        predicted, fallback = predicted_tpot(rows, model_of[name], NODE_GPU[node], others)
        if predicted is not None:
            result.append((name, predicted, p95(tpot[name]), fallback))
    return result


def collect(out):
    groups = collections.defaultdict(lambda: dict(errors=[], fallback=0, missing=0, violation=[]))
    profiles = {}
    for path in sorted((out / "meta").glob("*.json")):
        meta = json.loads(path.read_text(encoding="utf-8"))
        if meta.get("scenario") != "S2" or meta.get("status") != "completed":
            continue
        raw = out / "raw" / meta["run_id"]
        plan = json.loads((raw / "plan.json").read_text(encoding="utf-8"))
        if plan["profile"] not in profiles:
            profiles[plan["profile"]] = json.loads(Path(plan["profile"]).read_text(encoding="utf-8"))
        with (raw / "requests.jsonl").open(encoding="utf-8") as source:
            requests = [json.loads(line) for line in source if line.strip()]
        group = groups[(meta["config"], f"{len(plan_gpu_capacity(plan)[0])}gpu", meta["rho"])]
        pods = round_errors(meta, requests, profiles[plan["profile"]])
        group["errors"] += [abs(m - p) / m for _, p, m, _ in pods]
        group["fallback"] += sum(f for *_, f in pods)
        group["violation"].append(meta["measurements"]["slo_violation_rate"])
    return groups


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("out", type=Path, help="Result directory containing meta/ and raw/")
    args = parser.parse_args()
    groups = collect(args.out)
    rows = []
    for (config, gpu_set, rho), g in sorted(groups.items()):
        rows.append(dict(config=config, gpu_set=gpu_set, rho=rho, pods=len(g["errors"]), fallback_pods=g["fallback"],
                         tpot_mape=statistics.mean(g["errors"]) if g["errors"] else None,
                         slo_violation_mean=statistics.mean(v for v in g["violation"] if v is not None)))
    b1 = {(r["gpu_set"], r["rho"]): r["slo_violation_mean"] for r in rows if r["config"] == "b1"}
    for r in rows:
        base = b1.get((r["gpu_set"], r["rho"]))
        r["p2_improvement"] = ((base - r["slo_violation_mean"]) / base
                               if r["config"] == "p2" and base else None)
    dest = args.out / "tpot_mape.csv"
    with dest.open("w", encoding="utf-8", newline="") as target:
        writer = csv.DictWriter(target, list(rows[0]))
        writer.writeheader()
        writer.writerows({k: "" if v is None else v for k, v in r.items()} for r in rows)
    all_errors = [e for g in groups.values() for e in g["errors"]]
    print(f"overall TPOT MAPE {statistics.mean(all_errors):.3f} over {len(all_errors)} Pod-rounds -> {dest}")


if __name__ == "__main__":
    main()
