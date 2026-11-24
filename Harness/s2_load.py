"""Run a seeded open-loop S2 workload from the evaluation PC."""
from concurrent.futures import ThreadPoolExecutor, as_completed
from contextlib import ExitStack
import json
import os
import random
import time

from core import arrival_trace, request_summary
from model_request import completion, forward_pod
from node_rtt import measure_node
from s1_deploy import deploy_round
from storage import write_json


def concurrency_limit():
    workers = int(os.environ.get("HARNESS_LOAD_WORKERS", "64"))
    if workers < 1:
        raise ValueError("HARNESS_LOAD_WORKERS must be positive")
    return workers


def dispatch(plan, trace, endpoints, folder, workers=None, *, start=None, stop=None, nodes=None, select_pod=None):
    workers = concurrency_limit() if workers is None else workers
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
        measurements = meta["node_rtt"] = {}
        with ExitStack() as stack:
            for name, pod in meta["planned_pods"].items():
                state = meta["pods"][name]
                local_port = rtt = failure = None
                if not state or not state["ready"] or state["phase"] != "Running":
                    failure = dict(status="not_running", error="Pod not Ready at workload start")
                else:
                    node = state["node"]
                    if targets:
                        if node not in measurements:
                            measurements[node] = measure_node(call, scope, name, targets)
                        rtt = measurements[node]["median_ms"]
                    try:
                        local_port = stack.enter_context(forward_pod(cluster, name, port))
                    except (ValueError, OSError) as exc:
                        failure = dict(status="failed", error=str(exc))
                endpoints[pod["name"]] = (name, local_port, rtt, failure)
            meta["measurements"].update(dispatch(plan, trace, endpoints, folder, nodes={
                name: (state or {}).get("node") for name, state in meta["pods"].items()}))
    return deploy_round(out, cluster, plan, workload, run_id=run_id)
