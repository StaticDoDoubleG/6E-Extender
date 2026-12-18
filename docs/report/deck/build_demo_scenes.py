"""시연 영상 편집용 장면(자료 화면)을 만든다.

build_deck.py의 스타일·도우미를 그대로 쓰고, 결과를 demo-scenes.pptx로 저장한다.
PNG는 PowerPoint로 내보낸다(export_demo_scenes.ps1).
"""
from pathlib import Path

HERE = Path(__file__).resolve().parent
src = (HERE / "build_deck.py").read_text(encoding="utf-8")
exec(src.split("# ---------------------------------------------------------------- 표지")[0])  # noqa: S102

OUT = HERE / "demo-scenes.pptx"
page = 0
SOFT = RGBColor(0xB8, 0xC4, 0xD2)
MINT = RGBColor(0x9F, 0xD8, 0xB9)


def dark():
    s = prs.slides.add_slide(BLANK)
    paint_bg(s)   # 중간발표 양식: 표지·전환 카드도 밝은 배경
    return s


def plain(title, message=None):
    s = prs.slides.add_slide(BLANK)
    paint_bg(s)
    text(s, 0.6, 0.5, 12.1, 0.7, title, 30, NAVY, True)
    if message:
        text(s, 0.6, 1.25, 12.1, 0.5, message, 15, INK2)
    return s


# 1. 소개 — 제목
s = dark()
text(s, 0.9, 1.6, 11.5, 0.5, "시연", 18, BLUE, True)
text(s, 0.9, 2.2, 11.5, 1.8, ["소비자용 GPU 시분할 환경을 위한", "VRAM·성능 인지형 스케줄러 extender"], 38, NAVY, True)
text(s, 0.9, 4.5, 11.5, 0.4, "같은 LLM 서빙 Pod 8개를 기존 방식(B3)과 제안 방식(P2)으로 배치해 비교한다", 18, NAVY)
text(s, 0.9, 6.6, 11.5, 0.4, "건국대학교 컴퓨터공학부 졸업프로젝트1", 12, INK2)

# 1. 소개 — 시연 환경
s = plain("시연 환경", "GPU가 서로 다른 세 노드를 하나의 k3s 클러스터로 묶었다")
gpus = [("RTX 3070", "8192 MiB"), ("RTX 3050", "6144 MiB"), ("GTX 1050 Ti", "4096 MiB")]
for i, (g, mem) in enumerate(gpus):
    x = 0.8 + i * 4.1
    rect(s, x, 1.9, 3.6, 2.6, TINT)
    text(s, x, 2.05, 3.6, 0.35, f"노드 {i + 1}", 13, INK2, True, PP_ALIGN.CENTER)
    rect(s, x + 0.45, 2.55, 2.7, 1.0, NAVY)
    text(s, x + 0.45, 2.6, 2.7, 0.5, g, 18, WHITE, True, PP_ALIGN.CENTER)
    text(s, x + 0.45, 3.05, 2.7, 0.4, mem, 13, RGBColor(0xB8, 0xC4, 0xD2), align=PP_ALIGN.CENTER)
    text(s, x, 3.75, 3.6, 0.5, "시분할 칸 4개", 14, INK2, align=PP_ALIGN.CENTER)
rect(s, 0.8, 4.8, 11.8, 0.55, RGBColor(0xE6, 0xEC, 0xF8))
text(s, 0.8, 4.8, 11.8, 0.55, "하나의 k3s 클러스터 (WireGuard)", 15, GREEN, True, PP_ALIGN.CENTER, MSO_ANCHOR.MIDDLE)
card(s, 0.8, 5.65, 5.7, 1.3, "Pod 8개 (S5 선언값 노후화)",
     "Qwen2.5 0.5B×3 · 1.5B×2 · 3B×3. 3B는 컨텍스트를 4096→32768로 늘려 실제 VRAM이 약 3.2 GiB", size=13)
card(s, 6.9, 5.65, 5.7, 1.3, "비교하는 두 방식",
     "B3: 사용자가 적은 VRAM 선언값으로 배치  ·  P2: extender가 실행 인자로 VRAM과 부하를 계산해 배치", size=13)

# 장면 전환 카드
for tag, title, sub in [("장면 1", "기존 방식 B3", "사용자 VRAM 선언값으로 배치 — 선언값이 낡으면?"),
                        ("장면 2", "제안 방식 P2", "실행 인자로 VRAM을 계산하고 부하를 보고 배치")]:
    s = dark()
    text(s, 0.9, 2.6, 11.5, 0.5, tag, 18, BLUE, True)
    text(s, 0.9, 3.1, 11.5, 1.0, title, 44, NAVY, True)
    text(s, 0.9, 4.2, 11.5, 0.5, sub, 18, INK2)

# 4. B3 요약 자막용
s = plain("기존 방식 B3: 선언값 노후화로 OOM", "스케줄러는 용량 안이라고 판단했지만 실제 GPU에서는 메모리가 넘쳤다")
table(s, 0.8, 1.9, 7.2, [["3B 모델 (컨텍스트 32768)", "VRAM (MiB)"],
                         ["사용자 선언값 (예전 값 그대로)", "2372"],
                         ["실제 사용량 (프로파일 실측)", "**3130~3260**"]], [3, 1.4], 16, 0.6,
      highlight=lambda r, c: RGBColor(0xFA, 0xDB, 0xD8) if (r, c) == (2, 1) else None)
