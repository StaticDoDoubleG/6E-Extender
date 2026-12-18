"""Build the final-report deck (공지 7개 항목 순서) with python-pptx.

Run from the repository root:  python docs/report/deck/build_deck.py
Output: docs/report/deck/final-report.pptx
"""
import json
from pathlib import Path

from pptx import Presentation
from pptx.chart.data import CategoryChartData, XyChartData
from pptx.dml.color import RGBColor
from pptx.enum.chart import XL_CHART_TYPE, XL_LEGEND_POSITION, XL_LABEL_POSITION
from pptx.enum.shapes import MSO_SHAPE, MSO_CONNECTOR
from pptx.enum.text import PP_ALIGN, MSO_ANCHOR
from pptx.util import Inches, Pt

ROOT = Path(__file__).resolve().parents[3]
OUT = Path(__file__).resolve().parent / "final-report.pptx"

# 중간발표(2026-10-28) 양식: 미색 배경, 짙은 남회색 제목, 파란 강조, 흰 카드에 얇은 테두리
FONT = "Noto Sans KR"
BG = RGBColor(0xF7, 0xF5, 0xF0)
NAVY = RGBColor(0x1F, 0x2A, 0x37)
INK = RGBColor(0x1F, 0x2A, 0x37)
INK2 = RGBColor(0x5B, 0x63, 0x6E)
LINE = RGBColor(0xE2, 0xE0, 0xDA)
TINT = RGBColor(0xFF, 0xFF, 0xFF)     # 카드: 흰 바탕 + LINE 테두리
HEAD = RGBColor(0xE6, 0xEA, 0xF2)     # 표 머리줄
BAND = RGBColor(0xFB, 0xFA, 0xF7)     # 표 줄무늬
WHITE = RGBColor(0xFF, 0xFF, 0xFF)
BLUE = RGBColor(0x2F, 0x4F, 0xA8)
GREEN = BLUE                           # 제안 방식 강조(중간발표의 파란 강조색)
RED = RGBColor(0xC0, 0x39, 0x2B)
CFG = {"B1": "257DE0", "B2": "F47230", "B3": "00B894", "P1": "F2A600", "P2": "E0528F"}
CONFIGS = list(CFG)

prs = Presentation()
prs.slide_width, prs.slide_height = Inches(13.333), Inches(7.5)
BLANK = prs.slide_layouts[6]
W, H = 13.333, 7.5
page = 0


def rgb(h):
    return RGBColor.from_string(h)


def text(slide, x, y, w, h, s, size=16, color=INK, bold=False, align=PP_ALIGN.LEFT, anchor=MSO_ANCHOR.TOP):
    box = slide.shapes.add_textbox(Inches(x), Inches(y), Inches(w), Inches(h))
    tf = box.text_frame
    tf.word_wrap = True
    tf.margin_left = tf.margin_right = tf.margin_top = tf.margin_bottom = 0
    tf.vertical_anchor = anchor
    lines = s if isinstance(s, list) else [s]
    for i, line in enumerate(lines):
        p = tf.paragraphs[0] if i == 0 else tf.add_paragraph()
        p.alignment = align
        runs = line if isinstance(line, list) else [(line, {})]
        for r in runs:
            if isinstance(r, str):
                r = (r, {})
            run = p.add_run()
            run.text = r[0]
            f = run.font
            f.name = FONT
            f.size = Pt(r[1].get("size", size))
            f.bold = r[1].get("bold", bold)
            f.color.rgb = r[1].get("color", color)
    return box


def bullets(slide, x, y, w, h, items, size=16, gap=8):
    box = slide.shapes.add_textbox(Inches(x), Inches(y), Inches(w), Inches(h))
    tf = box.text_frame
    tf.word_wrap = True
    tf.margin_left = tf.margin_right = tf.margin_top = tf.margin_bottom = 0
    for i, item in enumerate(items):
        p = tf.paragraphs[0] if i == 0 else tf.add_paragraph()
        p.space_after = Pt(gap)
        sub = item.startswith("  ")
        run = p.add_run()
        run.text = ("– " if sub else "• ") + item.strip()
        run.font.name = FONT
        run.font.size = Pt(size - 2 if sub else size)
        run.font.color.rgb = INK2 if sub else INK
        if sub:
            p.level = 1
    return box


def rect(slide, x, y, w, h, fill=TINT, line=None, shape=MSO_SHAPE.ROUNDED_RECTANGLE, radius=0.05):
    s = slide.shapes.add_shape(shape, Inches(x), Inches(y), Inches(w), Inches(h))
    s.fill.solid()
    s.fill.fore_color.rgb = fill
    if line is None and fill == TINT:
        line = LINE
    if line:
        s.line.color.rgb = line
        s.line.width = Pt(1.0)
    else:
        s.line.fill.background()
    s.shadow.inherit = False
    if shape == MSO_SHAPE.ROUNDED_RECTANGLE:
        s.adjustments[0] = radius
    return s


def card(slide, x, y, w, h, head, body, fill=TINT, head_color=NAVY, size=14):
    rect(slide, x, y, w, h, fill)
    text(slide, x + 0.25, y + 0.2, w - 0.5, 0.4, head, 17, head_color, True)
    if isinstance(body, list):
        bullets(slide, x + 0.25, y + 0.7, w - 0.5, h - 0.85, body, size, 4)
    else:
        text(slide, x + 0.25, y + 0.7, w - 0.5, h - 0.85, body, size, INK)


def arrow(slide, x1, y1, x2, y2, color=INK2):
    c = slide.shapes.add_connector(MSO_CONNECTOR.STRAIGHT, Inches(x1), Inches(y1), Inches(x2), Inches(y2))
    c.line.color.rgb = color
    c.line.width = Pt(1.75)
    ln = c.line._get_or_add_ln()
    tail = ln.makeelement("{http://schemas.openxmlformats.org/drawingml/2006/main}tailEnd", {"type": "triangle"})
    ln.append(tail)
    return c


def table(slide, x, y, w, rows, widths=None, size=13, row_h=0.4, highlight=None, header_fill=HEAD):
    nr, nc = len(rows), len(rows[0])
    shape = slide.shapes.add_table(nr, nc, Inches(x), Inches(y), Inches(w), Inches(row_h * nr))
    t = shape.table
    if widths:
        total = sum(widths)
        for i, cw in enumerate(widths):
            t.columns[i].width = Inches(w * cw / total)
    for r in range(nr):
        t.rows[r].height = Inches(row_h)
        for c in range(nc):
            cell = t.cell(r, c)
            cell.margin_left = cell.margin_right = Inches(0.08)
            cell.margin_top = cell.margin_bottom = Inches(0.03)
            cell.vertical_anchor = MSO_ANCHOR.MIDDLE
            val = rows[r][c]
            bold = r == 0 or (isinstance(val, str) and val.startswith("**"))
            val = val.strip("*") if isinstance(val, str) else str(val)
            tf = cell.text_frame
            tf.word_wrap = True
            p = tf.paragraphs[0]
            p.text = ""
            run = p.add_run()
            run.text = val
            run.font.name = FONT
            run.font.size = Pt(size)
            run.font.bold = bold
            cell.fill.solid()
            if r == 0:
                cell.fill.fore_color.rgb = header_fill
                run.font.color.rgb = NAVY
            else:
                hl = highlight(r, c) if highlight else None
                cell.fill.fore_color.rgb = hl or (WHITE if r % 2 else BAND)
                run.font.color.rgb = INK
    return t


