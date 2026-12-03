"""Run offline validation, plan and execute cluster rounds, and aggregate real-GPU results."""

import argparse
import json
import math
from pathlib import Path
import random
import sys

from core import (CONFIGS, arrival_trace, experiment_plan, initial_pods, pod_manifest,
                  request_rates, request_summary, validate_settings)
from storage import (ARTIFACTS, SCHEMA_VERSION, SUMMARY_FIELDS, completed_summary, digest,
                     expected_runs, file_hash, load_summaries, output_lock, read_experiment,
                     read_json, timestamp, write_csv, write_json, write_text)

ROOT = Path(__file__).resolve().parent
REVISION = "offline-1"
SOURCE_FILES = ("harness.py", "core.py", "storage.py", "analysis.py")


def synthetic_run(settings, seed):
    pods = initial_pods()
    order = list(pods)
    random.Random(f"pod-order:{seed}").shuffle(order)
    # The offline mock keeps its tok/s settings; 256 output tokens per request.
    rates = request_rates(pods, settings["mock_solo_tok_s"],
                          settings["mock_capacity_tok_s"] / 256, settings["rho"])
    trace = arrival_trace(pods, rates, seed, settings["warmup_s"] + settings["measure_s"])
    rng = random.Random(f"outcomes:{seed}")
    running = {pod["name"]: rng.random() >= .12 for pod in pods}
    rows = []
    for event in trace:
        if event["at_s"] < settings["warmup_s"]:
            continue
        status = "ok" if running[event["pod"]] else "not_running"
        raw_ttft = rng.uniform(100, 3400) if status == "ok" else None
        rows.append(dict(event, status=status, ttft_raw_ms=raw_ttft,
                         rtt_median_ms=10 if raw_ttft is not None else None,
                         ttft_ms=raw_ttft - 10 if raw_ttft is not None else None,
                         tpot_ms=rng.uniform(15, 120) if status == "ok" else None))
    return order, running, trace, rows


