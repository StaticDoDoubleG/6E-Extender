#!/usr/bin/env python3
"""프로파일 전체 측정(S4): 모델 x GPU x L의 VRAM과 동거 구성별 속도를 재서 약속 B 표를 만든다.

  python sweep.py plan                  측정할 항목과 예상 시간만 출력
  python sweep.py run                   측정(끊겨도 같은 명령으로 이어서 함) + 표 저장 + 검증
  python sweep.py export                지금까지 끝난 측정으로 표만 다시 만듦
  python sweep.py validate PROFILE      표가 스키마·하네스·Extender 조건에 맞는지 검사

공통 옵션: --config config.yaml --out out/ --only-gpu gpu-3070 --backend kube|fake
GPU(노드)마다 스레드 하나로 병렬 측정하고, 한 노드 안에서는 한 번에 한 구성만 띄운다.
"""
import argparse
from contextlib import ExitStack
import datetime as dt
import hashlib
import itertools
import json
import math
import os
from pathlib import Path
import statistics
import sys
import threading
import time
import urllib.request

import yaml

import measure

HERE = Path(__file__).resolve().parent
REPO = HERE.parent
SCHEMA = REPO / "Contracts" / "profile.schema.json"
MODELS = ["qwen2.5-0.5b", "qwen2.5-1.5b", "qwen2.5-3b"]
PRINT_LOCK = threading.Lock()


def now():
    return dt.datetime.now().astimezone().isoformat(timespec="seconds")


