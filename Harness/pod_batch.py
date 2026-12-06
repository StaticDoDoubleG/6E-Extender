"""Submit, observe and clean up a batch of experiment Pods."""

import json
import re
import time

import extender_metrics
from kube_client import delete_run_pods, kubectl
from storage import read_json, timestamp, write_json

PERFORMANCE_FIELDS = ("cuda_oom", "requests", "slo_violation_rate", "ttft_p95_ms",
                      "tpot_p95_ms", "util_max_min_ratio", "extender_p95_ms")


def pod_observation(pod):
    status = pod.get("status", {})
    conditions = {c["type"]: c for c in status.get("conditions", [])}
    scheduled = conditions.get("PodScheduled", {})
    readiness = conditions.get("Ready", {}).get("status")
    containers = status.get("containerStatuses", [])
    return dict(uid=pod["metadata"]["uid"], phase=status.get("phase"),
                node=pod["spec"].get("nodeName"),
                ready={"True": True, "False": False}.get(readiness),
                scheduled=scheduled.get("status"), reason=scheduled.get("reason"),
                message=scheduled.get("message"),
                restarts=sum(c["restartCount"] for c in containers) if containers else None)


def snapshot(call, selector, folder, meta, expected):
    pods = json.loads(call("get", "pods", *selector, "-o", "json"))["items"]
    write_json(folder / "pods.json", pods)
    rows = {p["metadata"]["name"]: pod_observation(p) for p in pods}
    if rows.keys() - expected.keys():
        raise ValueError("Unexpected Pod in run label selection")
    meta["pods"] = {name: rows.get(name) for name in expected}
    if meta.get("scenario") in ("S3", "S5"):
        for name, row in rows.items():
            if row["phase"] == "Running":
                meta.setdefault("ever_running", {})[name] = True
            if row["ready"] and row["phase"] == "Running":
                meta.setdefault("ever_ready", {})[name] = True
    metrics = meta["measurements"]
    metrics.update(pods_seen=len(rows), pods_running=sum(r["phase"] == "Running" for r in rows.values()),
                   pods_ready=sum(r["ready"] is True for r in rows.values()))
    metrics["restarts"] = (sum(r["restarts"] for r in rows.values())
                           if rows.keys() == expected.keys() and
                           all(r["restarts"] is not None for r in rows.values()) else None)
    meta["observed_at"] = timestamp()
    for name, target in expected.items():
        row = rows.get(name)
        if not row:
            return False
        if target == "ready":
            if not (row["ready"] and row["phase"] == "Running" and row["node"]):
                return False
        elif not (row["phase"] == "Pending" and row["node"] is None and row["scheduled"] == "False"
                  and row["reason"] == "Unschedulable" and "Insufficient nvidia.com/gpu" in (row["message"] or "")):
            return False
    return True


def startup_observation(state, evidence):
    if not state:
        return {"reason": "pod_not_observed"}
    containers = {name: c["state"] for name, c in evidence.get("containers", {}).items()}
    return dict(phase=state["phase"], scheduling_reason=state.get("reason"),
                scheduling_message=state.get("message"), container_states=containers)


def confirmed_placement_failure(row, scheduler, cuda_oom):
    if row["reason"] != "Unschedulable":
        return cuda_oom
    message = row.get("message") or ""
    if scheduler in ("sched-p1", "sched-p2"):
        codes = set(re.findall(r"\[fdda:([^\]]+)\]", message))
        blockers = ("existing reservation restricts", "performance profile unavailable",
                    "no VRAM measurement or bracketing measurements", "GPU node metadata unavailable")
        if codes - {"capacity", "gpu_slots"} or any(reason in message for reason in blockers):
            return False
        if codes or "GPU node unavailable or slots occupied by confirmed placements or reservations" in message:
            return True
        if re.search(r"\brequires \d+ MiB including existing pods and margins, GPU budget \d+ MiB\b", message):
            return True
    return cuda_oom or any(reason in message for reason in
                           ("Insufficient nvidia.com/gpu", "Insufficient fdda.io/vram-mib"))


