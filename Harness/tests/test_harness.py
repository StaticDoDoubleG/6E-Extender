"""Run from repository root: python -m unittest discover -s Harness -v"""

from collections import Counter
import csv
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
import xml.etree.ElementTree as ET

from analysis import analyze, mean_ci, paired_differences
from core import (MODELS, arrival_trace, experiment_plan, initial_pods, pod_manifest,
                  request_rates, request_summary, slo_violation, validate_settings)
from harness import ROOT, run_demo, synthetic_run
from storage import file_hash, output_lock, read_json, write_json


def small_settings():
    settings = read_json(ROOT / "settings.demo.json")
    settings.update(seeds=[1, 2], warmup_s=10, measure_s=60)
    return settings


class CoreTests(unittest.TestCase):
    def test_plan_matrix_and_b2_grouping(self):
        plan = experiment_plan()
        self.assertEqual(len(plan), 200)
        self.assertEqual(Counter(r["scenario"] for r in plan), {"S1": 50, "S2": 100, "S3": 25, "S5": 25})
        self.assertTrue(all(r["config"] == "b2" for r in plan[-40:]))
        reduced = [r for r in plan if r["scenario"] == "S2" and r["gpu_set"] == "2gpu"]
        self.assertEqual({r["rho"] for r in reduced}, {.9})
        self.assertTrue(all(not r["executed"] for r in plan))

    def test_settings_reject_invalid_and_unknown_inputs(self):
        for key, value in (("backend", "k3d"), ("rho", 0), ("rho", 1.1),
                           ("rho", float("nan")), ("seeds", [1, 1]), ("seeds", [True]),
                           ("measure_s", 0), ("warmup_s", -1), ("unexpected", 2)):
            with self.subTest(key=key, value=value):
                settings = small_settings()
                settings[key] = value
                with self.assertRaises(ValueError):
                    validate_settings(settings)

    def test_planned_load_and_reproducible_arrivals(self):
        pods = initial_pods()
        self.assertEqual(Counter(p["model"] for p in pods), dict(zip(MODELS, (3, 2, 3))))
        rates = request_rates(pods, dict(zip(MODELS, (.9, .6, .4))), 2, .6)
        self.assertAlmostEqual(sum(rates.values()), 1.2)
        # Weights follow the solo cap_rps ratio; capacity is already in req/s.
        self.assertAlmostEqual(rates[f"{MODELS[0]}-1"] / rates[f"{MODELS[2]}-1"], .9 / .4)
        first = arrival_trace(pods, rates, 1, 720)
        self.assertEqual(first, arrival_trace(pods, rates, 1, 720))
        self.assertNotEqual(first, arrival_trace(pods, rates, 2, 720))
        self.assertTrue(all(0 < e["at_s"] < 720 and 128 <= e["input_tokens"] <= 512
                            and e["output_tokens"] == 256 for e in first))

    def test_slo_includes_failures_and_accepts_boundaries(self):
        rows = [dict(status="ok", ttft_ms=3000, tpot_ms=100), dict(status="not_running"),
                dict(status="timeout"), dict(status="ok", ttft_ms=100, tpot_ms=101)]
        result = request_summary(rows)
        self.assertEqual(result["requests"], 4)
        self.assertEqual(result["slo_violation_rate"], .75)
        self.assertAlmostEqual(result["ttft_p95_ms"], 2855)
        self.assertTrue(slo_violation(dict(status="ok", ttft_ms=float("nan"), tpot_ms=10)))
        self.assertIsNone(request_summary([])["slo_violation_rate"])
        self.assertIsNone(request_summary([dict(status="not_running")])["ttft_p95_ms"])

    def test_warmup_exclusion_and_rtt_correction(self):
        settings = small_settings()
        order, running, trace, rows = synthetic_run(settings, 1)
        expected = [event for event in trace if event["at_s"] >= settings["warmup_s"]]
        self.assertEqual(len(rows), len(expected))
        self.assertEqual({p["name"] for p in order}, set(running))
        for row in rows:
            if row["status"] == "ok":
                self.assertAlmostEqual(row["ttft_ms"], row["ttft_raw_ms"] - row["rtt_median_ms"])
            else:
                self.assertIsNone(row["ttft_ms"])

    def test_dummy_contract_and_unimplemented_configs(self):
        pod = dict(initial_pods()[-1], ctx=32768)
        for config in ("b1", "p1", "p2"):
            manifest = pod_manifest(pod, config, "test")
            self.assertEqual(manifest["spec"]["schedulerName"], f"sched-{config}")
            self.assertEqual(manifest["metadata"]["namespace"], "exp")
            container = manifest["spec"]["containers"][0]
            self.assertEqual(container["command"], ["sh", "-c", "sleep 3600"])
            self.assertEqual(container["args"][2:4], ["-c", "32768"])
            self.assertEqual(container["resources"]["requests"]["nvidia.com/gpu"], 1)
        for config in ("b2", "b3", "unknown"):
            with self.assertRaises(ValueError):
                pod_manifest(pod, config, "test")


