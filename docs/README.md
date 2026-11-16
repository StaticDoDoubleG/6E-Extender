# docs: 문서 모음

- 이 폴더에는 팀이 함께 보는 **설계·절차·보고 문서**를 둔다. 코드와 지시서는 각 역할 폴더에, 측정 결과는 `data/`에 둘 것.
- 문서는 전부 md로 둔다. 원본이 다른 형식이면 md로 옮겨 올릴 것.

---

## 0. 개요

### 이 폴더의 문서

| 분류 | 파일 | 내용 | 관리 |
|---|---|---|---|
| 개요 | [`briefing.md`](briefing.md) | 프로젝트 5분 요약, 역할별 업무, 약속 A·B·C | 최준원 |
| 기획 | [`proposal.md`](proposal.md) | 제안서: 배경, 문제 정의, 시스템 구조, 평가 방법, 일정 | 최준원 |
| 설계 | [`extender-design.md`](extender-design.md) | 스케줄러 extender 설계서: Filter·Prioritize·Bind, 장부·락, 스케줄러 3개 구성 | 이도원 |
| 절차 | [`cluster-access.md`](cluster-access.md) | 클러스터 접근 구성(1부 인프라 체크리스트)과 팀원 접속 안내(2부) | 최준원 |
| 절차 | [`prebuild-repro.md`](prebuild-repro.md) | 3070·3050 선행 구축과 F1~F3 재현 측정 | 최준원 |
| 절차 | [`network-build.md`](network-build.md) | 격리 가상망(SDN VXLAN)과 VPN 전용 통신 구축 지시서. `cluster-access.md` 1.3과 `prebuild-repro.md` 4장의 WireGuard 절차를 대체 | 최준원 |
| 보고 | [`report/midterm-outline-sep.md`](report/midterm-outline-sep.md) | 중간보고서 구성안 (9월 제안 발표에서 주제를 바꾼 경과 포함, **현재 기준판**) | 전원 |
| 보고 | [`report/midterm-outline.md`](report/midterm-outline.md) | 중간보고서 구성안 초기판 (참고용) | 전원 |
| 보고 | [`report/midterm-script.md`](report/midterm-script.md) | 중간발표 임시 대본(25장, 약 14분 20초)과 예상 질문 짧은 답 | 전원 |
| 보고 | [`report/midterm-qna.md`](report/midterm-qna.md) | 중간발표 예상 비판과 답변, 실측 근거, 출처 | 전원 |
| 보고 (작성 예정) | `report/test-plan-result.md` | 테스트 계획서·결과서. 정량 목표 G1~G9 판정표 포함 | 조보연 |
| 보고 (작성 예정) | `report/demo-scenario.md` | 시연 영상 시나리오: 실측 그래프와 k3d 실시간 시연 순서 | 전원 |

### 문서별 쓰임

| 알고 싶은 것 | 볼 문서 |
|---|---|
| 우리가 뭘 만드는지, 누가 뭘 맡았는지 | `briefing.md` |
| 왜 이 문제인지, 무엇으로 증명하는지 | `proposal.md` |
| extender를 어떻게 구현하는지 | `extender-design.md` |
| extender를 실행·배포·복구하는 방법 | [`Extender/README.md`](../Extender/README.md), [`deploy/README.md`](../Extender/deploy/README.md), [`RECOVERY.md`](../Extender/docs/RECOVERY.md) |
| 로컬 기능 검증 결과와 아직 검증하지 않은 범위 | [`VALIDATION.md`](../Extender/docs/VALIDATION.md) |
| 클러스터에 어떻게 접속하는지 | `cluster-access.md` 2부 |
| 클러스터를 어떻게 만들었는지 | `prebuild-repro.md`, `network-build.md` |
| 교수님 질문에 어떻게 답하는지 | `report/midterm-qna.md` |

---

## 1. 폴더 구성

```
docs/
  README.md
  briefing.md          # 팀 브리핑
  proposal.md          # 제안서
  extender-design.md   # 스케줄러 extender 설계서
  cluster-access.md    # 클러스터 접근 구성 및 팀원 안내
  prebuild-repro.md    # 3070·3050 선행 구축 및 재현 측정
  network-build.md     # 격리 가상망·VPN 구축 지시서
  report/              # 중간보고서 구성안, 발표 대본, 질의응답, (예정) 테스트 계획서·결과서
  images/              # 문서에 쓰는 그림 (파일 이름에 문서 이름을 붙일 것)
```

---

## 2. 규칙
- **비밀 정보는 문서에도 쓰지 말 것.** kubeconfig, 토큰, WireGuard 키, 비밀번호, 내부망 IP 대역의 실제 값은 `<…>` 같은 자리표시자로 둔다.
- 수치는 출처를 함께 적을 것: 제안서의 사전 측정값은 `proposal.md` 3.5절, 실험 결과는 `data/results/`의 `run_id`.
- 다른 문서의 내용을 복사하지 말고 **절 번호로 가리킬 것.** (예: 「설계서 3.5」) 같은 내용이 두 곳에 있으면 한쪽만 고쳐져 어긋난다.
- 약속 A·B·C의 정의는 `Contracts/`가 기준이다. 문서와 다르면 `Contracts/`를 따를 것.
- 제안서는 목표·평가 방법, 상세 설계서는 현재 스케줄러 동작, 실행·복구 안내는 운영 절차를 설명한다. 동작을 보완하면 관련 설명과 링크를 함께 갱신한다. 중간보고 자료와 검증 기록의 과거 결과는 당시 구현의 이력으로 읽고, 현재 검증 범위는 `Extender/docs/VALIDATION.md`의 최신 절을 확인한다.
- 문서를 바꾸면 바꾼 사람이 이 표의 관리자에게 알릴 것.
- 문서 안에서 다른 문서를 「…」로 부르는 이름은 위 표의 파일과 같은 문서를 가리킨다.

---

## 3. 시점별로 채울 것

| 주차 | 채울 문서 |
|---|---|
| 9~10 | 위 표의 문서를 이 폴더로 옮김 (완료) |
| 11~13 | 설계서·제안서의 수치를 실험 결과에 맞춰 갱신 |
| 14~15 | 테스트 계획서·결과서, 시연 영상 시나리오 |
| 16 | 최종 제출본 정리 |
