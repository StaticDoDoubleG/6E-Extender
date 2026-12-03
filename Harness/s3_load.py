"""Apply the S3 membership schedule while the evaluation PC sends open-loop load."""
from concurrent.futures import ThreadPoolExecutor
from contextlib import ExitStack
import json
from pathlib import Path
import re
from threading import Event
import time

from extender_metrics import METRICS
from model_request import forward_pod
from node_rtt import measure_node
from oom_evidence import collect_oom
from pod_batch import pod_observation
from s1_deploy import deploy_round, render_round_pod
from s2_load import dispatch
from scenario_plan import choose_target, churn_trace
from storage import read_json, write_json


def startup_outcome(state, containers, running, ready, retired):
    if running and ready:
        return "running_observed", None
    # Pending, image pull retries and a missing Ready observation alone are
    # insufficient to establish a terminal startup failure.
    for container in containers.values():
        ended = container["state"].get("terminated", {})
        reason = ended.get("reason")
        if reason in ("ContainerCannotRun", "StartError"):
            return "confirmed_start_failure", reason
        if (not running and state.get("phase") == "Failed" and ended.get("exitCode", 0) != 0
                and reason not in ("ContainerStatusUnknown", "Unknown")):
            return "confirmed_start_failure", reason or f"exit {ended['exitCode']}"
    if running:
        return "running_observed", None
    if retired and state.get("uid"):
        return "deleted_before_running_observed", None
    return "insufficient_evidence", None


def assess_g1(plan, meta, records):
    """Assess a single round using Pod identity, observed phase and pre-deletion evidence."""
    expected = len(plan["pods"]) + sum(e["action"] == "create" for e in plan["events"])
    outcomes = {}
    observed_oom = 0
    oom_complete = meta.get("oom_evidence", {}).get("complete") is True
    for name in meta["planned_pods"]:
        state = meta["pods"].get(name) or {}
        evidence = records.get(name, {})
        if not state.get("uid") or evidence.get("uid") != state["uid"]:
            evidence = {}
        containers = evidence.get("containers", {})
        pod_oom_complete = bool(containers) and not evidence.get("issues")
        oom_complete = oom_complete and pod_oom_complete
        oom = sum(bool(log["matching_lines"]) for container in containers.values()
                  for log in container["logs"].values())
        observed_oom += oom
        result, reason = startup_outcome(state, containers, meta["ever_running"].get(name, False),
                                         meta.get("ever_ready", {}).get(name, False),
                                         name in meta.get("retired_pods", {}))
        outcomes[name] = dict(uid=state.get("uid"), outcome=result, reason=reason,
                              oom_evidence_complete=pod_oom_complete,
                              observed_cuda_oom_instances=oom if containers else None)

    reasons = []
    if observed_oom:
        reasons.append("cuda_oom_observed")
    if any(p["outcome"] == "confirmed_start_failure" for p in outcomes.values()):
        reasons.append("confirmed_start_failure")
    if meta["config"] not in ("p1", "p2"):
        verdict = "not_applicable"
    elif reasons:
        verdict = "failed"
    else:
        if meta["status"] != "completed" or len(outcomes) != expected:
            reasons.append("incomplete_round")
        if not all(p["outcome"] == "running_observed" for p in outcomes.values()):
            reasons.append("running_not_observed")
        if not oom_complete or meta["measurements"].get("cuda_oom") != 0:
            reasons.append("incomplete_oom_evidence")
        verdict = "inconclusive" if reasons else "passed"
    return dict(status=verdict, reasons=reasons, expected_pods=expected, pods=outcomes)


