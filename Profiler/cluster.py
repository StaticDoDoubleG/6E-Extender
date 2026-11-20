"""실제 클러스터 백엔드: kubectl로 파드를 띄우고 Prometheus에서 VRAM을 읽는다.

sweep.py는 이 인터페이스만 쓴다(테스트는 fake.py의 같은 인터페이스로 대체):
  launch(pods) -> {name: dict(ok, reason, offloaded, log_tail, image_id)}
  endpoint(name) -> context manager, base URL
  delete(names)
  node_processes(node) -> [MiB, ...] | None (지표 없음)
  node_used(node) -> MiB | None
  node_labels(node) -> dict
"""
from contextlib import contextmanager
import json
from pathlib import Path
import re
import string
import subprocess
import tempfile
import threading
import time
import urllib.parse
import urllib.request

OOM_RE = re.compile(r"out of memory|failed to allocate|cudaMalloc failed|unable to allocate|CUDA error", re.I)
OFFLOAD_RE = re.compile(r"offloaded (\d+)/(\d+) layers to GPU")


def offload_status(log):
    m = OFFLOAD_RE.findall(log or "")
    if not m:
        return None
    done, total = map(int, m[-1])
    return f"{done}/{total}"


class KubeBackend:
    def __init__(self, cfg, template_path):
        self.k = cfg["kube"]
        self.p = cfg["prometheus"]
        self.models = cfg["models"]
        self.template = string.Template(Path(template_path).read_text(encoding="utf-8"))
        if self.p.get("mode") == "exporter" and not self.p.get("allow_admin_exporter"):
            raise ValueError("prometheus.mode=exporter는 관리자 VPN 피어 전용(팀원 환경 재현 아님). mode: probe를 쓸 것")
        self._probe_lock = threading.Lock()
        self._probe_ready = False
        self._probe_name = None

    # --- kubectl ---
    def _cmd(self, *args, namespaced=True):
        cmd = ["kubectl"]
        if self.k.get("context"):
            cmd += ["--context", self.k["context"]]
        if self.k.get("kubeconfig"):
            cmd += ["--kubeconfig", self.k["kubeconfig"]]
        if namespaced:
            cmd += ["-n", self.k["namespace"]]
        return cmd + list(args)

    def kubectl(self, *args, input=None, check=True, namespaced=True, timeout=180):
        r = subprocess.run(self._cmd(*args, namespaced=namespaced), input=input, text=True,
                           capture_output=True, timeout=timeout)
        if check and r.returncode != 0:
            raise RuntimeError(f"kubectl {' '.join(args)} 실패: {r.stderr.strip()}")
        return r

    def render(self, name, node, model, ctx):
        text = self._render(name, node, model, ctx)
        extra = [str(a) for a in self.k.get("extra_args") or []]
        if not extra:
            return text
        import yaml
        pod = yaml.safe_load(text)
        pod["spec"]["containers"][0]["args"] += extra  # 약속 A 인자 뒤에만 붙인다
        return yaml.safe_dump(pod, sort_keys=False)

    def _render(self, name, node, model, ctx):
        return self.template.substitute(name=name, namespace=self.k["namespace"], node=node,
                                        image=self.k["image"], model_path=self.models[model],
                                        ctx=ctx, port=self.k["port"],
                                        claim=self.k.get("model_claim", "model-store"))

    def launch(self, pods):
        """pods: [dict(name, node, model, ctx)]. 모두 만든 뒤 Ready 또는 실패까지 기다린다."""
        manifest = "\n---\n".join(self.render(**p) for p in pods)
        self.kubectl("apply", "-f", "-", input=manifest)
        deadline = time.monotonic() + self.k["ready_timeout_s"]
        result = {}
        pending = [p["name"] for p in pods]
        while pending and time.monotonic() < deadline:
            for name in list(pending):
                obj = json.loads(self.kubectl("get", "pod", name, "-o", "json").stdout)
                st = obj.get("status", {})
                ready = any(c["type"] == "Ready" and c["status"] == "True" for c in st.get("conditions", []))
                phase = st.get("phase")
                if ready or phase in ("Failed", "Succeeded"):
                    log = self.kubectl("logs", name, "--tail=400", check=False).stdout
                    cs = (st.get("containerStatuses") or [{}])[0]
                    term = (cs.get("state", {}).get("terminated") or {})
                    reason = None
                    if not ready:
                        reason = "cuda_oom" if OOM_RE.search(log) else (term.get("reason") or phase)
                    result[name] = dict(ok=ready, reason=reason, offloaded=offload_status(log),
                                        log_tail=log[-3000:], image_id=cs.get("imageID"))
                    pending.remove(name)
            time.sleep(2)
        for name in pending:
            log = self.kubectl("logs", name, "--tail=200", check=False).stdout
            result[name] = dict(ok=False, reason="ready_timeout", offloaded=offload_status(log),
                                log_tail=log[-3000:], image_id=None)
        return result

    def delete(self, names):
        """VPN·API가 잠깐 끊겨도 남지 않게, 실제로 사라질 때까지 재시도한다."""
        names = list(names)
        for attempt in range(10):
            if not names:
                return
            try:
                self.kubectl("delete", "pod", *names, "--ignore-not-found", "--wait=true", "--timeout=180s",
                             check=False, timeout=240)
                left = set(self.leftover_pods())
                names = [n for n in names if n in left]
            except Exception:
                pass
            if names:
                time.sleep(min(60, 5 * (attempt + 1)))
        raise RuntimeError(f"파드 삭제 실패: {names}")

    def leftover_pods(self, node=None):
        r = self.kubectl("get", "pods", "-l", "app=profiler", "-o",
                         "jsonpath={range .items[*]}{.metadata.name} {.spec.nodeSelector.kubernetes\\.io/hostname}{'\\n'}{end}")
        rows = [line.split() for line in r.stdout.splitlines() if line.strip()]
        return [x[0] for x in rows if node is None or (len(x) > 1 and x[1] == node)]

    @contextmanager
    def endpoint(self, name):
        port = self.k["port"]
        if self.k.get("access") == "pod-ip":
            ip = self.kubectl("get", "pod", name, "-o", "jsonpath={.status.podIP}").stdout.strip()
            yield f"http://{ip}:{port}"
            return
        with tempfile.TemporaryDirectory() as tmp:
            log = Path(tmp) / "pf.log"
            with log.open("wb") as out:
                proc = subprocess.Popen(self._cmd("port-forward", "--address=127.0.0.1", f"pod/{name}", f":{port}"),
                                        stdout=out, stderr=subprocess.STDOUT)
                try:
                    deadline = time.monotonic() + 20
                    while time.monotonic() < deadline:
                        text = log.read_text(encoding="utf-8", errors="replace")
                        if proc.poll() is not None:
                            raise RuntimeError("port-forward 실패: " + text.strip())
                        m = re.search(r"Forwarding from 127\.0\.0\.1:(\d+) ->", text)
                        if m:
                            yield f"http://127.0.0.1:{m.group(1)}"
                            return
                        time.sleep(0.1)
                    raise RuntimeError("port-forward 시작 시간 초과")
                finally:
                    if proc.poll() is None:
                        proc.kill()
                    proc.wait()

    # --- Prometheus ---
    # probe 모드: 팀원 권한 공식 경로(Deploy/storage/MODEL_STORAGE_SPEC.md 2.1).
    # team-serving 안의 작은 파드에서 Prometheus를 직접 조회하고, 노트북은 kubectl exec로 결과만 받는다.
    # 노드 수집기(:9400) 직접 접근·포트포워드 중계를 쓰지 않는다. GPU를 쓰지 않고 label이 달라 측정 파드 정리에 걸리지 않는다.
    PROBE_LABEL = "profiler-probe"

    def _probe_manifest(self):
        name = self.p.get("probe_pod", "profiler-metrics-probe")
        return name, json.dumps({
            "apiVersion": "v1", "kind": "Pod",
            "metadata": {"name": name, "namespace": self.k["namespace"], "labels": {"app": self.PROBE_LABEL}},
            "spec": {"restartPolicy": "Never", "terminationGracePeriodSeconds": 1,
                     "containers": [{"name": "probe", "image": self.p.get("probe_image", "busybox:1.36"),
                                     "command": ["sh", "-c", "sleep 86400"],
                                     "resources": {"requests": {"cpu": "10m", "memory": "16Mi"},
                                                   "limits": {"memory": "32Mi"}}}]}})

    def _ensure_probe(self):
        with self._probe_lock:
            if self._probe_ready:
                return self._probe_name
            name, manifest = self._probe_manifest()
            self.kubectl("apply", "-f", "-", input=manifest)
            self.kubectl("wait", "--for=condition=Ready", f"pod/{name}", "--timeout=180s", timeout=240)
            self._probe_name, self._probe_ready = name, True
            return name

    def close(self):
        """probe 파드를 지운다(측정 끝·중단 때 sweep이 부른다)."""
        if self.p.get("mode") != "probe":
            return
        name, _ = self._probe_manifest()
        self.kubectl("delete", "pod", name, "--ignore-not-found", "--wait=true", "--timeout=120s",
                     check=False, timeout=180)
        self._probe_ready = False

    def _fetch_json(self, url):
        if self.p.get("mode") == "probe":
            for attempt in range(3):
                name = self._ensure_probe()
                r = self.kubectl("exec", name, "--", "wget", "-qO-", "-T", "15", url, check=False, timeout=60)
                if r.returncode == 0 and r.stdout.strip():
                    return json.loads(r.stdout)
                time.sleep(2 * (attempt + 1))
            raise RuntimeError(f"probe 조회 실패: {r.stderr.strip()[:200]}")
        with urllib.request.urlopen(url, timeout=15) as r:
            return json.load(r)

    def _query(self, q):
        url = self.p["url"].rstrip("/") + "/api/v1/query?" + urllib.parse.urlencode({"query": q})
        body = self._fetch_json(url)
        if body.get("status") != "success":
            raise RuntimeError(f"Prometheus 오류: {body}")
        return [(s["metric"], float(s["value"][1])) for s in body["data"]["result"]]

    def _exporter(self, node, metric):
        """노드 지표 수집기(:9400)를 직접 읽는다. Prometheus가 스크레이프하는 것과 같은 값."""
        url = self.p["exporters"][node]
        with urllib.request.urlopen(url, timeout=10) as r:
            text = r.read().decode("utf-8", "replace")
        vals = []
        for line in text.splitlines():
            m = re.match(rf'{re.escape(metric)}\{{([^}}]*)\}}\s+(\S+)', line)
            if m and f'node="{node}"' in m.group(1):
                vals.append(float(m.group(2)))
        return vals

    def node_processes(self, node):
        if self.p.get("mode") == "exporter":
            return self._exporter(node, self.p["process_metric"])
        return [v for _, v in self._query(f'{self.p["process_metric"]}{{node="{node}"}}')]

    def node_used(self, node):
        if self.p.get("mode") == "exporter":
            vals = self._exporter(node, self.p["node_used_metric"])
        else:
            vals = [v for _, v in self._query(f'{self.p["node_used_metric"]}{{node="{node}"}}')]
        return sum(vals) if vals else None

    def node_labels(self, node):
        r = self.kubectl("get", "node", node, "-o", "json", check=False, namespaced=False)
        if r.returncode != 0:
            return {"error": r.stderr.strip()[:200]}
        labels = json.loads(r.stdout)["metadata"].get("labels", {})
        return {k: v for k, v in labels.items() if k.startswith("nvidia.com/")}