class Sweep:
    def __init__(self, cfg, backend, out, only_gpu=None, log=True):
        self.cfg, self.b, self.out = cfg, backend, Path(out)
        self.s, self.load = cfg["sweep"], cfg["load"]
        self.gpus = [g for g in cfg["gpus"] if not only_gpu or g["node"] in only_gpu]
        (self.out / "tasks").mkdir(parents=True, exist_ok=True)
        self.logfile = self.out / "sweep.log" if log else None
        self.stop = threading.Event()

    # ---------- 기록 ----------
    def log(self, node, msg):
        line = f"{now()} [{node}] {msg}"
        with PRINT_LOCK:
            print(line, flush=True)
            if self.logfile:
                with self.logfile.open("a", encoding="utf-8") as f:
                    f.write(line + "\n")

    def task_path(self, tid):
        return self.out / "tasks" / f"{tid}.json"

    def done(self, tid):
        p = self.task_path(tid)
        return json.loads(p.read_text(encoding="utf-8")) if p.exists() else None

    def save(self, tid, rec):
        p = self.task_path(tid)
        tmp = p.with_suffix(".tmp")
        tmp.write_text(json.dumps(rec, ensure_ascii=False, indent=1), encoding="utf-8")
        os.replace(tmp, p)

    # ---------- 계획 ----------
    def vram_tasks(self, g):
        return [dict(id=f"vram__{g['node']}__{m}__{c}", node=g["node"], model=m, ctx=c)
                for m in MODELS for c in self.s["contexts"]]

    def solo_vram(self, node):
        out = {}
        for m in MODELS:
            r = self.done(f"vram__{node}__{m}__{self.s['speed_ctx']}")
            if r and r.get("fits"):
                out[m] = r["vram_mib"]
        return out

    def speed_groups(self, g, vram=None):
        """VRAM 합(+오차)이 용량-여유 안에 드는 모델 중복 조합. vram 없으면 VRAM 측정 결과 사용."""
        vram = vram if vram is not None else self.solo_vram(g["node"])
        cap = g["memory_mib"] - self.s["gpu_reserve_mib"]
        groups = []
        for k in range(1, self.s["max_pods_per_gpu"] + 1):
            for combo in itertools.combinations_with_replacement(sorted(vram), k):
                if sum(vram[m] + self.s["vram_margin_mib"] for m in combo) <= cap:
                    groups.append(list(combo))
        return groups

    def speed_id(self, node, group):
        return f"speed__{node}__{'+'.join(group)}"

    # ---------- 공통 ----------
    def wait_gpu_idle(self, node, timeout=600):
        mine = self.b.leftover_pods(node)
        if mine:  # 앞 구성에서 못 지운 내 파드가 GPU를 막고 있으면 먼저 지운다
            self.log(node, f"남은 측정 파드 정리: {mine}")
            self.b.delete(mine)
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline and not self.stop.is_set():
            procs = self.b.node_processes(node)
            if procs is not None and len(procs) == 0:
                return True
            time.sleep(5)
        return False

    def pod_name(self, node, *parts):
        h = hashlib.sha1("|".join(map(str, parts)).encode()).hexdigest()[:6]
        return f"prof-{node}-{h}"[:63]

    def build_info(self, url):
        try:
            with urllib.request.urlopen(url + "/props", timeout=10) as r:
                return json.load(r).get("build_info")
        except Exception as exc:
            return f"unknown ({type(exc).__name__})"

    # ---------- VRAM 측정 ----------
    def run_vram(self, t):
        node = t["node"]
        if not self.wait_gpu_idle(node):
            self.log(node, f"GPU에 다른 프로세스가 남아 있음. {t['id']} 건너뜀(다음 실행에서 재시도)")
            return
        base = self.b.node_used(node)
        name = self.pod_name(node, t["model"], t["ctx"])
        rec = dict(t, started=now(), pod=name)
        try:
            st = self.b.launch([dict(name=name, node=node, model=t["model"], ctx=t["ctx"])])[name]
            rec.update(launch=st)
            if not st["ok"]:
                rec.update(fits=False, reason=st["reason"])
                self.log(node, f"{t['model']} L={t['ctx']}: 실패({st['reason']}) -> 들어가지 않음으로 기록")
            else:
                if st["offloaded"] and st["offloaded"].split("/")[0] != st["offloaded"].split("/")[1]:
                    raise RuntimeError(f"일부 레이어만 GPU에 올라감: {st['offloaded']}")
                with self.b.endpoint(name) as url:
                    rec["build_info"] = self.build_info(url)
                    measure.stream_completion(url, {"prompt": "Hello", "n_predict": 8, "stream": True},
                                              self.load["request_timeout_s"])
                time.sleep(self.s["vram_settle_s"])
                vram, reads = self.read_stable(node, 1)
                used = self.b.node_used(node)
                rec.update(fits=True, vram_mib=vram, prom_reads=reads,
                           node_delta_mib=(used - base) if used is not None and base is not None else None)
                self.log(node, f"{t['model']} L={t['ctx']}: {vram} MiB (노드 증가분 {rec['node_delta_mib']})")
        finally:
            self.b.delete([name])
        rec["finished"] = now()
        self.save(t["id"], rec)

    def read_stable(self, node, count, timeout=300):
        """프로세스 수가 count이고 합이 stable_reads번 연속 같을 때까지 읽는다."""
        reads, deadline = [], time.monotonic() + timeout
        need = self.s["vram_stable_reads"]
        while time.monotonic() < deadline:
            procs = self.b.node_processes(node) or []
            if len(procs) == count:
                reads.append(sorted(procs))
                if len(reads) >= need and all(r == reads[-1] for r in reads[-need:]):
                    return [int(math.ceil(v)) for v in reads[-1]] if count > 1 else int(math.ceil(reads[-1][0])), reads
            time.sleep(self.cfg["prometheus"]["scrape_interval_s"])
        raise RuntimeError(f"VRAM 값이 안정되지 않음(프로세스 {count}개 기대, 읽은 값 {reads[-3:]})")

    # ---------- 속도 측정 ----------
    def run_speed(self, g, group):
        node, tid = g["node"], self.speed_id(g["node"], group)
        pods = [dict(name=self.pod_name(node, tid, i), node=node, model=m, ctx=self.s["speed_ctx"])
                for i, m in enumerate(group)]
        names = [p["name"] for p in pods]
        rec = dict(id=tid, node=node, group=group, started=now(), reps=[])
        launched = False
        try:
            for rep in range(self.s["repeats"]):
                if self.stop.is_set():
                    return
                if not launched:
                    if not self.wait_gpu_idle(node):
                        self.log(node, f"GPU에 다른 프로세스가 남아 있음. {tid} 건너뜀")
                        return
                    st = self.b.launch(pods)
                    launched = True
                    rec.setdefault("launch", []).append(st)
                    bad = {n: s["reason"] for n, s in st.items() if not s["ok"]}
                    if bad:
                        rec.update(fits=False, reason=bad)
                        self.log(node, f"{'+'.join(group)}: 띄우기 실패 {bad}")
                        break
                with ExitStack() as stack:
                    urls = {p["name"]: stack.enter_context(self.b.endpoint(p["name"])) for p in pods}
                    if rep == 0:
                        rec["build_info"] = self.build_info(next(iter(urls.values())))
                    summary, _, wall = measure.run_load(
                        urls, conc=self.load["conc"], secs=self.load["secs"], n_predict=self.load["n_predict"],
                        input_tokens=tuple(self.load["input_tokens"]), token_ids=tuple(self.load["token_ids"]),
                        seed=f"{self.load['seed']}:{tid}:{rep}", warmup_requests=self.load["warmup_requests"],
                        request_timeout_s=self.load["request_timeout_s"])
                procs = self.b.node_processes(node)
                rec["reps"].append(dict(rep=rep, wall_s=wall, vram_procs=procs,
                                        pods={n: dict(model=p["model"], **summary[n]) for n, p in zip(names, pods)}))
                errs = sum(s["errors"] for s in summary.values())
                tps = {p["model"]: summary[p["name"]]["tok_per_s"] for p in pods}
                self.log(node, f"{'+'.join(group)} 반복 {rep + 1}/{self.s['repeats']}: tok/s {tps}, 오류 {errs}")
                if errs:  # 실패가 섞인 구성은 저장하지 않고 다음 실행에서 다시 잰다
                    raise RuntimeError(f"요청 실패 {errs}건: {next(s['first_error'] for s in summary.values() if s['first_error'])}")
                if self.s["fresh_pods_per_repeat"]:
                    self.b.delete(names)
                    launched = False
            else:
                rec["fits"] = True
        finally:
            self.b.delete(names)
        rec["finished"] = now()
        self.save(tid, rec)

    # ---------- 실행 ----------
    def run_gpu(self, g):
        node = g["node"]
        try:
            todo = [t for t in self.vram_tasks(g) if not self.done(t["id"])]
            self.log(node, f"VRAM 측정 남은 항목 {len(todo)}")
            for t in todo:
                if self.stop.is_set():
                    return
                try:
                    self.run_vram(t)
                except Exception as exc:
                    self.log(node, f"{t['id']} 오류: {exc}")
            groups = [x for x in self.speed_groups(g) if not self.done(self.speed_id(node, x))]
            self.log(node, f"속도 측정 남은 구성 {len(groups)}")
            for group in groups:
                if self.stop.is_set():
                    return
                try:
                    self.run_speed(g, group)
                except Exception as exc:
                    self.log(node, f"{'+'.join(group)} 오류: {exc}")
            self.log(node, "완료")
        except Exception as exc:
            self.log(node, f"중단: {exc}")

    def run(self):
        left = self.b.leftover_pods()
        if left:
            self.log("-", f"이전 실행이 남긴 파드 정리: {left}")
            self.b.delete(left)
        meta_path = self.out / "meta.json"
        meta = json.loads(meta_path.read_text(encoding="utf-8")) if meta_path.exists() else dict(sessions=[])
        meta["config"] = self.cfg
        meta["nodes"] = {g["node"]: self.b.node_labels(g["node"]) for g in self.gpus}
        meta["sessions"].append(dict(started=now()))
        meta_path.write_text(json.dumps(meta, ensure_ascii=False, indent=1), encoding="utf-8")
        threads = [threading.Thread(target=self.run_gpu, args=(g,), daemon=True) for g in self.gpus]
        [t.start() for t in threads]
        try:
            while any(t.is_alive() for t in threads):
                time.sleep(0.5)
        except KeyboardInterrupt:
            self.log("-", "중단 요청: 진행 중인 구성을 정리합니다(끝난 구성은 보존)")
            self.stop.set()
            [t.join(timeout=300) for t in threads]
            self.b.delete(self.b.leftover_pods())
            getattr(self.b, "close", lambda: None)()
            raise
        getattr(self.b, "close", lambda: None)()
        meta["sessions"][-1]["finished"] = now()
        meta_path.write_text(json.dumps(meta, ensure_ascii=False, indent=1), encoding="utf-8")

    # ---------- 표 만들기 ----------
    def export(self):
        rows, warnings = [], []
        for g in self.cfg["gpus"]:
            node, gpu = g["node"], g["profile_gpu"]
            vram = {}
            for t in self.vram_tasks(g):
                r = self.done(t["id"])
                if r and r.get("fits"):
                    vram[(t["model"], t["ctx"])] = r["vram_mib"]
            speeds = {}
            for group in self.speed_groups(g):
                r = self.done(self.speed_id(node, group))
                if not r:
                    warnings.append(f"{node} {'+'.join(group)}: 속도 측정 안 됨")
                    continue
                if not r.get("fits"):
                    warnings.append(f"{node} {'+'.join(group)}: 함께 띄우지 못함 {r.get('reason')}")
                    continue
                speeds[tuple(group)] = aggregate(r)
                errs = sum(p["errors"] for rep in r["reps"] for p in rep["pods"].values())
                if errs:
                    warnings.append(f"{node} {'+'.join(group)}: 요청 실패 {errs}건")
            if gpu is None:
                if vram:
                    warnings.append(f"{node}: profile_gpu가 null이라 profile.json에서 제외(측정값은 out/에 보존)")
                continue
            sc = self.s["speed_ctx"]
            for (m, c), v in sorted(vram.items()):
                sp = speeds.get((m,), {}).get(m) if c == sc else None
                rows.append(row(m, gpu, c, v, [], sp))
            for group, per_model in sorted(speeds.items()):
                if len(group) == 1:
                    continue
                for m in sorted(set(group)):
                    peers = list(group)
                    peers.remove(m)
                    rows.append(row(m, gpu, sc, vram[(m, sc)], peers, per_model[m]))
        return rows, warnings


