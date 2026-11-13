from http.server import BaseHTTPRequestHandler, HTTPServer
import json
from pathlib import Path
import tempfile
from threading import Thread
import unittest
from unittest.mock import patch

from k3d_smoke import run_smoke
from model_request import completion, read_stream
from run_config import RunConfig
from storage import read_json


class ModelRequestTests(unittest.TestCase):
    def test_stream_timing_and_incomplete_response(self):
        events = [b": ping\n", b"\n", b'data: {"content":""}\n', b"\n",
                  b'data: {"content":" "}\n', b"\n", b'data: {"content":"Hi"}\n', b"\n"]
        metrics = dict(ttft_raw_ms=None, ttft_ms=None, rtt_median_ms=10, tpot_ms=None)
        with patch("model_request.time.perf_counter", return_value=1.125):
            with self.assertRaisesRegex(ValueError, "terminal"):
                read_stream(events, 1, metrics)
        self.assertEqual(metrics["ttft_raw_ms"], 125)
        self.assertEqual(metrics["ttft_ms"], 115)
        self.assertIsNone(metrics["tpot_ms"])
        read_stream([b'data: {"stop":true}\n', b"\n"], 1, metrics)
        self.assertIsNone(metrics["tpot_ms"])

    def test_completion_before_delete_and_failure_record(self):
        order = []

        class Handler(BaseHTTPRequestHandler):
            def do_POST(self):
                order.append(self.path)
                body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
                self.send_response(self.server.reply_code if body["n_predict"] == (16 if body["stream"] else 1) else 400)
                self.end_headers()
                if body["stream"]:
                    self.wfile.write(b'data: {"content":"Hi"}\n\ndata: {"stop":true,"timings":{"predicted_per_token_ms":12.5}}\n\n')
                else:
                    self.wfile.write(b'{"content":"Hi"}')

            def log_message(self, *args):
                pass

        root = Path(__file__).resolve().parents[1] / "outputs"
        root.mkdir(exist_ok=True)
        with HTTPServer(("127.0.0.1", 0), Handler) as server, tempfile.TemporaryDirectory(dir=root) as tmp:
            worker = Thread(target=server.serve_forever, daemon=True)
            worker.start()
            try:
                folder = Path(tmp)
                template = folder / "pod.json"
                template.write_text('{"apiVersion":"v1","kind":"Pod","spec":{"containers":[{"name":"s","image":"s"}]}}')
                cfg = RunConfig("real_gpu", "test", "exp", "eval", None)
                pod = {}

                def kubectl(context, *args, **kwargs):
                    order.append(args[2])
                    if args[2] == "create":
                        pod.update(read_json(Path(args[-1])))
                        pod["metadata"]["uid"] = "uid1"
                        pod["spec"]["nodeName"] = "test"
                        pod["status"] = dict(phase="Running", conditions=[dict(type="Ready", status="True")])
                    if args[-1] == "jsonpath={.spec.nodeName}":
                        return pod["spec"]["nodeName"]
                    if args[-1] == "json":
                        return json.dumps({"items": [pod] if args[3] == "pods" else []})
                    return ""

                for code, stream in ((200, False), (200, True), (503, True)):
                    order.clear()
                    server.reply_code = code
                    with patch("node_rtt.ping_samples", return_value=[0, 0, 0, 1, 2]) as ping, patch("k3d_smoke.kubectl", side_effect=kubectl), patch("model_request.request_pod",
                            side_effect=lambda cfg, name, port, streaming, rtt: completion(server.server_port, streaming, rtt)):
                        if code == 200:
                            targets = {"other": "192.0.2.2", "test": "192.0.2.1"} if stream else None
                            run_smoke(folder, cfg, template, 8080, stream, rtt_targets=targets)
                        else:
                            with self.assertRaisesRegex(ValueError, "503"):
                                run_smoke(folder, cfg, template, 8080, stream)
                    meta = read_json(folder / "meta" / (pod["metadata"]["name"] + ".json"))
                    record = meta["http_request"]
                    probed = stream and code == 200
                    if probed:
                        ping.assert_called_once_with("192.0.2.1")
                        self.assertEqual(record["rtt_measurement"]["node"], meta["node"])
                    self.assertEqual(order, ["create", "wait"] + (["get"] if probed else []) +
                                     ["/completion", "get", "get", "delete", "get"])
                    self.assertEqual(record["http_status"], code)
                    self.assertGreaterEqual(record["elapsed_ms"], 0)
                    self.assertEqual(record["error"] is None, code == 200)
                    if stream:
                        self.assertEqual(record["tpot_ms"], 12.5 if code == 200 else None)
                        self.assertEqual(record["ttft_raw_ms"] is not None, code == 200)
                        self.assertEqual(record["ttft_ms"], record["ttft_raw_ms"] if probed else None)
                    self.assertEqual(meta["cleanup"], "verified_absent")
            finally:
                server.shutdown()
                worker.join()
