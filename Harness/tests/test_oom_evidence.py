import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from oom_evidence import collect_oom
from storage import read_json


class OomEvidenceTests(unittest.TestCase):
    def collect(self, status, current, previous=None):
        pod = dict(metadata=dict(name="test", uid="uid"), spec={"containers": [{"name": "llama"}]},
                   status={"containerStatuses": [dict(name="llama", **status)]})
        def call(verb, *args):
            if verb == "get":
                return json.dumps(dict(items=[pod]))
            result = previous if "--previous" in args else current
            if isinstance(result, Exception):
                raise result
            return result
        meta = dict(run_id="r", expected={"test": "ready"}, backend="real_gpu", measurements={"cuda_oom": None})
        with TemporaryDirectory() as tmp:
            collect_oom(call, Path(tmp), meta)
            evidence = read_json(Path(tmp) / "oom/evidence.json")
        return meta["measurements"]["cuda_oom"], evidence

    def test_kernel_kill_separate_from_cuda(self):
        count, report = self.collect(dict(restartCount=0, state={"terminated": {"reason": "OOMKilled"}}),
                                     "server started\nCPU out of memory")
        self.assertEqual(count, 0)
        self.assertTrue(report["pods"]["test"]["containers"]["llama"]["oom_killed"])

    def test_previous_instance_counted_once(self):
        count, _ = self.collect(dict(restartCount=1, state={"running": {}}), "server ready",
                                "CUDA error: out of memory\ncudaMalloc failed: out of memory")
        self.assertEqual(count, 1)

    def test_missing_evidence(self):
        for status, log in [(dict(restartCount=0, state={"waiting": {}}), None),
                            (dict(restartCount=0, state={"running": {}}), ValueError("Forbidden")),
                            (dict(restartCount=0, state={"running": {}}), ""),
                            (dict(restartCount=2, state={"running": {}}), "ready")]:
            with self.subTest(status=status, log=log):
                count, report = self.collect(status, log, "CUDA error: out of memory")
                self.assertIsNone(count)
                self.assertFalse(report["complete"])