def aggregate(rec):
    """반복 r마다 모델별 tok_per_s·req_per_s(같은 모델 파드는 평균)의 중앙값, TPOT·TTFT는 전체 요청의 P95."""
    out = {}
    for m in set(rec["group"]):
        per_rep, rps, tpot, ttft = [], [], [], []
        for rep in rec["reps"]:
            pods = [p for p in rep["pods"].values() if p["model"] == m]
            vals = [p["tok_per_s"] for p in pods if p["tok_per_s"]]
            if vals:
                per_rep.append(statistics.fmean(vals))
            rv = [p["req_per_s"] for p in pods if p.get("req_per_s")]
            if rv:
                rps.append(statistics.fmean(rv))
            for p in pods:
                tpot += p["tpot_samples"]
                ttft += p["ttft_samples"]
        out[m] = dict(tok_per_s=round(statistics.median(per_rep), 1) if per_rep else None,
                      cap_rps=round(statistics.median(rps), 4) if rps else None,
                      tpot_ms=measure.percentile(tpot, .95), ttft_ms=measure.percentile(ttft, .95),
                      tok_per_s_cv=round(statistics.pstdev(per_rep) / statistics.fmean(per_rep), 3)
                      if len(per_rep) > 1 else None)
    return out


def row(model, gpu, ctx, vram, corunners, sp):
    sp = sp or {}
    r = dict(model=model, gpu=gpu, ctx=ctx, vram_mib=int(vram), corunners=sorted(corunners),
             tok_per_s=sp.get("tok_per_s"), tpot_ms=sp.get("tpot_ms"), ttft_ms=sp.get("ttft_ms"),
             cap_rps=sp.get("cap_rps"))
    for k in ("tpot_ms", "ttft_ms"):
        if r[k] is not None:
            r[k] = round(r[k], 1)
    return r