def record_s1_outcome(folder, meta, timed_out):
    evidence = meta.get("oom_evidence", {})
    if timed_out:
        if not evidence.get("file"):
            meta["errors"].append("Missing S1 OOM evidence")
            return
        records = read_json(folder / evidence["file"])["pods"]
        explained = []
        for name, row in meta["pods"].items():
            record = records.get(name, {})
            if not row or record.get("uid") != row["uid"]:
                explained.append(False)
                continue
            if row and row["ready"] is True:
                if record["issues"]:
                    explained.append(False)
                continue
            logs = records.get(name, {}).get("containers", {})
            cuda = any(log.get("matching_lines") for c in logs.values() for log in c["logs"].values())
            explained.append(confirmed_placement_failure(row, meta.get("scheduler_name"), cuda))
        if explained and all(explained):
            meta["placement_outcome"] = "observed_failure"
        else:
            meta["errors"].append("Readiness deadline expired without a confirmed placement outcome")
    elif not evidence.get("complete"):
        meta["errors"].append("Incomplete S1 OOM evidence")
    else:
        meta["placement_outcome"] = "ready"


def release_gates(call, selector, manifests):
    """Remove scheduling gates in manifest order once every gated Pod exists."""
    gated = [m["metadata"]["name"] for m in manifests if m["spec"].get("schedulingGates")]
    if not gated:
        return
    for _ in range(30):
        pods = json.loads(call("get", "pods", *selector, "-o", "json"))["items"]
        if set(gated) <= {p["metadata"]["name"] for p in pods}:
            break
        time.sleep(1)
    else:
        raise ValueError("Gated Pods were not all observed within 30 attempts")
    for name in gated:
        call("patch", "pod", name, "--type=json", "-p", '[{"op":"remove","path":"/spec/schedulingGates"}]')


