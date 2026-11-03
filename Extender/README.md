# Extender: 스케줄러 지시서

- 담당: **이도원**
- 질문·접속 문제: 최준원 (인프라) / 약속(Contracts) 변경은 관련 담당자 합의
- 작업 위치: 클러스터 네임스페이스 `team-sched`, 이 폴더(`Extender/`), 개발은 노트북의 k3d(`dev/k3d/`)
- 상세 설계는 「스케줄러 extender 설계서」(프로젝트 문서)에 있음. 이 문서는 **무엇을, 어떤 순서로, 어디까지** 할지 정한 지시서다.

---

## 0. 이걸 꼭 보시오.

### 이도원이 만드는 것
쿠버네티스가 "이 파드 어느 노드에 둘까?"라고 물을 때 대답하는 프로그램, **extender** 1개와 비교용 kube-scheduler 설정 3개.

| 동사 | 하는 일 |
|---|---|
| Filter | 프로파일 표로 VRAM을 계산해 **들어가지 않는 GPU를 뺀다** |
| Prioritize | 남은 GPU 중 SLO를 가장 덜 어기고 처리량 손실이 적은 곳에 **점수**를 준다 |
| Bind | 파드를 실제로 **배치하고 장부에 기록**한다(동시에 여러 파드가 와도 VRAM을 두 번 배정하지 않게) |

그리고 비교용 kube-scheduler 3개(A: b1·b2·b3, B: p1, C: p2)를 설정해 띄운다.

### 이도원이 만들지 않는 것
- 프로파일 표(강윤원), 실험 자동화·그래프(조보연), 클러스터·VPN·모니터링 구축(최준원)
- 기본 스케줄러(k3s 내장)는 건드리지 말 것. 보조 스케줄러만 `team-sched`에 띄운다.

### 일정과 완료 기준

| 주차 | 할 일 | 끝났다고 말할 수 있는 상태 |
|---|---|---|
| 9~10 | k3d에서 골격, 파드 해석기, 가짜 프로파일 표, Filter, Bind, 락, 장부, 스케줄러 A·B 설정 | 단위 테스트 통과, k3d에서 파드 8개 동시 생성 시 VRAM 초과 배정 0건 |
| 11 | 실제 클러스터 연동, 실제 프로파일 표로 교체, P1 완성, S1 실험 | 실제 클러스터에서 S1 실행 시 CUDA OOM 0건 (G1) |
| 12 | Prioritize, 스케줄러 C, P2 완성 | 설계서 4절의 3가지 비교 순서가 단위 테스트로 검증됨 |
| 13 | 안정화, 지표 정리, 시연용 k3d 구성 | extender 처리 시간 100 ms 이하 (락 대기 제외, G9) |

> **막히면 혼자 2시간 이상 붙잡지 말 것.** 상태를 적어서 팀 채널에 공유할 것.

---

## 1. 받는 것과 주는 것

| 받는 것 | 주는 사람 | 개발 중에는 |
|---|---|---|
| 프로파일 표 (약속 B) | 강윤원 | `Contracts/sample_profile.json` |
| 서버 실행 인자 (약속 A) | 강윤원 | `Contracts/README.md` |
| 접속 권한, 보조 스케줄러용 ServiceAccount | 최준원 | k3d에서는 불필요 |

| 주는 것 | 받는 사람 |
|---|---|
| 스케줄러 이름 5개 (약속 C) | 조보연 |
| extender 이미지·매니페스트 | 최준원 (배포 요구사항 확인) |
| 지표 (`/metrics`) | 조보연 (오버헤드 보고) |

---

## 2. 주차별

