# 프로젝트 제안서
## 소비자용 GPU 시분할 환경을 위한 VRAM·성능 인지형 SLM 추론 파드 스케줄러

## 1. 프로젝트 개요

| 항목 | 내용 |
|---|---|
| 프로젝트명(국문) | 소비자용 GPU 시분할 환경을 위한 VRAM·성능 인지형 SLM 추론 파드 스케줄러 |
| 프로젝트명(영문) | VRAM- and Performance-Aware Pod Scheduling for SLM Inference on Time-Sliced Consumer GPUs |
| 한 줄 요약 | MIG·vGPU를 쓸 수 없는 소비자용 GPU에서는 NVIDIA 디바이스 플러그인의 시분할(time-slicing)이나 MPS로 GPU를 나눠 쓰며, 본 프로젝트는 시분할을 사용한다. 이때 기본 kube-scheduler는 GPU에 대해 논리 장치 개수만 보고 파드를 배치하므로, VRAM 초과로 인한 할당 실패와 이기종 GPU 간 성능 차이, 동거 파드 간 간섭을 고려하지 못한다. 본 프로젝트는 모델별 VRAM 점유량과 GPU별·동거 구성별 처리량을 측정하는 프로파일러와, 이를 반영해 파드 배치를 결정하는 스케줄러 확장기(scheduler extender)를 구현하고 기본 스케줄러, 수동 튜닝, 사용자 VRAM 선언 방식과 정량 비교한다. |
| 1학기 구현체 | SLM 파드 스케줄러(extender) + 프로파일러 + 평가 하네스 |
| 2학기 구현체 | 위 스케줄러 위에서 동작하는 공유 인지형 오토스케일러(KEDA 외부 스케일러) |
| 하드웨어 비용 | 0원 (GTX 1050 Ti, RTX 3050 6GB, RTX 3070 각 1장, 팀원 보유 장비 사용, 신규 구매 없음) |

## 2. 배경 및 필요성

소규모 조직의 온프레미스 환경은 GPU가 몇 장으로 고정되어 있고, 소형 언어모델(SLM) 여러 종을 동시에 서빙해야 하는 경우가 많다. SLM 한 개는 VRAM 수 GB만 쓰므로 GPU 한 장을 통째로 점유하면 대부분이 놀게 된다.

MIG는 A100·H100 같은 데이터센터급과 일부 상위 워크스테이션 GPU에서만 지원되고 GeForce 계열에는 없다. 따라서 소비자용 GPU의 공유 수단은 NVIDIA 디바이스 플러그인이 제공하는 시분할과 MPS이며, 본 프로젝트는 시분할을 사용한다.

쿠버네티스의 기본 동작은 GPU 1장에 파드 1개이다. 파드가 `nvidia.com/gpu: 1`을 요청하면 물리 GPU 1장이 통째로 할당된다. 시분할은 하나의 물리 GPU를 `replicas` 개수만큼의 논리 장치로 광고하고, 해당 파드들의 CUDA 컨텍스트를 번갈아 실행한다. 파드는 여전히 논리 장치 1개를 요청하지만, 논리 장치 1개가 물리 GPU 한 장의 일부를 뜻하게 되어 한 GPU에 여러 파드가 동거한다. 시분할은 메모리·장애 격리를 제공하지 않으므로, 같은 GPU의 파드들이 쓰는 VRAM 합계가 용량을 넘으면 나중에 메모리를 할당하려는 파드가 CUDA 메모리 할당 실패로 시작하지 못한다.

GPU를 나눠 쓰는 배치는 대규모 운영 환경에서도 해결되지 않은 문제로 보고된다. Alibaba의 이기종 GPU 클러스터 분석은 낮은 GPU 이용률과 이기종 머신 간 부하 불균형을 주요 문제로 꼽았고[24], 같은 클러스터의 GPU 공유 작업을 다룬 연구는 부분 GPU 요청을 단순 패킹하면 쓰지 못하는 GPU가 대량으로 남는다는 것을 보이고 쿠버네티스 스케줄러 플러그인으로 이를 줄였다[25]. 쿠버네티스 스케줄러가 GPU 사용량을 고려하지 않아 단편화와 간섭, QoS 위반이 생긴다는 지적도 있다[26]. 성능 측면에서는 같은 LLM 서비스라도 요청 크기·요청률·SLO에 따라 비용 효율이 가장 좋은 GPU 종류가 달라지고[28], 한 GPU를 함께 쓰는 추론 모델 사이의 간섭이 SLO 달성과 이용률을 동시에 끌어올리지 못하게 하는 주요 원인으로 보고된다[30, 31].

기본 스케줄러(kube-scheduler)는 필터와 점수 단계의 플러그인으로 노드를 고른다. NodeResourcesFit 필터는 CPU·메모리·확장 자원(GPU 논리 장치 포함)의 요청량이 노드의 잔여량 이하인지 확인하고, 점수 단계는 기본적으로 CPU·메모리 사용량과 PodTopologySpread·어피니티 등을 반영한다. 그러나 GPU에 대해 스케줄러가 아는 것은 논리 장치의 개수뿐이다. GPU 메모리(VRAM)의 용량과 사용량, 파드가 쓰는 VRAM, GPU 종류별 처리량, 동거 파드가 서로의 속도에 미치는 영향은 쿠버네티스의 자원 모델에 없다.

## 3. 문제 정의

### 3.1 기본 스케줄러(시분할 + kube-scheduler)가 GPU에 대해 모르는 것(암묵적 가정)

| # | 가정 | 환경에서 깨지는 방식 |
|---|---|---|
| A1 | GPU 논리 장치 1개는 어느 GPU에서나 같은 자원이다 | GPU마다 VRAM 용량과 처리량이 다르다(RTX 3070 8GB·448GB/s, RTX 3050 6GB·168GB/s, GTX 1050 Ti 4GB·112GB/s). 스케줄러가 보는 것은 개수뿐이므로 같은 논리 장치 1개가 전혀 다른 용량을 뜻한다 |
| A2 | 논리 장치 개수만 맞으면 VRAM은 충분하다 | 시분할은 메모리를 제한하지 않으므로 같은 GPU의 파드들이 VRAM 합계를 넘기면 할당 실패가 발생한다. 스케줄러는 VRAM 여유를 모른다 |
| A3 | 같은 GPU의 파드 간 영향은 무시할 수 있다 | 시분할로 GPU 시간을 나누므로 동시에 요청을 처리하는 파드가 늘수록 파드당 처리량이 줄고 지연이 커지며, 그 크기는 동거 파드의 모델 크기에 따라 다르다 |

CPU·메모리 요청, 토폴로지 분산, 어피니티는 기본 스케줄러가 이미 지원하며 베이스라인 B2에서 최대한 활용한다. 본 프로젝트는 GPU에 대해 스케줄러에 없는 정보(모델별 VRAM 점유량, GPU 종류별·동거 구성별 처리량)를 추가한다.

### 3.2 실패 양상

| 코드 | 실패 양상 | 원인 | 관측 방법 |
|---|---|---|---|
| F1 | VRAM 초과에 따른 CUDA 메모리 할당 실패, 파드 시작 실패·재시작 | A2 | 서빙 프로세스의 CUDA OOM 로그, 컨테이너 비정상 종료·CrashLoopBackOff·재시작 횟수 |
| F2 | GPU 성능과 무관하게 파드가 배치되어 약한 GPU의 파드가 느려지고 강한 GPU에는 여유가 남음 | A1 | 노드 이용률(처리량/용량), 파드 분포, SLO 위반 파드의 GPU 분포 |
| F3 | 동거 파드 증가로 TTFT·TPOT 증가. 증가폭은 동거 구성에 따라 다름 | A3 | 동거 구성별 P95 TTFT·TPOT |