def deploy_batch(out, manifests, expected, meta, run_config, prepare=None, plan=None, workload=None):
    run_id, namespace, context = meta["run_id"], meta["namespace"], meta["context"]
    folder = out / "raw" / run_id
    folder.mkdir(parents=True)
    meta_path = out / "meta" / (run_id + ".json")
    meta_path.parent.mkdir(parents=True, exist_ok=True)
    scope = ("-n", namespace)
    selector = ("-l", "harness-run=" + run_id)
    if plan is not None:
        write_json(folder / "plan.json", plan)
    manifest_path = folder / "manifest.json"
    write_json(manifest_path, dict(apiVersion="v1", kind="List", items=manifests))
    write_json(meta_path, meta)
    print(f"Deployment run: {meta_path}", flush=True)

    def call(*args, **kwargs):
        return kubectl(context, *args, kubeconfig=run_config.kubeconfig if run_config else None, **kwargs)

    def scoped(*args):
        return call(*scope, *args)

    timed_out = False
    attempted = False
    before_metrics = None
    try:
        if prepare:
            prepare(call, folder)
        if (plan and meta["backend"] == "real_gpu" and meta["config"] in ("p1", "p2")
                and ((plan.get("s1_matrix") and meta["scenario"] == "S1")
                     or (plan.get("s2_matrix") and meta["scenario"] == "S2")
                     or meta["scenario"] in ("S3", "S5"))):
            before_metrics = extender_metrics.snapshot(call, folder, "before")
        attempted = True
        scoped("create", "-f", str(manifest_path))
        release_gates(scoped, selector, manifests)
        deadline = time.monotonic() + 120
        while not snapshot(scoped, selector, folder, meta, expected):
            if time.monotonic() >= deadline:
                if plan and plan.get("s1_matrix"):
                    timed_out = True
                    break
                if workload is not None:
                    break
                raise ValueError("Expected Pod conditions not observed within 120s")
            time.sleep(2)
        if workload is not None:
            workload(folder, meta, call, scope)
            snapshot(scoped, selector, folder, meta, expected)
    except (OSError, ValueError, KeyError, KeyboardInterrupt) as exc:
        meta["errors"].append(str(exc) or type(exc).__name__)
    finally:
        if attempted:
            if meta["result_kind"] in ("s1_deployment", "s3_load", "s5_load"):
                from oom_evidence import collect_oom
                try:
                    collect_oom(scoped, folder, meta)
                except (OSError, ValueError, KeyError, KeyboardInterrupt) as exc:
                    meta["oom_evidence"] = dict(complete=False, error=str(exc) or type(exc).__name__)
            try:
                if meta["errors"]:
                    snapshot(scoped, selector, folder, meta, expected)
                if meta.get("scenario") == "S3" and meta.get("oom_evidence", {}).get("file"):
                    from s3_load import merge_retired_evidence
                    merge_retired_evidence(folder, meta)
                events = []
                for row in meta["pods"].values():
                    if row:
                        result = scoped("get", "events", "--field-selector",
                                        "involvedObject.uid=" + row["uid"], "-o", "json")
                        events.extend(json.loads(result)["items"])
                write_json(folder / "events.json", events)
            except (OSError, ValueError, KeyError, KeyboardInterrupt) as exc:
                meta["errors"].append(str(exc) or type(exc).__name__)
            finally:
                try:
                    delete_run_pods(call, scope, selector)
                    meta["cleanup"] = "verified_absent"
                except (OSError, ValueError, KeyboardInterrupt) as exc:
                    meta["cleanup"] = "unverified"
                    meta["errors"].append(str(exc) or type(exc).__name__)
        if meta.get("scenario") in ("S3", "S5"):
            meta["pods"].update(meta.get("retired_pods", {}))
            if plan and meta["scenario"] == "S5" and meta["config"] == "b3":
                from scenario_plan import observed_b3_placement
                meta["observed_b3_placement"] = observed_b3_placement(plan, meta)
            meta["pods_planned"] = len(meta["planned_pods"])
            history = meta.get("ever_ready", {})
            for name, state in meta["pods"].items():
                if state and state["ready"] and state["phase"] == "Running":
                    history[name] = True
            meta["ever_ready"] = {name: history.get(name, False) for name in meta["planned_pods"]}
            meta["measurements"]["pods_ever_ready"] = sum(meta["ever_ready"].values())
            meta["ever_running"] = {name: meta.get("ever_running", {}).get(name, False)
                                   for name in meta["planned_pods"]}
            meta["measurements"]["pods_ever_running"] = sum(meta["ever_running"].values())
            report_path = folder / "oom" / "evidence.json"
            records = read_json(report_path)["pods"] if report_path.exists() else {}
            meta["startup_observations"] = {
                name: startup_observation(state, records.get(name, {}))
                for name, state in meta["pods"].items() if not meta["ever_ready"].get(name)
            }
        if before_metrics is not None and meta["cleanup"] == "verified_absent":
            try:
                after_metrics = extender_metrics.snapshot(call, folder, "after")
                extender_metrics.record_processing(meta, before_metrics, after_metrics)
            except (OSError, ValueError, KeyboardInterrupt) as exc:
                meta["errors"].append(f"Extender end-of-round check failed: {exc}")
        if plan and plan.get("s1_matrix") and not meta["errors"]:
            try:
                record_s1_outcome(folder, meta, timed_out)
            except (OSError, ValueError, KeyError) as exc:
                meta["errors"].append(f"Cannot classify S1 observation: {exc}")
        meta.update(status="failed" if meta["errors"] else "completed", finished_at=timestamp())
        if meta.get("scenario") == "S3":
            from s3_load import assess_g1
            # The final snapshot may be missing even though a deleted Pod's
            # logs and terminal state have already been written successfully.
            for name, relative in meta.get("retired_evidence", {}).items():
                if name not in records:
                    try:
                        records[name] = read_json(folder / relative)["pods"][name]
                    except (OSError, ValueError, KeyError) as exc:
                        records[name] = {"issues": [str(exc)]}
            meta["g1"] = assess_g1(plan, meta, records)
        if meta.get("scenario") == "S5":
            from s5_outcome import assess_round
            meta["g3"] = assess_round(meta, records)
        write_json(meta_path, meta)
    if meta["errors"]:
        raise ValueError(f"{meta_path}: " + " | ".join(meta["errors"]))
    return meta
