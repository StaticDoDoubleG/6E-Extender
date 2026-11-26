"""Run a seeded open-loop S2 workload from the evaluation PC."""
from concurrent.futures import ThreadPoolExecutor, as_completed, wait
from contextlib import ExitStack
import json
import os
import random
from threading import Event
import time

from core import arrival_trace, request_summary
from model_request import completion, forward_pod
from node_rtt import measure_node
from pod_batch import snapshot
from s1_deploy import deploy_round
from storage import write_json


READINESS_POLL_S = 2


def concurrency_limit(plan=None, timeout_s=30, headroom=2):
    """Open-loop load must not drop requests to healthy Pods while requests to an overloaded Pod
    wait for the 30 s client timeout, so size the pool for every request that can be in flight.
    HARNESS_LOAD_WORKERS overrides the size; without a plan the floor of 64 is returned."""
    override = os.environ.get("HARNESS_LOAD_WORKERS")
    if override is not None:
        workers = int(override)
        if workers < 1:
            raise ValueError("HARNESS_LOAD_WORKERS must be positive")
        return workers
    if plan is None:
        return 64
    rate = sum(plan["requests_per_second"].values())
    return max(64, int(rate * timeout_s * headroom) + 1)


def dispatch(plan, trace, endpoints, folder, workers=None, *, start=None, stop=None, nodes=None, select_pod=None):
    workers = concurrency_limit(plan) if workers is None else workers
    measured = []
    pending = {}
    duration = plan["warmup_s"] + plan["measure_s"]

    def send(event, port, rtt, request_id):
        rng = random.Random(f"prompt:{plan['seed']}:{request_id}")
        # Qwen accepts token IDs directly. Use ordinary vocabulary IDs.
        body = dict(prompt=[rng.randrange(1000, 10000) for _ in range(event["input_tokens"])],
                    n_predict=event["output_tokens"], ignore_eos=True, stream=True, cache_prompt=False)
        sent_at = time.monotonic() - start
        return dict(completion(port, True, rtt, body=body), sent_at_s=sent_at)

    with (folder / "requests.jsonl").open("x", encoding="utf-8") as output, ThreadPoolExecutor(workers) as pool:
        def record(row, result):
            row.update(result)
            output.write(json.dumps(row, allow_nan=False) + "\n")
            output.flush()
            if row["stage"] == "measure":
                measured.append(row)

        def finish(future):
            row = pending.pop(future)
            try:
                result = future.result()
            except Exception as exc:
                result = dict(status="failed", error=str(exc))
            record(row, result)

        start = time.monotonic() if start is None else start
        for index, event in enumerate(trace):
            delay = max(0, start + event["at_s"] - time.monotonic())
            if stop is None:
                time.sleep(delay)
            elif stop.wait(delay):
                break
            for future in list(pending):
                if future.done():
                    finish(future)
            if select_pod is not None:
                event = dict(event, pod=select_pod(event))
            name, port, rtt, failure = endpoints[event["pod"]]
            row = dict(event, request_id=index, actual_pod=name,
                       stage="warmup" if event["at_s"] < plan["warmup_s"] else "measure",
                       sent_at_s=None, http_status=None, elapsed_ms=None, ttft_raw_ms=None,
                       ttft_ms=None, tpot_ms=None, rtt_median_ms=rtt)
            if nodes is not None:
                row["node"] = nodes.get(name)
            if failure:
                record(row, failure)
            elif len(pending) >= workers:
                record(row, dict(status="client_overload", error="Load generator concurrency limit"))
            else:
                pending[pool.submit(send, event, port, rtt, index)] = row
        for future in as_completed(pending):
            finish(future)
        delay = max(0, start + duration - time.monotonic())
        if stop is None:
            time.sleep(delay)
        else:
            stop.wait(delay)
    summary = request_summary(measured)
    # Missing latency for a successful request leaves the overall violation rate unknown.
    if any(r["status"] == "ok" and (r["ttft_ms"] is None or r["tpot_ms"] is None) for r in measured):
        summary["slo_violation_rate"] = None
    summary["client_overload"] = sum(r["status"] == "client_overload" for r in measured)
    return summary


def run_s2(out, cluster, plan, port, targets=None, *, run_id=None):
    if plan["scenario"] not in ("S2", "S5"):
        raise ValueError("Static load requires an S2 or S5 plan")
    trace = arrival_trace(plan["pods"], plan["requests_per_second"], plan["seed"],
                          plan["warmup_s"] + plan["measure_s"])

    def workload(folder, meta, call, scope):
        write_json(folder / "trace.json", trace)
        endpoints = {}
        nodes = {}
        measurements = meta["node_rtt"] = {}
        with ExitStack() as stack:
            tunnels = {name: stack.enter_context(ExitStack()) for name in meta["planned_pods"]}

            def update_endpoints():
                for name, pod in meta["planned_pods"].items():
                    key = pod["name"]
                    state = meta["pods"][name] or {}
                    nodes[name] = state.get("node")
                    if not state.get("ready") or state.get("phase") != "Running":
                        unavailable = dict(status="not_running", error="Pod not Ready in latest observation")
                        endpoints[key] = (name, None, None, unavailable)
                        tunnels[name].close()
                        continue
                    if key in endpoints and endpoints[key][1] is not None:
                        continue
                    endpoints[key] = (name, None, None, dict(status="failed", error="Connecting to Ready Pod"))
                    node = state["node"]
                    rtt = None
                    if targets:
                        if node not in measurements:
                            measurements[node] = measure_node(call, scope, name, targets)
                        rtt = measurements[node]["median_ms"]
                    try:
                        local_port = tunnels[name].enter_context(forward_pod(cluster, name, port))
                        endpoints[key] = (name, local_port, rtt, None)
                    except (ValueError, OSError) as exc:
                        endpoints[key] = (name, None, rtt, dict(status="failed", error=str(exc)))

            update_endpoints()
            if plan["scenario"] == "S2":
                summary = dispatch(plan, trace, endpoints, folder, nodes=nodes)
            else:
                # The arrival clock keeps running during kubectl, RTT probes and tunnel setup.
                stop = Event()
                selector = ("-l", "harness-run=" + meta["run_id"])
                with ThreadPoolExecutor(1) as sender:
                    future = sender.submit(dispatch, plan, trace, endpoints, folder, nodes=nodes, stop=stop)
                    try:
                        while not wait([future], timeout=READINESS_POLL_S).done:
                            snapshot(lambda *args: call(*scope, *args), selector, folder, meta, meta["expected"])
                            update_endpoints()
                        summary = future.result()
                    finally:
                        stop.set()
            meta["measurements"].update(summary)
    return deploy_round(out, cluster, plan, workload, run_id=run_id)
