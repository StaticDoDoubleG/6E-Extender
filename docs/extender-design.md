# 스케줄러 extender 설계서

- 대상: 이도원(스케줄러, 구현), 조보연(평가, 연동), 최준원(인프라, 연동), 강윤원(프로파일 표 제공)
- 관련 문서: 「팀 브리핑」 2부 약속 A·B·C, 제안서 6장·8장

## 1. 비교용 스케줄러 구성

비교 구성 5종(B1~B3, P1, P2)은 스케줄러 이름 5개로 구분하지만, 띄우는 스케줄러는 3개다. kube-scheduler 설정의 extender 목록은 그 스케줄러의 모든 프로필에 공통으로 적용되므로, extender를 쓰는 구성과 쓰지 않는 구성을 한 스케줄러에 섞을 수 없다.

| 스케줄러 | 프로필(`schedulerName`) | extender | 비고 |
|---|---|---|---|
| A | `sched-b1`, `sched-b2`, `sched-b3` | 없음 | B1·B3는 기본 설정, B2는 NodeResourcesFit 점수에 `nvidia.com/gpu` 포함 |
| B | `sched-p1` | filter, bind | 기본 점수 플러그인 유지 |
| C | `sched-p2` | filter, prioritize, bind | 기본 점수 플러그인 끔 |

구성별 차이와 담당:

| 구성 | 스케줄러 쪽 | 파드 쪽 (평가 담당) | 노드 쪽 (인프라 담당) |
|---|---|---|---|
| B1 | A의 기본 프로필 | `schedulerName`만 지정 | 시분할 replicas 4 |
| B2 | A의 B2 프로필 | 3B는 3050·3070에만(nodeAffinity), 같은 모델끼리 분산(PodTopologySpread) | replicas를 3070 4·3050 3·1050 Ti 2로 전환 |
| B3 | A의 기본 프로필과 같은 설정 | `vram-mib` requests 선언(기본 컨텍스트 4096 기준, GPU 종류 중 최댓값) | 노드에 `vram-mib` 광고(`gpu.memory` − 256 MiB) |
| P1 | B | `schedulerName`만 지정 | replicas 4 |
| P2 | C | `schedulerName`만 지정 | replicas 4 |

운영 규칙:
- 실험은 한 번에 한 구성만 돌린다. 스케줄러끼리는 서로의 배치를 모르고, extender 장부에는 P1·P2 파드만 들어간다. 회차 사이에 `exp` 네임스페이스를 비운다.
- B2의 replicas는 디바이스 플러그인 설정이라 B2 실험 전후로 노드 설정을 바꾸고 플러그인을 다시 띄워야 한다. 평가 하네스는 B2 실험을 한데 묶어 실행하고, 전환 단계를 넣는다.
- `vram-mib` 확장 자원은 상시 광고해 두어도 B3 파드만 요청하므로 다른 구성에 영향이 없다.

## 2. extender 구조

```
kube-scheduler B (sched-p1) ─┐  /p1/filter, /p1/bind
kube-scheduler C (sched-p2) ─┤  /p2/filter, /p2/prioritize, /p2/bind
                             ▼
┌──────────────── extender (Deployment 1개, team-sched) ────────────────┐
│ HTTP 핸들러: filter / prioritize / bind / healthz / metrics            │
│ 파드 해석기: 컨테이너 인자 -m, -c → (모델, 컨텍스트 길이)               │
│ 프로파일 저장소: ConfigMap의 프로파일 표(약속 B) 조회·보간              │
│ 노드 캐시: informer로 GPU 종류·VRAM 라벨 보관                          │
│ 배치 장부: 노드별 파드 목록과 예측 VRAM 합                             │
│ 직렬화 락: 한 파드의 Filter부터 Bind까지 다른 파드의 Filter 대기        │
└───────────────────────────────────────────────────────────────────────┘
```

- 언어는 Go를 권장한다. `k8s.io/kube-scheduler/extender/v1`에 요청·응답 타입이 있고 client-go informer를 쓸 수 있다. Python(FastAPI + kubernetes 클라이언트)으로도 같은 구조를 만들 수 있다.
- 실행 계정은 「클러스터 접근 안내」 1.6의 스케줄러용 ServiceAccount를 쓴다(파드 바인딩, 노드·파드 조회 권한).

## 3. 구성요소