def paint_bg(s, color=BG):
    bg = s.background.fill
    bg.solid()
    bg.fore_color.rgb = color


def new_slide(title, message=None, dark=False):
    global page
    s = prs.slides.add_slide(BLANK)
    if dark:
        bg = s.background.fill
        bg.solid()
        bg.fore_color.rgb = NAVY
        return s
    paint_bg(s)
    page += 1
    text(s, 0.6, 0.5, 11.6, 0.7, title, 30, NAVY, True)
    if message:
        text(s, 0.6, 1.25, 12.1, 0.5, message, 15, INK2)
    text(s, 12.1, 6.95, 0.7, 0.3, f"{page:02d}", 11, INK2, align=PP_ALIGN.RIGHT)
    return s


def section_tag(slide, label):
    import re
    label = re.sub(r"^\d+\.\s*", "", label)
    text(slide, 0.6, 0.22, 8, 0.3, f"{page:02d} · {label}", 11, BLUE, True)


def style_chart(chart, legend=True, size=12):
    chart.font.name = FONT
    chart.font.size = Pt(size)
    chart.font.color.rgb = INK2
    chart.has_legend = legend
    if legend:
        chart.legend.position = XL_LEGEND_POSITION.TOP
        chart.legend.include_in_layout = False
    va = chart.value_axis
    va.major_gridlines.format.line.color.rgb = LINE
    va.format.line.fill.background()
    chart.category_axis.format.line.color.rgb = INK2
    chart.category_axis.tick_labels.font.size = Pt(size + 1)
    chart.category_axis.tick_labels.font.color.rgb = INK


def config_columns(slide, x, y, w, h, cats, values, maxv, fmt='0.00', label_series=("P2",), number_format=None):
    data = CategoryChartData()
    data.categories = cats
    for c in CONFIGS:
        data.add_series(c, values[c])
    gf = slide.shapes.add_chart(XL_CHART_TYPE.COLUMN_CLUSTERED, Inches(x), Inches(y), Inches(w), Inches(h), data)
    ch = gf.chart
    style_chart(ch)
    ch.value_axis.maximum_scale = maxv
    ch.value_axis.minimum_scale = 0
    ch.value_axis.tick_labels.number_format = number_format or fmt
    ch.value_axis.tick_labels.number_format_is_linked = False
    plot = ch.plots[0]
    plot.gap_width = 60
    plot.overlap = -8
    for s in plot.series:
        s.format.fill.solid()
        s.format.fill.fore_color.rgb = rgb(CFG[s.name])
        if s.name in label_series:
            s.data_labels.show_value = True
            s.data_labels.number_format = fmt
            s.data_labels.number_format_is_linked = False
            s.data_labels.position = XL_LABEL_POSITION.OUTSIDE_END
            s.data_labels.font.size = Pt(12)
            s.data_labels.font.bold = True
            s.data_labels.font.color.rgb = INK
    return ch


def notes(slide, s):
    slide.notes_slide.notes_text_frame.text = s


# ---------------------------------------------------------------- 표지
s = prs.slides.add_slide(BLANK)
paint_bg(s)
text(s, 0.9, 2.05, 11.5, 0.4, "졸업프로젝트1 최종발표 · 2026.12.18", 15, BLUE, True)
text(s, 0.9, 2.55, 11.5, 0.45, "소비자용 GPU 시분할 환경을 위한", 19, INK2)
text(s, 0.9, 3.15, 11.5, 1.8, ["VRAM·성능 인지형", "SLM 추론 Pod 스케줄러"], 44, NAVY, True)
text(s, 0.9, 5.15, 8, 0.7, ["최준원(팀장) 202211390 · 이도원 202211332", "조보연 202211377"], 15, INK2)
text(s, 8.9, 5.5, 3.5, 0.35, "지도교수 하영국", 15, BLUE, align=PP_ALIGN.RIGHT)

# ---------------------------------------------------------------- 목차
s = prs.slides.add_slide(BLANK)
paint_bg(s)
text(s, 0.6, 0.5, 11, 0.7, "목차", 30, NAVY, True)
toc = [("1", "프로젝트 개요 및 목표", "개요 · 문제 · 목표 · 중간 대비 변경"),
       ("2", "팀원별 소개 및 역할", ""),
       ("3", "요구사항 분석", "기능 · 비기능 요구사항과 충족 결과"),
       ("4", "프로젝트 구성도 및 서비스 모델", ""),
       ("5", "시스템 구조 및 인터페이스 설계", "프로파일러 · Filter·Bind · Prioritize · 인터페이스"),
       ("6", "프로토타입 개발 및 테스트 결과", "실험 설계 · 안전성 · SLO · 정확도 · 한계"),
       ("7", "졸업프로젝트2 추가 개발 계획", "")]
for i, (n, t, sub) in enumerate(toc):
    col, row = i // 4, i % 4
    x, y = 0.8 + col * 6.2, 1.6 + row * 1.35
    circ = rect(s, x, y, 0.75, 0.75, NAVY, shape=MSO_SHAPE.OVAL)
    text(s, x, y, 0.75, 0.75, n, 22, WHITE, True, PP_ALIGN.CENTER, MSO_ANCHOR.MIDDLE)
    text(s, x + 1.0, y + 0.02, 5, 0.4, t, 20, INK, True)
    if sub:
        text(s, x + 1.0, y + 0.45, 5, 0.35, sub, 13, INK2)

# ---------------------------------------------------------------- 1. 개요
s = new_slide("프로젝트 개요",
              "MIG가 없는 소비자용 GPU를 시분할로 나눠 쓸 때, VRAM과 성능을 보고 Pod를 배치하는 스케줄러를 만들고 실제 GPU에서 200회 실험으로 검증했다")
