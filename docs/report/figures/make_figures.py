"""Draw the final-presentation reference graphs as SVG with only the standard library.

Run from the repository root:  python docs/report/figures/make_figures.py
Numbers come from data/ (profile, S1/S2 CSVs and raw requests) or, where the value is an
aggregate already reported, from docs/report/results-s1-s2.md.
"""
import csv
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[3]
OUT = Path(__file__).resolve().parent
sys.path.insert(0, str(ROOT / "Harness"))

FONT = "Pretendard, 'Malgun Gothic', 'Apple SD Gothic Neo', sans-serif"
INK, INK2, GRID, SURFACE = "#191919", "#666666", "#e5e5e5", "#ffffff"
CONFIGS = ["B1", "B2", "B3", "P1", "P2"]
COLOR = {"B1": "#257de0", "B2": "#f47230", "B3": "#00b894", "P1": "#f2a600", "P2": "#ee7fac"}
GPU_COLOR = {"RTX 3070": "#257de0", "RTX 3050": "#f47230", "GTX 1050 Ti": "#00b894"}
W, H = 960, 540
L, R, T, B = 80, 30, 70, 90


class Svg:
    def __init__(self, title):
        self.parts = [f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 {W} {H}" width="{W}" height="{H}" '
                      f'font-family="{FONT}"><rect width="{W}" height="{H}" fill="{SURFACE}"/>']
        self.text(L, 38, title, 22, INK, weight=700)

    def text(self, x, y, s, size=14, fill=INK2, anchor="start", weight=400):
        self.parts.append(f'<text x="{x:.1f}" y="{y:.1f}" font-size="{size}" fill="{fill}" '
                          f'text-anchor="{anchor}" font-weight="{weight}">{s}</text>')

    def line(self, x1, y1, x2, y2, stroke=GRID, width=1, dash=None):
        d = f' stroke-dasharray="{dash}"' if dash else ""
        self.parts.append(f'<line x1="{x1:.1f}" y1="{y1:.1f}" x2="{x2:.1f}" y2="{y2:.1f}" '
                          f'stroke="{stroke}" stroke-width="{width}"{d}/>')

    def bar(self, x, y0, w, y1, fill):
        """Bar from baseline y0 up to y1 with 4px rounded data end."""
        h = y0 - y1
        if h <= 0:
            return
        r = min(4, h, w / 2)
        self.parts.append(f'<path d="M{x:.1f},{y0:.1f} V{y1 + r:.1f} Q{x:.1f},{y1:.1f} {x + r:.1f},{y1:.1f} '
                          f'H{x + w - r:.1f} Q{x + w:.1f},{y1:.1f} {x + w:.1f},{y1 + r:.1f} V{y0:.1f} Z" fill="{fill}"/>')

    def circle(self, x, y, r, fill, opacity=1):
        self.parts.append(f'<circle cx="{x:.1f}" cy="{y:.1f}" r="{r}" fill="{fill}" fill-opacity="{opacity}" '
                          f'stroke="{SURFACE}" stroke-width="1"/>')

    def poly(self, pts, stroke):
        p = " ".join(f"{x:.1f},{y:.1f}" for x, y in pts)
        self.parts.append(f'<polyline points="{p}" fill="none" stroke="{stroke}" stroke-width="2"/>')

    def legend(self, items, y=58):
        x = W - R
        for name, color in reversed(items):
            x -= 14 + 8 * len(name) + 22
            self.parts.append(f'<rect x="{x:.1f}" y="{y - 10}" width="12" height="12" rx="2" fill="{color}"/>')
            self.text(x + 18, y, name, 14, INK)

    def save(self, name):
        (OUT / name).write_text("\n".join(self.parts + ["</svg>"]), encoding="utf-8")
        print("wrote", name)


def axis_y(svg, lo, hi, ticks, fmt, top=T, bottom=H - B, label=None):
    scale = lambda v: bottom - (v - lo) / (hi - lo) * (bottom - top)
    for t in ticks:
        svg.line(L, scale(t), W - R, scale(t))
        svg.text(L - 8, scale(t) + 5, fmt(t), 13, INK2, "end")
    if label:
        svg.text(18, top - 12, label, 13, INK2)
    return scale