### 3.3 연구 질문

- RQ1: 기본 스케줄러 + 시분할은 어떤 조건(모델 혼합, 파드 수, GPU 구성)에서 F1~F3를 일으키며 그 크기는 어느 정도인가?
- RQ2: VRAM·성능·간섭을 반영한 스케줄러는 동일 환경의 기본 스케줄러(B1), 수동 튜닝(B2), 사용자 VRAM 선언 방식(B3) 대비 배치 실패와 SLO 위반을 얼마나 줄이는가?
- RQ3: 포화 부하에서 측정한 프로파일로 예측한 파드별 TPOT는 실제 부하 수준 ρ에서 측정한 TPOT와 얼마나 맞으며(MAPE), 예측 오차가 큰 부하 수준에서 P2의 개선폭은 어떻게 변하는가?

### 3.4 용어와 기호

| 기호·용어 | 뜻 |
|---|---|
| TTFT / TPOT | 첫 토큰까지의 시간 / 출력 토큰당 생성 시간 |
| m, g, L | 모델, GPU 종류, 컨텍스트 길이(llama.cpp `-c`) |
| g* | 기준 GPU 종류(RTX 3070) |
| K | GPU당 최대 파드 수 = 시분할 replicas = 4 (B2는 GPU별 차등) |
| c, C | 어떤 파드와 같은 GPU에서 함께 실행되는 다른 파드들의 모델 목록(중복 허용, 크기 ≤ K−1) / 후보 GPU에 이미 있는 파드들의 모델 목록 |
| v(m,g,L) | 파드 하나의 VRAM 점유량(MiB) |
| t(m,g,c) | 동거 구성 c에서 모델 m 파드 하나의 출력 처리량(슬롯 4개 합계, tokens/s). 단독은 t(m,g,∅) |
| p(m,g,c) | 동거 구성 c에서 모델 m 파드의 요청당 TPOT(ms, 포화 부하에서의 P95) |
| δ | 파드당 VRAM 예측 오차 한도 = 128 MiB (G2) |
| ρ | 부하 수준(8.3절) |
| SLO | TTFT ≤ 3초, TPOT ≤ 100 ms (8.4절) |
| B1~B3, P1·P2 | 비교 구성(8.1절) |
| S1~S5 | 시나리오(8.2절) |

### 3.5 축소 구성 사전 측정

9주차에 구축한 축소 구성(RTX 3070, RTX 3050 6GB, 시분할 replicas 4, 기본 kube-scheduler)에서 Qwen2.5-3B(Q4_K_M) llama.cpp 서버 파드로 F1~F3를 재현했다. 서버 인자는 `-c 4096 -np 4 -ngl all --fit off -fa on`이고, 부하는 파드마다 동시 요청 4개(출력 128 토큰)를 60초간 유지했다.

| 항목 | 결과 | 대응 |
|---|---|---|
| VRAM 점유량 | v(3B, 3070, 4096) = 2244 MiB, v(3B, 3050, 4096) = 2158 MiB, v(3B, 3050, 32768) = 3174 MiB | v가 GPU 종류와 L에 따라 다름 |
| 같은 GPU에 3B 3개 | 3050의 논리 장치 3/4를 쓴 상태에서 3번째 파드가 CUDA 메모리 할당 실패로 시작하지 못함 | F1 |
| 기본 스케줄러 배치: 3B × 5 | 3070에 3개, 3050에 2개를 놓으면 모두 들어가지만, 기본 스케줄러가 CPU 요청량이 적은 3050에 3개를 배치해 생성 순서를 바꾼 5회 모두 1개가 CUDA 메모리 할당 실패 | F1, A2 |
| 기본 스케줄러 배치: 3B(L = 32768) × 2 + 3B(L = 4096) × 2 | 5회 중 1회, L = 32768 파드 2개가 모두 3050에 놓여 KV 캐시 할당 실패. 네 파드의 요청 스펙이 같아 스케줄러는 컨텍스트 차이를 구분하지 못함 | F1, S5 |
| llama.cpp 기본값(`--fit`·`-ngl` 기본)으로 3번째 3B | 할당 실패 대신 37개 레이어 중 7개만 GPU에 올라가 Running 상태로 31.7 tok/s, TPOT P95 126.2 ms(SLO 위반) | F1이 성능 저하로 나타남 |
| 단독 성능(3B) | 3070 437.0 tok/s·TPOT P95 9.1 ms, 3050 187.1 tok/s·21.2 ms(처리량 2.34배) | F2 |
| 동거(3B 파드의 TPOT P95) | 3B 1개와 동거: 3070 19.2 ms, 3050 43.7 ms / 0.5B 1·2·3개와 동거: 3070 12.3·16.2·19.8 ms, 3050 27.3·36.4·43.6 ms | F3 |

이 결과는 설계에 두 가지로 반영한다.
- 동거에 따른 성능 저하는 동거 파드 수가 아니라 구성에 따라 달라진다(0.5B 3개 ≈ 3B 1개). 따라서 프로파일은 동거 구성 c 단위의 t(m,g,c)·p(m,g,c)로 측정하며, 논리 장치 수로 정하는 규칙(B2)은 이 차이를 표현하지 못한다.
- 축소 구성에서 VRAM에 들어가는 동거 구성의 3B TPOT P95는 최대 43.6 ms로 SLO 이내였다. 축소 구성의 SLO 위반은 F1(시작 실패, CPU 오프로드)에서 생기며, 동거에 의한 TPOT 위반과 Prioritize 1순위 기준의 효과는 1050 Ti를 포함한 세 GPU 구성에서 비교한다.

## 4. 관련 기술·연구와 본 프로젝트의 위치

### 4.1 관련 기술

| 기술 | 내용 | 본 프로젝트와의 관계 |
|---|---|---|
| NVIDIA 디바이스 플러그인 시분할 | 하나의 GPU를 여러 논리 장치로 광고하고 파드를 번갈아 실행한다. 메모리 격리는 없다 | 본 프로젝트의 공유 방식. 시분할 자체는 바꾸지 않고 배치 결정만 개선한다 |
| HAMi (CNCF 인큐베이팅) | 디바이스 플러그인과 스케줄러 extender, 소프트웨어 vGPU 라이브러리로 파드별 GPU 메모리·코어 상한을 강제한다. 사용자가 `gpumem`·`gpucores`를 파드 스펙에 직접 선언한다 | 본 프로젝트는 컨테이너에 라이브러리를 주입하지 않고, 모델별 VRAM·처리량을 프로파일러가 측정해 스케줄러가 판단한다 |
| gpushare-scheduler-extender (Alibaba Cloud) | GPU 메모리를 확장 자원으로 광고하고, scheduler extender의 filter·bind로 GPU 메모리 요청량에 맞게 파드를 배치한다 | 본 프로젝트와 같은 extender 방식이다. 차이는 메모리 요청량을 사용자가 선언하지 않고 프로파일로 산출하는 점, 그리고 GPU 성능과 동거 간섭을 점수에 반영하는 점이다 |
| NVIDIA KAI-Scheduler | GPU 일부(비율·메모리)를 요청하는 GPU 공유를 지원하는 쿠버네티스 스케줄러 | 공유량을 사용자가 선언하는 방식. 본 프로젝트는 기본 스케줄러를 유지하고 extender로 확장한다 |
| Kubernetes 스케줄러 extender (KEP-1819) | kube-scheduler가 filter·prioritize·bind(·preempt) 단계에서 외부 HTTP 서비스를 호출한다 | 구현 수단. 기본 스케줄러를 교체하지 않고 확장한다 |
| 확장 자원으로 VRAM 선언 | 노드 상태 패치로 `vram-mib` 같은 확장 자원을 광고하고, 파드가 `requests`로 VRAM을 선언하면 기본 스케줄러가 VRAM 적합성을 판단한다. 쿠버네티스 기본 기능만으로 가능하다 | 선언 방식의 비교 구성 B3로 포함한다. 선언값은 실행 인자와 분리되어 있어 컨텍스트 길이·모델이 바뀌면 따로 갱신해야 한다 |
| Kubernetes DRA | 장치 속성 기반 요청을 지원하고, consumable capacity로 GPU 메모리 양을 요청할 수 있다(v1.34 alpha, v1.36 beta) | 수량을 선언하는 방식. 본 프로젝트는 프로파일 기반 산출과 성능·간섭 인지 점수를 더한다 |