section_tag(s, "1. 프로젝트 개요 및 목표")
for i, (h, b) in enumerate([
        ("프로파일러", "모델 × GPU × 동거 구성별 VRAM·처리량·TPOT·처리 용량 실측 → 157행 프로파일"),
        ("스케줄러 extender", "Filter(VRAM) · Prioritize(부하·SLO) · Bind(영속 장부)로 kube-scheduler 확장"),
        ("평가 하네스", "5개 구성 × 4개 시나리오 × 시드 5회 자동 실행과 통계 판정")]):
    card(s, 0.6 + i * 4.1, 2.0, 3.8, 2.2, h, b, size=15)
for i, (big, small) in enumerate([("3종", "RTX 3070 8GB · RTX 3050 6GB · GTX 1050 Ti 4GB"),
                                  ("× 4", "GPU당 시분할 칸 (replicas 4)"),
                                  ("200회", "실제 GPU 비교 실험, 약 36시간")]):
    x = 0.6 + i * 4.1
    text(s, x, 4.65, 3.8, 0.9, big, 44, GREEN, True)
    text(s, x, 5.55, 3.8, 0.8, small, 15, INK2)

# ---------------------------------------------------------------- 2. 문제 정의
s = new_slide("문제 정의", "기본 스케줄러는 GPU를 논리 장치 개수로만 본다. 시분할은 실행 시간만 나누고 VRAM과 성능은 나누지 않는다")
section_tag(s, "1. 프로젝트 개요 및 목표")
table(s, 0.6, 2.0, 7.4, [["기본 스케줄러가 모르는 것", "실패 양상"],
                         ["Pod별 VRAM 점유량", "F1  VRAM 합계 초과 → CUDA OOM, 시작 실패"],
                         ["GPU별 처리 성능 차이", "F2  느린 GPU에 부하 집중"],
                         ["동거 Pod 간 간섭", "F3  동거 증가로 TPOT 증가"]], [1, 1.5], 15, 0.6)
rect(s, 8.5, 2.0, 4.2, 4.3, TINT)
text(s, 8.8, 2.2, 3.7, 0.4, "선언 방식의 한계", 18, NAVY, True)
text(s, 8.8, 2.8, 3.7, 0.9, "+1 GiB", 48, RED, True)
text(s, 8.8, 3.8, 3.7, 2.4, ["3B 모델은 컨텍스트 4096 → 32768에서 VRAM이 약 1 GiB 늘어난다.",
                             "", "VRAM을 확장 자원으로 고정 선언하면 실행 설정이 바뀔 때 값이 틀어진다."], 15, INK)
text(s, 0.6, 4.7, 7.4, 1.5, ["예) 6 GB GPU에 칸이 남아 있어도 3B Pod 두 개(컨텍스트 32768)를 올리면 VRAM이 넘친다.",
                             "기본 스케줄러는 칸만 보므로 이를 막지 못한다."], 15, INK2)

# ---------------------------------------------------------------- 3. 목표
s = new_slide("연구 질문과 정량 목표", "배치 실패를 없애고 SLO 위반을 기존 방식보다 줄이는 것이 목표이며, 아홉 개 정량 목표로 판정했다")
section_tag(s, "1. 프로젝트 개요 및 목표")
rq = [("RQ1", "기본 스케줄러는 어떤 조건에서 F1~F3를 일으키며 그 크기는?"),
      ("RQ2", "제안 스케줄러는 기존 방식 대비 배치 실패와 SLO 위반을 얼마나 줄이는가?"),
      ("RQ3", "프로파일로 예측한 VRAM과 TPOT는 실제와 얼마나 맞는가?")]
for i, (k, v) in enumerate(rq):
    y = 2.0 + i * 1.15
    rect(s, 0.6, y, 4.6, 1.0, TINT)
    text(s, 0.8, y + 0.12, 1, 0.4, k, 16, GREEN, True)
    text(s, 0.8, y + 0.45, 4.2, 0.55, v, 13, INK)
text(s, 0.6, 5.6, 4.6, 0.8, ["SLO: TTFT ≤ 3초, TPOT ≤ 100 ms"], 15, NAVY, True)
table(s, 5.6, 2.0, 7.1, [["목표", "내용"],
                         ["G1", "S1·S3·S5에서 P1·P2 전 Pod Running, CUDA OOM 0"],
                         ["G2", "VRAM 추정 오차 128 MiB 이하"],
                         ["G3", "S5에서 B3는 OOM 1건 이상, P1·P2는 0건"],
                         ["G4", "S2 ρ 0.6·0.9에서 P2 위반율이 기준선보다 낮음"],
                         ["G5", "S3·S5에서 P2 위반율이 B2보다 낮음"],
                         ["G6", "S2 ρ 0.9 노드 이용률 비율 P2가 B1보다 1에 가까움"],
                         ["G7", "B1의 F1~F3 발생 조건 제시"],
                         ["G8", "TPOT 예측 MAPE와 P2 개선폭 보고"],
                         ["G9", "extender 처리 시간 100 ms 이하"]], [0.6, 5], 13, 0.43)

# ---------------------------------------------------------------- 4. 변경
s = new_slide("중간 보고서 대비 변경 내용과 사유", "첫 실험에서 드러난 문제를 고치며 배치 기준과 실험 운용을 바꿨다")
section_tag(s, "1. 프로젝트 개요 및 목표")
table(s, 0.6, 1.9, 12.1, [
    ["항목", "중간 보고서", "최종", "사유"],
    ["Prioritize 기준", "동거로 인한 처리량 손실 최소", "대기 Pod까지 내다보고 처리 용량을 넘는 Pod가 없는 노드", "처리량 손실만 보면 요청 많은 Pod가 느린 GPU에 놓이고, 뒤 Pod 자리를 앞 Pod가 차지"],
    ["프로파일", "VRAM, 처리량, TTFT", "+ 처리 용량(초당 완료 요청 수)", "부하 기준 배치에 필요, 실험과 같은 요청으로 재측정"],
    ["Pod 입력", "모델·컨텍스트 라벨", "실행 인자 -m, -c 직접 해석 + 요청률 annotation", "라벨과 실제 실행 설정이 어긋나는 위험 제거"],
    ["실험 운용", "Pod 순차 생성, 명목 요청률", "일괄 생성 후 순서대로 해제, 기준 배치로 요청률 결정", "첫 실행에서 결함을 찾아 고친 뒤 전체 재측정"],
    ["S4", "독립 시나리오", "프로파일러 측정에 통합", "단독 성능 확인은 프로파일 측정과 같은 일"]],
    [1.2, 2, 3, 3.6], 13, 0.85)

