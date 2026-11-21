from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from run_config import RunConfig
from series import run_series
from storage import read_json, write_json


class SeriesTests(unittest.TestCase):
    def test_resume_recovers_partial_round_and_skips_completed_seed(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "meta").mkdir()
            cluster = RunConfig("real_gpu", "ctx", "exp", "eval", None)
            args = (root, cluster, root / "settings", "pilot", ["b1", "p1"], [1, 2])
            calls = []

            def plan(cluster, path, config_override, seed_override, s1_matrix=False):
                return dict(config=config_override, seed=seed_override, scenario="S1", pods=[])

            def deploy(out, cluster, plan, run_id):
                calls.append((plan["config"], plan["seed"]))
                meta = dict(run_id=run_id, status="completed", cleanup="verified_absent", errors=[])
                if len(calls) == 2:
                    meta.update(status="running", cleanup="not_required")
                write_json(out / "meta" / (run_id + ".json"), meta)
                if meta["status"] == "running":
                    raise KeyboardInterrupt()
                return meta

            with (patch("series.plan_round", side_effect=plan),
                  patch("series.deploy_s1", side_effect=deploy),
                  patch("series.delete_run_pods") as cleanup, patch("series.aggregate")):
                with self.assertRaises(KeyboardInterrupt):
                    run_series(*args)
                state = read_json(root / "series" / "pilot.json")
                failed = state["rounds"]["b1-seed-2"][0]
                run_series(*args)
                run_series(*args)
                self.assertEqual(cleanup.call_args.args[2], ("-l", "harness-run=" + failed))
                self.assertEqual(calls, [("b1", 1), ("b1", 2), ("b1", 2), ("p1", 1), ("p1", 2)])
                with self.assertRaisesRegex(ValueError, "inputs changed"):
                    run_series(*args[:-1], [3])
