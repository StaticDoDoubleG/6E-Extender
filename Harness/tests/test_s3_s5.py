from contextlib import nullcontext
import csv
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from extender_metrics import METRICS
from series import run_series
from test_extender_metrics import metrics
from round_plan import plan_round
from round_summary import aggregate
from run_config import RunConfig
from s1_deploy import render_round_pod
from s2_load import run_s2
from s3_load import assess_g1, run_s3, verify_release
from s5_outcome import assess_round, matrix_g3
from scenario_plan import b3_overflow_example, churn_trace
from storage import read_json, write_json

ROOT = Path(__file__).resolve().parents[1]
CLUSTER = RunConfig("real_gpu", "capstone", "exp", "team-eval", None)


def plan(scenario, config, seed=1):
    return plan_round(CLUSTER, ROOT / f"round.{scenario}.full.json", config_override=config, seed_override=seed)


class ClusterFixture:
    def __init__(self):
        self.pods = {}
        self.deleted = []

    def call(self, context, nsflag, namespace, verb, resource, *args, **kwargs):
        if verb == "create":
            doc = read_json(Path(args[0]))
            for pod in doc.get("items", [doc]):
                name = pod["metadata"]["name"]
                pod["metadata"]["uid"] = name
                pod["spec"]["nodeName"] = "gpu-3050"
                pod["status"] = dict(phase="Running", conditions=[dict(type="Ready", status="True")],
                                     containerStatuses=[dict(name="llama", restartCount=0, state={"running": {}})])
                self.pods[name] = pod
        elif verb == "logs":
            return "CUDA_ERROR_OUT_OF_MEMORY" if resource.endswith("-1") else "model loaded"
        elif verb == "get" and resource == "events":
            return '{"items":[]}'
        elif verb == "get" and resource == "pod":
            return json.dumps(self.pods[args[0]])
        elif verb == "get" and args[-1] == "json":
            return json.dumps(dict(items=list(self.pods.values())))
        elif verb == "delete" and resource == "pod":
            self.deleted.append(args[0])
            del self.pods[args[0]]
        elif verb == "delete":
            self.pods.clear()
        return ""


class ReferenceRateTests(unittest.TestCase):
    def test_reference_placement_keeps_every_pod_at_rho(self):
        from round_plan import GPU_MEMORY_MIB, NODE_MARGIN_MIB, POD_MARGIN_MIB
        rows = read_json(ROOT.parent / "data/profiles/profile.json")
        vram = {(r["gpu"], r["model"], r["ctx"]): r["vram_mib"] for r in rows if not r["corunners"]}
        for scenario, rho in (("s2", .9), ("s5", .6)):
            a = plan(scenario, "p2")
            pods = {p["name"]: p for p in a["pods"]}
            placed = [n for names in a["reference_placement"].values() for n in names]
            self.assertEqual(sorted(placed), sorted(pods))
            for node, names in a["reference_placement"].items():
                gpu = a["node_gpus"][node] if "node_gpus" in a else dict(zip(a["allowed_nodes"], ("rtx3070", "rtx3050-6g", "gtx1050ti")))[node]
                self.assertLessEqual(len(names), 4)
                used = sum(vram[gpu, pods[n]["model"], pods[n]["ctx"]] + POD_MARGIN_MIB for n in names)
                self.assertLessEqual(used, GPU_MEMORY_MIB[gpu] - NODE_MARGIN_MIB)
            for name, rate in a["requests_per_second"].items():
                # No Pod is offered more than rho of its capacity in the reference placement.
                self.assertLessEqual(rate / a["reference_cap_rps"][name], rho + 1e-9)
                self.assertAlmostEqual(rate, rho * a["reference_cap_rps"][name])

    def test_slow_gpu_pod_is_not_overloaded(self):
        # Formerly a 3B Pod got 0.368 req/s while a solo 3B on the 1050 Ti serves 0.236.
        a = plan("s5", "b1")
        rows = read_json(ROOT.parent / "data/profiles/profile.json")
        solo = {r["gpu"]: r["cap_rps"] for r in rows
                if r["model"] == "qwen2.5-3b" and r["ctx"] == 4096 and not r["corunners"]}
        for name in a["reference_placement"]["gpu-1050ti"]:
            if name.startswith("qwen2.5-3b"):
                self.assertLessEqual(a["requests_per_second"][name], .6 * solo["gtx1050ti"] + 1e-9)

    def test_reference_rates_are_shared_by_configs(self):
        rates = {c: plan("s5", c)["requests_per_second"] for c in ("b1", "b2", "b3", "p1", "p2")}
        self.assertEqual(len({json.dumps(r, sort_keys=True) for r in rates.values()}), 1)


