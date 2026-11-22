from pathlib import Path
import unittest
from unittest.mock import patch

from round_plan import plan_round
from run_config import load_run_config
from s1_deploy import deploy_s1
from storage import read_json


class K3dBaselineTests(unittest.TestCase):
    def test_model_is_preserved_and_baseline_constraints_are_distinct(self):
        harness = Path(__file__).resolve().parents[1]
        config = load_run_config(harness / "run.k3d.example.json")
        settings = harness / "round.k3d.llama.json"
        manifests = {}
        for baseline in ("b1", "b2", "b3"):
            plan = plan_round(config, settings, config_override=baseline)
            with patch("s1_deploy.deploy_batch") as submit:
                deploy_s1(harness, config, plan)
            manifests[baseline] = submit.call_args.args[1][0]["spec"]
            self.assertEqual(manifests[baseline]["schedulerName"], "sched-" + baseline)
            self.assertEqual(manifests[baseline]["volumes"][0]["persistentVolumeClaim"]["claimName"],
                             "model-store")
        base, spread, vram = (manifests[key] for key in ("b1", "b2", "b3"))
        self.assertNotIn("topologySpreadConstraints", base)
        self.assertEqual(spread["containers"], base["containers"])
        self.assertEqual(spread["topologySpreadConstraints"][0]["labelSelector"],
                         {"matchLabels": {"model": "qwen2.5-3b"}})
        terms = spread["affinity"]["nodeAffinity"]["requiredDuringSchedulingIgnoredDuringExecution"]
        self.assertEqual(len(terms["nodeSelectorTerms"][0]["matchExpressions"][0]["values"]), 2)
        rows = read_json(harness.parent / "data/profiles/profile.json")
        gpus = read_json(settings)["gpus"]
        expected = max(r["vram_mib"] for r in rows if r["model"] == "qwen2.5-3b"
                       and r["gpu"] in gpus and r["ctx"] == 4096 and not r["corunners"])
        for field in ("requests", "limits"):
            resources = vram["containers"][0]["resources"][field]
            self.assertEqual(resources["fdda.io/vram-mib"], str(expected))
            self.assertEqual(resources["nvidia.com/gpu"], 1)