# ---------------------------------------------------------------- 5. 팀원
s = new_slide("팀원별 소개 및 역할", "역할 사이 약속(Contracts)을 먼저 고정해 세 명이 서로 기다리지 않고 동시에 개발했다")
section_tag(s, "2. 팀원별 소개 및 역할")
team = [("최준원 (팀장)", "인프라·서빙·프로파일러", ["PVE VM·GPU 패스스루", "WireGuard, k3s 3노드", "시분할·GFD·Prometheus", "llama.cpp 서빙 템플릿", "VRAM·처리량·처리 용량 측정", "157행 프로파일 테이블"]),
        ("이도원", "스케줄러", ["extender Filter·Prioritize·Bind", "영속 장부·재시작 복구", "단위 테스트, 스케줄러 설정"]),
        ("조보연", "평가", ["Pod 배포기·부하 생성기", "시나리오 자동 실행", "통계 판정·결과 분석"])]
for i, (name, role, items) in enumerate(team):
    x = 0.6 + i * 4.1
    rect(s, x, 2.0, 3.85, 4.4, TINT)
    circ = rect(s, x + 0.25, 2.25, 0.8, 0.8, NAVY, shape=MSO_SHAPE.OVAL)
    text(s, x + 0.25, 2.25, 0.8, 0.8, name[0], 22, WHITE, True, PP_ALIGN.CENTER, MSO_ANCHOR.MIDDLE)
    text(s, x + 0.25, 3.25, 3.4, 0.4, name, 17, INK, True)
    text(s, x + 0.25, 3.65, 3.4, 0.35, role, 14, GREEN, True)
    bullets(s, x + 0.25, 4.15, 3.4, 2.2, items, 13, 4)

# ---------------------------------------------------------------- 6. 요구사항
s = new_slide("요구사항 분석", "기능 요구사항 8개를 모두 구현했고, 비기능 요구사항의 수치 기준을 실험으로 확인했다")
section_tag(s, "3. 요구사항 분석")
table(s, 0.6, 1.9, 7.3, [
    ["ID", "기능 요구사항", "구현"],
    ["FR-1", "모델·GPU·컨텍스트별 VRAM 측정·산출", "5개 지점 실측 + 보간"],
    ["FR-2", "단독·동거 처리량, 처리 용량 프로파일", "단독 45행 · 동거 112행"],
    ["FR-3", "VRAM 부족 노드 제외 (Filter)", "여유분 포함 판정"],
    ["FR-4", "부하·SLO 기준 점수 (Prioritize)", "대기 Pod 전망 + 8단계 비교"],
    ["FR-5", "직접 바인딩, 배치 기록 유지 (Bind)", "SQLite 장부, 복구"],
    ["FR-6", "Pod 실행 인자, 노드 GPU 라벨 해석", "-m · -c, GFD 라벨"],
    ["FR-7", "구성·시나리오 자동 실행과 수집", "200회, 체크포인트 재개"],
    ["FR-8", "서빙·GPU·스케줄링 지표 수집", "Prometheus, /metrics"]], [0.7, 3.2, 2.4], 12, 0.46)
table(s, 8.2, 1.9, 4.5, [
    ["비기능", "기준", "결과"],
    ["신뢰성", "제안 구성 OOM 0", "**충족**"],
    ["성능", "결정 100 ms 이하", "**P95 최대 85 ms**"],
    ["비침입성", "엔진·스케줄러 무수정", "**충족**"],
    ["호환성", "Ampere·Pascal, k3s", "**충족**"],
    ["재현성", "시드 고정, 5회 반복", "**충족**"],
    ["확장성", "GPU 추가 = 재측정만", "**무중단 갱신**"]], [1.1, 1.8, 1.6], 12, 0.6)

# ---------------------------------------------------------------- 7. 구성도
s = new_slide("프로젝트 구성도", "서로 다른 장소의 호스트 3대에 GPU VM을 하나씩 두고 WireGuard로 묶어 하나의 k3s 클러스터를 만들었다")
section_tag(s, "4. 프로젝트 구성도 및 서비스 모델")
gpus = [("RTX 3070", "8192 MiB · Ampere"), ("RTX 3050 6GB", "6144 MiB · Ampere"), ("GTX 1050 Ti", "4096 MiB · Pascal")]
for i, (g, spec) in enumerate(gpus):
    x = 0.8 + i * 4.1
    rect(s, x, 2.0, 3.6, 3.2, TINT)
    text(s, x + 0.2, 2.1, 3.2, 0.35, f"PVE 호스트 {i + 1}", 13, INK2, True)
    rect(s, x + 0.25, 2.55, 3.1, 2.4, WHITE, LINE)
    text(s, x + 0.45, 2.65, 2.8, 0.35, "GPU VM = k3s 노드", 14, INK, True)
    rect(s, x + 0.45, 3.15, 2.7, 0.9, NAVY)
    text(s, x + 0.45, 3.2, 2.7, 0.5, g, 17, WHITE, True, PP_ALIGN.CENTER)
    text(s, x + 0.45, 3.6, 2.7, 0.4, spec, 12, RGBColor(0xB8, 0xC4, 0xD2), align=PP_ALIGN.CENTER)
    text(s, x + 0.45, 4.2, 2.7, 0.7, "시분할 칸 4 · 패스스루", 13, INK2, align=PP_ALIGN.CENTER)
rect(s, 0.8, 5.5, 11.8, 0.55, RGBColor(0xDC, 0xF0, 0xE4))
text(s, 0.8, 5.5, 11.8, 0.55, "WireGuard 오버레이 — 하나의 k3s 클러스터", 15, GREEN, True, PP_ALIGN.CENTER, MSO_ANCHOR.MIDDLE)
for i in range(3):
    arrow(s, 2.6 + i * 4.1, 5.2, 2.6 + i * 4.1, 5.5, GREEN)
text(s, 0.8, 6.3, 11.8, 0.5, "NVIDIA 디바이스 플러그인(시분할) · GPU Feature Discovery(노드 라벨) · Prometheus(NVML 프로세스별 VRAM)", 13, INK2)

# ---------------------------------------------------------------- 8. 서비스 모델
s = new_slide("서비스 모델", "운영자는 Pod를 배포만 하고, 어느 GPU에 올릴지는 스케줄러가 정한다")
section_tag(s, "4. 프로젝트 구성도 및 서비스 모델")
flow = [("운영자", "모델·컨텍스트를 실행 인자로 지정해 배포\nVRAM 선언 불필요"),
        ("스케줄러 extender", "프로파일로 VRAM·부하 판단\nGPU 자동 선택"),
        ("GPU 노드", "llama-server Pod\n여러 모델이 GPU 공유"),
        ("사용자", "OpenAI 호환 API로\n추론 요청")]
for i, (h, b) in enumerate(flow):
    x = 0.6 + i * 3.15
    card(s, x, 2.2, 2.7, 2.2, h, b, size=14)
    if i < 3:
        arrow(s, x + 2.72, 3.3, x + 3.13, 3.3)