def merge_retired_evidence(folder, meta):
    path = folder / "oom/evidence.json"
    report = read_json(path)
    pods_path = folder / "pods.json"
    snapshots = {p["metadata"]["name"]: p for p in read_json(pods_path)} if pods_path.exists() else {}
    for name, relative in meta.get("retired_evidence", {}).items():
        if name in report["pods"]:
            continue
        retired = read_json(folder / relative)
        snapshots[name] = read_json((folder / relative).parents[1] / "pod.json")
        if report["pods"].keys() & retired["pods"].keys():
            raise ValueError("Duplicate Pod in S3 OOM evidence")
        for pod in retired["pods"].values():
            for container in pod["containers"].values():
                for log in container["logs"].values():
                    log["file"] = "../" + relative.rsplit("/", 1)[0] + "/" + log["file"]
        report["pods"].update(retired["pods"])
        report["complete"] &= retired["complete"]
        report["observed_cuda_oom_instances"] += retired["observed_cuda_oom_instances"]
    write_json(pods_path, list(snapshots.values()))
    write_json(path, report)
    meta["oom_evidence"].update(complete=report["complete"],
                                observed_cuda_oom_instances=report["observed_cuda_oom_instances"])
    meta["measurements"]["cuda_oom"] = report["observed_cuda_oom_instances"] if report["complete"] else None


def verify_release(call, scoped, selector, plan, meta, node, profile):
    """Reconcile this node's aggregate ledger MiB with its surviving bound Pods."""
    gpu = plan["node_gpus"][node]
    deadline = time.monotonic() + 60
    while True:
        pods = json.loads(scoped("get", "pods", "-l", selector, "-o", "json"))["items"]
        expected = 0
        for obj in pods:
            if obj["spec"].get("nodeName") == node:
                pod = meta["planned_pods"][obj["metadata"]["name"]]
                expected += profile[gpu, pod["model"], pod["ctx"]]
        metrics = call("get", "--raw", METRICS)
        if "extender_ready 1" not in metrics.splitlines():
            raise ValueError("Extender unavailable while checking S3 release")
        used = re.search(r'^extender_ledger_vram_mib\{node="' + re.escape(node) + r'"\} (\d+)$',
                         metrics, re.MULTILINE)
        actual = int(used[1]) if used else 0
        if actual == expected:
            return dict(node=node, expected_mib=expected, observed_mib=actual)
        if time.monotonic() >= deadline:
            raise ValueError(f"S3 release on {node}: ledger={actual}, surviving Pods={expected} MiB")
        time.sleep(1)


