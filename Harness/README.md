# Harness: 평가 지시서

- 담당: **조보연**
- 작업 위치: `Harness/`, 클러스터 네임스페이스 `team-eval`(실험 파드는 `exp`), 개발은 노트북의 k3d
- 기준 문서: 제안서 8장(평가 방법), 팀 브리핑 2부

## 0. 한 장 요약
5가지 방식(B1, B2, B3, P1, P2)을 **같은 조건에서 자동으로** 돌리고 누가 얼마나 나은지 숫자로 보여 줍니다. 버튼 하나로 정해진 실험 전체가 돌고 결과 표가 나오는 것이 목표입니다.

## 1. 받는 것과 주는 것

| 받는 것 | 주는 사람 | 개발 중에는 |
|---|---|---|
| 스케줄러 이름 5개 (약속 C) | 이도원 | 이름만 있으면 되므로 바로 사용 |
| 프로파일 표 (약속 B) | 강윤원 | `Contracts/sample_profile.json` |
| B2 노드 설정 전환 스크립트, B3 `vram-mib` 광고 | 최준원 | 가짜 호출(no-op)로 대체 |

| 주는 것 | 받는 사람 |
|---|---|
| 결과 표·그래프, 실험 로그 | 팀 전체(중간보고서, 최종 시연) |

## 2. 만들 것
1. **배포기**: 시나리오(S1~S5)대로 `exp`에 파드를 띄우고 지웁니다. 구성별 파드 템플릿(B1·P1·P2는 `schedulerName`만, B2는 배치 규칙, B3는 `vram-mib` 요청)이 필요합니다.
2. **부하 생성기**: 포아송 도착, 입력 128~512 토큰, 출력 256 토큰(`n_predict` 256, `ignore_eos`), 시드 고정. TTFT와 TPOT를 기록합니다.
3. **실행 순서 관리**: **한 번에 한 구성만** 실행하고 회차 사이에 `exp`를 비웁니다. B2 실험은 한데 묶어 실행하고 전후에 노드 설정 전환 단계를 넣습니다.
4. **하네스**: 구성 5 × 시나리오 × 시드 5개를 밤새 자동 반복하고 결과를 수집합니다.
5. **분석**: 평균, 표준편차, 95% 신뢰구간, SLO 위반율, 그래프. 부하 수준 ρ를 프로파일 표의 `tok_per_s`로 계산합니다(제안서 8.3).

## 3. 주차별

| 주차 | 할 일 | 완료 기준 |
|---|---|---|
| 9~10 | 부하 생성기, 배포기, 구성별 파드 템플릿 | k3d에서 더미 서버로 S1을 B1·P1 두 구성으로 끝까지 돌림 |
| 11 | 첫 실험 S1 (세 GPU·축소 구성 50회, 약 4시간) | 결과 표가 자동 생성됨 |
| 12~13 | S2·S3·S5 야간 자동 실험(약 43시간 분량 전체) | 실패한 회차 재시도, 중간 저장 |
| 14~15 | 분석, 테스트 계획서·결과서, 시연 영상 | 정량 목표 G1~G9 판정표 완성 |

## 4. 모르면 먼저 읽을 것 (공식 문서)
- 파드·Job 개념: [Pods](https://kubernetes.io/docs/concepts/workloads/pods/), [Jobs](https://kubernetes.io/docs/concepts/workloads/controllers/job/)
- 라벨·노드 선택·분산 규칙(B2 템플릿): [Assigning Pods to Nodes](https://kubernetes.io/docs/concepts/scheduling-eviction/assign-pod-node/), [Pod Topology Spread Constraints](https://kubernetes.io/docs/concepts/scheduling-eviction/topology-spread-constraints/)
- 확장 자원 요청(B3 템플릿): [Resource Management for Pods and Containers](https://kubernetes.io/docs/concepts/configuration/manage-resources-containers/)
- 파이썬에서 클러스터 조작: [kubernetes-client/python](https://github.com/kubernetes-client/python)
- 지수분포 간격(포아송 도착): [`random.expovariate`](https://docs.python.org/3/library/random.html#random.expovariate)
- 통계: [`scipy.stats.t`](https://docs.scipy.org/doc/scipy/reference/generated/scipy.stats.t.html)(신뢰구간), [pandas](https://pandas.pydata.org/docs/user_guide/10min.html), [matplotlib](https://matplotlib.org/stable/tutorials/pyplot.html)

## 5. 주의
- 판정은 사람이 아니라 **측정값**으로 자동으로 냅니다. 모델 출력 품질은 평가 대상이 아닙니다.
- 모든 구성이 **같은 시드 집합**을 공유합니다.
- Running이 아닌 파드로 향한 요청도 그대로 보내 **SLO 위반으로 셉니다**(제안서 8.3).
- TTFT는 부하 생성기에서 잰 값에서 노드별 WireGuard RTT 중앙값을 뺍니다.
- 실험 중 다른 팀원이 `exp`나 GPU 노드를 쓰지 않도록 시간표를 팀 채널에 공지합니다.

## 6. 완료 판정
- [ ] 명령 하나로 구성×시나리오×시드가 자동 실행되고 결과 표가 생성된다
- [ ] 중간에 끊겨도 완료된 회차를 건너뛰고 이어서 실행된다
- [ ] 결과 표에 평균, 표준편차, 95% 신뢰구간이 있다
- [ ] 실험 조건(스케줄러 버전, 이미지 다이제스트, 프로파일 표 버전)이 결과와 함께 저장된다
