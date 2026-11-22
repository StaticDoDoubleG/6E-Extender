import csv
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from extender_metrics import METRICS, record_processing
from pod_batch import deploy_batch
from round_summary import aggregate
from run_config import RunConfig
from storage import read_json


def metrics(**verbs):
    lines = ["# TYPE extender_processing_seconds histogram", "extender_ready 1", "extender_storage_errors_total 0"]
    for verb, counts in verbs.items():
        for bound, count in zip(("0.1", "1", "+Inf"), counts):
            lines.append(f'extender_processing_seconds_bucket{{verb="{verb}",le="{bound}"}} {count}')
    return "\n".join(lines)


class ExtenderMetricsTests(unittest.TestCase):
    def test_matrix_round_persists_weighted_delta_before_aggregation(self):
        cluster = RunConfig("real_gpu", "capstone", "exp", "team-eval", None)
        before = metrics(filter=[21, 30, 40])
        # 19 filter samples <=100 ms and one new bind sample in (100, 1000] ms.
        after = metrics(filter=[40, 49, 59], bind=[0, 1, 1])
        for config in ("p1", "p2", "b1"):
            with self.subTest(config=config), tempfile.TemporaryDirectory() as tmp:
                out = Path(tmp)
                responses = iter([before, after])
                operations = []
                def kubectl(context, *args, **kwargs):
                    if args == ("get", "--raw", METRICS):
                        operations.append("metrics")
                        return next(responses)
                    self.assertEqual(args[2], "create")
                    operations.append("create")
                    return ""
                meta = dict(run_id="s1-test", backend="real_gpu", context="capstone", namespace="exp",
                            config=config, scenario="S1", seed=1, rho=None, gpu_set="2gpu", pods_planned=1,
                            result_kind="s1_deployment", pods={}, errors=[], measurements={"extender_p95_ms": None},
                            oom_evidence={"complete": True})
                with (patch("pod_batch.kubectl", side_effect=kubectl), patch("pod_batch.snapshot", return_value=True),
                      patch("oom_evidence.collect_oom"),
                      patch("pod_batch.delete_run_pods", side_effect=lambda *args: operations.append("delete"))):
                    deploy_batch(out, [], {}, meta, cluster, plan={"s1_matrix": True})
                saved = read_json(out / "meta/s1-test.json")
                aggregate(out)
                with (out / "summary.csv").open(encoding="utf-8") as source:
                    row = next(csv.DictReader(source))
                if config == "b1":
                    self.assertEqual(operations, ["create", "delete"])
                    self.assertEqual(row["extender_p95_ms"], "")
                    continue
                self.assertEqual(operations, ["metrics", "create", "delete", "metrics"])
                self.assertEqual(float(row["extender_p95_ms"]), 100)
                self.assertEqual(saved["extender_processing"]["requests"], 20)
                self.assertAlmostEqual(saved["extender_processing"]["by_verb"]["bind"]["p95_ms"], 955)
                for boundary, expected in [("before", before), ("after", after)]:
                    raw = out / "raw/s1-test" / f"extender-{boundary}.prom"
                    self.assertEqual(raw.read_text().strip(), expected)

    def test_idle_or_invalid_interval_is_unmeasured(self):
        start = metrics(bind=[3, 4, 6])
        for end in (start, metrics(), metrics(bind=[2, 3, 5]), metrics(bind=[4, 4, 6]),
                    start.replace('le="0.1"', 'le="0.2"'), start.replace('+Inf', '2')):
            meta = {"measurements": {}}
            record_processing(meta, start, end)
            self.assertIsNone(meta["measurements"]["extender_p95_ms"])
            self.assertTrue(meta["extender_processing"]["unmeasured_reason"])

    def test_first_scrape_without_verbs_and_open_ended_bucket(self):
        meta = {"measurements": {}}
        record_processing(meta, metrics(), metrics(prioritize=[0, 0, 1]))
        self.assertEqual(meta["measurements"]["extender_p95_ms"], 1000)