### 4.2 관련 연구

| 연구 | 핵심 | 본 프로젝트와의 관계 |
|---|---|---|
| Gavel (OSDI 2020) | 작업×가속기 처리량 행렬로 이기종 인지 정책을 정식화하고 space sharing 같은 최적화도 고려한다 | 학습 작업 중심의 클러스터 정책. 본 프로젝트는 소비자 GPU의 시분할 환경에서 서빙 파드의 배치를 쿠버네티스 스케줄링 단계에 구현한다 |
| Gandiva (OSDI 2018) | 시분할, 작업 패킹, 이주로 학습 클러스터의 GPU 활용률을 높인다 | 패킹 판단이 휴리스틱이고 학습 작업 대상. 본 프로젝트는 프로파일 기반으로 배치를 판단한다 |
| Lucid (ASPLOS 2023) | 비침입적 프로파일링으로 함께 둘 작업을 판단한다 | 학습 작업·데이터센터 GPU 대상. 본 프로젝트는 GPU 종류별·동거 구성별 프로파일을 사용한다 |
| Orion (EuroSys 2024) | 커널 호출을 가로채 간섭을 줄이는 세밀한 GPU 공유 | 런타임 수준 개입. 본 프로젝트는 개입 없이 배치 단계에서만 개선한다 |
| AlpaServe (OSDI 2023) | 모델 병렬화를 이용한 통계적 다중화로 여러 모델을 GPU 클러스터에서 함께 서빙한다 | 서빙 시스템 내부의 배치·병렬화 설계. 본 프로젝트는 서빙 엔진을 바꾸지 않고 쿠버네티스 배치를 개선한다 |
| MuxServe (ICML 2024) | 여러 LLM을 GPU에서 공간·시간적으로 다중화해 서빙한다 | 데이터센터 GPU와 엔진 수준 다중화. 본 프로젝트는 소비자 GPU의 시분할 위에서 비침입적으로 동작한다 |
| MLaaS in the Wild (NSDI 2022) | Alibaba 이기종 GPU 클러스터의 작업 분석. 낮은 GPU 이용률, 이기종 머신 간 부하 불균형을 주요 문제로 제시 | 문제의 실재성 근거. 본 프로젝트는 같은 문제를 소비자 GPU 소규모 클러스터의 서빙 파드 배치에서 다룬다 |
| FGD (ATC 2023) | GPU 공유 작업의 부분 GPU 요청을 단편화 지표로 배치하는 쿠버네티스 스케줄러 플러그인. 패킹 방식 대비 미할당 GPU를 최대 49% 줄임 | 쿠버네티스 스케줄러 단계에서 GPU 공유 배치를 개선한다는 같은 접근. FGD는 요청량을 선언받아 단편화를 줄이고, 본 프로젝트는 실측 VRAM과 성능·간섭으로 판단한다 |
| Kube-Knots (CLUSTER 2019) | GPU 사용량을 보지 않는 쿠버네티스 배치가 단편화·간섭·QoS 위반을 만든다고 보고, 사용량 예측 기반 오케스트레이션 제안 | 기본 스케줄러가 GPU 상태를 모르는 것이 문제라는 근거. 본 프로젝트는 사용량 대신 VRAM 적합성과 SLO 기준 성능을 판단한다 |
| KubeShare (HPDC 2020) | 쿠버네티스에서 GPU를 정수 단위가 아닌 비율로 나누고, 파드가 GPU 비율과 메모리 상한을 선언하게 함 | 선언 방식의 대표 사례(B3와 같은 계열) |
| Mélange (arXiv 2024) | LLM 서빙에서 요청 크기·요청률·SLO에 따라 비용 효율이 좋은 GPU 종류가 다르며, 이기종 GPU 혼합이 단일 종류보다 최대 77% 저렴함을 보임 | GPU 종류별 성능 차이를 배치에 반영해야 한다는 근거(F2). 본 프로젝트는 GPU 구매 조합이 아니라 고정된 GPU 위의 파드 배치를 다룬다 |
| Helix (ASPLOS 2025) | 이기종 GPU·네트워크에서 LLM 배치와 요청 분배를 최대 유량 문제로 정식화 | 이기종 GPU 서빙 배치 연구. 모델 분할 서빙 대상이며, 본 프로젝트는 모델 하나가 GPU 하나에 들어가는 SLM 파드를 다룬다 |
| gpulet (ATC 2022) | 추론 모델을 공간·시간 분할로 함께 배치하며, 간섭 예측 모델로 SLO를 지키는 스케줄링 | 동거 간섭을 예측해 배치해야 한다는 근거(F3). 하드웨어 공간 분할을 쓰며, 본 프로젝트는 시분할 위에서 실측 프로파일로 간섭을 반영한다 |
| USHER (OSDI 2024) | 모델 간 간섭이 GPU 연산·메모리 이용률을 함께 높이지 못하게 하는 주원인임을 보이고, 간섭 인지 배치로 goodput 최대 2.6배 개선 | 간섭 인지 배치의 효과 근거. 데이터센터 GPU·엔진 수준 병합을 포함하며, 본 프로젝트는 엔진을 수정하지 않는다 |

이들 연구는 GPU 공유 배치, 이기종 GPU, 동거 간섭이 실제 운영에서 성능과 비용을 좌우한다는 것을 보이지만, 대부분 학습 작업, 런타임·엔진 수준 개입, 데이터센터 GPU를 대상으로 한다. 쿠버네티스 수준의 GPU 공유 배치 도구와 연구(HAMi, gpushare-scheduler-extender, KAI-Scheduler, DRA, KubeShare, FGD)는 사용자가 선언한 메모리·비율로 판단한다. 본 프로젝트는 서빙 엔진과 프레임워크를 수정하지 않고, 사용자 선언 없이 실측 프로파일로 VRAM 적합성과 GPU 성능·동거 간섭을 판단한다는 점에서 구분된다.

## 5. 프로젝트 목표

### 5.1 정성적 목표
- 시분할 GPU 위에서 여러 SLM을 서빙하는 k3s 클러스터를 구축한다.
- 모델×GPU 종류별 VRAM 점유량, 단독 처리량, 동거 구성별 처리량을 측정하는 프로파일러를 구현한다.
- 프로파일을 사용해 VRAM이 부족한 노드를 거르고, SLO 위반과 처리량 손실이 가장 작은 노드를 우선하는 스케줄러 extender를 구현한다.
- 기본 스케줄러(B1), 수동 튜닝 설정(B2), 사용자 VRAM 선언 방식(B3) 대비 효과를 재현 가능한 실험으로 검증한다.

### 5.2 정량적 목표