class BatchGateTests(unittest.TestCase):
    def test_initial_pods_are_gated_and_released_in_order(self):
        from pod_batch import release_gates
        a = plan("s5", "p2")
        doc = render_round_pod(CLUSTER, a, a["pods"][0], "trial", "trial-1", gated=True)
        self.assertEqual(doc["spec"]["schedulingGates"], [{"name": "fdda.io/batch"}])
        self.assertNotIn("schedulingGates", render_round_pod(CLUSTER, a, a["pods"][0], "trial", "trial-1")["spec"])
        manifests = [dict(metadata=dict(name=f"p{i}"), spec=dict(schedulingGates=[{"name": "fdda.io/batch"}]))
                     for i in (2, 1, 3)]
        calls = []
        listed = iter([["p2"], ["p2", "p1", "p3"]])

        def call(*args):
            calls.append(args)
            if args[0] == "get":
                return json.dumps(dict(items=[dict(metadata=dict(name=n)) for n in next(listed)]))
            return ""
        with patch("pod_batch.time"):
            release_gates(call, ("-l", "x"), manifests)
        self.assertEqual([c[2] for c in calls if c[0] == "patch"], ["p2", "p1", "p3"])
        self.assertEqual([c[0] for c in calls], ["get", "get", "patch", "patch", "patch"])