rect(s, 0.6, 4.9, 12.1, 1.3, TINT)
text(s, 0.9, 5.05, 11.5, 1.0, [[("대상 환경  ", {"bold": True, "color": NAVY}),
                                 ("GPU가 몇 장뿐인 연구실·소규모 조직의 온프레미스 SLM 서빙", {})],
                                [("제공 가치  ", {"bold": True, "color": NAVY}),
                                 ("OOM 없는 GPU 공유, 응답 시간 목표(SLO)를 고려한 자동 배치", {})]], 15, INK)

# ---------------------------------------------------------------- 9. 시스템 구조
s = new_slide("시스템 구조", "기본 kube-scheduler를 교체하지 않고 HTTP extender로 확장했다")
section_tag(s, "5. 시스템 구조 및 인터페이스 설계")
boxes = {"하네스": (0.6, 2.0), "kube-scheduler": (3.6, 2.0), "extender": (6.9, 2.0), "GPU 노드 ×3": (10.2, 2.0)}
desc = {"하네스": "Pod 배포 · 부하 생성", "kube-scheduler": "기본 Filter · 점수 합산",
        "extender": "Filter · Prioritize · Bind\nSQLite 장부", "GPU 노드 ×3": "llama-server Pod"}
for k, (x, y) in boxes.items():
    fill = NAVY if k == "extender" else TINT
    col = WHITE if k == "extender" else INK
    rect(s, x, y, 2.6, 1.5, fill)
    text(s, x, y + 0.2, 2.6, 0.4, k, 16, col, True, PP_ALIGN.CENTER)
    text(s, x, y + 0.65, 2.6, 0.8, desc[k], 12, WHITE if k == "extender" else INK2, align=PP_ALIGN.CENTER)
arrow(s, 3.2, 2.75, 3.6, 2.75)
arrow(s, 6.2, 2.75, 6.9, 2.75)
arrow(s, 9.5, 2.75, 10.2, 2.75)
rect(s, 6.9, 4.0, 2.6, 0.8, RGBColor(0xDC, 0xF0, 0xE4))
text(s, 6.9, 4.0, 2.6, 0.8, "프로파일 ConfigMap", 14, GREEN, True, PP_ALIGN.CENTER, MSO_ANCHOR.MIDDLE)
arrow(s, 8.2, 4.0, 8.2, 3.5, GREEN)
text(s, 0.6, 5.2, 12, 0.4, "배치 순서", 15, NAVY, True)
steps = ["Pod 생성", "기본 Filter", "VRAM Filter", "Prioritize", "Bind", "장부 갱신"]
for i, st in enumerate(steps):
    x = 0.6 + i * 2.05
    rect(s, x, 5.7, 1.75, 0.65, GREEN if st in ("VRAM Filter", "Prioritize", "Bind") else TINT)
    text(s, x, 5.7, 1.75, 0.65, st, 14, WHITE if st in ("VRAM Filter", "Prioritize", "Bind") else INK, True,
         PP_ALIGN.CENTER, MSO_ANCHOR.MIDDLE)
    if i < 5:
        arrow(s, x + 1.77, 6.03, x + 2.03, 6.03)

# ---------------------------------------------------------------- 10. 프로파일러
s = new_slide("프로파일러와 프로파일 테이블", "GPU 3종 × 모델 3종의 VRAM과 단독·동거 처리 성능을 실측해 157행 테이블을 만들었다")
section_tag(s, "5. 시스템 구조 및 인터페이스 설계")
rows = json.loads((ROOT / "data/profiles/profile.json").read_text(encoding="utf-8"))
ctxs = [2048, 4096, 8192, 16384, 32768]
cd = CategoryChartData()
cd.categories = [f"{c // 1024}K" for c in ctxs]
names = {"rtx3070": "RTX 3070", "rtx3050-6g": "RTX 3050", "gtx1050ti": "GTX 1050 Ti"}
for g, n in names.items():
    v = {r["ctx"]: r["vram_mib"] for r in rows if r["model"] == "qwen2.5-3b" and r["gpu"] == g and not r["corunners"]}
    cd.add_series(n, [v[c] for c in ctxs])
cd.add_series("B3 선언값", [2372] * 5)
gf = s.shapes.add_chart(XL_CHART_TYPE.LINE_MARKERS, Inches(0.6), Inches(1.9), Inches(7.0), Inches(4.8), cd)
ch = gf.chart
style_chart(ch)
ch.has_title = True
ch.chart_title.text_frame.text = "Qwen2.5-3B VRAM (MiB) — 컨텍스트 길이별"
ch.chart_title.text_frame.paragraphs[0].runs[0].font.size = Pt(14)
ch.value_axis.minimum_scale = 1800
ch.value_axis.maximum_scale = 3400
for sr, col in zip(ch.plots[0].series, ["257DE0", "F47230", "00B894", "5A5F66"]):
    sr.format.line.color.rgb = rgb(col)
    sr.format.line.width = Pt(2.25)
    sr.smooth = False
    sr.marker.format.fill.solid()
    sr.marker.format.fill.fore_color.rgb = rgb(col)
    sr.marker.format.line.color.rgb = rgb(col)
ch.plots[0].series[3].format.line.dash_style = 4
bullets(s, 8.0, 2.0, 4.7, 4.5, [
    "서버 인자 고정: -np 4 -ngl all -fa on -ub 512",
    "VRAM: 컨텍스트 5개 지점, NVML 프로세스별 측정",
    "처리량·TPOT·처리 용량: 실험과 같은 요청(입력 128~512, 출력 256 토큰), Pod당 동시 4개 포화 부하",
    "단독 45행 + VRAM에 들어가는 동거 구성 112행",
    "3B는 4K → 32K에서 약 1 GiB 증가, 고정 선언값(2372 MiB)으로는 따라갈 수 없음"], 15, 10)

# ---------------------------------------------------------------- 11. Filter·Bind
s = new_slide("Extender ① Filter와 Bind", "Pod 실행 인자로 VRAM을 계산해 넘치는 노드를 거르고, 바인딩 경쟁은 장부와 락으로 막는다")
section_tag(s, "5. 시스템 구조 및 인터페이스 설계")
rect(s, 0.6, 1.95, 12.1, 1.3, NAVY)
text(s, 0.9, 2.05, 11.5, 0.4, "Filter 통과 조건", 14, RGBColor(0x9F, 0xD8, 0xB9), True)
text(s, 0.9, 2.45, 11.5, 0.7, "Σ(기존 Pod 예측 VRAM + δ) + (새 Pod 예측 VRAM + δ)  ≤  GPU 용량 − 256 MiB,   δ = 128 MiB", 18, WHITE, True)
card(s, 0.6, 3.6, 3.85, 2.8, "VRAM 예측", ["-m(모델), -c(컨텍스트)를 실행 인자에서 직접 읽음",
                                           "측정점 사이는 KV 캐시 크기로 보간",
                                           "선언값이 필요 없음"], size=14)