def grouped(svg, groups, series, values, scale, errors=None, labels=None, under=None, top=T, bottom=H - B, colors=COLOR):
    span = (W - L - R) / len(groups)
    bw = min(30, (span - 40) / len(series) - 2)
    for gi, g in enumerate(groups):
        x0 = L + gi * span + (span - len(series) * (bw + 2)) / 2
        for si, s in enumerate(series):
            v = values[g][s]
            x = x0 + si * (bw + 2)
            svg.bar(x, scale(0), bw, scale(v), colors[s])
            if errors:
                lo, hi = errors[g][s]
                cx = x + bw / 2
                svg.line(cx, scale(max(lo, 0)), cx, scale(hi), INK, 1.5)
                svg.line(cx - 5, scale(hi), cx + 5, scale(hi), INK, 1.5)
                svg.line(cx - 5, scale(max(lo, 0)), cx + 5, scale(max(lo, 0)), INK, 1.5)
            if labels and labels(g, s):
                svg.text(x + bw / 2, scale(errors[g][s][1] if errors else v) - 8, labels(g, s), 13, INK, "middle", 700)
            if under:
                svg.text(x + bw / 2, scale(0) + 18, under(g, s), 12, INK2, "middle")
        svg.text(L + gi * span + span / 2, bottom + (44 if under else 26), g, 15, INK, "middle")
    svg.line(L, scale(0), W - R, scale(0), INK2, 1)


# Slide 5: 3B VRAM grows with context (profile, no co-runners).
def fig_vram_context():
    rows = json.loads((ROOT / "data/profiles/profile.json").read_text(encoding="utf-8"))
    names = {"rtx3070": "RTX 3070", "rtx3050-6g": "RTX 3050", "gtx1050ti": "GTX 1050 Ti"}
    ctxs = [2048, 4096, 8192, 16384, 32768]
    svg = Svg("Qwen2.5-3B VRAM: 컨텍스트 길이에 따른 증가")
    scale = axis_y(svg, 0, 4000, range(0, 4001, 1000), str, label="VRAM (MiB)")
    xs = {c: L + 60 + i * (W - L - R - 120) / 4 for i, c in enumerate(ctxs)}
    svg.line(L, scale(2372), W - R, scale(2372), INK2, 1.5, "6 4")
    svg.text(W - R, scale(2372) - 8, "B3 선언값 2372 MiB", 13, INK2, "end")
    for gpu, name in names.items():
        pts = {r["ctx"]: r["vram_mib"] for r in rows
               if r["model"] == "qwen2.5-3b" and r["gpu"] == gpu and not r["corunners"]}
        svg.poly([(xs[c], scale(pts[c])) for c in ctxs], GPU_COLOR[name])
        for c in ctxs:
            svg.circle(xs[c], scale(pts[c]), 5, GPU_COLOR[name])
        if gpu == "rtx3070":
            svg.text(xs[32768], scale(pts[32768]) - 14, f"{pts[32768]}", 13, INK, "middle", 700)
        if gpu == "gtx1050ti":
            svg.text(xs[32768], scale(pts[32768]) + 22, f"{pts[32768]}", 13, INK, "middle", 700)
    for c in ctxs:
        svg.text(xs[c], H - B + 26, f"{c // 1024}K", 15, INK, "middle")
    svg.text((W + L) / 2, H - B + 56, "컨텍스트 길이 (토큰)", 14, INK2, "middle")
    svg.legend(list(GPU_COLOR.items()))
    svg.save("fig05-vram-context.svg")


