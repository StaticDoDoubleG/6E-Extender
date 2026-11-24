from contextlib import ExitStack
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

import run_s2_matrix as matrix
from extender_metrics import METRICS
from pod_batch import deploy_batch
from round_plan import plan_round
from run_config import RunConfig
from s1_deploy import deploy_round
from storage import read_json

from test_extender_metrics import metrics

ROOT = Path(__file__).resolve().parent.parent
CLUSTER = RunConfig("real_gpu", "capstone", "exp", "team-eval", Path("evaluation"))


class S2MatrixTests(unittest.TestCase):
    def test_plans_follow_proposal_conditions(self):
        plans = [plan_round(CLUSTER, path, config_override="b3", seed_override=1, s2_matrix=True, rho_override=rho)
                 for path, rho in matrix.CONDITIONS]
        self.assertEqual([(len(p["pods"]), p["rho"]) for p in plans], [(8, 0.3), (8, 0.6), (8, 0.9), (7, 0.9)])
        self.assertTrue(all(p["scenario"] == "S2" and p["s2_matrix"] and p["measure_s"] == 600 for p in plans))
        self.assertTrue(all("vram_mib" in pod for p in plans for pod in p["pods"]))
        self.assertEqual(plans[3]["allowed_nodes"], ["gpu-3070", "gpu-3050"])
        rates = [sum(p["requests_per_second"].values()) for p in plans[:3]]
        self.assertAlmostEqual(rates[1], 2 * rates[0])

    def test_load_pool_covers_requests_waiting_for_client_timeout(self):
        from s2_load import concurrency_limit
        for path, rho in matrix.CONDITIONS:
            plan = plan_round(CLUSTER, path, config_override="b1", seed_override=1, s2_matrix=True, rho_override=rho)
            rate = sum(plan["requests_per_second"].values())
            self.assertGreaterEqual(concurrency_limit(plan), rate * 30)
        self.assertEqual(concurrency_limit({"requests_per_second": {"a": 0.1}}), 64)

    def test_s2_matrix_requires_real_gpu_s2(self):
        with self.assertRaisesRegex(ValueError, "S2 matrix"):
            plan_round(CLUSTER, ROOT / "round.s1.full.json", s2_matrix=True)

    def test_b2_and_b3_templates_apply_to_s2_matrix_rounds(self):
        for config, check in (("b3", lambda m: m["spec"]["containers"][0]["resources"]["limits"]["fdda.io/vram-mib"]),
                              ("b2", lambda m: m["spec"]["topologySpreadConstraints"])):
            plan = plan_round(CLUSTER, matrix.FULL, config_override=config, seed_override=1,
                              s2_matrix=True, rho_override=0.3)
            with tempfile.TemporaryDirectory() as tmp, patch("s1_deploy.deploy_batch") as batch:
                deploy_round(Path(tmp), CLUSTER, plan, workload=lambda *a: None)
                for manifest in batch.call_args.args[1]:
                    self.assertTrue(check(manifest))

    def test_extender_p95_recorded_for_s2_matrix_rounds(self):
        before, after = metrics(filter=[1, 1, 1]), metrics(filter=[9, 9, 9], bind=[8, 8, 8])
        for config, measured in (("p2", True), ("b1", False)):
            with self.subTest(config=config), tempfile.TemporaryDirectory() as tmp:
                out = Path(tmp)
                responses = iter([before, after])
                operations = []

                def kubectl(context, *args, **kwargs):
                    if args == ("get", "--raw", METRICS):
                        operations.append("metrics")
                        return next(responses)
                    return ""

                meta = dict(run_id="s2-test", backend="real_gpu", context="capstone", namespace="exp",
                            config=config, scenario="S2", seed=1, rho=0.9, pods_planned=0, result_kind="s2_load",
                            pods={}, errors=[], measurements={"extender_p95_ms": None})
                with (patch("pod_batch.kubectl", side_effect=kubectl), patch("pod_batch.snapshot", return_value=True),
                      patch("pod_batch.delete_run_pods")):
                    deploy_batch(out, [], {}, meta, CLUSTER, plan={"s2_matrix": True},
                                 workload=lambda *a: operations.append("load"))
                saved = read_json(out / "meta/s2-test.json")
                if measured:
                    self.assertEqual(operations, ["metrics", "load", "metrics"])
                    self.assertEqual(saved["extender_processing"]["requests"], 16)
                    self.assertIsNotNone(saved["measurements"]["extender_p95_ms"])
                else:
                    self.assertEqual(operations, ["load"])
                    self.assertNotIn("extender_processing", saved)

    def test_matrix_runs_conditions_per_config_and_resumes(self):
        with tempfile.TemporaryDirectory() as tmp, ExitStack() as patches:
            out = Path(tmp)
            patches.enter_context(patch("sys.argv", ["run_s2_matrix", "--out", tmp, "--execute",
                                                     "--configs", "b1", "b3", "p2", "--seeds", "1", "2"]))
            for name, result in [("load_run_config", CLUSTER), ("empty_namespace", None),
                                 ("preflight", {"passed": True}), ("check_nodes", None),
                                 ("ledger_clear", None), ("kubectl", "Bound"), ("find_bash", "test-bash")]:
                patches.enter_context(patch.object(matrix, name, return_value=result))
            mode = patches.enter_context(patch.object(matrix, "switch"))
            series = patches.enter_context(patch.object(matrix, "run_series"))
            series.side_effect = [None] * 4 + [None, ValueError("API unavailable")]
            with self.assertRaisesRegex(ValueError, "API unavailable"):
                matrix.main()
            self.assertEqual([c.args[1:3] for c in mode.call_args_list], [("b3", False), ("b3", True)])
            self.assertEqual(read_json(out / "s2-matrix/state.json")["finished"], ["b1"])
            first = series.call_args_list[0]
            self.assertEqual(first.args[3], "s2-matrix-full-rho03-b1")
            self.assertEqual((first.args[6], first.kwargs["rho"], first.kwargs["s2_matrix"]), (8080, 0.3, True))
            self.assertEqual(series.call_args_list[3].args[3], "s2-matrix-reduced-rho09-b1")
            series.side_effect = None
            series.reset_mock()
            matrix.main()
            self.assertEqual([c.args[3] for c in series.call_args_list][-1], "s2-matrix-reduced-rho09-p2")
            self.assertEqual(series.call_count, 8)
            series.reset_mock()
            matrix.main()
            series.assert_not_called()


if __name__ == "__main__":
    unittest.main()
