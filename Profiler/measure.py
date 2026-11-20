#!/usr/bin/env python3
"""llama-server 부하·측정 (docs/prebuild-repro.md 6.3 참고 구현 기반).

파드(URL)마다 동시 요청 conc개를 secs초 동안 계속 보내고 파드별로 집계한다.
- tok_per_s: 성공 요청의 predicted_n 합 / 경과 시간 (동시 요청 4개 합계)
- tpot: 서버 timings.predicted_per_token_ms (1/tok_per_s 아님)
- ttft: 스트리밍 응답에서 첫 글자가 올 때까지 클라이언트 측 시간

단독 사용: python measure.py --targets http://127.0.0.1:8080[,http://...] --secs 60
"""
import argparse
import json
import math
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


def run_load(targets, *, conc=4, secs=60, n_predict=128, prompt="Hello",
             warmup_requests=2, request_timeout_s=600):
    """targets: {key: base_url}. 반환: {key: summary dict}, 요청 원본 목록."""
    body = {"prompt": prompt, "n_predict": n_predict, "ignore_eos": True,
            "cache_prompt": False, "stream": True}
    # 워밍업: 첫 요청 몇 개는 느리므로 버린다(파드마다 동시에).
    warm = [threading.Thread(target=lambda u=u: [stream_completion(u, body, request_timeout_s)
                                                 for _ in range(warmup_requests)])
            for u in targets.values()]
    [t.start() for t in warm]
    [t.join() for t in warm]

    records, lock = [], threading.Lock()
    stop = time.monotonic() + secs

    def worker(key, url):
        while time.monotonic() < stop:
            rec = stream_completion(url, body, request_timeout_s)
            rec["target"] = key
            with lock:
                records.append(rec)

    threads = [threading.Thread(target=worker, args=(k, u)) for k, u in targets.items() for _ in range(conc)]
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
    ap.add_argument("--n", type=int, default=128)
    a = ap.parse_args()
    urls = a.targets.split(",")
    result, _, _ = run_load({u: u.rstrip("/") for u in urls}, conc=a.conc, secs=a.secs, n_predict=a.n)
    for url, s in result.items():
        s = {k: v for k, v in s.items() if not k.endswith("_samples")}
        print(url, json.dumps(s, ensure_ascii=False))


if __name__ == "__main__":
    main()