# Slide 11: CUDA OOM rounds out of 5 per configuration.
def fig_oom():
    s1 = {c: 0 for c in CONFIGS}
    with (ROOT / "data/results/s1-matrix-02/summary.csv").open(encoding="utf-8") as f:
        for row in csv.DictReader(f):
            if row["gpu_set"] == "2gpu" and int(row["cuda_oom"] or 0) > 0:
                s1[row["config"].upper()] += 1
    values = {
        "S1 축소(2 GPU)": s1,
        "S3 유입·종료": dict(B1=2, B2=1, B3=0, P1=0, P2=0),
        "S5 선언값 노후화": dict(B1=4, B2=1, B3=3, P1=0, P2=0),
    }
    svg = Svg("CUDA OOM 발생 회차 (각 5회 중)")
    scale = axis_y(svg, 0, 5, range(6), str, label="OOM 회차")
    grouped(svg, list(values), CONFIGS, values, scale, labels=lambda g, s: str(values[g][s]))
    svg.legend([(c, COLOR[c]) for c in CONFIGS])
    svg.text(L, H - 20, "P1·P2는 모든 시나리오에서 0회. S2는 OOM을 수집하지 않아 제외.", 13)
    svg.save("fig11-oom.svg")


# Slide 12: S5 seed 2 node VRAM, B3 vs P2, with physical capacity.
def fig_s5_vram():
    nodes = ["RTX 3070", "RTX 3050", "GTX 1050 Ti"]
    cap = {"RTX 3070": 8192, "RTX 3050": 6144, "GTX 1050 Ti": 4096}
    used = {"B3": dict(zip(nodes, [3898, 6900, 2844])), "P2": dict(zip(nodes, [6490, 4278, 3130]))}
    svg = Svg("S5 시드 2: 노드별 VRAM 합계 (프로파일 기준)")
    scale = axis_y(svg, 0, 9000, range(0, 9001, 2000), str, label="VRAM (MiB)")
    span = (W - L - R) / 3
    bw = 70
    for i, n in enumerate(nodes):
        x0 = L + i * span + span / 2 - bw - 4
        svg.line(L + i * span + 30, scale(cap[n]), L + (i + 1) * span - 30, scale(cap[n]), INK, 2, "6 4")
        svg.text(L + (i + 1) * span - 30, scale(cap[n]) - 8, f"용량 {cap[n]}", 12, INK, "end")
        for j, c in enumerate(["B3", "P2"]):
            v = used[c][n]
            x = x0 + j * (bw + 8)
            svg.bar(x, scale(0), bw, scale(v), COLOR[c])
            over = v > cap[n]
            svg.text(x + bw / 2, scale(v) - 8, f"{v}" + (" 초과" if over else ""), 13, "#c0392b" if over else INK,
                     "middle", 700)
        svg.text(L + i * span + span / 2, H - B + 26, n, 15, INK, "middle")
    svg.line(L, scale(0), W - R, scale(0), INK2)
    svg.legend([("B3", COLOR["B3"]), ("P2", COLOR["P2"])])
    svg.text(L, H - 20, "B3는 3B 선언값(2372 MiB)으로 3050에 3B 2개를 올려 +756 MiB 초과, OOM. P2는 8개 모두 용량 안.", 13)
    svg.save("fig12-s5-seed2-vram.svg")


# Slide 14: S2 SLO violation rate with 95% CI (results-s1-s2.md).
S2 = {
    "3 GPU ρ 0.3": [(0.244, .154, .334), (0.035, .019, .050), (0.142, .047, .236), (0.165, .029, .302), (0.001, -.001, .002)],
    "3 GPU ρ 0.6": [(0.633, .524, .741), (0.541, .480, .602), (0.527, .326, .728), (0.581, .366, .795), (0.046, .037, .056)],
    "3 GPU ρ 0.9": [(0.736, .656, .816), (0.671, .616, .727), (0.682, .542, .821), (0.699, .553, .845), (0.601, .512, .691)],
    "2 GPU ρ 0.9": [(0.560, .454, .666), (0.567, .541, .593), (0.545, .415, .676), (0.546, .415, .676), (0.663, .594, .732)],
}


