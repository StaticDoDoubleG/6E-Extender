#!/usr/bin/env python3
"""llama-server 부하·측정 (docs/prebuild-repro.md 6.3 참고 구현 기반).

파드(URL)마다 동시 요청 conc개를 secs초 동안 계속 보내고 파드별로 집계한다.
- tok_per_s: 성공 요청의 predicted_n 합 / 경과 시간 (동시 요청 4개 합계)
- req_per_s: 성공 요청 수 / 경과 시간 (약속 B cap_rps)
- 요청 형태: 실험 하네스와 같음(입력 128~512 토큰 ID, 출력 256, ignore_eos, cache_prompt false)
- tpot: 서버 timings.predicted_per_token_ms (1/tok_per_s 아님)
- ttft: 스트리밍 응답에서 첫 글자가 올 때까지 클라이언트 측 시간

단독 사용: python measure.py --targets http://127.0.0.1:8080[,http://...] --secs 60
"""
import argparse
import json
import math
import random
import threading
import time
import urllib.request


def percentile(xs, q):
    xs = sorted(x for x in xs if x is not None)
    if not xs:
        return None
    return round(xs[min(len(xs) - 1, int(q * len(xs)))], 2)


def stream_completion(url, body, timeout):
    """한 요청. 반환: dict(predicted_n, tpot_ms, ttft_ms, prompt_ms, error)."""
    start = time.perf_counter()
    rec = dict(predicted_n=0, tpot_ms=None, ttft_ms=None, prompt_ms=None, error=None)
    try:
        req = urllib.request.Request(url + "/completion", json.dumps(body).encode(),
                                     {"Content-Type": "application/json"})
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            for raw in resp:
                line = raw.strip()
                if not line.startswith(b"data:"):
                    continue
                payload = line[5:].strip()
                if payload == b"[DONE]":
                    break
                event = json.loads(payload)
                if "error" in event:
                    raise ValueError(f"server error: {event['error']}")
                if event.get("content") and rec["ttft_ms"] is None:
                    rec["ttft_ms"] = (time.perf_counter() - start) * 1000
                if event.get("stop"):
                    t = event.get("timings") or {}
                    rec["predicted_n"] = int(t.get("predicted_n", 0))
                    tpot = t.get("predicted_per_token_ms")
                    if isinstance(tpot, (int, float)) and math.isfinite(tpot):
                        rec["tpot_ms"] = float(tpot)
                    rec["prompt_ms"] = t.get("prompt_ms")
                    break
            else:
                raise ValueError("stream ended without stop event")
        if rec["tpot_ms"] is None:
            raise ValueError("missing timings.predicted_per_token_ms")
    except Exception as exc:  # 요청 하나의 실패는 기록만 하고 계속 간다
        rec["error"] = f"{type(exc).__name__}: {exc}"
    return rec


def make_body(rng, *, input_tokens=(128, 512), token_ids=(1000, 9999), n_predict=256):
    """실험 하네스(Harness/s2_load.py)와 같은 요청: 길이 균등분포의 토큰 ID 목록, 출력 고정."""
    n = rng.randint(input_tokens[0], input_tokens[1])
    return {"prompt": [rng.randint(token_ids[0], token_ids[1]) for _ in range(n)],
            "n_predict": n_predict, "ignore_eos": True, "cache_prompt": False, "stream": True}


def run_load(targets, *, conc=4, secs=60, n_predict=256, input_tokens=(128, 512),
             token_ids=(1000, 9999), seed=0, warmup_requests=2, request_timeout_s=600):
    """targets: {key: base_url}. 반환: {key: summary dict}, 요청 원본 목록, 경과 시간.

    요청마다 random.Random(seed, 파드, 작업자, 순번)으로 입력을 새로 뽑는다(캐시 재사용 없음)."""
    def body(key, worker, i):
        return make_body(random.Random(f"{seed}:{key}:{worker}:{i}"), input_tokens=input_tokens,
                         token_ids=token_ids, n_predict=n_predict)

    # 워밍업: 첫 요청 몇 개는 느리므로 버린다(파드마다 동시에).
    warm = [threading.Thread(target=lambda k=k, u=u: [stream_completion(u, body(k, "warm", i), request_timeout_s)
                                                      for i in range(warmup_requests)])
            for k, u in targets.items()]
    [t.start() for t in warm]
    [t.join() for t in warm]

    records, lock = [], threading.Lock()
    stop = time.monotonic() + secs

    def worker(key, url, w):
        i = 0
        while time.monotonic() < stop:
            rec = stream_completion(url, body(key, w, i), request_timeout_s)
            rec["target"] = key
            i += 1
            with lock:
                records.append(rec)

    threads = [threading.Thread(target=worker, args=(k, u, w)) for k, u in targets.items() for w in range(conc)]
    t0 = time.monotonic()
    [t.start() for t in threads]
    [t.join() for t in threads]
    wall = time.monotonic() - t0
    return {key: summarize([r for r in records if r["target"] == key], wall) for key in targets}, records, wall


def summarize(recs, wall):
    ok = [r for r in recs if r["error"] is None]
    return dict(
        requests=len(recs), errors=len(recs) - len(ok),
        tokens=sum(r["predicted_n"] for r in ok), wall_s=round(wall, 3),
        tok_per_s=round(sum(r["predicted_n"] for r in ok) / wall, 2) if wall > 0 and ok else None,
        req_per_s=round(len(ok) / wall, 4) if wall > 0 and ok else None,
        tpot_p50_ms=percentile([r["tpot_ms"] for r in ok], .5),
        tpot_p95_ms=percentile([r["tpot_ms"] for r in ok], .95),
        ttft_p95_ms=percentile([r["ttft_ms"] for r in ok], .95),
        prompt_p95_ms=percentile([r["prompt_ms"] for r in ok], .95),
        tpot_samples=[r["tpot_ms"] for r in ok], ttft_samples=[r["ttft_ms"] for r in ok],
        first_error=next((r["error"] for r in recs if r["error"]), None),
    )


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--targets", required=True, help="base URL 목록, 쉼표 구분")
    ap.add_argument("--conc", type=int, default=4)
    ap.add_argument("--secs", type=float, default=60)
    ap.add_argument("--n", type=int, default=256)
    a = ap.parse_args()
    urls = a.targets.split(",")
    result, _, _ = run_load({u: u.rstrip("/") for u in urls}, conc=a.conc, secs=a.secs, n_predict=a.n)
    for url, s in result.items():
        s = {k: v for k, v in s.items() if not k.endswith("_samples")}
        print(url, json.dumps(s, ensure_ascii=False))


if __name__ == "__main__":
    main()