card(s, 4.72, 3.6, 3.85, 2.8, "Bind와 직렬화", ["extender가 직접 바인딩 후 장부 기록",
                                                "바인딩 완료까지 다음 Filter 대기",
                                                "비동기 바인딩의 VRAM 이중 계산 방지"], size=14)
card(s, 8.84, 3.6, 3.85, 2.8, "영속 장부·운영", ["SQLite(PVC), 재시작 시 장부 복원",
                                                 "삭제·실패는 watch로 반영",
                                                 "비루트·읽기 전용 루트 FS, 프로파일 무중단 갱신"], size=14)

# ---------------------------------------------------------------- 12. Prioritize
s = new_slide("Extender ② Prioritize", "기다리는 Pod까지 모든 배치를 미리 따져, 어느 Pod도 처리 용량을 넘지 않는 노드를 고른다")
section_tag(s, "5. 시스템 구조 및 인터페이스 설계")
rect(s, 0.6, 1.95, 5.2, 4.6, TINT)
text(s, 0.85, 2.1, 4.8, 0.4, "핵심 개념", 17, NAVY, True)
text(s, 0.85, 2.6, 4.8, 3.9, [
    [("이용률", {"bold": True}), (" = Pod 요청률 ÷ 그 GPU·동거 구성의 처리 용량", {})], "",
    [("대기 Pod 전망", {"bold": True}), (": 새 Pod를 후보에 둔 뒤, 아직 노드가 없는 Pod(최대 8개)를 모든 노드에 놓는 경우를 전부 탐색", {})], "",
    [("점수", {"bold": True}), (": 1위 10 · 2위 5 · 3위 0", {})], "",
    [("탐색 시간", {"bold": True}), (": 대기 8개·노드 3개에서 약 30 ms", {})]], 14, INK)
order = ["전망: 들어갈 곳 없는 Pod 수", "전망: 처리 용량을 넘는 Pod 수", "전망: 최대 이용률",
         "이 노드의 과부하 Pod 수", "예상 TPOT가 SLO를 넘는 Pod 수", "최대 이용률", "정규화 처리량 손실",
         "배치 후 VRAM 사용률"]
text(s, 6.2, 1.95, 6.5, 0.4, "사전식 비교 순서 (앞 항목이 같을 때만 다음 항목)", 15, NAVY, True)
for i, o in enumerate(order):
    y = 2.45 + i * 0.52
    fill = GREEN if i < 3 else NAVY
    rect(s, 6.2, y, 0.42, 0.42, fill, shape=MSO_SHAPE.OVAL)
    text(s, 6.2, y, 0.42, 0.42, str(i + 1), 13, WHITE, True, PP_ALIGN.CENTER, MSO_ANCHOR.MIDDLE)
    text(s, 6.8, y + 0.04, 5.9, 0.4, o, 15, INK)
text(s, 6.2, 6.7, 6.5, 0.4, "초록: 대기 Pod 전망   남색: 이 노드 기준", 12, INK2)

# ---------------------------------------------------------------- 13. 인터페이스
s = new_slide("인터페이스 설계", "역할 사이 약속 세 가지와 extender HTTP 경로로 구성요소를 연결했다")
section_tag(s, "5. 시스템 구조 및 인터페이스 설계")
table(s, 0.6, 1.9, 12.1, [
    ["약속", "제공 → 사용", "내용"],
    ["A. 모델 서버 실행 방식", "프로파일러 → extender·하네스", "llama-server 인자 형식(-m, -c), Pod 자원 고정(CPU 500m, 메모리 1Gi/2Gi, GPU 1)"],
    ["B. 프로파일 표", "프로파일러 → extender·하네스", "JSON 스키마 검증: model, gpu, ctx, corunners, vram_mib, tpot_ms, cap_rps 등"],
    ["C. 스케줄러 이름", "extender → 하네스", "sched-b1~p2를 schedulerName으로 선택, 요청률 annotation fdda.io/request-rate"]],
    [2.2, 2.6, 7.3], 13, 0.55)
table(s, 0.6, 4.4, 12.1, [
    ["extender 경로", "입력", "출력"],
    ["/p1/filter, /p2/filter", "ExtenderArgs (Pod, 후보 노드)", "통과 노드, 노드별 제외 사유"],
    ["/p2/prioritize", "ExtenderArgs", "노드별 점수 0 · 5 · 10"],
    ["/p1/bind, /p2/bind", "ExtenderBindingArgs", "바인딩 결과"],
    ["/metrics", "—", "처리 시간, 락 대기, 장부 상태"]], [2.6, 4, 5.5], 13, 0.45)

# ---------------------------------------------------------------- 14. 테스트 설계
s = new_slide("테스트 설계", "5개 구성 × 4개 시나리오 × 시드 5회, 총 200회를 실제 GPU에서 자동 실행했다")
section_tag(s, "6. 프로토타입 개발 및 테스트 결과")
table(s, 0.6, 1.9, 5.6, [
    ["구성", "내용"],
    ["B1", "기본 kube-scheduler + 시분할"],
    ["B2", "수동 규칙(3B 전용 노드, 칸 수 조정, 분산)"],
    ["B3", "VRAM 확장 자원 선언(4096 기준)"],
    ["P1", "extender Filter·Bind"],
    ["**P2**", "**Filter·Prioritize·Bind (제안)**"]], [0.8, 4.8], 14, 0.5)
table(s, 6.5, 1.9, 6.2, [
    ["시나리오", "내용", "회차"],
    ["S1 동시 배치", "8개 동시 배포, 세 GPU·축소 구성", "50"],
    ["S2 정적 부하", "ρ 0.3·0.6·0.9", "100"],
    ["S3 유입·종료", "이벤트 20개, ρ 0.6", "25"],
    ["S5 선언값 노후화", "3B 컨텍스트 4096 → 32768", "25"]], [1.8, 3.6, 0.8], 14, 0.6)
bullets(s, 0.6, 5.2, 12.1, 1.8, [
    "요청률: 모든 Pod 이용률이 ρ가 되는 기준 배치를 탐색해 Pod별 요청률 결정, 모든 구성에 같은 값",
    "부하: 포아송 도착, 입력 128~512·출력 256 토큰, 워밍업 2분·측정 10분",
    "집계: 시드 5회 평균과 95% 신뢰구간, 같은 시드끼리 짝 차이로 비교 · extender·하네스 단위 테스트 별도"], 14, 6)

