"""probe 모드(공식 경로): Prometheus 조회가 클러스터 안 파드의 wget으로만 나가는지, :9400을 안 쓰는지 확인."""
import json
from pathlib import Path
import sys
import unittest
from unittest import mock

HERE = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(HERE))
import yaml  # noqa: E402
import cluster  # noqa: E402


class R:
    def __init__(self, out="", rc=0):
        self.stdout, self.stderr, self.returncode = out, "", rc


def prom(*vals):
    return json.dumps({"status": "success", "data": {"resultType": "vector", "result": [
        {"metric": {"node": "gpu-3070", "pid": str(i)}, "value": [0, str(v)]} for i, v in enumerate(vals)]}})


class Probe(unittest.TestCase):
    def setUp(self):
        self.cfg = yaml.safe_load((HERE / "config.yaml").read_text(encoding="utf-8"))
        self.calls = []

    def backend(self, replies):
        b = cluster.KubeBackend(self.cfg, HERE / "pod-template.yaml")
        it = iter(replies)

        def fake(*args, input=None, check=True, namespaced=True, timeout=180):
            self.calls.append((args, input))
            if args[0] == "exec":
                return next(it)
            return R()
        b.kubectl = fake
        return b

    def test_config_uses_probe(self):
        self.assertEqual(self.cfg["prometheus"]["mode"], "probe")

    def test_exporter_mode_refused_without_admin_flag(self):
        self.cfg["prometheus"]["mode"] = "exporter"
        with self.assertRaises(ValueError):
            cluster.KubeBackend(self.cfg, HERE / "pod-template.yaml")

    def test_queries_go_through_probe_pod(self):
        b = self.backend([R(prom(2244.0)), R(prom(2253.0))])
        with mock.patch("urllib.request.urlopen", side_effect=AssertionError("노트북에서 직접 HTTP 조회")):
            self.assertEqual(b.node_processes("gpu-3070"), [2244.0])
            self.assertEqual(b.node_used("gpu-3070"), 2253.0)
        applies = [c for c in self.calls if c[0][0] == "apply"]
        self.assertEqual(len(applies), 1, "probe 파드는 한 번만 만든다")
        pod = json.loads(applies[0][1])
        self.assertEqual(pod["metadata"]["labels"]["app"], "profiler-probe")  # 측정 파드 정리(app=profiler)에 안 걸림
        self.assertNotIn("nvidia.com/gpu", json.dumps(pod))
        execs = [c[0] for c in self.calls if c[0][0] == "exec"]
        for args in execs:
            url = args[-1]
            self.assertTrue(url.startswith("http://prometheus.infra.svc.cluster.local:9090/api/v1/query?"), url)
            self.assertNotIn("9400", url)
        self.assertIn("nvml_process_vram_used_mib", execs[0][-1].replace("%7B", "{"))

    def test_retry_then_fail(self):
        b = self.backend([R("", 1)] * 3)
        with mock.patch("time.sleep"):
            with self.assertRaises(RuntimeError):
                b.node_processes("gpu-3070")

    def test_close_deletes_probe(self):
        b = self.backend([])
        b.close()
        self.assertTrue(any(c[0][:3] == ("delete", "pod", "profiler-metrics-probe") for c in self.calls))


if __name__ == "__main__":
    unittest.main()