def run_demo(out, settings):
    validate_settings(settings)
    provenance = dict(settings=settings, python=sys.version, revision=REVISION,
                      sources={name: file_hash(ROOT / name) for name in SOURCE_FILES})
    fingerprint = digest(provenance)
    with output_lock(out) as out:
        manifest_path = out / "experiment.json"
        if manifest_path.exists():
            manifest = read_experiment(out)
            if manifest["fingerprint"] != fingerprint:
                raise ValueError("Settings/source/Python changed: choose a NEW output directory with --out")
        else:
            if any(out.glob("mock-*")):
                raise ValueError("Run artifacts exist without experiment.json; choose a new output directory")
            manifest = dict(schema_version=SCHEMA_VERSION, backend="mock", synthetic=True,
                            created_at=timestamp(), fingerprint=fingerprint, settings=settings,
                            provenance=provenance,
                            note="SYNTHETIC DEMO; not scheduler performance evidence")
            write_json(manifest_path, manifest)

        runs = expected_runs(settings)
        unexpected = {p.name for p in out.glob("mock-*") if p.is_dir()} - {r[0] for r in runs}
        if unexpected:
            raise ValueError(f"Unexpected run folders: {sorted(unexpected)}")
    # Validate all completed demo runs before writing any missing or incomplete run.
        cached = {identifier: completed_summary(out, manifest, identifier, config, seed)
                  for identifier, config, seed in runs}
        completed = skipped = 0
        for identifier, config, seed in runs:
            if cached[identifier] is not None:
                skipped += 1
                continue
            folder = out / identifier
            folder.mkdir(exist_ok=True)
            meta = dict(run_id=identifier, config=config, scheduler_name=f"sched-{config}",
                        seed=seed, fingerprint=fingerprint, backend="mock", synthetic=True,
                        status="running", started_at=timestamp(),
                        note="No real scheduler, GPU, HTTP request or wall-clock wait")
            write_json(folder / "meta.json", meta)
            try:
                order, running, trace, rows = synthetic_run(settings, seed)
                write_json(folder / "trace.json", trace)
                write_text(folder / "requests.jsonl", "".join(
                    json.dumps(row, allow_nan=False) + "\n" for row in rows))
                summary = dict(run_id=identifier, config=config, scenario="S2", gpu_set="3gpu",
                               rho=settings["rho"], seed=seed, backend="mock", synthetic=True,
                               pods_planned=len(order), pods_running=sum(running.values()),
                               **request_summary(rows), cuda_oom=None, restarts=None,
                               gpu_utilization=None, extender_ms=None)
                write_json(folder / "summary.json", summary)
                meta.update(status="completed", finished_at=timestamp(),
                            pod_order=[pod["name"] for pod in order], mock_running=running,
                            files={name: file_hash(folder / name) for name in ARTIFACTS})
                write_json(folder / "meta.json", meta)
                completed += 1
            except Exception as exc:
                meta.update(status="failed", error=str(exc), finished_at=timestamp())
                write_json(folder / "meta.json", meta)
                raise
        summaries = load_summaries(out, manifest)
        write_csv(out / "summary.csv", summaries, SUMMARY_FIELDS)
        return dict(completed=completed, skipped=skipped, total=len(summaries))


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("command", choices=("plan", "plan-round", "deploy-s1", "run-s2", "run-series", "aggregate", "render", "demo", "analyze", "k3d-smoke",
                                            "k3d-deploy", "k3d-failure", "show-config", "preflight",
                                            "template-render", "template-deploy"))
    parser.add_argument("--template", type=Path, help="Pod or Deployment template (JSON/YAML)")
    parser.add_argument("--http-port", type=int, help="template-deploy: send one /completion request to this Pod port")
    parser.add_argument("--stream", action="store_true", help="Measure first output and server token timing")
    rtt = parser.add_mutually_exclusive_group()
    rtt.add_argument("--rtt-median-ms", type=float, help="Measured median RTT for this run's target node")
    rtt.add_argument("--rtt-targets", type=Path, help="Measure per-run RTT using node-to-WireGuard-IP JSON")
    parser.add_argument("--scheduler-deployment", help="Preflight: namespace/name of scheduler Deployment")
    parser.add_argument("--server-url", help="Preflight: reachable llama-server base URL")
    parser.add_argument("--model", help="Preflight: expected served model ID")
    parser.add_argument("--run-config", type=Path, help="Cluster execution settings (JSON)")
    parser.add_argument("--out", type=Path,
                        help="Output root (default: Harness/outputs/results for cluster runs, Harness/outputs/demo for offline runs)")
    parser.add_argument("--settings", type=Path, default=ROOT / "settings.demo.json",
                        help="Settings for plan/demo (analyze uses saved experiment settings)")
    parser.add_argument("--configs", nargs="+", choices=CONFIGS)
    parser.add_argument("--seeds", nargs="+", type=int)
    parser.add_argument("--series-id", help="Name of a repeatable experiment series")
    args = parser.parse_args(argv)
    cluster_results = args.command.startswith("k3d-") or args.command in (
        "template-deploy", "deploy-s1", "run-s2", "run-series", "aggregate")
    default_out = ROOT / "outputs" / ("results" if cluster_results else "demo")
    out = (args.out or default_out).resolve()
    try:
        run_config = None
        targets = None
        if args.rtt_targets:
            from node_rtt import load_targets
            if not args.stream and args.command not in ("run-s2", "run-series"):
                raise ValueError("--rtt-targets requires --stream")
            targets = load_targets(args.rtt_targets)
        if args.stream and args.http_port is None:
            raise ValueError("--stream requires --http-port")
        if args.rtt_median_ms is not None and (not args.stream or not math.isfinite(args.rtt_median_ms) or args.rtt_median_ms < 0):
            raise ValueError("--rtt-median-ms requires --stream and a finite nonnegative RTT")
        if args.http_port is not None and (args.command not in ("template-deploy", "run-s2", "run-series") or not 1 <= args.http_port <= 65535):
            raise ValueError("--http-port requires template-deploy and a port between 1 and 65535")
        if args.run_config:
            from run_config import load_run_config
            if args.command not in ("show-config", "preflight", "plan-round", "deploy-s1", "run-s2", "run-series") and not args.command.startswith(("k3d-", "template-")):
                raise ValueError("--run-config requires a cluster command")
            run_config = load_run_config(args.run_config)
        if args.command != "preflight" and any((args.scheduler_deployment, args.server_url, args.model)):
            raise ValueError("Probe options require preflight")
        if args.command == "run-series":
            from series import run_series
            if not (run_config and args.series_id and args.configs and args.seeds):
                raise ValueError("run-series requires --run-config, --series-id, --configs and --seeds")
            if args.rtt_median_ms is not None or args.template or args.settings == ROOT / "settings.demo.json":
                raise ValueError("Use round --settings and optional S2 --rtt-targets for run-series")
            print(json.dumps(run_series(out, run_config, args.settings, args.series_id,
                                        args.configs, args.seeds, args.http_port, targets), indent=2))
            return 0
        if any(x is not None for x in (args.series_id, args.configs, args.seeds)):
            raise ValueError("Series options require run-series")
        if args.command == "aggregate":
            from round_summary import aggregate
            print(json.dumps(aggregate(out), indent=2))
            return 0
        if args.command in ("plan-round", "deploy-s1", "run-s2"):
            from round_plan import plan_round
            if not run_config or args.settings == ROOT / "settings.demo.json":
                raise ValueError(f"{args.command} requires --run-config and --settings")
            plan = plan_round(run_config, args.settings)
            if args.command == "run-s2":
                from s2_load import run_s2
                if not args.http_port or args.rtt_median_ms is not None:
                    raise ValueError("run-s2 requires --http-port and accepts per-node --rtt-targets")
                print(json.dumps(run_s2(out, run_config, plan, args.http_port, targets), indent=2))
            elif args.command == "deploy-s1":
                from s1_deploy import deploy_s1
                result = deploy_s1(out, run_config, plan)
                print(json.dumps(result, indent=2))
            else:
                print(json.dumps(plan, indent=2))
            return 0
        if args.command.startswith("template-"):
            if not run_config or not args.template:
                raise ValueError("Template commands require --run-config and --template")
            if args.command == "template-render":
                from pod_template import load_pod_template
                manifest = load_pod_template(args.template, run_config.experiment_namespace,
                                             "template-preview", run_config.scheduler_name)
                print(json.dumps(manifest, indent=2))
            else:
                from k3d_smoke import run_smoke
                print(json.dumps(run_smoke(out, run_config, args.template, args.http_port,
                                           args.stream, args.rtt_median_ms, targets)))
            return 0
        if args.template:
            raise ValueError("--template requires template-render or template-deploy")
        if args.command == "preflight":
            from preflight import preflight
            if not run_config:
                raise ValueError("preflight requires --run-config")
            report = preflight(run_config, args.scheduler_deployment, args.server_url, args.model)
            print(json.dumps(report, indent=2))
            return 0 if report["passed"] else 1
        if args.command == "show-config":
            if not run_config:
                raise ValueError("show-config requires --run-config")
            print(json.dumps(run_config.public_settings(), indent=2))
            return 0
        if run_config and run_config.backend != "k3d":
            raise ValueError("k3d validation requires backend=k3d")
        if run_config and run_config.scheduler_name not in (None, "default-scheduler"):
            raise ValueError("Use template-deploy to test a custom scheduler; k3d dummy tests use default-scheduler")
        if args.command == "k3d-smoke":
            from k3d_smoke import run_smoke
            print(json.dumps(run_smoke(out, run_config)))
        elif args.command in ("k3d-deploy", "k3d-failure"):
            from k3d_deploy import run_deployment
            result = run_deployment(out, insufficient_gpu=args.command == "k3d-failure", run_config=run_config)
            print(json.dumps(result["measurements"]))
        elif args.command == "demo":
            print(json.dumps(run_demo(out, read_json(args.settings))))
        elif args.command == "analyze":
            from analysis import analyze
            print(json.dumps(analyze(out)))
        else:
            settings = validate_settings(read_json(args.settings)) if args.command == "plan" else None
            with output_lock(out) as out:
                if args.command == "plan":
                    runs = experiment_plan(settings["seeds"])
                    write_json(out / "plan.json", dict(
                        execution="plan-only", runs=runs, total=len(runs),
                        excluded=["S4: profiler-owned sweep"],
                        prerequisites=["Complete measured profiles", "Validated 2gpu pod list",
                                       "S3 lifecycle events", "Real cluster backend and all schedulers"]))
                    print(f"Wrote {len(runs)} planned runs; none executed.")
                else:
                    for config in ("b1", "p1", "p2"):
                        write_json(out / f"dummy-{config}.json", dict(apiVersion="v1", kind="List", items=[
                            pod_manifest(pod, config, f"dry-{config}") for pod in initial_pods()]))
                    print("Rendered B1/P1/P2 dummy JSON only; no kubectl invocation.")
        print(f"Output: {out}")
        return 0
    except (OSError, ValueError, KeyError, TypeError) as exc:
        print(f"Error: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