class StatisticsTests(unittest.TestCase):
    def test_t_interval_and_missing_observations(self):
        result = mean_ci([1, 2, 3, 4, 5])
        self.assertEqual(result["mean"], 3)
        self.assertAlmostEqual(result["std"], 1.58113883)
        self.assertAlmostEqual(result["ci_low"], 1.03675684, places=6)
        self.assertEqual(mean_ci([4] * 5)["ci_high"], 4)
        result = mean_ci([None, 3])
        self.assertEqual((result["n"], result["missing"]), (1, 1))
        self.assertIsNone(result["ci_low"])
        self.assertIsNone(mean_ci([None])["mean"])
        with self.assertRaises(ValueError):
            mean_ci([float("inf")])

    def test_pairing_requires_identical_seed_sets(self):
        rows = [dict(scenario="S2", gpu_set="3gpu", rho=.6, config="p2", seed=1)]
        with self.assertRaises(ValueError):
            paired_differences(rows)


class OutputTests(unittest.TestCase):
    def setUp(self):
        # Exercise repository-local output directly, without modifying Git metadata.
        parent = ROOT / "outputs"
        parent.mkdir(exist_ok=True)
        self.temporary = tempfile.TemporaryDirectory(prefix="test-", dir=parent)
        self.addCleanup(self.temporary.cleanup)
        self.root = Path(self.temporary.name)
        self.out = self.root / "outputs" / "demo"
        self.settings = small_settings()

    def test_demo_resume_analysis_and_fairness_inside_repository(self):
        self.assertEqual(run_demo(self.out, self.settings), dict(completed=10, skipped=0, total=10))
        before = file_hash(self.out / "mock-b1-s2-1" / "meta.json")
        self.assertEqual(run_demo(self.out, self.settings), dict(completed=0, skipped=10, total=10))
        self.assertEqual(before, file_hash(self.out / "mock-b1-s2-1" / "meta.json"))
        for name in ("trace.json", "requests.jsonl"):
            self.assertEqual((self.out / "mock-b1-s2-1" / name).read_bytes(),
                             (self.out / "mock-p2-s2-1" / name).read_bytes())
        self.assertEqual(analyze(self.out), dict(runs=10, statistics=15, paired_comparisons=12, plots=3))
        raw_csv = (self.out / "statistics.csv").read_bytes()
        self.assertNotIn(b"\r\r\n", raw_csv)
        self.assertEqual(len(raw_csv.splitlines()), 16)
        with (self.out / "paired_differences.csv").open(encoding="utf-8", newline="") as handle:
            self.assertTrue(all(float(row["mean"]) == 0 for row in csv.DictReader(handle)))
        for path in self.out.glob("*.svg"):
            self.assertEqual(ET.parse(path).getroot().tag, "{http://www.w3.org/2000/svg}svg")
            self.assertIn("SYNTHETIC DEMO", path.read_text(encoding="utf-8"))
        self.assertFalse((self.out / ".harness.lock").exists())

    def test_changed_settings_do_not_overwrite_results(self):
        run_demo(self.out, self.settings)
        before = file_hash(self.out / "experiment.json")
        with self.assertRaisesRegex(ValueError, "NEW output"):
            run_demo(self.out, dict(self.settings, rho=.9))
        self.assertEqual(before, file_hash(self.out / "experiment.json"))

    def test_completed_corruption_is_rejected_by_resume_and_analysis(self):
        run_demo(self.out, self.settings)
        corrupted = self.out / "mock-b1-s2-1" / "requests.jsonl"
        corrupted.write_text("damaged", encoding="utf-8")
        with self.assertRaisesRegex(ValueError, "corrupt"):
            run_demo(self.out, self.settings)
        with self.assertRaisesRegex(ValueError, "corrupt"):
            analyze(self.out)
        self.assertEqual(corrupted.read_text(encoding="utf-8"), "damaged")

    def test_incomplete_run_can_resume_but_cannot_be_analyzed(self):
        run_demo(self.out, self.settings)
        meta_path = self.out / "mock-b1-s2-1" / "meta.json"
        meta = read_json(meta_path)
        meta["status"] = "running"
        write_json(meta_path, meta)
        (meta_path.parent / "summary.json").unlink()
        with self.assertRaisesRegex(ValueError, "incomplete"):
            analyze(self.out)
        self.assertEqual(run_demo(self.out, self.settings), dict(completed=1, skipped=9, total=10))

    def test_lock_prevents_simultaneous_writers(self):
        with output_lock(self.out):
            with self.assertRaisesRegex(ValueError, "locked"):
                run_demo(self.out, self.settings)
        self.assertFalse((self.out / "experiment.json").exists())

    def test_cli_plan_render_and_error_exit(self):
        def cli(*args):
            return subprocess.run([sys.executable, str(ROOT / "harness.py"), *args],
                                  cwd=self.root, capture_output=True, text=True)
        for command in ("plan", "render"):
            result = cli(command, "--out", str(self.out))
            self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(read_json(self.out / "plan.json")["total"], 200)
        self.assertEqual(len(read_json(self.out / "dummy-p1.json")["items"]), 8)
        missing = self.root / "missing"
        result = cli("analyze", "--out", str(missing))
        self.assertNotEqual(result.returncode, 0)
        self.assertFalse(missing.exists())


if __name__ == "__main__":
    unittest.main()
