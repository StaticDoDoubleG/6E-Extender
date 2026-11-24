"""Run a configuration/seed matrix, checkpointing each attempted round."""
from pathlib import Path
import re
from uuid import uuid4

from core import CONFIGS, validate_seeds
from kube_client import delete_run_pods, kubectl
from round_plan import plan_round, plans_for_fingerprint
from round_summary import aggregate
from s1_deploy import deploy_s1
from s2_load import run_s2
from storage import digest, file_hash, output_lock, read_json, timestamp, write_json


def recover(out, cluster, run_id):
    path = out / "meta" / (run_id + ".json")
    meta = read_json(path) if path.exists() else None
    if meta and meta["run_id"] != run_id:
        raise ValueError(f"Round metadata mismatch: {path}")
    if meta and meta["cleanup"] == "verified_absent":
        return meta["status"] == "completed"

    def call(*args, **kwargs):
        return kubectl(cluster.context, *args, kubeconfig=cluster.kubeconfig, **kwargs)

    delete_run_pods(call, ("-n", cluster.experiment_namespace), ("-l", "harness-run=" + run_id))
    if meta:
        meta.update(status="failed", cleanup="verified_absent", finished_at=timestamp())
        meta["errors"].append("Recovered an interrupted series round")
        write_json(path, meta)
    return False


def run_series(out, cluster, settings, name, configs, seeds, port=None, targets=None, *, s1_matrix=False,
               before_round=None, s2_matrix=False, rho=None):
    if not re.fullmatch(r"[a-z0-9][a-z0-9-]{0,62}", name):
        raise ValueError("Use 1..63 lowercase letters, digits and hyphens for --series-id")
    validate_seeds(seeds)
    if not configs or len(set(configs)) != len(configs) or set(configs) - set(CONFIGS):
        raise ValueError("Expected distinct experiment configurations")
    with output_lock(out / "series") as folder:
        # Only pass S2 matrix options when set so existing callers and fingerprints stay unchanged.
        extra = {**({"s2_matrix": True} if s2_matrix else {}), **({"rho_override": rho} if rho is not None else {})}
        plans = [plan_round(cluster, settings, config_override=config, seed_override=seed, s1_matrix=s1_matrix, **extra)
                 for config in configs for seed in seeds]
        scenario = plans[0]["scenario"]
        if scenario != "S1" and not port:
            raise ValueError(f"{scenario} series requires --http-port")
        if scenario == "S1" and (port or targets):
            raise ValueError("HTTP and RTT options apply to S2")
        templates = {p["template"] for plan in plans for p in plan["pods"]}
        fingerprint = digest(dict(plans=plans_for_fingerprint(plans), port=port, targets=targets,
                                  kubeconfig=str(cluster.kubeconfig),
                                  templates={p: file_hash(Path(p)) for p in templates}))
        path = folder / (name + ".json")
        state = read_json(path) if path.exists() else dict(fingerprint=fingerprint, rounds={})
        if state["fingerprint"] != fingerprint:
            raise ValueError(f"Series inputs changed: use a new --series-id ({path})")
        for plan in plans:
            key = f"{plan['config']}-seed-{plan['seed']}"
            attempts = state["rounds"].setdefault(key, [])
            if attempts and recover(out, cluster, attempts[-1]):
                continue
            if before_round:
                before_round()
            run_id = scenario.lower() + "-" + uuid4().hex
            attempts.append(run_id)
            write_json(path, state)
            if scenario == "S1":
                result = deploy_s1(out, cluster, plan, run_id=run_id)
            elif scenario == "S3":
                from s3_load import run_s3
                result = run_s3(out, cluster, plan, port, targets, run_id=run_id)
            else:
                result = run_s2(out, cluster, plan, port, targets, run_id=run_id)
            if result["status"] != "completed" or result["cleanup"] != "verified_absent":
                raise ValueError(f"Round incomplete: {run_id}")
        return dict(series=str(path), rounds=len(plans), summary=aggregate(out))
