from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch
import json

from k3d_smoke import GPU_CONFIG, run_smoke
from storage import read_json


class SmokeTests(unittest.TestCase):
    def setUp(self):
        parent = Path(__file__).resolve().parents[1] / "outputs"
        parent.mkdir(exist_ok=True)
        temp = tempfile.TemporaryDirectory(dir=parent)
        self.addCleanup(temp.cleanup)
        self.out = Path(temp.name)
        self.fail = None
        self.node_reads = 0
        self.namespace_exists = False
        self.exists = False
        self.manifest = None
        self.config = read_json(GPU_CONFIG)
        self.enterContext(patch("k3d_smoke.kubectl", side_effect=self.kubectl))
        self.enterContext(patch("k3d_smoke.time.sleep"))

    def kubectl(self, context, *args, **kwargs):
        self.assertEqual(context, "k3d-" + self.config["cluster"])
        conditions = [{"type": "Ready", "status": "True"}]
        if args[:2] == ("get", "nodes"):
            self.node_reads += 1
            if self.fail == "connect":
                raise ValueError("connection refused")
            nodes = [{"spec": {}, "metadata": {"labels": {"sim/gpu": n["gpu"]}},
                      "status": {"conditions": conditions, "allocatable":
                                 {"nvidia.com/gpu": str(n["replicas"])} if self.node_reads > 1 else {}}}
                     for n in self.config["nodes"]]
            return json.dumps({"items": nodes})
        if args[:2] == ("get", "namespace"):
            return "namespace/exp" if self.namespace_exists else ""
        if args == ("create", "namespace", "exp"):
            self.namespace_exists = True
            return "namespace/exp created"
        self.assertEqual(args[:2], ("-n", "exp"))
        action = args[2]
        if action == "create":
            self.manifest = read_json(Path(args[-1]))
            self.exists = True
            if self.fail == "create":
                raise ValueError("create reply lost")
            return ""
        if action == "wait":
            if self.fail == "wait":
                raise ValueError("Ready timeout")
            return ""
        if args[3] == "events":
            self.assertIn("involvedObject.uid=uid1", args)
            return '{"items":[]}'
        self.assertIn("harness-run=" + self.manifest["metadata"]["labels"]["harness-run"], args)
        if action == "delete":
            if self.fail == "delete":
                raise ValueError("delete timeout")
            self.exists = False
            return ""
        if args[-1] == "name":
            return self.manifest["metadata"]["name"] if self.exists else ""
        pod = dict(metadata=dict(self.manifest["metadata"], uid="uid1"), spec={"nodeName": "agent-0"},
                   status={"phase": "Running", "conditions": conditions})
        return json.dumps({"items": [pod] if self.exists else []})

    def test_success_and_rerun(self):
        first = run_smoke(self.out)
        second = run_smoke(self.out)
        self.assertNotEqual(first["run_id"], second["run_id"])
        self.assertEqual(first["cleanup"], "verified_absent")
        self.assertEqual(first["status"], "completed")
        self.assertEqual(self.node_reads, 3)
        folder = self.out / "raw" / first["run_id"]
        self.assertEqual(read_json(folder / "manifest.json")["spec"]["schedulerName"], "default-scheduler")
        self.assertEqual(read_json(folder / "pods.json")[0]["metadata"]["uid"], first["uid"])
        self.assertEqual(read_json(folder / "events.json")["items"], [])

    def failed_run(self, failure):
        self.fail = failure
        with self.assertRaises(ValueError):
            run_smoke(self.out)
        meta = read_json(next((self.out / "meta").glob("*.json")))
        self.assertEqual(meta["status"], "failed")
        self.assertTrue(meta["errors"])
        return meta

    def test_connection_failure_before_pod(self):
        self.assertEqual(self.failed_run("connect")["cleanup"], "not_required")
        self.assertFalse(self.namespace_exists)

    def test_ready_timeout_observes_before_cleanup(self):
        meta = self.failed_run("wait")
        self.assertEqual(meta["cleanup"], "verified_absent")
        self.assertTrue((self.out / "raw" / meta["run_id"] / "events.json").is_file())

    def test_lost_create_reply_still_cleans_up(self):
        self.assertEqual(self.failed_run("create")["cleanup"], "verified_absent")
        self.assertFalse(self.exists)

    def test_cleanup_failure_marks_run_failed(self):
        self.assertEqual(self.failed_run("delete")["cleanup"], "unverified")