def split(table):
    values = {g: {c: v[i][0] for i, c in enumerate(CONFIGS)} for g, v in table.items()}
    errors = {g: {c: (v[i][1], v[i][2]) for i, c in enumerate(CONFIGS)} for g, v in table.items()}
    return values, errors


def fig_s2_violation():
    values, errors = split(S2)
    svg = Svg("S2: SLO 위반율 (5회 평균, 95% 신뢰구간)")
    scale = axis_y(svg, 0, 1, [0, .2, .4, .6, .8, 1], lambda t: f"{t:.1f}", label="위반율")
    grouped(svg, list(S2), CONFIGS, values, scale, errors,
            labels=lambda g, s: f"{values[g][s]:.3f}" if s == "P2" else None)
    svg.legend([(c, COLOR[c]) for c in CONFIGS])
    svg.text(L, H - 20, "SLO: TTFT 2 s 이하 그리고 TPOT 100 ms 이하. ρ는 기준 배치에서 파드별 이용률.", 13)
    svg.save("fig14-s2-violation.svg")


# Slide 15: node utilization max/min ratio (G6), from results-s1-s2.md.
G6 = {
    "3 GPU ρ 0.3": [(7.96, 3.18, 12.73), (3.87, 3.20, 4.53), (6.64, 0.47, 12.81), (6.45, 0.32, 12.59), (4.71, 3.96, 5.45)],
    "3 GPU ρ 0.6": [(4.76, 1.95, 7.57), (3.29, 3.00, 3.58), (4.14, 0.87, 7.40), (4.62, 1.37, 7.88), (3.95, 3.63, 4.27)],
    "3 GPU ρ 0.9": [(3.01, 1.28, 4.73), (2.14, 1.89, 2.38), (2.68, 0.84, 4.53), (2.96, 1.15, 4.77), (3.92, 3.63, 4.20)],
    "2 GPU ρ 0.9": [(1.56, 1.11, 2.00), (1.30, 1.25, 1.35), (1.31, 0.86, 1.75), (1.30, 0.86, 1.74), (1.38, 1.31, 1.45)],
}


def fig_util_ratio():
    values, errors = split(G6)
    svg = Svg("S2: 노드 이용률 최대/최소 비율 (낮을수록 균형)")
    scale = axis_y(svg, 0, 14, range(0, 15, 2), str, label="최대/최소")
    grouped(svg, list(G6), CONFIGS, values, scale, errors,
            labels=lambda g, s: f"{values[g][s]:.2f}" if s == "P2" else None)
    svg.legend([(c, COLOR[c]) for c in CONFIGS])
    svg.text(L, H - 20, "G6 목표: 3 GPU ρ 0.9에서 P2가 B1보다 낮을 것. 결과 P2 3.92 대 B1 3.01로 미충족.", 13)
    svg.save("fig15-util-ratio.svg")


# Slide 16 (and 12): S3 and S5 violation with CI, OOM rounds annotated.
def fig_s3_s5():
    table = {
        "S3 유입·종료": [(0.637, .556, .718), (0.408, .259, .556), (0.566, .444, .689), (0.604, .475, .732), (0.206, .107, .305)],
        "S5 선언값 노후화": [(0.582, .515, .649), (0.417, .376, .459), (0.482, .316, .649), (0.623, .526, .720), (0.061, .047, .074)],
    }
    oom = {"S3 유입·종료": [2, 1, 0, 0, 0], "S5 선언값 노후화": [4, 1, 3, 0, 0]}
    values, errors = split(table)
    svg = Svg("S3·S5: SLO 위반율 (95% 신뢰구간)과 OOM 회차")
    scale = axis_y(svg, 0, 1, [0, .2, .4, .6, .8, 1], lambda t: f"{t:.1f}", label="위반율")
    grouped(svg, list(table), CONFIGS, values, scale, errors,
            labels=lambda g, s: f"{values[g][s]:.3f}" if s == "P2" else None,
            under=lambda g, s: str(oom[g][CONFIGS.index(s)]))
    svg.text(L - 8, scale(0) + 18, "OOM", 12, INK2, "end")
    svg.legend([(c, COLOR[c]) for c in CONFIGS])
    svg.text(L, H - 20, "막대 아래: OOM 발생 회차(5회 중). P2는 두 시나리오 모두 OOM 0회.", 13)
    svg.save("fig16-s3-s5-violation.svg")


