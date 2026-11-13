import json
from contextlib import redirect_stderr, redirect_stdout
from io import StringIO
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from k3d_smoke import run_smoke
from harness import main
from pod_template import load_pod_template
from run_config import RunConfig
from storage import read_json


class TemplateTests(unittest.TestCase):
    def test_scheduler_selection_matches_preview_submission_and_meta(self):
        root = Path(__file__).resolve().parents[1] / "outputs"
        root.mkdir(exist_ok=True)
        with tempfile.TemporaryDirectory(dir=root) as temp:
            folder = Path(temp)
            path = folder / "pod.json"
            source = json.dumps(dict(apiVersion="v1", kind="Pod", spec=dict(
                containers=[dict(name="server", image="team/server")])))
            path.write_text(source, encoding="utf8")
            self.assertEqual(load_pod_template(path, "exp", "preview")["spec"]["schedulerName"], "default-scheduler")
            (folder / "credentials").touch()
            for scheduler in ("sched-b1", "sched-p1"):
                settings = dict(backend="real_gpu", context="team", experiment_namespace="exp",
                                harness_namespace="team-eval", kubeconfig="credentials", scheduler_name=scheduler)
                cfg = folder / "run.json"
                cfg.write_text(json.dumps(settings), encoding="utf8")
                args = ["--run-config", str(cfg), "--template", str(path), "--out", str(folder)]
                with redirect_stdout(StringIO()) as preview:
                    self.assertEqual(main(["template-render", *args]), 0)
                self.assertEqual(json.loads(preview.getvalue())["spec"]["schedulerName"], scheduler)
                with patch("k3d_smoke.kubectl", side_effect=[ValueError("offline"), '{"items":[]}', "", ""]) as api:
                    with redirect_stdout(StringIO()), redirect_stderr(StringIO()):
                        self.assertEqual(main(["template-deploy", *args]), 1)
                submitted = read_json(Path(api.call_args_list[0].args[-1]))
                run_id = submitted["metadata"]["labels"]["harness-run"]
                meta = read_json(folder / "meta" / (run_id + ".json"))
                self.assertEqual(submitted["spec"]["schedulerName"], scheduler)
                self.assertEqual(meta["scheduler_name"], scheduler)
            self.assertEqual(path.read_text(encoding="utf8"), source)

    def test_remote_deployment_uses_template_and_cleans_partial_create(self):
        root = Path(__file__).resolve().parents[1] / "outputs"
        root.mkdir(exist_ok=True)
        with tempfile.TemporaryDirectory(dir=root) as temp:
            folder = Path(temp)
            path = folder / "deployment.json"
            spec = dict(containers=[dict(name="server", image="team/server", args=["-c", "4096"])],
                        schedulerName="sched-b1", volumes=[{"name": "models", "emptyDir": {}}])
            path.write_text(json.dumps(dict(apiVersion="apps/v1", kind="Deployment", spec=dict(
                template=dict(metadata=dict(labels={"app": "server"}), spec=spec)))), encoding="utf8")
            config = RunConfig("real_gpu", "team", "exp", "team-eval", folder / "credentials")
            with patch("k3d_smoke.kubectl", side_effect=[ValueError("reply lost"), '{"items":[]}', "", ""]) as api:
                with self.assertRaisesRegex(ValueError, "reply lost"):
                    run_smoke(folder, config, path)
            calls = api.call_args_list
            self.assertTrue(all(c.args[:3] == ("team", "-n", "exp") and
                                c.kwargs["kubeconfig"] == config.kubeconfig for c in calls))
            self.assertEqual([c.args[3] for c in calls], ["create", "get", "delete", "get"])
            meta = read_json(next((folder / "meta").glob("*.json")))
            pod = read_json(folder / "raw" / meta["run_id"] / "manifest.json")
            self.assertEqual(pod["spec"], spec)
            self.assertEqual(pod["metadata"]["labels"], {"app": "server", "harness-run": meta["run_id"]})
            self.assertEqual(meta["cleanup"], "verified_absent")
            self.assertEqual(meta["result_kind"], "deployment_validation")
            path.write_text('{"apiVersion":"v1","kind":"Service"}', encoding="utf8")
            with self.assertRaises(ValueError):
                load_pod_template(path, "exp", "test")