def run_s3(out, cluster, plan, port, targets=None, *, run_id=None):
    trace = churn_trace(plan)
    profile = {(r["gpu"], r["model"], r["ctx"]): r["vram_mib"]
               for r in read_json(Path(plan["profile"])) if not r["corunners"]}

    def workload(folder, meta, call, scope):
        def scoped(*args, **kwargs):
            return call(*scope, *args, **kwargs)

        selector = "harness-run=" + meta["run_id"]
        names = {p["name"]: n for n, p in meta["planned_pods"].items()}
        for index, event in enumerate(plan["events"]):
            if event["action"] == "create":
                names[event["pod"]["name"]] = f"{meta['run_id']}-arrival-{index + 1}"

        unavailable = dict(status="not_running", error="Pod not Ready at request time")
        endpoints = {key: (name, None, None, unavailable) for key, name in names.items()}
        nodes = {}
        rtts = meta["node_rtt"] = {}
        history = meta.setdefault("ever_ready", {})
        running = meta.setdefault("ever_running", {})
        retired = meta["retired_pods"] = {}
        evidence = meta["retired_evidence"] = {}
        events = []
        write_json(folder / "trace.json", trace)
        stop = Event()

        rates = plan["requests_per_second"]

        def route(event):
            return choose_target(rates, event["route_quantile"])

        with ExitStack() as stack, ThreadPoolExecutor(1) as sender:
            forwards = {}

            def refresh():
                pods = json.loads(scoped("get", "pods", "-l", selector, "-o", "json"))["items"]
                states = {p["metadata"]["name"]: pod_observation(p) for p in pods}
                for name in meta["expected"]:
                    state = states.get(name)
                    pod = meta["planned_pods"][name]
                    key = pod["name"]
                    if state and state["phase"] == "Running":
                        running[name] = True
                    if state and state["node"]:
                        nodes[name] = state["node"]
                    if not state or not (state["ready"] and state["phase"] == "Running"):
                        endpoints[key] = (name, None, None, unavailable)
                        if name in forwards:
                            forwards.pop(name).close()
                    elif name not in forwards:
                        history[name] = True
                        node = nodes[name]
                        if targets and node not in rtts:
                            rtts[node] = measure_node(call, scope, name, targets)
                        rtt = rtts.get(node, {}).get("median_ms")
                        local = stack.enter_context(ExitStack())
                        try:
                            local_port = local.enter_context(forward_pod(cluster, name, port))
                        except (ValueError, OSError) as exc:
                            endpoints[key] = (name, None, rtt, dict(status="failed", error=str(exc)))
                        else:
                            forwards[name] = local
                            endpoints[key] = (name, local_port, rtt, None)
                meta["pods"].update(states)

            refresh()
            start = time.monotonic()
            future = sender.submit(dispatch, plan, trace, endpoints, folder, start=start, stop=stop, nodes=nodes, select_pod=route)
            index = 0
            try:
                while index < len(plan["events"]) or not future.done():
                    if future.done():
                        future.result()
                    now = time.monotonic() - start
                    if index == len(plan["events"]) or plan["events"][index]["at_s"] > now:
                        refresh()
                        delay = plan["events"][index]["at_s"] - (time.monotonic() - start) if index < len(plan["events"]) else 1
                        time.sleep(max(0, min(1, delay)))
                        continue
                    event = plan["events"][index]
                    pod = event["pod"]
                    name = names[pod["name"]]
                    step = folder / f"event-{index + 1:02d}"
                    step.mkdir()
                    entry = dict(action=event["action"], name=name, scheduled_s=event["at_s"], started_s=now)
                    events.append(entry)
                    write_json(folder / "lifecycle.json", events)
                    if event["action"] == "create":
                        manifest = render_round_pod(cluster, plan, pod, meta["run_id"], name,
                                                    event["requests_per_second"][pod["name"]])
                        write_json(step / "manifest.json", manifest)
                        meta["planned_pods"][name] = pod
                        meta["expected"][name] = "ready"
                        scoped("create", "-f", str(step / "manifest.json"))
                        rates = event["requests_per_second"]
                        entry["membership_changed_s"] = time.monotonic() - start
                    else:
                        obj = json.loads(scoped("get", "pod", name, "-o", "json"))
                        state = pod_observation(obj)
                        write_json(step / "pod.json", obj)
                        entry.update(uid=state["uid"], node=state["node"])
                        history[name] = bool(history.get(name) or state["ready"])
                        if state["phase"] == "Running":
                            running[name] = True
                        archive = dict(run_id=meta["run_id"], expected={name: "ready"},
                                       measurements={}, backend=meta["backend"])
                        collect_oom(scoped, step, archive)
                        evidence[name] = f"{step.name}/oom/evidence.json"
                        kube_events = scoped("get", "events", "--field-selector",
                                             "involvedObject.uid=" + state["uid"], "-o", "json")
                        write_json(step / "events.json", json.loads(kube_events))
                        scoped("delete", "pod", name, "--wait=true", "--timeout=60s", timeout=70)
                        rates = event["requests_per_second"]
                        entry["membership_changed_s"] = time.monotonic() - start
                        retired[name] = state
                        del meta["expected"][name]
                        endpoints[pod["name"]] = (name, None, None, unavailable)
                        if name in forwards:
                            forwards.pop(name).close()
                        if plan["config"] in ("p1", "p2"):
                            affected = [state["node"]] if state["node"] else plan["allowed_nodes"]
                            entry["ledger_release"] = [
                                verify_release(call, scoped, selector, plan, meta, node, profile)
                                for node in affected
                            ]
                    if entry["membership_changed_s"] >= plan["warmup_s"] + plan["measure_s"]:
                        raise ValueError("S3 lifecycle exceeded the planned load interval")
                    refresh()
                    entry["finished_s"] = time.monotonic() - start
                    write_json(folder / "lifecycle.json", events)
                    index += 1
                meta["measurements"].update(future.result())
            finally:
                stop.set()
    return deploy_round(out, cluster, plan, workload, run_id=run_id)
