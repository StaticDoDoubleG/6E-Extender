"""Seed-level statistics for verified synthetic demo runs; standard library only."""

from collections import defaultdict
from html import escape
import math
from pathlib import Path
import statistics

from core import CONFIGS, METRICS
from storage import (SUMMARY_FIELDS, load_summaries, output_lock, read_experiment,
                     write_csv, write_text)

# Two-sided 95% Student t critical values, indexed by df-1, df = 1..29.
T_975 = (12.706204736, 4.302652730, 3.182446305, 2.776445105, 2.570581836,
         2.446911851, 2.364624252, 2.306004135, 2.262157163, 2.228138852,
         2.200985160, 2.178812830, 2.160368656, 2.144786688, 2.131449546,
         2.119905299, 2.109815578, 2.100922040, 2.093024054, 2.085963447,
         2.079613845, 2.073873068, 2.068657610, 2.063898562, 2.059538553,
         2.055529439, 2.051830516, 2.048407142, 2.045229642)


def mean_ci(values):
    # Missing per-run percentiles are explicitly counted, never replaced with zero.
    present = [value for value in values if value is not None]
    if any(isinstance(v, bool) or not isinstance(v, (int, float)) or not math.isfinite(v) for v in present):
        raise ValueError("Statistics require finite numeric observations or null")
    n = len(present)
    if n > 30:
        raise ValueError("This bundled t table supports at most 30 observations")
    result = dict(n=n, missing=len(values) - n, mean=None, std=None, ci_low=None, ci_high=None)
    if n:
        result["mean"] = statistics.mean(present)
    if n >= 2:
        std = statistics.stdev(present)
        margin = T_975[n - 2] * std / math.sqrt(n)
        result.update(std=std, ci_low=result["mean"] - margin, ci_high=result["mean"] + margin)
    return result


def summarize(rows):
    groups = defaultdict(list)
    for row in rows:
        groups[(row["scenario"], row["gpu_set"], row["rho"], row["config"])].append(row)
    results = []
    for (scenario, gpu_set, rho, config), group in sorted(groups.items()):
        seeds = [r["seed"] for r in group]
        if len(set(seeds)) != len(seeds):
            raise ValueError("Duplicate seeds in a comparison group")
        for metric in METRICS:
            results.append(dict(scenario=scenario, gpu_set=gpu_set, rho=rho, config=config,
                                metric=metric, synthetic=True,
                                **mean_ci([r[metric] for r in group])))
    return results


def paired_differences(rows):
    groups = defaultdict(dict)
    for row in rows:
        group = groups[(row["scenario"], row["gpu_set"], row["rho"], row["config"])]
        if row["seed"] in group:
            raise ValueError("Duplicate seed in paired comparison")
        group[row["seed"]] = row
    results = []
    conditions = sorted({key[:3] for key in groups})
    for scenario, gpu_set, rho in conditions:
        proposed = groups[(scenario, gpu_set, rho, "p2")]
        for config in CONFIGS:
            if config == "p2":
                continue
            baseline = groups[(scenario, gpu_set, rho, config)]
            if not proposed or set(proposed) != set(baseline):
                raise ValueError(f"Seed sets do not match for P2 vs {config}")
            for metric in METRICS:
                differences = []
                for seed in sorted(proposed):
                    a, b = proposed[seed][metric], baseline[seed][metric]
                    differences.append(None if a is None or b is None else a - b)
                results.append(dict(scenario=scenario, gpu_set=gpu_set, rho=rho,
                                    comparison=f"p2-{config}", metric=metric, synthetic=True,
                                    **mean_ci(differences)))
    return results


def metric_svg(rows, metric):
    """One condition per plot: mean of seed-level metrics, with 95% t intervals."""
    selected = {row["config"]: row for row in rows if row["metric"] == metric}
    finite = [r[key] for r in selected.values() for key in ("mean", "ci_low", "ci_high")
              if r[key] is not None]
    low, high = min([0.0, *finite]), max([0.0, *finite])
    if high == low:
        high = low + 1
    padding = (high - low) * .12
    low, high = low - padding, high + padding

    def y(value):
        return 325 - (value - low) / (high - low) * 210

    first = next(iter(selected.values()))
    title = f"{metric} | {first['scenario']} / {first['gpu_set']} / rho={first['rho']}"
    parts = ['<svg xmlns="http://www.w3.org/2000/svg" width="820" height="430" viewBox="0 0 820 430">',
             f'<title>{escape(title)} — SYNTHETIC DEMO</title>',
             '<rect width="820" height="430" fill="#f8fafc"/>',
             '<g font-family="sans-serif" fill="#0f172a">',
             '<text x="35" y="32" font-size="20" font-weight="bold">SYNTHETIC DEMO — NOT GPU PERFORMANCE</text>',
             f'<text x="35" y="60" font-size="15">{escape(title)}</text>',
             '<text x="35" y="83" font-size="12">Mean across seeds; error bars: 95% Student t CI (not clipped)</text>']
    for index in range(5):
        value = low + (high - low) * index / 4
        yy = y(value)
        parts.append(f'<line x1="105" x2="780" y1="{yy:.2f}" y2="{yy:.2f}" stroke="#cbd5e1"/>')
        parts.append(f'<text x="95" y="{yy + 4:.2f}" text-anchor="end" font-size="12">{value:.3g}</text>')
    for index, config in enumerate(CONFIGS):
        row, x = selected[config], 165 + index * 140
        parts.append(f'<text x="{x}" y="355" text-anchor="middle" font-size="15">{config.upper()}</text>')
        parts.append(f'<text x="{x}" y="375" text-anchor="middle" font-size="12">n={row["n"]}; missing={row["missing"]}</text>')
        if row["mean"] is None:
            parts.append(f'<text x="{x}" y="210" text-anchor="middle">N/A</text>')
            continue
        if row["ci_low"] is not None:
            a, b = y(row["ci_low"]), y(row["ci_high"])
            parts.append(f'<path d="M{x},{a:.2f} V{b:.2f} M{x-8},{a:.2f} H{x+8} M{x-8},{b:.2f} H{x+8}" stroke="#2563eb" stroke-width="2" fill="none"/>')
        parts.append(f'<circle cx="{x}" cy="{y(row["mean"]):.2f}" r="5" fill="#2563eb"/>')
    parts.append('<text x="35" y="410" font-size="12">Identical mock outcomes across configurations are intentional. No scheduler ranking is measured.</text></g></svg>')
    return "\n".join(parts) + "\n"


def analyze(out):
    with output_lock(Path(out), create=False) as out:
        manifest = read_experiment(out)
        rows = load_summaries(out, manifest)
        stats = summarize(rows)
        paired = paired_differences(rows)
        write_csv(out / "summary.csv", rows, SUMMARY_FIELDS)
        write_csv(out / "statistics.csv", stats, tuple(stats[0]))
        write_csv(out / "paired_differences.csv", paired, tuple(paired[0]))
        for metric in METRICS:
            write_text(out / f"{metric}.svg", metric_svg(stats, metric))
        return dict(runs=len(rows), statistics=len(stats), paired_comparisons=len(paired), plots=len(METRICS))
