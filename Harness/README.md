# Harness: 평가 지시서

[진행 상황 및 추후 구현 범위](PROGRESS.md) · [테스트 진행 및 명령 모음](TESTING.md) · [검증 기록](VALIDATION.md)

- 담당: **조보연**
- 질문·접속 문제: 최준원 (인프라) / 약속(Contracts) 변경은 관련 담당자 합의
- 작업 위치: 클러스터 네임스페이스 `team-eval`(실험 파드는 `exp`), 이 폴더(`Harness/`), 개발은 노트북의 k3d(`dev/k3d/`). 실제 GPU 클러스터 실험은 인프라(최준원)가 관리자 PC에서 관리자 kubeconfig를 실행 설정의 `kubeconfig`로 지정해 돌린다(B2·B3 전환에 노드 권한이 필요하고 팀원 계정에는 없음)
- 기준 문서: 제안서 8장(평가 방법), 팀 브리핑 2부

---

## 0. 사전 정의 요소

### 만드는 것
5가지 방식(B1, B2, B3, P1, P2)을 **같은 조건에서 자동으로** 돌리고, 누가 얼마나 나은지 숫자로 보여 주는 도구. **버튼 하나로 정해진 실험 전체가 돌고 결과 표가 나오는 것**이 목표다.
- 모델이 답을 잘하는지는 평가하지 않음. 시스템 지표만 볼 것.

### 할 일
1. **배포기**: 시나리오(S1~S5)대로 `exp`에 파드를 띄우고 지운다. 구성별 파드 템플릿(B1·P1·P2는 `schedulerName`만, B2는 배치 규칙, B3는 `fdda.io/vram-mib` 요청)이 필요하다.
2. **부하 생성기**: 포아송 도착, 입력 128~512 토큰, 출력 256 토큰(`n_predict` 256, `ignore_eos`), 시드 고정. TTFT와 TPOT를 기록한다.
3. **실행 순서 관리**: **한 번에 한 구성만** 실행하고 회차 사이에 `exp`를 비운다. P1·P2 회차 뒤에는 활성 장부 점유가 없는지도 확인한다. 종료 미확인 항목이 남으면 다음 회차를 중단하고 [운영자 확인·해제 절차](../Extender/docs/RECOVERY.md#수동-확인과-해제)를 따른다. 장부 DB를 회차마다 초기화하지 않는다. B2 실험은 한데 묶어 실행하고 노드 설정 전환 단계를 앞뒤에 넣는다.
4. **하네스**: 구성 5 × 시나리오 × 시드 5개를 밤새 자동 반복하고 결과를 수집한다.
5. **분석**: 평균, 표준편차, 95% 신뢰구간, SLO 위반율, 그래프. 부하 수준 ρ는 프로파일 표의 `tok_per_s`로 계산(제안서 8.3).

### 일정과 완료 기준

| 주차 | 할 일 | 끝났다고 말할 수 있는 상태 |
|---|---|---|
| 9~10 | 부하 생성기, 배포기, 구성별 파드 템플릿 | k3d에서 더미 서버로 S1을 B1·P1 두 구성으로 끝까지 돌림 |
| 11 | 첫 실험 S1 (세 GPU·축소 구성 50회, 약 4시간) | 결과 표가 자동 생성됨 |
| 12~13 | S2·S3·S5 야간 자동 실험 (전체 약 43시간 분량) | 실패한 회차 재시도, 중간 저장이 동작함 |
| 14~15 | 분석, 테스트 계획서·결과서, 시연 영상 | G1~G9 판정표 완성 |

## 1. 받는 것과 주는 것

| 받는 것 | 주는 사람 | 개발 중에는 |
|---|---|---|
| 스케줄러 이름 5개 (약속 C) | 이도원 | 이름만 있으면 되므로 바로 사용 |
| 프로파일 표 (약속 B) | 강윤원 | `Contracts/sample_profile.json` |
| B2 노드 설정 전환 스크립트, B3 `fdda.io/vram-mib` 광고 | 최준원 | 가짜 호출(아무 일도 안 하는 함수)로 대체. 실제 호출: `Deploy/scripts/switch-timeslicing-mode.sh b2` / `b1`(B2 전후), `Deploy/scripts/patch-b3-vram.sh apply` / `remove`(B3 전후, 기본 키 `fdda.io/vram-mib`). `exp`가 빈 상태에서 부르고, 종료 코드가 0이 아니면 그 구성을 진행하지 않는다 |

| 주는 것 | 받는 사람 |
|---|---|
| 결과 표·그래프, 실험 로그 | 팀 전체 (중간보고서, 최종 시연) |

---

## 2. 참고 자료
- 파드·Job 개념: [Pods](https://kubernetes.io/docs/concepts/workloads/pods/), [Jobs](https://kubernetes.io/docs/concepts/workloads/controllers/job/)
- 라벨·노드 선택·분산 규칙(B2 템플릿): [Assigning Pods to Nodes](https://kubernetes.io/docs/concepts/scheduling-eviction/assign-pod-node/), [Pod Topology Spread Constraints](https://kubernetes.io/docs/concepts/scheduling-eviction/topology-spread-constraints/)
- 확장 자원 요청(B3 템플릿): [Resource Management for Pods and Containers](https://kubernetes.io/docs/concepts/configuration/manage-resources-containers/)
- 파이썬에서 클러스터 조작: [kubernetes-client/python](https://github.com/kubernetes-client/python)
- 지수분포 간격(포아송 도착): [`random.expovariate`](https://docs.python.org/3/library/random.html#random.expovariate)
- 통계: [`scipy.stats.t`](https://docs.scipy.org/doc/scipy/reference/generated/scipy.stats.t.html)(신뢰구간), [pandas](https://pandas.pydata.org/docs/user_guide/10min.html), [matplotlib](https://matplotlib.org/stable/tutorials/pyplot.html)

---

## 3. 주의
- 판정은 사람이 아니라 **측정값**으로 자동으로 낼 것.
- 모든 구성이 **같은 시드 집합**을 공유한다.
- Running이 아닌 파드로 향한 요청도 그대로 보내 **SLO 위반으로 센다**(제안서 8.3).
- TTFT는 부하 생성기에서 잰 값에서 노드별 WireGuard RTT 중앙값을 뺀다.
- 실험 중 다른 팀원이 `exp`나 GPU 노드를 쓰지 않도록 시간표를 팀 채널에 공지할 것.

---

## 4. 완료 판정
- [ ] 명령 하나로 구성×시나리오×시드가 자동 실행되고 결과 표가 생성된다
- [ ] 중간에 끊겨도 완료된 회차를 건너뛰고 이어서 실행된다
- [ ] 결과 표에 평균, 표준편차, 95% 신뢰구간이 있다
- [ ] 실험 조건(스케줄러 버전, 이미지 다이제스트, 프로파일 표 버전)이 결과와 함께 저장된다

---

