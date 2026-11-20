"""가짜 백엔드: 클러스터 없이 sweep 전체 흐름을 검증한다.

파드마다 로컬 HTTP 서버(llama-server 흉내: /health, /props, /completion 스트리밍)를 띄우고,
VRAM은 'KV 계산식 + 고정 비용'으로 만든 값을 Prometheus 대신 돌려준다.
GPU 용량을 넘기면 실제처럼 cuda_oom으로 실패한다. 숫자는 전부 가짜다.
"""
from contextlib import contextmanager
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import threading
import time

KV_KIB = {"qwen2.5-0.5b": 12, "qwen2.5-1.5b": 28, "qwen2.5-3b": 36}
WEIGHTS = {"qwen2.5-0.5b": 420, "qwen2.5-1.5b": 1120, "qwen2.5-3b": 1960}
BASE_TPOT = {"qwen2.5-0.5b": 4.0, "qwen2.5-1.5b": 6.5, "qwen2.5-3b": 9.0}
GPU_SLOW = {"gpu-3070": 1.0, "gpu-3050": 2.3, "gpu-1050ti": 2.6}


def fake_vram(model, ctx, node):
    return WEIGHTS[model] + KV_KIB[model] * ctx // 1024 + 180 + (230 if node == "gpu-3070" else 210)


class FakeBackend:
    def __init__(self, cfg, time_scale=0.01):
        self.mem = {g["node"]: g["memory_mib"] for g in cfg["gpus"]}
        self.time_scale = time_scale
        self.pods = {}  # name -> dict(node, model, ctx, vram, server)
        self.lock = threading.Lock()

    def _peers(self, node):
        return sum(1 for p in self.pods.values() if p["node"] == node)

    def _server(self, name):
        backend = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *a):
                pass

            def _json(self, obj):
                data = json.dumps(obj).encode()
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(data)))
                self.end_headers()
                self.wfile.write(data)

            def do_GET(self):
                if self.path == "/health":
                    self._json({"status": "ok"})
                elif self.path == "/props":
                    self._json({"build_info": "fake-b0000"})
                else:
                    self.send_error(404)

            def do_POST(self):
                body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
                pod = backend.pods[name]
                n = body.get("n_predict", 16)
                tpot = BASE_TPOT[pod["model"]] * GPU_SLOW[pod["node"]] * (1 + 0.7 * (backend._peers(pod["node"]) - 1))
                self.send_response(200)
                self.send_header("Content-Type", "text/event-stream")
                self.end_headers()
                time.sleep(0.02 * backend.time_scale * 10)
                self.wfile.write(b'data: {"content": "Hi", "stop": false}\n\n')
                time.sleep(n * tpot / 1000 * backend.time_scale)
                final = {"content": "", "stop": True, "timings": {
                    "predicted_n": n, "predicted_per_token_ms": tpot, "prompt_ms": 15.0}}
                self.wfile.write(b"data: " + json.dumps(final).encode() + b"\n\n")

        srv = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        srv.daemon_threads = True
        threading.Thread(target=srv.serve_forever, daemon=True).start()
        return srv

    def launch(self, pods):
        result = {}
        for p in pods:
            vram = fake_vram(p["model"], p["ctx"], p["node"])
            with self.lock:
                used = sum(q["vram"] for q in self.pods.values() if q["node"] == p["node"])
                if used + vram > self.mem[p["node"]]:
                    result[p["name"]] = dict(ok=False, reason="cuda_oom", offloaded=None,
                                             log_tail="CUDA error: out of memory", image_id=None)
                    self.pods[p["name"]] = dict(p, vram=0, server=None)
                    continue
                self.pods[p["name"]] = dict(p, vram=vram, server=None)
            self.pods[p["name"]]["server"] = self._server(p["name"])
            result[p["name"]] = dict(ok=True, reason=None, offloaded="37/37", log_tail="",
                                     image_id="fake@sha256:0")
        return result

    def delete(self, names):
        for n in names:
            pod = self.pods.pop(n, None)
            if pod and pod["server"]:
                pod["server"].shutdown()
                pod["server"].server_close()

    def leftover_pods(self, node=None):
        return [n for n, p in self.pods.items() if node is None or p["node"] == node]

    @contextmanager
    def endpoint(self, name):
        yield f"http://127.0.0.1:{self.pods[name]['server'].server_address[1]}"

    def node_processes(self, node):
        return [float(p["vram"]) for p in self.pods.values() if p["node"] == node and p["vram"]]

    def node_used(self, node):
        return float(sum(self.node_processes(node)) + 5)

    def node_labels(self, node):
        return {"nvidia.com/cuda.driver-version.full": "fake"}
