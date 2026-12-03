"""Build experiment plans, generate seeded request arrivals, and summarize request metrics."""

import math
import random

MODELS = ("qwen2.5-0.5b", "qwen2.5-1.5b", "qwen2.5-3b")
# Keep B2 last in the default experiment plan.
CONFIGS = ("b1", "b3", "p1", "p2", "b2")
METRICS = ("slo_violation_rate", "ttft_p95_ms", "tpot_p95_ms")


def positive_number(value, name, allow_zero=False):
    if (isinstance(value, bool) or not isinstance(value, (int, float))
            or not math.isfinite(value) or value < 0
            or (value == 0 and not allow_zero)):
        raise ValueError(f"{name} must be finite and {'non-negative' if allow_zero else 'positive'}")
    return value


def validate_seeds(seeds):
    if (not isinstance(seeds, list) or not 1 <= len(seeds) <= 30
            or any(type(seed) is not int or seed < 0 for seed in seeds)
            or len(set(seeds)) != len(seeds)):
        raise ValueError("seeds must contain 1..30 unique non-negative integers")
    return seeds


def validate_settings(settings):
    fields = {"backend", "seeds", "rho", "warmup_s", "measure_s",
              "mock_capacity_tok_s", "mock_solo_tok_s"}
    if not isinstance(settings, dict) or set(settings) != fields:
        raise ValueError(f"Settings must contain exactly: {', '.join(sorted(fields))}")
    if settings["backend"] != "mock":
        raise ValueError("Only the offline mock backend is implemented")
    validate_seeds(settings["seeds"])
    positive_number(settings["rho"], "rho")
    if settings["rho"] > 1:
        raise ValueError("rho must be in (0, 1]")
    positive_number(settings["warmup_s"], "warmup_s", allow_zero=True)
    positive_number(settings["measure_s"], "measure_s")
    positive_number(settings["mock_capacity_tok_s"], "mock_capacity_tok_s")
    speeds = settings["mock_solo_tok_s"]
    if not isinstance(speeds, dict) or set(speeds) != set(MODELS):
        raise ValueError("mock_solo_tok_s must contain all three model names")
    for model, speed in speeds.items():
        positive_number(speed, f"mock_solo_tok_s[{model}]")
    return settings


def experiment_plan(seeds=None):
    """List the S1, S2, S3 and S5 cases for each configuration and seed (200 runs by default)."""
    seeds = validate_seeds([1, 2, 3, 4, 5] if seeds is None else seeds)
    cases = [("S1", "3gpu", None), ("S1", "2gpu", None)]
    cases += [("S2", "3gpu", rho) for rho in (0.3, 0.6, 0.9)]
    cases += [("S2", "2gpu", 0.9), ("S3", "3gpu", 0.6), ("S5", "3gpu", 0.6)]
    return [dict(config=config, scheduler_name=f"sched-{config}", scenario=scenario,
                 gpu_set=gpu_set, rho=rho, seed=seed, executed=False)
            for config in CONFIGS for scenario, gpu_set, rho in cases for seed in seeds]


def initial_pods():
    """Build the fixed eight-Pod mix with a 4096-token context for each Pod."""
    return [dict(name=f"{model}-{index}", model=model, ctx=4096)
            for model, count in zip(MODELS, (3, 2, 3)) for index in range(1, count + 1)]


def plan_gpu_capacity(plan):
    """Return (per-GPU capacity, unit) of a round plan.

    Plans made with cap_rps store req/s under gpu_capacity_rps. Earlier result
    plans stored tok/s under gpu_capacity_tok_s; they are read for analysis only.
    """
    if "gpu_capacity_rps" in plan:
        return plan["gpu_capacity_rps"], "req/s"
    return plan.get("gpu_capacity_tok_s", {}), "tok/s"


def request_rates(pods, solo_rates, capacity, rho):
    """Split rho * capacity (req/s) across pods by each model's solo rtx3070 cap_rps."""
    positive_number(capacity, "capacity")
    positive_number(rho, "rho")
    if rho > 1 or not pods or len({p["name"] for p in pods}) != len(pods):
        raise ValueError("Require rho <= 1 and a non-empty list of uniquely named pods")
    weights = [positive_number(solo_rates[p["model"]], p["model"]) for p in pods]
    # Planned pods, including non-running ones, remain in the offered-load denominator.
    return {p["name"]: rho * capacity * weight / sum(weights)
            for p, weight in zip(pods, weights)}


def arrival_trace(pods, rates, seed, duration):
    positive_number(duration, "duration")
    events = []
    for pod in pods:
        name = pod["name"]
        rate = positive_number(rates[name], f"rate[{name}]")
        rng = random.Random(f"arrivals:{seed}:{name}")
        at = 0.0
        while True:
            at += rng.expovariate(rate)
            if at >= duration:
                break
            events.append(dict(pod=name, at_s=at, input_tokens=rng.randint(128, 512),
                               output_tokens=256))
    return sorted(events, key=lambda event: (event["at_s"], event["pod"]))


def valid_latency(value):
    return (not isinstance(value, bool) and isinstance(value, (int, float))
            and math.isfinite(value) and value >= 0)


def slo_violation(row):
    if row.get("status") != "ok":
        return True
    ttft, tpot = row.get("ttft_ms"), row.get("tpot_ms")
    return (not valid_latency(ttft) or not valid_latency(tpot)
            or ttft > 3000 or tpot > 100)


def percentile(values, q):
    if not 0 <= q <= 1:
        raise ValueError("q must be in [0, 1]")
    values = sorted(values)
    if not values:
        return None
    position = (len(values) - 1) * q
    lo, hi = math.floor(position), math.ceil(position)
    return values[lo] + (values[hi] - values[lo]) * (position - lo)


def request_summary(rows):
    def latencies(field):
        return [row[field] for row in rows
                if row.get("status") == "ok" and valid_latency(row.get(field))]
    return dict(requests=len(rows),
                slo_violation_rate=sum(slo_violation(row) for row in rows) / len(rows) if rows else None,
                ttft_p95_ms=percentile(latencies("ttft_ms"), .95),
                tpot_p95_ms=percentile(latencies("tpot_ms"), .95))


def pod_manifest(pod, config, run_id):
    """Render a BusyBox manifest with the B1, P1 or P2 scheduler name for offline validation."""
    if config not in ("b1", "p1", "p2"):
        raise ValueError("Render supports B1/P1/P2 only; B2/B3 need confirmed cluster settings")
    return dummy_manifest(pod, f"sched-{config}", run_id)


def dummy_manifest(pod, scheduler_name, run_id, namespace="exp"):
    """Build the same dummy workload for an explicitly selected scheduler."""
    return {
        "apiVersion": "v1", "kind": "Pod",
        "metadata": {"name": f"{run_id}-{pod['name']}", "namespace": namespace,
                     "labels": {"app": "harness", "harness-run": run_id, "model": pod["model"]}},
        "spec": {
            "schedulerName": scheduler_name, "restartPolicy": "Never",
            "containers": [{
                "name": "llama", "image": "busybox:1.36",
                "command": ["sh", "-c", "sleep 3600"],
                "args": ["-m", f"/models/{pod['model']}-instruct-q4_k_m.gguf",
                         "-c", str(pod["ctx"]), "-np", "4", "-ngl", "all",
                         "--fit", "off", "-fa", "on", "-ub", "512", "--metrics"],
                "resources": {
                    "requests": {"cpu": "50m", "memory": "32Mi", "nvidia.com/gpu": 1},
                    "limits": {"memory": "64Mi", "nvidia.com/gpu": 1}}}]}}
