import json
import unittest
from unittest.mock import patch

from preflight import preflight
from run_config import RunConfig


class PreflightTests(unittest.TestCase):
    config = RunConfig("real_gpu", "cluster", "exp", "team-eval", None)

    def call(self, context, *args, **kwargs):
        if args[:2] == ("auth", "whoami"):
            return "member-eval"
        if args[:2] == ("get", "nodes"):
            return json.dumps({"items": [{"metadata": {"name": "gpu"}, "spec": {}, "status": {
                "allocatable": {"nvidia.com/gpu": "1"}, "conditions": [{"type": "Ready", "status": "True"}]}}]})
        if args[:2] == ("auth", "can-i"):
            return "yes"
        if "deployment" in args:
            return json.dumps({"metadata": {"generation": 2}, "status": {"observedGeneration": 2,
                               "updatedReplicas": 1, "replicas": 1, "availableReplicas": 1}})
        if args == ("-n", "exp", "get", "pods", "-o", "json"):
            return '{"items":[]}'
        self.fail(f"Unexpected command {args}")

    def test_complete_and_wrong_model(self):
        for model, passed in (("served", True), ("missing", False)):
            with patch("preflight.kubectl", side_effect=self.call), patch("preflight.server_json",
                    side_effect=[{"status": "ok"}, {"data": [{"id": "served"}]}]):
                report = preflight(self.config, "team-sched/b1", "http://localhost", model)
            self.assertEqual(report["passed"], passed)
            self.assertFalse(any(c["status"] == "skipped" for c in report["checks"]))

    def test_unreachable_api_stops_kubectl(self):
        with patch("preflight.kubectl", side_effect=ValueError("connection timeout")) as run:
            report = preflight(self.config)
        run.assert_called_once()
        self.assertFalse(report["passed"])
        self.assertEqual(report["checks"][0]["detail"], "connection timeout")
