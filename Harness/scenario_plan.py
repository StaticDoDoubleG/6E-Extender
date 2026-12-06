"""Seeded S3 membership changes and profile-based S5 placement checks."""
import itertools
import random

from core import arrival_trace


def plan_churn(plan, settings, rates_for):
    rng = random.Random(f"churn:{plan['seed']}")
    active = list(plan["pods"])
    count = settings["event_count"]
    mean = settings["mean_interval_s"]
    if count != 20 or mean != 60:
        raise ValueError("S3 requires 20 events with a mean interval of 60 seconds")
    sources = []
    events = []
    at = plan["warmup_s"]
    for index in range(count):
        at += rng.expovariate(1 / mean)
        if index % 2 == 0:
            action = "delete"
            pod = active.pop(rng.randrange(len(active)))
        else:
            action = "create"
            if not sources:
                sources = list(plan["pods"])
                rng.shuffle(sources)
            pod = dict(sources.pop(), name=f"arrival-{index // 2 + 1}")
            active.append(pod)
        # Each membership is rated against its own reference placement.
        rates, placement, caps = rates_for(active)
        events.append(dict(at_s=at, action=action, pod=pod, requests_per_second=rates,
                           reference_placement=placement, reference_cap_rps=caps))
    plan["events"] = events
    # Observe the final arrival for one further mean interval.
    plan["measure_s"] = at - plan["warmup_s"] + mean


def churn_trace(plan):
    # Each membership offers rho * cap_i of its reference placement, so the
    # cluster-wide rate changes with membership. Draw arrivals at the highest
    # total and thin them to the current total; routing quantiles are drawn once,
    # so every policy sees the same arrival times, prompts and token counts.
    totals = [sum(plan["requests_per_second"].values()),
              *(sum(e["requests_per_second"].values()) for e in plan["events"])]
    offered = max(totals)
    duration = plan["warmup_s"] + plan["measure_s"]
    rows = arrival_trace([{"name": "cluster"}], {"cluster": offered}, plan["seed"], duration)
    rng = random.Random(f"routing:{plan['seed']}")
    thinning = random.Random(f"thinning:{plan['seed']}")
    next_event = 0
    rates = plan["requests_per_second"]
    kept = []
    for row in rows:
        while next_event < len(plan["events"]) and plan["events"][next_event]["at_s"] <= row["at_s"]:
            rates = plan["events"][next_event]["requests_per_second"]
            next_event += 1
        row["route_quantile"] = rng.random()
        if thinning.random() >= sum(rates.values()) / offered:
            continue
        row["pod"] = choose_target(rates, row["route_quantile"])
        kept.append(row)
    return kept


def choose_target(rates, quantile):
    limit = quantile * sum(rates.values())
    cumulative = 0
    for name, rate in rates.items():
        cumulative += rate
        if cumulative > limit:
            return name
    return next(reversed(rates))


def b3_overflow_example(plan, rows):
    # B3 advertises physical memory minus the 256 MiB node reserve.
    from run_s1_matrix import SLOTS
    nodes = plan["allowed_nodes"]
    pods = plan["pods"]
    solo = {(r["gpu"], r["model"], r["ctx"]): r["vram_mib"] for r in rows if not r["corunners"]}
    declared = {}
    for pod in pods:
        model = pod["model"]
        declared[model] = 128 + max(v for (_, m, ctx), v in solo.items() if m == model and ctx == 4096)
    # Find a complete placement admitted by B3 (4 GPU slots per node).
    # Exceed even physical VRAM, not just the smaller advertised budget.
    for assignment in itertools.product(range(len(nodes)), repeat=len(pods)):
        placement = {node: [] for node in nodes}
        requested = dict.fromkeys(nodes, 0)
        actual = dict.fromkeys(nodes, 0)
        for pod, idx in zip(pods, assignment):
            node = nodes[idx]
            placement[node].append(pod["name"])
            requested[node] += declared[pod["model"]]
            if len(placement[node]) > 4 or requested[node] > SLOTS[node][1]:
                break
            actual[node] += pod["profile_vram_mib"][node]
        else:
            overflow = {n: actual[n] - (SLOTS[n][1] + 256) for n in nodes
                        if actual[n] > SLOTS[n][1] + 256}
            if overflow:
                return dict(placement=placement, declared_mib=requested, profiled_mib=actual,
                            overflow_mib=overflow)
    raise ValueError("No B3-admissible full placement exceeds physical VRAM with the S5 profile")



def observed_b3_placement(plan, meta):
    """Apply the same profile to the actual binding; keep Pending Pods explicit."""
    from run_s1_matrix import SLOTS
    usage = dict.fromkeys(plan["allowed_nodes"], 0)
    missing = []
    for name, pod in meta["planned_pods"].items():
        node = (meta["pods"].get(name) or {}).get("node")
        if node not in usage:
            missing.append(name)
            continue
        usage[node] += pod["profile_vram_mib"][node]
    return dict(profiled_mib=usage, unassigned=missing,
                overflow_mib={n: v - SLOTS[n][1] - 256 for n, v in usage.items() if v > SLOTS[n][1] + 256})