class ScenarioTests(unittest.TestCase):
    def test_churn_schedule_and_requests(self):
        a = plan("s3", "b1")
        b = plan("s3", "p2")
        self.assertEqual(a["events"], b["events"])
        self.assertNotEqual(a["events"], plan("s3", "b1", 2)["events"])
        active = {p["name"] for p in a["pods"]}
        self.assertEqual(len(a["events"]), 20)
        previous = a["warmup_s"]
        for e in a["events"]:
            self.assertGreater(e["at_s"], previous)
            previous = e["at_s"]
            if e["action"] == "delete":
                active.remove(e["pod"]["name"])
            else:
                self.assertNotIn(e["pod"]["name"], active)
                active.add(e["pod"]["name"])
            self.assertEqual(active, set(e["requests_per_second"]))
            for name, rate in e["requests_per_second"].items():
                self.assertAlmostEqual(rate, e["reference_cap_rps"][name] * .6)
        self.assertEqual(churn_trace(a), churn_trace(b))

    def test_s5_submitted_context_and_declaration(self):
        a = plan("s5", "b3")
        s2 = plan_round(CLUSTER, ROOT / "round.s2.full.json", config_override="b3", s2_matrix=True)
        self.assertTrue(a["b3_overflow_example"]["overflow_mib"])
        for pod, original in zip(a["pods"], s2["pods"]):
            doc = render_round_pod(CLUSTER, a, pod, "trial", "trial-1")
            container = doc["spec"]["containers"][0]
            self.assertEqual(container["args"][container["args"].index("-c") + 1],
                             "32768" if pod["model"] == "qwen2.5-3b" else "4096")
            for field in ("requests", "limits"):
                self.assertEqual(int(container["resources"][field]["fdda.io/vram-mib"]), original["vram_mib"])
            rate = doc["metadata"]["annotations"]["fdda.io/request-rate"]
            self.assertNotIn("e", rate)
            self.assertAlmostEqual(float(rate), a["requests_per_second"][pod["name"]])
            pod["profile_vram_mib"] = dict.fromkeys(a["allowed_nodes"], 1)
        with self.assertRaisesRegex(ValueError, "No B3-admissible"):
            b3_overflow_example(a, read_json(Path(a["profile"])))

    def test_request_rate_annotation_only_on_load_rounds(self):
        s2 = plan_round(CLUSTER, ROOT / "round.s2.full.json", config_override="p2", s2_matrix=True)
        pod = s2["pods"][0]
        doc = render_round_pod(CLUSTER, s2, pod, "trial", "trial-1")
        self.assertAlmostEqual(float(doc["metadata"]["annotations"]["fdda.io/request-rate"]),
                               s2["requests_per_second"][pod["name"]])
        s1 = dict(s2, scenario="S1", requests_per_second={})
        doc = render_round_pod(CLUSTER, s1, pod, "trial", "trial-1")
        self.assertNotIn("fdda.io/request-rate", doc["metadata"].get("annotations", {}))

    def test_s5_evidence_and_summary(self):
        a = plan("s5", "b3")
        a.update(warmup_s=0, measure_s=.001)
        cluster = ClusterFixture()
        with tempfile.TemporaryDirectory() as tmp, patch("pod_batch.kubectl", cluster.call), patch(
                "s2_load.forward_pod", return_value=nullcontext(9000)):
            out = Path(tmp)
            result = run_s2(out, CLUSTER, a, 8080, run_id="s5-test")
            self.assertEqual(result["measurements"]["cuda_oom"], 1)
            self.assertEqual(result["g3"]["observation"], "failure_observed")
            self.assertEqual(result["g3"]["affected_pods"], ["s5-test-1"])
            self.assertEqual(result["cleanup"], "verified_absent")
            self.assertEqual(result["observed_b3_placement"]["unassigned"], [])
            self.assertEqual(aggregate(out)["total"], 1)

    def test_s5_routes_late_ready_pod_and_preserves_first_failure(self):
        a = plan("s5", "b3")
        a.update(warmup_s=0, measure_s=.6)
        name = a["pods"][0]["name"]
        trace = [dict(pod=name, at_s=t, input_tokens=128, output_tokens=256) for t in (0, .55)]
        cluster = ClusterFixture()
        with tempfile.TemporaryDirectory() as tmp:
            out = Path(tmp)
            log = out / "raw/s5-late/requests.jsonl"

            def kubectl(context, *args, **kwargs):
                if cluster.pods and args[2:4] == ("get", "pods"):
                    ready = log.exists() and log.stat().st_size > 0
                    cluster.pods["s5-late-1"]["status"]["conditions"][0]["status"] = str(ready)
                return cluster.call(context, *args, **kwargs)

            with (patch("pod_batch.kubectl", kubectl), patch("pod_batch.time") as clock,
                  patch("s2_load.READINESS_POLL_S", .01), patch("s2_load.arrival_trace", return_value=trace),
                  patch("s2_load.forward_pod", return_value=nullcontext(9000)),
                  patch("s2_load.measure_node", return_value={"median_ms": 7}) as rtt,
                  patch("s2_load.completion", return_value=dict(status="ok", ttft_ms=1, tpot_ms=2))):
                clock.monotonic.side_effect = [0, 121]
                meta = run_s2(out, CLUSTER, a, 8080, {"gpu-3050": "127.0.0.1"}, run_id="s5-late")
            first, later = [json.loads(line) for line in log.read_text().splitlines()]
            self.assertEqual((first["status"], later["status"]), ("not_running", "ok"))
            self.assertEqual((later["actual_pod"], later["node"], later["rtt_median_ms"]),
                             ("s5-late-1", "gpu-3050", 7))
            self.assertEqual(meta["measurements"]["slo_violation_rate"], .5)
            self.assertTrue(meta["ever_ready"]["s5-late-1"])
            rtt.assert_called_once()

    def test_g3_distinguishes_startup_failure_from_missing_evidence(self):
        meta = dict(status="completed", pods={"p": {"uid": "id", "phase": "Failed"}},
                    planned_pods={"p": {}}, ever_ready={}, measurements={"cuda_oom": None},
                    oom_evidence={"complete": False})
        detail = dict(state={"terminated": {"reason": "StartError", "exitCode": 128}}, logs={})
        records = {"p": dict(uid="id", containers={"llama": detail}, issues=["missing log"])}
        report = assess_round(meta, records)
        self.assertEqual(report["observation"], "failure_observed")
        self.assertEqual(report["pods"]["p"]["startup_failures"][0]["reason"], "StartError")
        self.assertIsNone(report["pods"]["p"]["observed_cuda_oom_instances"])
        records["p"]["uid"] = "different"
        self.assertEqual(assess_round(meta, records)["observation"], "inconclusive")
        records["p"]["uid"] = "id"
        detail["state"] = {"waiting": {"reason": "ContainerCreating"}}
        self.assertEqual(assess_round(meta, records)["observation"], "inconclusive")
        meta["ever_ready"]["p"] = True
        self.assertEqual(assess_round(meta, records)["observation"], "inconclusive")
        meta["pods"]["p"]["phase"] = "Running"
        detail.update(state={"running": {}}, logs={"current": {"matching_lines": []}})
        records["p"]["issues"] = []
        meta["oom_evidence"]["complete"] = True
        meta["measurements"]["cuda_oom"] = 0
        self.assertEqual(assess_round(meta, records)["observation"], "zero_confirmed")

    def test_g3_matrix_uses_formal_seeds_and_latest_completed_attempt(self):
        with tempfile.TemporaryDirectory() as tmp:
            out = Path(tmp)
            (out / "meta").mkdir()
            (out / "series").mkdir()
            series = {c: "s5-" + c for c in ("b3", "p1", "p2")}
            for config, name in series.items():
                rounds = {}
                for seed in range(1, 6):
                    key = f"{config}-seed-{seed}"
                    rounds[key] = ["abandoned", key]
                    write_json(out / "meta" / (key + ".json"), dict(run_id=key, seed=seed, scenario="S5",
                               backend="real_gpu", config=config, status="completed", cleanup="verified_absent",
                               g3={"observation": "zero_confirmed"}))
                write_json(out / "series" / (name + ".json"), {"rounds": rounds})
            def observation(key, value):
                path = out / "meta" / (key + ".json")
                meta = read_json(path)
                meta["g3"]["observation"] = value
                write_json(path, meta)
            self.assertEqual(matrix_g3(out, series)["status"], "failed")
            observation("b3-seed-2", "failure_observed")
            self.assertEqual(matrix_g3(out, {"b3": "s5-b3"})["status"], "inconclusive")
            self.assertEqual(matrix_g3(out, series)["status"], "passed")
            observation("p1-seed-5", "inconclusive")
            self.assertEqual(matrix_g3(out, series)["status"], "inconclusive")
            observation("p2-seed-1", "failure_observed")
            self.assertEqual(matrix_g3(out, series)["status"], "failed")

    def test_s3_deleted_pods_survive_cleanup_and_aggregation(self):
        a = plan("s3", "b1")
        # Exercise one removal and replacement at real entry points in under two seconds.
        a["events"] = a["events"][:2]
        a["events"][0]["at_s"], a["events"][1]["at_s"] = 0, .03
        a.update(warmup_s=0, measure_s=1.2)
        trace = [dict(at_s=.4, route_quantile=.99, input_tokens=128, output_tokens=256)]
        cluster = ClusterFixture()
        with tempfile.TemporaryDirectory() as tmp, patch("pod_batch.kubectl", cluster.call), patch(
                "s3_load.forward_pod", return_value=nullcontext(9000)), patch(
                "s3_load.churn_trace", return_value=trace), patch(
                "s2_load.completion", return_value=dict(status="ok", ttft_ms=3, tpot_ms=4)):
            out = Path(tmp)
            result = run_s3(out, CLUSTER, a, 8080, run_id="s3-test")
            self.assertEqual(result["cleanup"], "verified_absent")
            self.assertFalse(cluster.pods)
            self.assertEqual(result["pods_planned"], 9)
            self.assertEqual(result["measurements"]["pods_ever_running"], 9)
            self.assertEqual(result["g1"]["status"], "not_applicable")
            self.assertEqual(result["g1"]["pods"][cluster.deleted[0]]["outcome"], "running_observed")
            folder = out / "raw/s3-test"
            report = read_json(folder / "oom/evidence.json")
            self.assertTrue(report["complete"])
            self.assertEqual(len(report["pods"]), 9)
            self.assertEqual(len(read_json(folder / "pods.json")), 9)
            self.assertEqual(report["observed_cuda_oom_instances"], 1)
            retired = report["pods"][cluster.deleted[0]]
            log = retired["containers"]["llama"]["logs"]["current"]["file"]
            self.assertTrue((folder / "oom" / log).is_file())
            self.assertEqual(len(read_json(folder / "lifecycle.json")), 2)
            request = json.loads((folder / "requests.jsonl").read_text())
            self.assertEqual(request["actual_pod"], "s3-test-arrival-2")
            self.assertEqual(request["node"], "gpu-3050")
            self.assertEqual(aggregate(out)["total"], 1)

    def test_release_waits_for_surviving_usage(self):
        a = plan("s3", "p1")
        snapshots = iter([1200, 512])
        def metrics(*args):
            return f'extender_ready 1\nextender_ledger_vram_mib{{node="gpu-3050"}} {next(snapshots)}'
        def scoped(*args):
            return json.dumps(dict(items=[dict(metadata=dict(name="other"), spec=dict(nodeName="gpu-3050"))]))
        meta = {"planned_pods": {"other": {"model": "model", "ctx": 4096}}}
        with patch("s3_load.time.sleep"):
            r = verify_release(metrics, scoped, "harness-run=trial", a, meta, "gpu-3050",
                               {("rtx3050-6g", "model", 4096): 512})
        self.assertEqual(r["observed_mib"], 512)

    def test_g1_distinguishes_failure_retirement_and_missing_evidence(self):
        a = {"pods": [{"name": "initial"}], "events": [{"action": "create"}]}
        meta = dict(config="p2", status="completed", planned_pods={"initial": {}, "new": {}},
                    pods={n: {"uid": n, "phase": "Running"} for n in ("initial", "new")},
                    ever_running={"initial": True, "new": True}, retired_pods={},
                    oom_evidence={"complete": True}, measurements={"cuda_oom": 0})
        records = {n: {"uid": n, "containers": {"llama": {"state": {"running": {}},
                   "logs": {"current": {"matching_lines": []}}}}, "issues": []} for n in meta["pods"]}
        self.assertEqual(assess_g1(a, meta, records)["status"], "passed")
        meta["ever_running"]["initial"] = False
        meta["retired_pods"]["initial"] = meta["pods"]["initial"]
        meta["pods"]["initial"]["phase"] = "Pending"
        records["initial"]["containers"]["llama"]["state"] = {"waiting": {"reason": "ContainerCreating"}}
        meta["oom_evidence"]["complete"] = False
        meta["measurements"]["cuda_oom"] = None
        assessed = assess_g1(a, meta, records)
        self.assertEqual(assessed["status"], "inconclusive")
        self.assertEqual(assessed["pods"]["initial"]["outcome"], "deleted_before_running_observed")
        del records["new"]
        meta["ever_running"]["new"] = False
        self.assertEqual(assess_g1(a, meta, records)["pods"]["new"]["outcome"], "insufficient_evidence")
        meta["pods"]["initial"]["phase"] = "Failed"
        records["initial"]["containers"]["llama"]["state"] = {
            "terminated": {"reason": "ContainerCannotRun", "exitCode": 128}}
        assessed = assess_g1(a, meta, records)
        self.assertEqual(assessed["status"], "failed")
        self.assertEqual(assessed["pods"]["initial"]["reason"], "ContainerCannotRun")
        records["initial"]["uid"] = "different-instance"
        self.assertEqual(assess_g1(a, meta, records)["status"], "inconclusive")

    def test_g1_requires_all_planned_arrivals_and_complete_oom_evidence(self):
        a = plan("s3", "p1")
        meta = dict(config="p1", status="failed", planned_pods={}, pods={}, ever_running={},
                    oom_evidence={}, measurements={"cuda_oom": None})
        assessed = assess_g1(a, meta, {})
        self.assertEqual(assessed["expected_pods"], 18)
        self.assertEqual(assessed["status"], "inconclusive")
        self.assertIn("incomplete_round", assessed["reasons"])
        meta.update(status="completed", planned_pods={"one": {}}, pods={"one": {"uid": "one"}},
                    ever_running={"one": True})
        records = {"one": {"uid": "one", "containers": {"llama": {"state": {}, "logs": {
            "previous": {"matching_lines": ["CUDA out of memory"]}}}}, "issues": ["missing current log"]}}
        self.assertEqual(assess_g1(a, meta, records)["status"], "failed")

    def test_s3_full_schedule_saves_passing_g1_for_18_pods(self):
        a = plan("s3", "p1")
        cluster = ClusterFixture()
        boundaries = iter([metrics(bind=[0, 0, 0]), metrics(bind=[18, 18, 18])])

        def kubectl(context, *args, **kwargs):
            if args == ("get", "--raw", METRICS):
                return next(boundaries)
            if args[2] == "logs":
                return "model loaded"
            return cluster.call(context, *args, **kwargs)

        with (tempfile.TemporaryDirectory() as tmp, patch("pod_batch.kubectl", kubectl),
              patch("s3_load.time") as clock, patch("s3_load.dispatch", return_value={}),
              patch("s3_load.forward_pod", return_value=nullcontext(9000)),
              patch("s3_load.verify_release", return_value={})):
            # Advance between planned events without spending 22 minutes waiting.
            clock.monotonic.return_value = 0
            def advance(seconds):
                clock.monotonic.return_value += seconds
            clock.sleep.side_effect = advance
            run_s3(Path(tmp), CLUSTER, a, 8080, run_id="s3-full")
            saved = read_json(Path(tmp) / "meta/s3-full.json")
            self.assertEqual(saved["g1"]["status"], "passed")
            self.assertEqual(saved["g1"]["expected_pods"], 18)
            self.assertEqual(len(saved["g1"]["pods"]), 18)
            self.assertEqual(len(cluster.deleted), 10)
            self.assertEqual(saved["g1"]["reasons"], [])


    def test_series_checkpoint_and_extender_summary_for_both_scenarios(self):
        for scenario, config in (("s3", "p1"), ("s5", "p2")):
            with self.subTest(scenario=scenario), tempfile.TemporaryDirectory() as tmp:
                out = Path(tmp)
                cluster = ClusterFixture()
                a = plan(scenario, config)
                a.update(warmup_s=0, measure_s=.001, events=[])
                boundaries = iter([metrics(bind=[0, 0, 0]), metrics(bind=[4, 4, 4])])

                def kubectl(context, *args, **kwargs):
                    if args == ("get", "--raw", METRICS):
                        return next(boundaries)
                    return cluster.call(context, *args, **kwargs)

                args = (out, CLUSTER, ROOT / f"round.{scenario}.full.json", "pilot", [config], [1], 8080)
                with (patch("series.plan_round", return_value=a), patch("pod_batch.kubectl", kubectl),
                      patch("s2_load.forward_pod", return_value=nullcontext(9000)),
                      patch("s3_load.forward_pod", return_value=nullcontext(9000))):
                    run_series(*args)
                    run_series(*args)
                state = read_json(out / "series/pilot.json")
                self.assertEqual(len(state["rounds"][f"{config}-seed-1"]), 1)
                with (out / "summary.csv").open() as f:
                    rows = list(csv.DictReader(f))
                self.assertEqual(len(rows), 1)
                self.assertEqual(rows[0]["scenario"], scenario.upper())
                self.assertGreater(float(rows[0]["extender_p95_ms"]), 0)