### 3.1 파드 해석기
- 컨테이너 인자에서 `-m <모델 경로>`와 `-c <L>`을 읽는다. 모델 경로는 매핑 표로 모델 ID(`qwen2.5-0.5b` 등)로 바꾼다.
- `-c`가 없으면 4096으로 본다.
- llama-server 파드가 아니면 판단하지 않고 모든 노드를 통과시킨다.

### 3.2 프로파일 저장소
- 시작할 때 ConfigMap의 프로파일 표(약속 B)를 읽는다. 표가 바뀌면 다시 읽는다.
- `vram(m, g, L)`: 측정 지점 L ∈ {2048, 4096, 8192, 16384, 32768} 사이는 KV 캐시 계산식과 측정값으로 보간한다.
- `tps(m, g, corunners)`: 동거 구성별 파드 처리량(슬롯 4개 합계, tokens/s). Prioritize 2순위에 쓴다.
- `tpot(m, g, corunners)`: 동거 구성별 요청당 TPOT(포화 부하에서의 P95, ms). Prioritize 1순위에 쓴다. 파드 처리량은 동시 요청 4개의 합이라 1/tps는 요청당 TPOT가 아니므로, 프로파일러가 서버 timings로 직접 잰 값을 쓴다.
- 표에 없는 구성은 그 GPU에서 같은 파드 수일 때 측정된 가장 나쁜 값(처리량은 최솟값, TPOT는 최댓값)을 쓰고, 이 경우를 지표로 센다.

### 3.3 노드 캐시
- 노드 informer로 `nvidia.com/gpu.product`와 `nvidia.com/gpu.memory`(MiB)를 보관한다.
- `gpu.product`에서 `-SHARED`를 떼고 `rtx3070`, `rtx3050-6g`, `gtx1050ti`로 바꾼다.
- 스케줄러 설정을 `nodeCacheCapable: true`로 두어 스케줄러는 노드 이름만 보내고, extender는 이 캐시를 쓴다.

### 3.4 배치 장부
- 노드마다 `{파드 UID, 모델, L, 예측 VRAM}` 목록을 유지한다. Filter와 Prioritize는 장부만 보고 판단한다.
- 갱신 경로
  1. Bind 성공 시 추가
  2. 파드 informer에서 삭제·실패·완료를 감지하면 제거
  3. extender 시작 시, 노드가 지정된 GPU 파드 목록을 API에서 읽어 재구성
- VRAM은 NVML 실측이 아니라 프로파일 예측값으로 센다. 판단이 결정적이 되고, 예측 정확도는 정량 목표 G2(오차 128 MiB 이하)로 따로 검증한다.

### 3.5 직렬화 락
kube-scheduler는 파드를 하나씩 배치하지만 바인딩은 비동기로 실행되므로, 다음 파드의 Filter가 직전 파드의 Bind보다 먼저 올 수 있다. 장부가 Bind 시점에 갱신되므로 이 틈에 VRAM이 이중 배정될 수 있어 락으로 막는다.

| 사건 | 동작 |
|---|---|
| 파드 X의 Filter 도착, 진행 중인 파드 없음 | 진행 중 = X, 마감 = 지금 + 2초로 기록하고 처리 |
| 다른 파드 Y의 Filter 도착 | X의 락이 풀릴 때까지 대기 (최대 2초) |
| X의 Filter 재시도 | 대기 없이 처리 |
| X의 Filter 결과 후보 0개 | 즉시 락 해제 |
| X의 Bind 성공·실패 | 락 해제 |
| 마감 경과 | 락 해제, 횟수를 지표로 기록 |

## 4. 동사별 동작

### Filter (`/p1/filter`, `/p2/filter`, 같은 로직)
1. 락을 잡는다.
2. 노드마다 새 파드의 VRAM `v = vram(m, g, L)`을 계산한다(GPU 종류마다 다를 수 있음).
3. `Σ(장부 파드 VRAM + δ) + (v + δ) ≤ gpu.memory − 256 MiB`인 노드만 `NodeNames`로 반환한다. δ = 128 MiB는 파드당 예측 오차 한도(G2)로, GPU당 파드가 최대 4개여도 오차 누적 때문에 실제 VRAM이 용량을 넘지 않게 한다.
4. 탈락 노드는 `FailedNodes`에 필요량과 남은 양을 적어 반환한다(Pending 원인 분석용).