# ---------------------------------------------------------------- 15. 목표 판정
s = new_slide("결과 요약: 목표 판정", "아홉 개 목표 중 여섯 개 충족. 안전성 목표는 모두 달성했고, 노드 균형(G6)은 미충족")
section_tag(s, "6. 프로토타입 개발 및 테스트 결과")
verdict = [["목표", "판정", "근거"],
           ["G1", "충족", "P1·P2 S1·S3·S5 전 회차 Pod 전부 Running, OOM 0"],
           ["G2", "충족", "VRAM 최대 오차 16 MiB(컨텍스트 32768 포함)"],
           ["G3", "충족", "S5에서 B3 5회 중 3회 OOM, P1·P2 0회"],
           ["G4", "부분 충족", "세 GPU ρ 0.3·0.6 P2 유의하게 최저, ρ 0.9 평균 최저, 축소 ρ 0.9는 최고"],
           ["G5", "충족", "P2 − B2: S3 −0.202, S5 −0.357 (신뢰구간 0 미포함)"],
           ["G6", "미충족", "세 GPU ρ 0.9 이용률 비율 P2 3.92 대 B1 3.01"],
           ["G7", "제시", "축소 구성에서 B1 OOM 반복 (조건표)"],
           ["G8", "보고", "TPOT MAPE 15.3%, P2 개선폭 ρ 0.6 +92.7%"],
           ["G9", "충족", "extender P95 최대 85 ms"]]
colors = {"충족": RGBColor(0xDC, 0xF0, 0xE4), "부분 충족": RGBColor(0xFD, 0xF0, 0xD5), "미충족": RGBColor(0xFA, 0xDB, 0xD8)}
table(s, 0.6, 1.9, 12.1, verdict, [0.7, 1.3, 9], 14, 0.5,
      highlight=lambda r, c: colors.get(verdict[r][1]) if c == 1 else None)

# ---------------------------------------------------------------- 16. OOM
s = new_slide("안전성: CUDA OOM", "제안 구성은 모든 시나리오에서 OOM 0회, 기준선은 축소 구성·Pod 교체·선언값 노후화에서 OOM")
section_tag(s, "6. 프로토타입 개발 및 테스트 결과")
oom = {"B1": [3, 2, 4], "B2": [0, 1, 1], "B3": [0, 0, 3], "P1": [0, 0, 0], "P2": [0, 0, 0]}
ch = config_columns(s, 0.6, 1.8, 7.4, 4.9, ["S1 축소(2 GPU)", "S3 유입·종료", "S5 선언값 노후화"], oom, 5, '0',
                    label_series=CONFIGS)
ch.value_axis.major_unit = 1
ch.has_title = True
ch.chart_title.text_frame.text = "OOM 발생 회차 (각 5회 중)"
ch.chart_title.text_frame.paragraphs[0].runs[0].font.size = Pt(14)
rect(s, 8.4, 1.9, 4.3, 4.8, TINT)
text(s, 8.7, 2.05, 3.8, 0.4, "S5 시드 2 노드별 VRAM (MiB)", 15, NAVY, True)
table(s, 8.7, 2.55, 3.7, [["노드(용량)", "B3", "P2"],
                          ["3070 (8192)", "3898", "6490"],
                          ["3050 (6144)", "**6900 초과**", "4278"],
                          ["1050 Ti (4096)", "2844", "3130"]], [1.5, 1.1, 1.1], 13, 0.45,
      highlight=lambda r, c: RGBColor(0xFA, 0xDB, 0xD8) if (r, c) == (2, 1) else None)
text(s, 8.7, 4.55, 3.7, 2.0, ["B3는 3B를 선언값 2372 MiB로 보지만 실제는 3130~3260 MiB.",
                             "3050에 3B 두 개를 올려 +756 MiB 초과 → OOM.",
                             "P2는 실행 인자를 읽어 8개 모두 용량 안에 배치."], 13, INK)

# ---------------------------------------------------------------- 17. S2
s = new_slide("성능: 정적 부하(S2) SLO 위반율", "세 GPU에서 P2가 모든 부하 수준의 위반율 최저, ρ 0.6에서는 기준선의 1/10 이하")
section_tag(s, "6. 프로토타입 개발 및 테스트 결과")
s2 = {"B1": [0.244, 0.633, 0.736, 0.560], "B2": [0.035, 0.541, 0.671, 0.567], "B3": [0.142, 0.527, 0.682, 0.545],
      "P1": [0.165, 0.581, 0.699, 0.546], "P2": [0.001, 0.046, 0.601, 0.663]}
ch = config_columns(s, 0.6, 1.8, 8.3, 5.0, ["세 GPU ρ 0.3", "세 GPU ρ 0.6", "세 GPU ρ 0.9", "축소 ρ 0.9"], s2, 0.8, '0.000',
                    number_format='0.0')
bullets(s, 9.2, 2.0, 3.5, 4.8, [
    "SLO 위반율 = TTFT 3초 또는 TPOT 100 ms를 넘긴 요청 비율 (5회 평균)",
    "ρ 0.6 TTFT P95: P2 2.8초, 기준선 27.5~29.5초",
    "ρ 0.9: P2 평균 최저, 일부 기준선과 차이 유의하지 않음",
    "축소 ρ 0.9: P2가 두 GPU를 모두 0.9로 채워 함께 넘침 → 한계로 정리"], 14, 10)

# ---------------------------------------------------------------- 18. S3·S5
s = new_slide("성능: Pod 유입·종료(S3)와 선언값 노후화(S5)", "Pod가 바뀌고 설정이 바뀌어도 P2는 OOM 없이 위반율을 가장 낮췄다")
section_tag(s, "6. 프로토타입 개발 및 테스트 결과")
s35 = {"B1": [0.637, 0.582], "B2": [0.408, 0.417], "B3": [0.566, 0.482], "P1": [0.604, 0.623], "P2": [0.206, 0.061]}
config_columns(s, 0.6, 1.8, 6.8, 5.0, ["S3 유입·종료", "S5 선언값 노후화"], s35, 0.8, '0.000', number_format='0.0')
table(s, 7.7, 1.9, 5.0, [["P2 − 기준선", "S3", "S5"],
                         ["B1", "−0.431", "−0.521"],
                         ["B2", "−0.202", "−0.357"],
                         ["B3", "−0.360", "−0.421"],
                         ["P1", "−0.398", "−0.562"]], [1.6, 1.7, 1.7], 14, 0.5)
text(s, 7.7, 4.6, 5.0, 2.2, ["같은 시드끼리 짝 차이, 모두 95% 신뢰구간이 0을 포함하지 않음.",
                             "",
                             "P1은 OOM은 막지만 위반율은 B1과 비슷하다. SLO 차이는 부하를 보는 Prioritize가 만든다."], 14, INK)

