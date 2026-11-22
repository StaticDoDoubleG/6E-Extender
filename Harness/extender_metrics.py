"""Measure Extender handler latency over a single physical S1 round."""
import math
import re
import time

from storage import write_text

METRICS = "/api/v1/namespaces/team-sched/services/gpu-extender:http/proxy/metrics"
HISTOGRAM = "extender_processing_seconds"


def ledger_clear(call):
    deadline = time.monotonic() + 60
    while True:
        metrics = call("get", "--raw", METRICS)
        lines = metrics.splitlines()
        if "extender_ready 1" not in lines or "extender_storage_errors_total " not in metrics:
            raise ValueError("Extender metrics missing or extender not ready")
        if not any(line.startswith("extender_ledger_entries") and
                   not re.fullmatch(r'extender_ledger_entries\{state="[^"]+"\} 0', line)
                   for line in lines):
            return metrics
        if time.monotonic() >= deadline:
            raise ValueError("Active extender ledger entries remain. See Extender/docs/RECOVERY.md")
        time.sleep(2)


def snapshot(call, folder, boundary):
    metrics = ledger_clear(call)
    write_text(folder / f"extender-{boundary}.prom", metrics + "\n")
    return metrics


def histograms(metrics):
    series = {}
    for line in metrics.splitlines():
        if not line.startswith(HISTOGRAM + "_bucket"):
            continue
        match = re.fullmatch(r'\w+\{([^}]+)\}\s+(\d+)', line)
        if not match:
            raise ValueError("Invalid Extender histogram bucket")
        labels = dict(re.findall(r'(\w+)="([^"]+)"', match[1]))
        if set(labels) != {"le", "verb"}:
            raise ValueError("Invalid Extender bucket labels")
        bound = float(labels["le"])
        buckets = series.setdefault(labels["verb"], {})
        if not bound > 0 or bound in buckets:
            raise ValueError("Invalid or duplicate Extender bucket bound")
        buckets[bound] = int(match[2])
    if not series and f"# TYPE {HISTOGRAM} histogram" not in metrics.splitlines():
        raise ValueError("Missing Extender processing histogram")
    for buckets in series.values():
        counts = [buckets[b] for b in sorted(buckets)]
        if len(counts) < 2 or math.inf not in buckets or counts != sorted(counts):
            raise ValueError("Incomplete or non-monotonic Extender histogram")
    return series


def p95_ms(buckets):
    """Classic histogram quantile, using linear interpolation in the selected bucket."""
    total = buckets[math.inf]
    if total == 0:
        return None
    rank = total * 0.95
    lower, previous = 0.0, 0
    for upper, count in sorted(buckets.items()):
        if count >= rank:
            if math.isinf(upper):
                return lower * 1000
            return (lower + (upper - lower) * (rank - previous) / (count - previous)) * 1000
        lower, previous = upper, count


def record_processing(meta, before, after):
    """Pool per-verb bucket increments, weighting every handler invocation equally."""
    evidence = meta["extender_processing"] = {}
    meta["measurements"]["extender_p95_ms"] = None
    try:
        start, end = histograms(before), histograms(after)
        if start.keys() - end.keys():
            raise ValueError("Extender histogram disappeared during the round")
        recovery = r"(?m)^extender_initial_recovery_seconds (\S+)$"
        if re.findall(recovery, before) != re.findall(recovery, after):
            raise ValueError("Extender recovery changed during the round")
        total = {}
        by_verb = {}
        for verb, buckets in end.items():
            previous = start.get(verb, {})
            if (previous and buckets.keys() != previous.keys()) or (total and buckets.keys() != total.keys()):
                raise ValueError("Extender histogram bounds changed")
            delta = {b: buckets[b] - previous.get(b, 0) for b in sorted(buckets)}
            counts = list(delta.values())
            if counts[0] < 0 or counts != sorted(counts):
                raise ValueError("Extender histogram counter reset or inconsistent delta")
            for bound, count in delta.items():
                total[bound] = total.get(bound, 0) + count
            by_verb[verb] = dict(requests=delta[math.inf], p95_ms=p95_ms(delta))
        evidence.update(by_verb=by_verb, requests=total.get(math.inf, 0))
        if not evidence["requests"]:
            raise ValueError("No Extender handler observations during the round")
        meta["measurements"]["extender_p95_ms"] = p95_ms(total)
    except ValueError as exc:
        evidence["unmeasured_reason"] = str(exc)