# Slide 17: predicted vs measured TPOT per pod (S2 re-run).
def fig_tpot():
    import tpot_mape
    out = ROOT / "data/results/s2-matrix-04"
    points, profiles = [], {}
    for path in sorted((out / "meta").glob("*.json")):
        meta = json.loads(path.read_text(encoding="utf-8"))
        if meta.get("scenario") != "S2" or meta.get("status") != "completed":
            continue
        raw = out / "raw" / meta["run_id"]
        plan = json.loads((raw / "plan.json").read_text(encoding="utf-8"))
        profile = ROOT / "data/profiles" / Path(plan["profile"]).name
        if profile not in profiles:
            profiles[profile] = json.loads(profile.read_text(encoding="utf-8"))
        with (raw / "requests.jsonl").open(encoding="utf-8") as f:
            requests = [json.loads(line) for line in f if line.strip()]
        points += [(p, m) for _, p, m, _ in tpot_mape.round_errors(meta, requests, profiles[profile])]
    mape = sum(abs(m - p) / m for p, m in points) / len(points)
    hi = 120
    svg = Svg(f"S2: 예측 대 실측 TPOT (파드·회차 {len(points)}개, MAPE {mape * 100:.1f}%)")
    scale = axis_y(svg, 0, hi, range(0, hi + 1, 20), str, label="실측 TPOT P95 (ms)")
    sx = lambda v: L + v / hi * (W - L - R)
    for t in range(0, hi + 1, 20):
        svg.text(sx(t), H - B + 22, str(t), 13, INK2, "middle")
    svg.text((W + L) / 2, H - B + 50, "프로파일 예측 TPOT (ms)", 14, INK2, "middle")
    svg.line(sx(0), scale(0), sx(hi), scale(hi), INK2, 1.5, "6 4")
    clipped = 0
    for p, m in points:
        if p > hi or m > hi:
            clipped += 1
            continue
        svg.circle(sx(p), scale(m), 4, COLOR["B1"], 0.45)
    note = "점선: 예측 = 실측."
    if clipped:
        note += f" {hi} ms 밖 {clipped}개는 생략."
    svg.text(L, H - 20, note, 13)
    svg.save("fig17-tpot-scatter.svg")
    return len(points), mape


# Slide 18: extender latency P95 (max over runs) per scenario.
def fig_overhead():
    values = {"S1": 30, "S2": 85, "S3": 47, "S5": 41}
    svg = Svg("Extender 응답 시간 P95 (시나리오별 최댓값)")
    scale = axis_y(svg, 0, 120, range(0, 121, 20), str, label="ms")
    span = (W - L - R) / 4
    for i, (k, v) in enumerate(values.items()):
        x = L + i * span + span / 2 - 30
        svg.bar(x, scale(0), 60, scale(v), COLOR["P2"])
        svg.text(x + 30, scale(v) - 8, f"{v} ms", 14, INK, "middle", 700)
        svg.text(x + 30, H - B + 26, k, 15, INK, "middle")
    svg.line(L, scale(100), W - R, scale(100), "#c0392b", 2, "6 4")
    svg.text(W - R, scale(100) - 8, "목표 100 ms", 13, "#c0392b", "end", 700)
    svg.line(L, scale(0), W - R, scale(0), INK2)
    svg.text(L, H - 20, "S2 85 ms는 3 GPU ρ 0.9 P2(대기 파드 최대 8개 선행 탐색 포함).", 13)
    svg.save("fig18-overhead.svg")


if __name__ == "__main__":
    fig_vram_context()
    fig_oom()
    fig_s5_vram()
    fig_s2_violation()
    fig_util_ratio()
    fig_s3_s5()
    print("tpot points, mape:", fig_tpot())
    fig_overhead()