# ---------------------------------------------------------------- 19. 정확도·오버헤드·균형
s = new_slide("예측 정확도 · 오버헤드 · 노드 균형", "VRAM 예측은 정확했고 결정 시간은 목표 안이었다. 노드 균형은 Pod별 SLO와 어긋났다")
section_tag(s, "6. 프로토타입 개발 및 테스트 결과")
stats = [("16 MiB", "VRAM 최대 예측 오차 (G2)", "S5 Pod 72쌍, 컨텍스트 32768 포함"),
         ("15.3%", "TPOT 예측 MAPE (G8)", "Pod·회차 772개, 저부하일수록 실측이 빠름"),
         ("85 ms", "extender P95 최대 (G9)", "S2 ρ 0.9 P2, 목표 100 ms")]
for i, (big, label, sub) in enumerate(stats):
    x = 0.6 + i * 4.1
    rect(s, x, 1.9, 3.8, 2.4, TINT)
    text(s, x + 0.3, 2.05, 3.3, 0.9, big, 44, GREEN, True)
    text(s, x + 0.3, 3.05, 3.3, 0.4, label, 16, INK, True)
    text(s, x + 0.3, 3.5, 3.3, 0.7, sub, 13, INK2)
g6 = {"B1": [3.01], "B2": [2.14], "B3": [2.68], "P1": [2.96], "P2": [3.92]}
ch = config_columns(s, 0.6, 4.55, 6.6, 2.6, ["세 GPU ρ 0.9 노드 이용률 최대/최소 (낮을수록 균형)"], g6, 5, '0.00',
                    label_series=CONFIGS, number_format='0')
ch.value_axis.major_unit = 1
text(s, 7.6, 4.7, 5.1, 2.4, ["노드 균형(G6)은 수동 규칙 B2가 가장 좋았다.",
                             "",
                             "P2는 요청이 많은 Pod를 빠른 GPU에 모아 Pod별 과부하를 피한다. 그래서 노드 사이 이용률 비율은 오히려 커졌다 — G6이 재는 노드 균형과 P2가 노리는 Pod별 SLO가 서로 어긋난다."], 14, INK)

# ---------------------------------------------------------------- 20. 재측정·한계
s = new_slide("고찰: 재측정과 남은 한계", "첫 실행의 결함을 근본부터 고쳐 전체를 다시 측정했고, 남은 한계는 2학기에 보정한다")
section_tag(s, "6. 프로토타입 개발 및 테스트 결과")
table(s, 0.6, 1.9, 7.2, [
    ["부분", "첫 실행의 결함", "수정"],
    ["프로파일", "실험과 다른 짧은 요청으로 측정 → 용량 약 3배 과대", "같은 요청으로 재측정, 처리 용량 추가"],
    ["하네스", "Pod 순차 생성, 배치와 무관한 요청률", "일괄 생성 후 해제, 기준 배치 요청률"],
    ["P2", "부하를 보지 않음, 뒤 Pod 미고려", "대기 Pod 전망, 과부하 비교"]], [1.1, 3.2, 2.9], 13, 0.75)
text(s, 0.6, 5.1, 7.2, 1.5, ["같은 S5 조건 P2 위반율: 0.07~0.36 → 0.05~0.07",
                             "측정 중 드라이버 패치 갱신: 재측정 차이 수 % 수준으로 비교 영향 거의 없음"], 14, INK2)
card(s, 8.2, 1.9, 4.5, 4.9, "남은 한계", [
    "여유 없는 배치: 처리 용량은 요청이 빈틈없이 들어올 때의 최대치 → 무작위 도착에서 90%를 채우면 대기열 급증, 축소 ρ 0.9에서 P2가 기준선보다 나쁨(0.663 대 0.55)",
    "재배치 부재: 놓인 Pod를 옮기지 않음 → S3 개선폭이 S5보다 작음(0.206 대 0.061)",
    "노드 균형(G6)과의 충돌",
    "TTFT가 클라이언트 타임아웃 30초에 잘림"], size=13)

# ---------------------------------------------------------------- 21. 결론과 2학기
s = new_slide("결론과 졸업프로젝트2 계획", "선언 없이 실행 인자와 실측 프로파일로 OOM을 막고, 부하 기반 배치로 SLO 위반을 크게 줄였다")
section_tag(s, "7. 졸업프로젝트2 추가 개발 계획")
table(s, 0.6, 1.9, 6.4, [
    ["연구 질문", "답"],
    ["RQ1", "축소 구성 5회 중 3회 OOM, Pod 교체·컨텍스트 변경에서도 OOM, TPOT P95 B2의 약 2배"],
    ["RQ2", "P1·P2 전 회차 OOM 0. P2 위반율 ρ 0.6 0.046, S3 0.206, S5 0.061 (기준선 0.41~0.64)"],
    ["RQ3", "VRAM 최대 오차 16 MiB, TPOT MAPE 15.3%"]], [1, 5.4], 13, 0.85)
rect(s, 7.3, 1.9, 5.4, 4.9, TINT)
text(s, 7.6, 2.05, 4.9, 0.4, "2학기: 공유 인지형 오토스케일러", 17, NAVY, True)
text(s, 7.6, 2.55, 4.9, 1.2, "KEDA 외부 스케일러(gRPC). 시분할 칸·VRAM 여유·예상 처리량으로 레플리카 수 결정, 기존 큐 길이 스케일러와 비교", 13, INK)
plan = [("1~4주", "요구사항·설계, 1학기 한계 보정"), ("5~10주", "외부 스케일러 구현, extender 연동"),
        ("11~13주", "비교 실험"), ("14~16주", "결과 분석, 최종 시연")]
for i, (wk, d) in enumerate(plan):
    y = 3.85 + i * 0.7
    rect(s, 7.6, y, 1.3, 0.5, GREEN)
    text(s, 7.6, y, 1.3, 0.5, wk, 13, WHITE, True, PP_ALIGN.CENTER, MSO_ANCHOR.MIDDLE)
    text(s, 9.1, y + 0.08, 3.5, 0.45, d, 13, INK)
text(s, 0.6, 5.6, 6.4, 1.0, "1학기 결과 반영: 무작위 도착 기준 처리 용량 측정 · 이용률 상한 여유 · 도착형 부하 재배치", 13, INK2)

# 대본을 슬라이드 노트로 넣는다 (final-script.md의 ### 순서 = 슬라이드 순서)
import re
script = (ROOT / "docs/report/final-script.md").read_text(encoding="utf-8").split("\n---\n")[0]
lines = [part.split("\n", 1)[1].strip() for part in re.split(r"(?m)^### ", script)[1:]]
for slide, line in zip(prs.slides, lines):
    notes(slide, line)

prs.save(OUT)
print("wrote", OUT, "slides:", len(prs.slides))