def validate(rows, gpus):
    """문제 목록을 돌려준다(비면 통과)."""
    problems = []
    import jsonschema
    try:
        jsonschema.validate(rows, json.loads(SCHEMA.read_text(encoding="utf-8")))
    except jsonschema.ValidationError as exc:
        problems.append(f"스키마: {exc.message} @ {list(exc.absolute_path)}")
    for r in rows:
        if (r["ctx"] == 4096 or r["corunners"]) and not all(r.get(k) and r[k] > 0 for k in ("tok_per_s", "tpot_ms", "cap_rps")):
            if r["corunners"] or r["ctx"] == 4096:
                problems.append(f"속도 칸 비어 있음: {r['gpu']} {r['model']} ctx={r['ctx']} with {r['corunners']}")
    for gpu in gpus:
        for m in MODELS:
            if not any(r["gpu"] == gpu and r["model"] == m and r["ctx"] == 4096 and not r["corunners"] for r in rows):
                problems.append(f"단독 행 없음: {gpu} {m} ctx=4096")
    sys.path.insert(0, str(REPO / "Harness"))
    try:
        from round_plan import profile_capacity
        if "rtx3070" in gpus:
            profile_capacity(rows, gpus)
    except Exception as exc:
        problems.append(f"하네스 round_plan.profile_capacity: {exc}")
    return problems