### Prioritize (`/p2/prioritize`)
후보 노드 g마다 다음 세 값을 계산해 사전식으로 비교한다. C는 g에 이미 있는 파드들의 모델 목록, C_i는 C에서 파드 i를 뺀 목록이다.

1. **SLO 위반 예상 파드 수**: 새 파드는 tpot(m, g, C), 기존 파드 i는 tpot(m_i, g, C_i + m)로 요청당 TPOT를 예측해 100 ms를 넘는 파드를 센다.
2. **정규화 처리량 손실**: 새 파드 1 − tps(m, g, C)/tps(m, rtx3070, ∅)와 기존 파드들의 Σ(tps(m_i, g, C_i) − tps(m_i, g, C_i + m))/tps(m_i, rtx3070, ∅)의 합
3. **배치 후 VRAM 사용률**

순위 1위 10점, 2위 5점, 3위 0점을 주고, 세 값이 모두 같으면 같은 점수를 준다.

### Bind (`/p1/bind`, `/p2/bind`, 같은 로직)
1. 스케줄러가 준 `{파드 이름, 네임스페이스, UID, 노드}`로 `pods/binding`을 생성한다.
2. 성공하면 장부에 추가하고, 실패하면 오류 문자열을 반환한다.
3. 어느 경우든 락을 푼다.

## 5. 스케줄러 설정

스케줄러 B·C의 extender 설정 골격:

```yaml
extenders:
- urlPrefix: "http://gpu-extender.team-sched.svc:8080/p2"   # 스케줄러 B는 /p1
  filterVerb: filter
  prioritizeVerb: prioritize        # 스케줄러 B에는 넣지 않음
  bindVerb: bind
  weight: 1
  nodeCacheCapable: true
  httpTimeout: 5s                   # 락 최대 대기 2초보다 길게
  ignorable: false
  managedResources:
  - name: nvidia.com/gpu
    ignoredByScheduler: false
```

- `managedResources` 때문에 GPU를 요청하는 파드에만 extender가 호출된다.
- 스케줄러 C는 프로필에서 기본 점수 플러그인을 끈다.
- 세 스케줄러 모두 리더 선출을 끈다(`leaderElection.leaderElect: false`).

## 6. 지표 (`/metrics`)

| 지표 | 쓰임 |
|---|---|
| 동사별 요청 수·처리 시간(락 대기 제외) | G9 판정(100 ms 이하) |
| 동사별 락 대기 시간 | G9와 분리해 보고. 동시 배치(S1)에서 최대 2초까지 생길 수 있음 |
| 스케줄러 측 왕복 지연 | 처리 시간 + 락 대기 + 네트워크를 합친 실제 체감 지연으로 보고 |
| Filter 탈락 수와 이유 | Pending 원인 분석 |
| Prioritize 오류 수 | 오류 시 스케줄러가 기본 점수로 진행하므로 실험 유효성 확인 |
| 마감 경과로 락을 푼 횟수 | 직렬화 동작 확인 |
| 노드별 장부 VRAM 합 | NVML 실측과 비교해 G2 근거 |
| 표에 없는 동거 구성 조회 횟수 | 프로파일 보완 대상 파악 |

## 7. 테스트

| 단계 | 내용 | 통과 기준 |
|---|---|---|
| 단위 | 인자 해석, VRAM 보간, Filter 산술, Prioritize 정렬(빈 3050 대 3B가 있는 3070 예시), 락 상태 전이 | 모든 케이스 통과 |
| k3d 통합 | 가짜 GPU 라벨과 작은 가짜 VRAM 노드에 파드 8개 동시 생성 | VRAM 초과 배정 0건 |
| k3d 복구 | 배치 중 extender 재시작 | 장부가 실제 배치와 일치 |
| 실제 클러스터 | S1에서 P1 실행 | 할당 실패 0건(G1) |

## 8. 일정 (스케줄러 담당: 이도원)

| 주차 | 내용 |
|---|---|
| 9~10 | k3d에서 골격, 파드 해석기, 가짜 프로파일 표, Filter, Bind, 락, 장부, 스케줄러 A·B 설정 |
| 11 | 실제 클러스터 연동, 실제 프로파일 표로 교체, P1 완성, S1 실험 |
| 12 | Prioritize, 스케줄러 C, P2 완성 |
| 13 | 안정화, 지표 정리, 시연용 k3d 구성 |