| # | 목표 | 대응 |
|---|---|---|
| G1 | S1·S3·S5에서 P1·P2의 배치 성공률 100%(모든 파드 Running), CUDA OOM 0건 | RQ2, F1 |
| G2 | VRAM 추정 오차(프로파일 산출값 − NVML 실측)의 절댓값 128 MiB 이하 (L = 32768 포함) | 프로파일러 |
| G3 | S5에서 B3는 CUDA OOM·시작 실패 1건 이상, P1·P2는 0건 | RQ2, F1 |
| G4 | S2의 ρ = 0.6·0.9에서 P2의 SLO 위반율·P95 TTFT가 B1·B3·P1보다 낮고 95% 신뢰구간이 겹치지 않음. B2와는 동등 이상(P2 − B2 위반율 차이의 95% 신뢰구간 상한 ≤ +2%p) | RQ2, F2·F3 |
| G5 | 파드 구성이 바뀌는 S3·S5에서 P2의 SLO 위반율이 B2보다 낮고 95% 신뢰구간이 겹치지 않음 | RQ2 |
| G6 | S2의 ρ = 0.9에서 노드 이용률(노드 처리량/노드 용량)의 최대/최소 비율이 P2에서 B1보다 1에 가까움 | F2 |
| G7 | B1의 F1~F3 발생 조건과 크기를 GPU 구성(세 GPU 전체, 1050 Ti 제외)별 표로 제시 | RQ1 |
| G8 | 프로파일의 요청당 TPOT p와 실측 TPOT 사이의 MAPE와 ρ별 P2 개선폭((B1 위반율 − P2 위반율)/B1 위반율)을 보고 | RQ3 |
| G9 | extender의 요청 처리 시간(직렬화 락 대기 제외) 100 ms 이하. 락 대기 시간과 스케줄러 측 왕복 지연은 따로 보고 | 오버헤드 |

ρ = 0.3은 모든 구성이 SLO를 지킬 수 있는 저부하 기준점으로 보고한다.

## 6. 제안 시스템 구조

```
[평가 하네스: 파드 배포기 + 부하 생성기]
          |  파드 생성 (llama-server 인자: 모델 -m, 컨텍스트 -c / nvidia.com/gpu 1)
          v
   [kube-scheduler] --filter/prioritize/bind--> [스케줄러 extender (직접 구현)]
          |                                       ^ 프로파일 테이블, 자체 배치 기록
          v                                       |
 [GPU 노드 VM ×3, 노드 = GPU 1장 패스스루, 시분할 replicas 4, GPU Feature Discovery]
   RTX 3070 · RTX 3050 6GB · GTX 1050 Ti  <--- [프로파일러] (VRAM·처리량·동거 구성별 처리량 측정)
          |
          v
 [llama.cpp 서버 파드 (SLM, GGUF 양자화)] --> [Prometheus + Grafana]
```

### 하드웨어와 워크로드

| GPU | VRAM | 메모리 대역폭 | 아키텍처 | 수량 |
|---|---|---|---|---|
| RTX 3070 | 8GB GDDR6 | 448 GB/s | Ampere (cc 8.6) | 1 |
| RTX 3050 6GB | 6GB GDDR6 | 168 GB/s | Ampere (cc 8.6) | 1 |
| GTX 1050 Ti | 4GB GDDR5 | 112 GB/s | Pascal (cc 6.1) | 1 |

| 모델(GGUF Q4) | 가중치 크기(대략) | 용도 |
|---|---|---|
| Qwen2.5-0.5B | 약 0.4GB | 소형 파드 |
| Qwen2.5-1.5B | 약 1.1GB | 중형 파드 |
| Qwen2.5-3B | 약 2.0GB | 대형 파드 |

서빙은 빌드 태그를 고정한 llama.cpp 서버로 하며, 모든 파드를 다음 인자로 실행한다.

`llama-server -m <모델> -c <L> -np 4 -ngl all --fit off -fa on -ub 512 --metrics`

- `-ngl all`로 모든 레이어를 GPU에 올리고 `--fit off`로 메모리 자동 조정을 끈다. llama-server는 기본으로 `--fit`이 켜져 있어 장치 메모리에 맞게 레이어 일부를 CPU로 옮기므로, 이를 끄지 않으면 VRAM이 부족할 때 할당 실패 대신 성능 저하로 나타나고 배치 결과가 시작 순서에 따라 달라진다.
- 컨텍스트 길이 L은 기본 4096이다. 슬롯 수를 4로 지정하면 KV 캐시는 슬롯마다 L/4 = 1024 토큰씩 나뉜다. 요청은 입력 128~512 토큰, 출력 256 토큰으로 이 안에 들어간다.
- flash attention(`-fa on`)과 마이크로배치(`-ub 512`)는 계산 버퍼 크기를 좌우하므로 모든 GPU에서 같은 값으로 고정한다.

파드당 VRAM은 가중치, KV 캐시, 계산 버퍼, 프로세스마다 생기는 CUDA 컨텍스트의 합이다. llama.cpp는 이들을 시작 시점에 할당하므로 실행 중 증가는 작다. f16 KV 캐시의 토큰당 크기는 층 수 × KV 헤드 수 × 헤드 차원 × 2(K·V) × 2바이트이며, 세 모델 모두 KV 헤드가 2개라 작다.

| 모델 | 층 | KV 헤드 | 헤드 차원 | 토큰당 KV | L = 4096 | L = 32768 |
|---|---|---|---|---|---|---|
| Qwen2.5-0.5B | 24 | 2 | 64 | 12 KiB | 48 MiB | 384 MiB |
| Qwen2.5-1.5B | 28 | 2 | 128 | 28 KiB | 112 MiB | 896 MiB |
| Qwen2.5-3B | 36 | 2 | 128 | 36 KiB | 144 MiB | 1,152 MiB |

세 모델은 모두 최대 32768 토큰 컨텍스트를 지원한다.

### 구성요소
- **서빙 레이어**: 위 설정의 llama.cpp 서버(CUDA)로 Qwen2.5 0.5B/1.5B/3B Q4 모델을 서빙한다. Pascal과 Ampere 모두에서 동작하므로 세 GPU를 모두 사용할 수 있다.
- **프로파일러**: 모델×GPU 종류마다 다음을 측정해 프로파일 테이블로 저장한다.
  - ① VRAM v(m,g,L): L ∈ {2048, 4096, 8192, 16384, 32768}에서 프로세스별 GPU 메모리 사용량으로 측정하고, 사이 값은 KV 캐시 계산식과 측정값으로 보간한다.
  - ② 단독 처리량 t(m,g,∅), 요청당 TPOT p(m,g,∅), TTFT
  - ③ 동거 구성 처리량 t(m,g,c)와 요청당 TPOT p(m,g,c): VRAM에 들어가는 모든 동거 구성(GPU당 최대 K개)에 대해 측정한다.
  - 프로세스별 GPU 메모리는 인프라가 운영하는 노드 단위 GPU 지표 수집기(NVML 기반, 호스트 PID 네임스페이스 접근)가 Prometheus로 내보내고, 프로파일러는 이를 Prometheus에서 읽는다. 서빙·실험 파드는 호스트 접근 권한 없이 실행된다.
  - 처리량 측정 조건: 같은 GPU의 모든 파드에 파드당 동시 요청 4개(= 슬롯 수)의 폐루프 부하를 60초 동안 걸고, 파드별 출력 tokens/s와 서버가 기록한 요청별 토큰당 생성 시간(`timings.predicted_per_token_ms`)의 P95를 기록한다(포화 부하). 파드 처리량은 동시에 처리하는 요청 4개의 합이므로 요청당 TPOT는 1/t가 아니라 약 4/t가 되며, 이 환산 대신 p를 직접 측정한다. 각 구성을 5회 반복한다.