rect(s, 8.4, 1.9, 4.3, 4.6, TINT)
text(s, 8.7, 2.05, 3.8, 0.4, "결과", 16, NAVY, True)
text(s, 8.7, 2.55, 3.8, 3.8, ["3050에 Pod가 몰림", "", "3B Pod 1개 Error", "cudaMalloc failed: out of memory", "",
                             "8개 중 7개만 서비스"], 16, INK)
text(s, 0.8, 4.0, 7.2, 2.4, ["선언값 합으로는 모든 노드가 용량 안이다.",
                             "하지만 컨텍스트가 늘어난 3B는 선언값보다 약 800 MiB를 더 쓴다.",
                             "선언에 의존하는 한, 설정이 바뀌면 스케줄러는 이를 알 수 없다."], 16, INK)

# 6. P2 요약 자막용
s = plain("제안 방식 P2: 8개 모두 용량 안에 배치", "사용자 선언 없이 extender가 실행 인자에서 VRAM을 계산했다")
for i, (step, body) in enumerate([("① 실행 인자 읽기", "모델 · 컨텍스트 길이 · 병렬 슬롯"),
                                  ("② VRAM 계산", "157행 실측 프로파일로 노드별 필요 VRAM"),
                                  ("③ Filter", "올리면 VRAM이 넘치는 노드를 후보에서 제외"),
                                  ("④ Prioritize", "요청률 ÷ 처리 능력이 낮은 노드 우선, 대기 Pod까지 고려")]):
    y = 1.9 + i * 1.15
    rect(s, 0.8, y, 6.6, 0.95, TINT)
    text(s, 1.0, y + 0.08, 6.2, 0.4, step, 16, NAVY, True)
    text(s, 1.0, y + 0.48, 6.2, 0.4, body, 14, INK2)
rect(s, 7.8, 1.9, 4.9, 4.4, TINT)
text(s, 8.1, 2.05, 4.4, 0.4, "결과", 16, NAVY, True)
table(s, 8.1, 2.6, 4.3, [["노드", "Pod 수"], ["RTX 3070", "4"], ["RTX 3050", "3"], ["GTX 1050 Ti", "1"]], [2, 1], 15, 0.5)
text(s, 8.1, 4.8, 4.3, 1.4, ["8개 모두 Running", "CUDA OOM 0건"], 18, GREEN, True)

# 7. 부하 응답 결과
s = plain("같은 조건에서 10분 부하를 건 결과", "S5 시드 2 · ρ 0.6 · 요청 1333개 · SLO: 첫 토큰 3초, 토큰 간격 100 ms")
table(s, 0.8, 1.9, 11.7, [["구성", "Running", "CUDA OOM", "SLO 위반율", "첫 토큰 P95", "토큰 간격 P95"],
                          ["B3 (기존)", "7 / 8", "1", "0.518", "29.4 s", "103 ms"],
                          ["**P2 (제안)**", "**8 / 8**", "**0**", "**0.052**", "**3.0 s**", "**44 ms**"]],
      [1.6, 1.2, 1.2, 1.4, 1.4, 1.5], 18, 0.7,
      highlight=lambda r, c: RGBColor(0xE6, 0xEC, 0xF8) if r == 2 else None)
for i, (big, label) in enumerate([("1/10", "SLO 위반율"), ("1/10", "첫 토큰 P95"), ("0건", "OOM")]):
    x = 0.8 + i * 4.0
    rect(s, x, 4.4, 3.7, 2.1, TINT)
    text(s, x + 0.3, 4.55, 3.1, 0.9, big, 44, GREEN, True)
    text(s, x + 0.3, 5.55, 3.1, 0.8, f"P2의 {label}" if big != "0건" else "P2의 CUDA OOM", 15, INK)
text(s, 0.8, 6.7, 11.7, 0.4, "같은 하드웨어 · 같은 요청 · 배치만 다름 (2026-12-16 리허설 측정)", 13, INK2)

# 8. extender 결정 시간
s = plain("extender 결정 시간", "스케줄링 경로에 들어가도 Pod 배치를 늦추지 않는다")
for i, (big, label, sub) in enumerate([("약 25 ms", "시연 배치 P95", "Filter · Prioritize · Bind"),
                                       ("85 ms", "전체 실험 최댓값", "S2 ρ 0.9, 가장 바쁜 조건"),
                                       ("100 ms", "목표 (G9)", "충족")]):
    x = 0.8 + i * 4.0
    rect(s, x, 2.0, 3.7, 2.6, TINT)
    text(s, x + 0.3, 2.15, 3.1, 0.9, big, 40, GREEN if i < 2 else NAVY, True)
    text(s, x + 0.3, 3.15, 3.1, 0.4, label, 16, INK, True)
    text(s, x + 0.3, 3.6, 3.1, 0.8, sub, 14, INK2)

# 9. 마무리
s = dark()
text(s, 0.9, 1.5, 11.5, 0.5, "정리", 18, BLUE, True)
text(s, 0.9, 2.1, 11.5, 0.8, "전체 실험 200회에서도 같은 결과", 34, NAVY, True)
for i, (big, label) in enumerate([("0회", "제안 방식 CUDA OOM (모든 시나리오)"),
                                  ("0.061", "S5 SLO 위반율 (비교 구성 중 최저)"),
                                  ("16 MiB", "VRAM 최대 예측 오차")]):
    x = 0.9 + i * 4.0
    text(s, x, 3.4, 3.7, 0.9, big, 44, BLUE, True)
    text(s, x, 4.4, 3.7, 0.8, label, 15, NAVY)
text(s, 0.9, 6.2, 11.5, 0.5, "사용자 선언 없이 VRAM 초과를 막고, 부하를 고려해 배치한다", 18, INK2)

prs.save(OUT)
print(OUT, len(prs.slides), "slides")