| 주차 | 할 일 | 완료 기준 |
|---|---|---|
| 9~10 | k3d에 가짜 GPU 노드 구성, extender 골격, 파드 해석기(`-m`,`-c` 읽기), Filter·Bind·장부·락, 스케줄러 A·B 설정 | 단위 테스트 통과, k3d에서 파드 8개 동시 생성 시 VRAM 초과 배정 0건 |
| 11 | 실제 클러스터 연동, 실제 프로파일 표로 교체, P1 완성 | 실제 클러스터에서 S1 실행 시 CUDA OOM 0건 (G1) |
| 12 | Prioritize, 스케줄러 C, P2 완성 | 설계서 4절의 3가지 순서 비교가 단위 테스트로 검증됨 |
| 13 | 안정화, 지표 정리, 시연용 k3d 구성 | extender 처리 시간 100 ms 이하 (락 대기 제외, G9) |

---

## 3. 개발 순서 (권장)
1. **k3d 클러스터 만들기**: 가짜 `nvidia.com/gpu` 확장 자원과 GPU 라벨(`nvidia.com/gpu.product`, `nvidia.com/gpu.memory`)을 노드에 등록할 것. (`dev/k3d/`)
2. **extender 껍데기**: HTTP 서버가 `filter`/`prioritize`/`bind`를 받아 일단 모든 노드를 통과시키게 만들고, kube-scheduler와 연결되는지부터 확인할 것.
3. **파드 해석기** → **프로파일 저장소(보간 포함)** → **노드 캐시** → **장부** → **Filter** → **Bind** → **직렬화 락** 순으로 하나씩 단위 테스트와 함께 추가할 것.
4. **Prioritize**는 11주차에 Filter가 안정된 뒤에 시작할 것.

---

## 4. 모르겠으면 읽어라! (공식 문서)
- 스케줄러 extender 개요: [KEP-1819 Scheduler Extender](https://www.kubernetes.dev/resources/keps/1819/)
- extender 요청·응답 타입: [k8s.io/kube-scheduler/extender/v1](https://pkg.go.dev/k8s.io/kube-scheduler/extender/v1) (Go 사용 시)
- 스케줄러 설정(`extenders`, `nodeCacheCapable`, `managedResources`): [kube-scheduler Configuration (v1)](https://kubernetes.io/docs/reference/config-api/kube-scheduler-config.v1/)
- 스케줄러 여러 개 운영(`schedulerName`): [Configure Multiple Schedulers](https://kubernetes.io/docs/tasks/extend-kubernetes/configure-multiple-schedulers/)
- 스케줄러 단계: [Scheduling Framework](https://kubernetes.io/docs/concepts/scheduling-eviction/scheduling-framework/)
- 가짜 GPU 자원 등록: [Advertise Extended Resources for a Node](https://kubernetes.io/docs/tasks/administer-cluster/extended-resource-node/)
- 로컬 클러스터: [k3d](https://k3d.io/stable/usage/configfile) (설정 파일로 노드·라벨 정의)
- 같은 방식의 선행 사례: [gpushare-scheduler-extender](https://github.com/AliyunContainerService/gpushare-scheduler-extender)
- 언어: Go 권장([A Tour of Go](https://go.dev/tour/)), Python도 가능

---

## 5. 하지 말 것 / 주의
- 기본 스케줄러(k3s 내장)는 건드리지 말 것. 보조 스케줄러만 `team-sched`에 띄운다.
- extender 설정은 한 스케줄러의 모든 프로필에 공통 적용됨. 그래서 스케줄러를 3개 따로 띄운다.
- 세 스케줄러 모두 `leaderElection.leaderElect: false`.
- VRAM은 NVML 실측이 아니라 **프로파일 예측값**으로 장부를 센다(판단을 결정적으로 하기 위해).
- 프로파일 표에 없는 동거 구성을 조회하면 "같은 GPU·같은 파드 수에서 가장 나쁜 값"을 쓰고 횟수를 지표로 남길 것. 강윤원에게 알려 표를 채우게 할 것.

---

## 6. 완료 판정
- [ ] Filter: 파드를 한꺼번에 띄워도 VRAM 때문에 죽는 파드 0건
- [ ] 장부: extender 재시작 후 실제 배치와 일치
- [ ] Prioritize: 사전식 비교 순서(SLO 위반 수 → 처리량 손실 → VRAM 사용률)가 테스트로 보장됨
- [ ] 스케줄러 이름 5개로 실험 파드 배치 가능