def load_backend(name, cfg):
    if name == "fake":
        import fake
        return fake.FakeBackend(cfg)
    import cluster
    return cluster.KubeBackend(cfg, HERE / "pod-template.yaml")


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("cmd", choices=["plan", "run", "export", "validate"])
    ap.add_argument("profile", nargs="?")
    ap.add_argument("--config", default=str(HERE / "config.yaml"))
    ap.add_argument("--out", default=str(HERE / "out"))
    ap.add_argument("--only-gpu", action="append", help="노드 이름, 여러 번 지정 가능")
    ap.add_argument("--backend", choices=["kube", "fake"], default="kube")
    ap.add_argument("--profile-out", help="표 저장 위치(기본 OUT/profile.json)")
    a = ap.parse_args()
    cfg = yaml.safe_load(Path(a.config).read_text(encoding="utf-8"))
    gpus = [g["profile_gpu"] for g in cfg["gpus"] if g["profile_gpu"]]

    if a.cmd == "validate":
        rows = json.loads(Path(a.profile).read_text(encoding="utf-8"))
        probs = validate(rows, sorted({r["gpu"] for r in rows}))
        print("\n".join(probs) if probs else f"통과: {len(rows)}행")
        sys.exit(1 if probs else 0)

    sw = Sweep(cfg, load_backend(a.backend, cfg) if a.cmd == "run" else None, a.out, a.only_gpu)
    if a.cmd == "plan":
        nv = len(sw.vram_tasks(cfg["gpus"][0])) * len(sw.gpus)
        s, ld = cfg["sweep"], cfg["load"]
        print(f"VRAM 항목: GPU당 {nv // max(1, len(sw.gpus))}개, 총 {nv}개")
        worst = 0
        for g in sw.gpus:
            from fake import fake_vram  # 실측 전이면 계산식으로 조합 수를 어림한다
            guess = sw.solo_vram(g["node"]) or {m: fake_vram(m, s["speed_ctx"], g["node"]) for m in MODELS}
            groups = sw.speed_groups(g, guess)
            est = len(sw.vram_tasks(g)) * (90 + s["vram_settle_s"]) + len(groups) * (
                90 + s["repeats"] * (ld["secs"] + 20) + (s["repeats"] * 90 if s["fresh_pods_per_repeat"] else 0))
            worst = max(worst, est)
            print(f"  {g['node']} -> {g['profile_gpu']}: 속도 구성 {len(groups)}개, 예상 {est / 3600:.1f}시간")
        print(f"GPU 병렬 실행 시 예상 총 {worst / 3600:.1f}시간")
        return
    if a.cmd == "run":
        sw.run()
    rows, warnings = sw.export()
    for w in warnings:
        print("경고:", w)
    dest = Path(a.profile_out or Path(a.out) / "profile.json")
    dest.parent.mkdir(parents=True, exist_ok=True)
    dest.write_text("[\n" + ",\n".join("  " + json.dumps(r, ensure_ascii=False) for r in rows) + "\n]\n",
                    encoding="utf-8")
    probs = validate(rows, gpus)
    print(f"{dest}: {len(rows)}행 저장")
    print("\n".join("검증 실패: " + p for p in probs) if probs else "검증 통과(스키마·단독 행·하네스)")
    sys.exit(1 if probs else 0)


if __name__ == "__main__":
    main()