- **스케줄러 extender**:
  - 입력: 파드의 모델과 컨텍스트 길이는 extender가 받은 파드 스펙에서 llama-server 실행 인자(`-m`, `-c`)를 읽어 얻는다. 별도 라벨이나 VRAM 선언은 필요 없다. GPU 종류와 VRAM 용량은 NVIDIA GPU Feature Discovery의 노드 라벨(`nvidia.com/gpu.product`, `nvidia.com/gpu.memory`[MiB])에서 읽는다. 시분할을 켜면 `gpu.product`에 `-SHARED`가 붙으므로 이를 제거해 GPU 종류로 쓴다.
  - Filter: 노드(=GPU)의 기존 활성 점유와 새 파드의 예측 VRAM에 각각 오차 한도 δ(128 MiB)를 더한 합이 GPU 용량에서 여유분(256 MiB)을 뺀 값 이하인 노드만 통과시킨다. 즉 Σ(v_i + δ) + (v + δ) ≤ `gpu.memory` − 256 MiB이다. 기존 활성 점유에는 배치 확정 전의 영속 예약과 종료 미확인 항목도 포함하며, 같은 UID는 한 번만 센다. 파드당 예측 오차가 G2 범위 안이면 GPU당 파드가 4개여도 오차가 누적되어 용량을 넘지 않는다. P2는 Prioritize 계산에 필요한 성능값을 대체값까지 구할 수 없는 후보도 제외한다. TPOT가 SLO를 넘는 후보는 제외하지 않고 아래 순위 계산에 반영한다.
  - Prioritize: 후보 GPU g마다 다음 세 값을 이 순서로 비교해(사전식) 작은 쪽을 우선한다.
    1. 배치 후 예상 요청당 TPOT가 SLO(100 ms)를 넘는 파드 수. 새 파드는 p(m,g,C), 기존 파드 i는 p(m_i,g,C_i+{m})로 예측한다(C_i는 C에서 i 자신을 뺀 목록). 포화 부하에서 측정한 값이므로 보수적인 예측이다.
    2. 정규화 처리량 손실: 새 파드의 손실 1 − t(m,g,C)/t(m,g*,∅)과 기존 파드들의 추가 손실 Σ(t(m_i,g,C_i) − t(m_i,g,C_i+{m}))/t(m_i,g*,∅)의 합. 모든 값을 기준 GPU 단독 처리량으로 나누므로, 비어 있는 느린 GPU와 파드가 있는 빠른 GPU를 같은 척도로 비교한다.
    3. 배치 후 VRAM 사용률(균형)
    - 순위 1위에 10점, 2위에 5점, 3위에 0점을 주고, 세 값이 모두 같은 후보는 같은 점수를 준다.
  - 배치 기록과 경쟁 조건 처리: kube-scheduler는 파드를 하나씩 배치하지만 바인딩은 비동기로 실행되므로, 다음 Filter가 직전 Bind보다 먼저 올 수 있다. extender는 Filter–Bind 게이트의 한 번 유지시간을 2초로 설정하고, Bind 직전 용량 재검사와 SQLite 영속 예약으로 만료 이후의 경쟁도 보호한다. API Bind는 예약 저장 후 실행하고 결과를 장부와 대조한다. 후보 0개면 게이트를 풀되 기존 예약은 유지한다. 삭제·실패 이벤트만으로 점유를 해제하지 않고 신뢰할 수 있는 종료 보고를 확인하며, 재시작 시에는 영속 장부와 API 배치를 병합한다. 미완료 배치는 extender의 직접 재전송 대신 kube-scheduler 재시도로 기본 배치 검사를 다시 거친다. 세부 상태·저장소·수동 해제·전체 대기시간의 범위는 [상세 설계서 3.4~3.5절](extender-design.md#34-배치-장부)을 따른다.
  - 스케줄러 설정: P1은 `filterVerb`·`bindVerb`, P2는 여기에 `prioritizeVerb`를 등록한다. `managedResources`에 `nvidia.com/gpu`를 지정하며 `ignorable: false`, `nodeCacheCapable: true`, `httpTimeout`은 게이트 한 번의 유지시간(2초)보다 길게 둔다. P2는 기본 점수 플러그인을 끈 프로필에서 동작해 extender 점수만으로 노드를 정한다. Prioritize 오류만으로 배치가 중단되지는 않으므로 실패 횟수를 기록하고 해당 실험의 유효성을 확인한다. 누락된 성능값으로 P2가 점수 없이 배치되는 일을 줄이기 위해 Filter와 Bind에서도 성능 계산 가능 여부를 확인한다.
  - VRAM은 NVML 실측이 아니라 프로파일 예측값으로 장부에 기록해 판단을 결정적으로 만들고, 예측 정확도는 G2로 따로 검증한다. 프로파일 표에 없는 동거 구성은 같은 대상 모델·GPU·동거자 수의 유효한 행에서 처리량 최솟값과 TPOT 최댓값을 사용하고 조회 횟수를 기록한다. 대체 가능한 행도 없으면 P2 후보를 제외하며, P1의 VRAM 판단은 유지한다.
  - 비교 구성용 스케줄러는 3개를 띄운다. kube-scheduler의 extender 설정은 한 스케줄러의 모든 프로필에 공통으로 적용되므로, extender를 쓰지 않는 스케줄러 A(프로필 B1·B2·B3), filter·bind만 쓰는 스케줄러 B(P1), filter·prioritize·bind를 쓰는 스케줄러 C(P2)로 나눈다. 실험 파드는 `schedulerName`으로 구성을 고른다.
- **모니터링**: Prometheus, Grafana, NVML 기반 GPU 지표(인프라 운영), llama.cpp 서버 지표.

### 결정 흐름
1. 파드 생성 시 kube-scheduler가 기본 필터(논리 장치 여유, CPU·메모리)를 적용한다.
2. extender Filter가 VRAM 여유를 판정해 후보 노드를 줄인다.
3. extender Prioritize가 후보 노드의 순위 점수를 반환한다(P2).
4. kube-scheduler가 점수가 가장 높은 노드를 고른다.
5. extender bind가 파드를 바인딩하고 배치 기록을 갱신한다.

## 7. 구현 범위

### 7.1 제약과 전제
- GPU는 RTX 3070, RTX 3050 6GB, GTX 1050 Ti 각 1장이며, MIG와 vGPU를 사용하지 않고 시분할 공유만 사용한다.
- GTX 1050 Ti, RTX 3050, RTX 3070에서 NVIDIA 디바이스 플러그인 시분할이 동작함을 확인했다. 3050·3070 노드는 replicas 4로 논리 장치 4개를 광고하고 GPU Feature Discovery가 `-SHARED` 제품명과 VRAM 용량 라벨을 붙인다.
- 각 GPU는 PVE 호스트의 VM에 패스스루하고, VM 하나가 k3s 노드 하나(GPU 1장)가 된다. 세 GPU VM은 모두 4 vCPU·8 GiB RAM으로 같게 만든다. 서빙 파드의 requests는 CPU 500m·메모리 1 GiB, limits는 메모리 2 GiB로 고정한다. CPU 요청을 1로 두면 시스템 파드의 요청량 때문에 4 vCPU 노드에 파드가 3개까지만 들어가 K = 4를 채울 수 없으므로 500m으로 정했다. 모든 레이어를 GPU에 올리므로 파드의 호스트 메모리는 서버 프로세스와 CUDA 런타임의 호스트 측 버퍼가 대부분이며, 모델 파일은 mmap으로 읽혀 회수 가능한 페이지 캐시에 남는다. 사전 측정에서 3B 파드의 호스트 메모리는 509~957 MiB, 최대 1586 MiB로 한도 안이었다.
- GPU 노드는 인프라 담당이 보유·관리하는 PVE 호스트의 VM으로 구성하며, 호스트는 서로 다른 장소에 있을 수 있다.
- 노드는 같은 LAN에 있을 필요가 없으며 WireGuard로 연결한다. 각 노드의 k3s는 WireGuard 주소를 노드 IP로 쓰고(`--node-ip`, `--flannel-iface`), 노드끼리 API(TCP 6443), flannel VXLAN(UDP 8472), kubelet(TCP 10250)로 서로 닿아야 한다. WireGuard 위에 VXLAN이 겹치므로 flannel MTU를 확인한다. 컨테이너 이미지와 모델 파일은 노드 로컬에 둔다.
- 비교 실험 기간에는 세 GPU 노드를 실험 전용으로 쓰고, 모든 구성(B1~B3, P1, P2)을 같은 노드 집합에서 실행한다.
- NVIDIA 드라이버는 Pascal을 지원하는 R580 브랜치로 모든 VM에서 고정하고, 컨테이너와 llama.cpp는 CUDA 12.x 계열로 빌드하여 Pascal(cc 6.1)과 Ampere(cc 8.6)를 모두 지원한다. R580 다음 브랜치부터는 Pascal 지원이 중단되었다.
- 신규 하드웨어는 구매하지 않는다. 프로파일 테이블이 GPU 종류 단위이므로 GPU를 추가해도 프로파일러를 다시 실행하면 그대로 적용된다.

### 7.1.1 이기종 구성의 역할
세 GPU는 VRAM이 4GB·6GB·8GB, 메모리 대역폭이 112·168·448 GB/s로 단계적으로 다르고, 아키텍처도 Pascal과 Ampere 두 세대에 걸친다. SLM 디코딩 속도는 메모리 대역폭과 아키텍처 세대에 따라 크게 달라지며, 공개된 llama.cpp CUDA 벤치마크에서도 카드별 차이가 확인된다. Llama 2 7B Q4_0 토큰 생성 속도는 같은 Pascal 계열에서 GTX 1080 Ti(484GB/s) 62.5 t/s, GTX 1070 Ti(256GB/s) 37.8 t/s, GTX 1060(192GB/s) 27.8 t/s이고[10], RTX 3070은 Llama 3 8B Q4_K_M에서 약 70.9 t/s다[23]. 1050 Ti와 3050 6GB는 공개 결과가 없으므로 인접 카드의 결과로 상대 성능을 가늠하고, 본 프로젝트의 모델(0.5B~3B)에서의 절대 처리량은 프로파일러가 측정한다.

같은 파드 묶음이 8GB GPU에는 들어가지만 4GB GPU에서는 VRAM을 초과하고, 3050과 3070은 대역폭이 약 2.7배 차이 나서 VRAM만 보는 판단으로는 둘을 구분하지 못한다. 따라서 이 구성은 A1(논리 장치의 비동등성)을 VRAM과 성능 두 측면에서 모두 재현하며, Filter(P1)와 Prioritize(P2)의 효과를 나눠 보일 수 있다. 이기종의 폭에 따른 차이는 1050 Ti를 뺀 축소 구성(3050·3070) 실험으로 비교한다.

1050 Ti는 GTX 1060·1070 Ti·1080 Ti와 같은 Pascal(compute capability 6.1)이며, 이 카드들은 llama.cpp CUDA 백엔드에서 정상 동작이 보고되어 있다[10]. 4GB VRAM에서 모델과 CUDA 버퍼가 들어가는 조합은 프로파일러의 첫 측정 항목으로 확정한다.

### 7.2 2026-2 (졸업프로젝트 1) 구현체: SLM 파드 스케줄러
1. PVE VM, GPU 패스스루, k3s, 디바이스 플러그인 시분할, GPU Feature Discovery, llama.cpp 서빙 환경 구축
2. 프로파일러와 평가 하네스(파드 배포기, 부하 생성기, 지표 수집) 구현
3. 베이스라인 B1·B2·B3 구성과 RQ1 실험(실패 양상 F1~F3 정량화)
4. 스케줄러 extender(Filter, Prioritize, Bind) 구현과 B1·B2·B3 대비 비교 실험

### 7.3 2027-1 (졸업프로젝트 2) 구현체: 공유 인지형 오토스케일러
1. 1학기 프로파일러와 extender를 입력으로 하는 KEDA 외부 스케일러(gRPC) 구현
2. 모델별 레플리카 수를 시분할 슬롯, VRAM 여유, 예상 처리량에 맞춰 결정
3. KEDA 큐 길이 스케일러 + 기본 스케줄러 대비 통합 시스템의 효과 검증
4. 최종 시연과 결과 보고

### 7.4 범위 밖
- 실행 중인 파드의 이주·선점
- 시분할 방식 자체의 변경, MPS·MIG·vGPU의 사용
- 컨테이너 안에 라이브러리를 주입하는 VRAM 상한 강제
- 모델 출력 품질 평가
- 서빙 엔진 내부 수정, 노드 오토스케일링

## 8. 평가 방법

### 8.1 비교 대상

| 코드 | 구성 | 목적 |
|---|---|---|
| B1 | 기본 kube-scheduler + 시분할(GPU당 replicas K = 4로 동일) | 주 베이스라인 |
| B2 | B1 + 모델 단위 수동 규칙: 3B 파드는 3050·3070 전용(nodeAffinity), GPU별 replicas는 3070 4·3050 3·1050 Ti 2, 같은 모델 파드는 PodTopologySpread로 분산, NodeResourcesFit 점수에 `nvidia.com/gpu` 포함. 팀이 GPU 사양을 보고 실험 전에 한 번 정하며, 모든 시나리오와 새로 생기는 파드에 같은 규칙을 적용한다 | 강한 베이스라인 |
| B3 | B1 + 노드에 VRAM 확장 자원(용량 = `gpu.memory` − 256 MiB)을 광고하고, 파드가 선언값(GPU 종류 중 가장 큰 v(m,g,4096) + δ)을 `requests`로 요청해 기본 스케줄러가 VRAM을 판단 | 선언 방식과 프로파일 방식의 비교 |
| P1 | B1 + extender Filter·Bind(VRAM, 프로파일 기반) | VRAM 인지의 단독 효과 |
| P2 | P1 + extender Prioritize(SLO·성능·간섭), 기본 점수 플러그인 끔 | 제안 스케줄러 전체 |

### 8.2 시나리오

| 시나리오 | 설명 | 겨냥하는 실패 |
|---|---|---|
| S1 동시 배치 | 크기가 다른 모델 파드를 한꺼번에 배포. 파드 목록은 S4 프로파일로 전수 탐색해 (i) Filter 조건(오차 한도 δ 포함)으로 모든 파드를 넣는 배치가 존재하고 (ii) 노드당 파드 수를 균등하게 나누는 배치 중 VRAM이 초과되는 경우가 있도록 정한다. 세 GPU 구성의 초기안은 3B×3, 1.5B×2, 0.5B×3이며 가능한 배치의 예는 3070 [3B, 3B, 1.5B], 3050 [3B, 1.5B, 0.5B], 1050 Ti [0.5B, 0.5B]이다. 축소 구성(3050·3070)은 노드 2개·VRAM 14 GiB 기준으로 별도 목록을 정하며, B2의 논리 장치 수(3070 4 + 3050 3)를 넘지 않도록 7개 이하로 둔다 | F1, F2 |
| S2 부하 하의 균형 | S1의 배치 위에 부하 수준 ρ = 0.3·0.6·0.9의 요청을 인가 | F2, F3 |
| S3 파드 유입·종료 | S1 목록의 모델 비율로 파드 생성·삭제 이벤트 20개를 평균 60초 간격(지수 분포)으로 발생시키고, 실행 중인 파드에 ρ = 0.6 부하를 인가 | F1~F3 |
| S4 동거 구성 스윕 | 한 GPU에 VRAM에 들어가는 모든 동거 구성을 올려 파드별 처리량 표 측정(프로파일러) | F3, 예측 오차 |
| S5 선언값 노후화 | S1 목록의 3B 파드를 모두 컨텍스트 4096에서 32768로 바꿔 배포(3B 기준 KV가 약 1 GiB 증가)하되 B3의 선언값은 4096 기준을 유지. B3 배치에서 GPU 1개 이상이 실제로 초과됨을 프로파일로 사전 계산해 확인하고, 실행 중인 파드에 ρ = 0.6 부하를 인가 | F1, 선언 방식 대비 프로파일 방식 |

### 8.3 부하와 측정 조건
- 부하 수준 ρ = 총 출력 토큰 요청률(요청률 × 256) / 클러스터 용량. 클러스터 용량은 구성(세 GPU 전체·축소 구성)에 포함된 각 GPU에 대해, S4에서 측정한 VRAM에 들어가는 동거 구성 중 최대 합계 출력 처리량을 더한 값이다.
- 파드 p의 요청률은 모델 속도에 비례해 나눈다: 파드 p의 출력 토큰 요청률 = ρ × 클러스터 용량 × t(m_p,g*,∅) / Σ_q t(m_q,g*,∅).
- 요청은 포아송 도착, 입력 길이는 128~512 토큰 균등 분포(시드 고정), 출력은 `n_predict` 256과 `ignore_eos`로 고정한다.
- 각 실행은 워밍업 2분 후 10분간 측정한다.
- 프로파일 측정과 비교 실험은 같은 노드 사양(4 vCPU·8 GiB)과 같은 서버 인자(CPU 스레드 수 포함)로 실행해, 프로파일이 실험 환경의 동거 효과를 그대로 반영하게 한다.
- 제공 부하는 계획된 파드 목록 기준으로 고정하며, Running이 아닌 파드로 향한 요청도 그대로 보내 SLO 위반으로 센다.
- TPOT는 llama.cpp 서버 응답의 토큰당 생성 시간(`timings.predicted_per_token_ms`)으로, TTFT는 부하 생성기에서 잰 첫 토큰 시간에서 실행마다 측정한 노드별 WireGuard RTT 중앙값을 빼서 산출한다.

### 8.4 지표와 SLO

| 분류 | 지표 |
|---|---|
| 배치 | 배치 성공률, CUDA OOM에 의한 시작 실패·재시작 횟수, Pending 지속시간 |
| 성능 | P50/P95 TTFT·TPOT, SLO 위반율 |
| 균형 | 노드 이용률(노드 처리량/노드 용량)의 최대/최소 비율, 파드 분포 |
| 모델 | VRAM 추정 오차, 예측 TPOT의 MAPE |
| 오버헤드 | extender 요청 처리 시간(락 대기 제외), 락 대기 시간, 스케줄러 측 extender 호출 왕복 지연, Prioritize 호출 실패 횟수 |

- SLO는 배치와 무관한 절대값으로 TTFT ≤ 3초, TPOT ≤ 100 ms(초당 10 토큰)이다. TPOT 100 ms는 대화형 LLM 서빙 연구에서 챗봇 응용에 쓰인 기준(DistServe, 13B 모델 챗봇 TPOT 0.1초)과 같으며[32], 출력이 사람이 읽는 속도보다 빠르게 나오는 수준이다. 10주차 S4에서 세 GPU 종류의 단독 실행이 모든 모델에 대해 이 기준을 만족함을 확인해 ρ = 0.3 기준점을 성립시킨다.
- SLO 위반율 = (TTFT 또는 TPOT 중 하나라도 SLO를 넘은 요청 + Running이 아닌 파드로 향한 요청) / 전체 요청.

### 8.5 실험 원칙
- S1·S2·S3·S5는 각 구성(B1~B3, P1, P2)마다 서로 다른 시드 5개로 반복하고, 같은 시드 집합을 모든 구성에 공유한다. 시드는 파드 생성 순서, 요청 도착, 입력 길이를 정한다. 평균, 표준편차, 95% 신뢰구간을 보고한다.
- S4는 배치 구성과 무관한 프로파일 측정으로, 동거 구성마다 5회 반복한다.
- 모든 판정은 시스템 지표로 자동 산출하며, 모델 출력 품질은 평가 대상이 아니다.
- B2를 제외한 모든 구성은 GPU당 replicas를 K = 4로 같게 두어, 논리 장치 개수가 아니라 각 구성의 판단 기준이 배치를 결정하게 한다. B2의 GPU별 replicas는 디바이스 플러그인 설정이므로 B2 실험을 한데 묶어 실행하고 전후로 노드 설정을 전환한다.
- 실험은 한 번에 한 구성만 실행하고, 회차 사이에 실험 네임스페이스를 비운다. 스케줄러끼리는 서로의 배치를 공유하지 않기 때문이다.
- S1·S2는 세 GPU 구성과 축소 구성(3050·3070, 1050 Ti 노드 cordon)에서 각각 수행한다. 축소 구성의 S2는 ρ = 0.9만 수행한다.

## 9. 추진 일정

### 9.1 2026-2

| 주차 | 커리큘럼 | 세부 내용 |
|---|---|---|
| 9 | 개발환경 구축 | PVE VM(동일 사양)·GPU 패스스루, 드라이버 R580 고정, WireGuard, k3s(노드 IP·MTU 설정), 3050·3070 시분할 동작 확인, 시분할 디바이스 플러그인·GPU Feature Discovery 설정, llama.cpp 빌드 고정·서빙 동작 확인 |
| 10 | 프로토타입 구현 | 프로파일러·부하 생성기 구현, S4 측정(GPU 3종, 약 10시간), SLO 기준점 확인, S1 파드 목록 확정 |
| 11 | 프로토타입 구현 | B1·B2·B3 구성, extender Filter·Bind·배치 기록 구현(P1), S1 실험(세 GPU·축소 구성, 50회, 약 4시간) |
| 12 | 프로토타입 구현 | extender Prioritize 구현, B1~B3·P1로 S2·S3·S5 실험(야간 자동 실행) |
| 13 | 프로토타입 구현 | P2로 전 시나리오 실험, 통합, 데모 환경 구축 |
| 14-15 | 테스트 | 결과 분석, 테스트 계획서·결과서, 시연 영상 촬영 |
| 16 | 기말고사 | 시연, 문서·코드 제출 |

비교 실험은 S1 50회(회당 약 5분), S2 100회(세 GPU 75회 + 축소 구성 25회, 회당 약 14분), S3 25회(회당 약 22분), S5 25회(회당 약 14분)로 총 약 43시간이며, 평가 하네스로 11~13주차 야간에 자동 실행한다.

### 9.2 2027-1

| 주차 | 내용 |
|---|---|
| 1~4 | 오토스케일러 요구사항·설계, 1학기 결과 반영 |
| 5~10 | KEDA 외부 스케일러(gRPC) 구현, 프로파일·extender 연동 |
| 11~13 | KEDA 큐 길이 스케일러 + 기본 스케줄러 대비 비교 실험 |
| 14~16 | 결과 정리, 최종 시연과 보고 |

### 시연 계획
- 실측 결과(그래프)와 파드 배치 과정을 촬영한 영상을 제시한다.
- 라이브 시연은 노트북의 로컬 k3d 클러스터에서 노드에 가상 `nvidia.com/gpu` 확장 자원과 GPU 종류·VRAM 노드 라벨을 등록하고, llama-server 인자를 가진 더미 이미지 파드를 배포해, extender가 VRAM 부족 노드를 걸러내고 순위로 배치를 결정하는 과정을 `kubectl`로 실시간 보여준다.

## 10. 팀 역할 분담

| 이름 | 역할 | 담당 영역 |
|---|---|---|
| 최준원 | 팀장·인프라 | PVE VM·GPU 패스스루, 드라이버, WireGuard, k3s, 시분할·GPU Feature Discovery 설정, 모니터링 |
| 강윤원 | 서빙·프로파일러 | llama.cpp 서빙, 모델별 VRAM·처리량·동거 구성별 처리량 측정 |
| 이도원 | 스케줄러 | extender(Filter, Prioritize, Bind, 배치 기록), 스케줄러 설정 연동 |
| 조보연 | 평가 | 파드 배포기, 부하 생성기, 시나리오 자동 실행, 통계 분석, 시연 환경 |

## 11. 차별점과 기대효과

### 11.1 차별점

| 비교 대상 | 제공하는 것 | 본 프로젝트가 더하는 것 |
|---|---|---|
| 기본 kube-scheduler + 시분할 | 논리 장치 개수 기준 배치 | VRAM 적합성 판단, GPU 종류별·동거 구성별 속도와 SLO를 반영한 배치 |
| VRAM 확장 자원 선언(B3), gpushare-scheduler-extender | 사용자 선언값 기준 VRAM 판단 | 실행 인자에서 VRAM을 산출해 선언과 실행 설정이 어긋나지 않음, 성능·동거 간섭을 점수에 반영 |
| HAMi, KAI-Scheduler | 사용자가 선언한 메모리·비율 기반 공유와 상한 강제(HAMi) | 사용자 선언과 라이브러리 주입 없이 배치 단계에서 VRAM 초과와 SLO 위반을 사전 회피 |
| Kubernetes DRA | 선언적 장치 요청과 메모리 양 요청 | 선언된 수량이 아닌 모델별 실측 프로파일 기반 판단 |

### 11.2 기대효과

- 소비자용 GPU 환경에서 시분할 공유의 배치 실패 조건과 크기를 정량적으로 보여준다.
- 파드 스펙에 VRAM·코어를 선언하지 않고도 VRAM 초과를 피하고 SLO를 고려하는 배치 방법을 제공한다.
- 1학기 프로파일러와 스케줄러가 2학기 오토스케일러의 입력이 되어 학기별 구현체가 이어진다.
- 오픈소스 구성요소와 소비자용 GPU만으로 재현할 수 있다.

## 12. 참고문헌

1. NVIDIA, k8s-device-plugin (GPU Sharing: Time-Slicing) — https://github.com/NVIDIA/k8s-device-plugin
2. NVIDIA, "Improving GPU Utilization in Kubernetes" — https://developer.nvidia.com/blog/improving-gpu-utilization-in-kubernetes
3. Amazon EKS, "Use time-slicing with NVIDIA GPUs on Amazon EKS" (메모리 격리 없음) — https://docs.aws.eu/eks/latest/userguide/device-management-nvidia-time-slicing.html
4. HAMi — GPU Sharing (Cozystack docs) — https://cozystack.io/docs/v1.6/kubernetes/gpu-sharing/
5. CNCF Blog, "Does Kubernetes DRA replace HAMi?" (2026-08) — https://www.cncf.io/blog/2026/08/07/does-kubernetes-dra-replace-hami/
6. Kubernetes KEP-1819, Scheduler Extender — https://www.k8s.dev/resources/keps/1819/
7. K3s Requirements (네트워킹) — https://docs.k3s.io/installation/requirements
8. llama.cpp — https://github.com/ggml-org/llama.cpp
9. KEDA External Scalers — https://keda.sh/docs/latest/concepts/external-scalers/
10. llama.cpp, "Performance of llama.cpp on Nvidia CUDA" (Discussion #15013) — https://github.com/ggml-org/llama.cpp/discussions/15013
11. D. Narayanan et al., "Heterogeneity-Aware Cluster Scheduling Policies for Deep Learning Workloads (Gavel)," OSDI 2020 — https://www.usenix.org/conference/osdi20/presentation/narayanan-deepak
12. W. Xiao et al., "Gandiva: Introspective Cluster Scheduling for Deep Learning," OSDI 2018 — https://www.usenix.org/conference/osdi18/presentation/xiao
13. Q. Hu et al., "Lucid: A Non-intrusive, Scalable and Interpretable Scheduler for Deep Learning Training Jobs," ASPLOS 2023 — https://doi.org/10.1145/3575693.3575705
14. F. Strati et al., "Orion: Interference-aware, Fine-grained GPU Sharing for ML Applications," EuroSys 2024 — https://doi.org/10.1145/3627703.3629578
15. Z. Li et al., "AlpaServe: Statistical Multiplexing with Model Parallelism for Deep Learning Serving," OSDI 2023 — https://www.usenix.org/conference/osdi23/presentation/li-zhouhan
16. J. Duan et al., "MuxServe: Flexible Spatial-Temporal Multiplexing for Multiple LLM Serving," ICML 2024 — https://proceedings.mlr.press/v235/duan24a.html
17. Alibaba Cloud, gpushare-scheduler-extender — https://github.com/AliyunContainerService/gpushare-scheduler-extender
18. NVIDIA, KAI-Scheduler — https://github.com/NVIDIA/KAI-Scheduler
19. NVIDIA, GPU Feature Discovery — https://github.com/NVIDIA/k8s-device-plugin/tree/main/docs/gpu-feature-discovery
20. Kubernetes, kube-scheduler configuration v1 (Extender) — https://pkg.go.dev/k8s.io/kube-scheduler/config/v1
21. llama-server(1) manual (`--fit`, `-ngl`, `-fa`, `--kv-unified`) — https://manpages.debian.org/unstable/llama.cpp-tools/llama-server.1.en.html
22. Guru3D, "NVIDIA GPU driver changes: Maxwell, Pascal and Volta unsupported after release 580 series" — https://www.guru3d.com/publish/comments/nvidia-gpu-driver-changes-maxwell-pascal-and-volta-unsupported-after-release-580-series/
23. XiongjieDai, GPU-Benchmarks-on-LLM-Inference — https://github.com/XiongjieDai/GPU-Benchmarks-on-LLM-Inference
24. Q. Weng et al., "MLaaS in the Wild: Workload Analysis and Scheduling in Large-Scale Heterogeneous GPU Clusters," NSDI 2022 — https://www.usenix.org/conference/nsdi22/presentation/weng
25. Q. Weng et al., "Beware of Fragmentation: Scheduling GPU-Sharing Workloads with Fragmentation Gradient Descent," ATC 2023 — https://home.cse.ust.hk/~weiwa/papers/fgd-atc23.pdf
26. P. Thinakaran et al., "Kube-Knots: Resource Harvesting through Dynamic Container Orchestration in GPU-based Datacenters," IEEE CLUSTER 2019 — https://par.nsf.gov/biblio/10170705
27. NTHU LSA Lab, KubeShare (ACM HPDC 2020) — https://github.com/NTHU-LSALAB/KubeShare
28. T. Griggs et al., "Mélange: Cost Efficient Large Language Model Serving by Exploiting GPU Heterogeneity," arXiv 2404.14527 — https://arxiv.org/abs/2404.14527
29. Y. Mei et al., "Helix: Serving Large Language Models over Heterogeneous GPUs and Network via Max-Flow," ASPLOS 2025 — https://arxiv.org/abs/2406.01566
30. S. Choi et al., "Serving Heterogeneous Machine Learning Models on Multi-GPU Servers with Spatio-Temporal Sharing," ATC 2022 — https://www.usenix.org/conference/atc22/presentation/choi-seungbeom
31. S. S. Shubha et al., "USHER: Holistic Interference Avoidance for Resource Optimized ML Inference," OSDI 2024 — https://www.usenix.org/conference/osdi24/presentation/shubha
32. Y. Zhong et al., "DistServe: Disaggregating Prefill and Decoding for Goodput-optimized Large Language Model Serving," OSDI 2024 — https://www.usenix.org/system/files/osdi24-zhong-yinmin.pdf
