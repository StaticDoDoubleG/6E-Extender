# 진행 상황 및 추후 구현 범위

S1 다중 Pod 배포, S2 부하 생성, 구성·시드별 반복 실행, 실제 GPU 회차의 CSV 집계를 구현했다. 실제 GPU에서 확인한 범위와 다음 실험의 통과 기준은 아래에 구분했다.

## k3d 및 실제 GPU 연동

더미 JSON의 `schedulerName`은 `sched-b1`, `sched-p1`, `sched-p2`다. 해당 스케줄러와 `exp`가 준비되지 않으면 적용해도 정상 실행되지 않는다.
더미 명세의 BusyBox 컨테이너는 `sleep`을 실행한다. 실제 모델 서버 시험에서는 Profiler의 llama 템플릿을 읽는다.
k3d 회차와 실제 GPU S1 본 실험은 B2 모델별 분산·GPU 라벨 조건 및 B3 프로파일 기반 VRAM 요청을 적용한다. S1 본 실험의 B3 선언량은 4096 컨텍스트 단독 실행에서 GPU 종류별 최댓값에 128 MiB를 더한다.
3 GPU 기본 구성은 0.5B×3, 1.5B×2, 3B×3이다. 축소 S1 설정은 GPU 2대(`gpu-3070`, `gpu-3050`)에 0.5B×2, 1.5B×2, 3B×3을 제출한다. 배치 가능 여부는 각 스케줄러의 실제 실행으로 확인한다.

외부 템플릿은 JSON 또는 단일 문서 YAML 형식의 v1 Pod와 apps/v1 Deployment를 지원한다. YAML 입력에는 PyYAML이 필요하다. Deployment에서는 spec.template을 꺼내 실험 네임스페이스에 Pod 하나를 생성한다. 이미지, 모델 인자, 볼륨, 자원 요청, 준비 프로브는 제공된 명세를 따른다. 이름과 harness-run 라벨은 매 실행 새로 부여한다. 기존 앱 라벨도 유지되므로 실험 네임스페이스에서 같은 라벨을 선택하는 서비스와 컨트롤러를 확인한다.

같은 템플릿으로 B1과 P1을 비교하려면 실행 설정의 `scheduler_name`을 각각 `sched-b1`, `sched-p1`로 지정한다. 설정을 생략하면 템플릿의 `spec.schedulerName`을 사용하며 둘 다 생략하면 `default-scheduler`를 명시한다. 미리보기와 제출 명세는 같은 규칙을 사용한다. 각 회차의 raw/<run_id>/manifest.json에 기록된 spec.schedulerName과 meta/<run_id>.json의 scheduler_name으로 선택 결과를 확인한다. 실제 배치에는 선택한 프로파일이 클러스터에 준비돼 있어야 한다.

template-render는 최종 명세를 콘솔에 표시한다. template-deploy는 해당 Pod의 Ready를 최대 120초 기다리고 상태·이벤트를 저장한 뒤 회차 라벨로 정리한다. Harness/outputs/results/meta의 result_kind는 deployment_validation이다. 모델 파일·PVC·Secret은 인프라가 실험 네임스페이스에 준비하며, 템플릿에는 비밀 참조만 넣는다. 제출한 명세는 Harness/outputs/results/raw에 저장된다.

`template-deploy --http-port <Pod 포트>`는 Ready 확인 후 해당 Pod에 localhost 전용 kubectl port-forward를 열고 llama-server의 `POST /completion`에 비스트리밍 요청 한 건을 보낸다(prompt=Hello, n_predict=1). 실행 계정에 실험 네임스페이스의 `pods/portforward` 생성 권한이 필요하다. 터널 준비 제한은 15초, HTTP 소켓 타임아웃은 30초다.

회차 메타의 `http_request`에서 status, http_status, elapsed_ms, error를 확인한다. elapsed_ms는 터널 준비 후 요청 전송부터 응답 처리까지의 경과 시간이다. Ready 이전 실패는 not_attempted, 터널 실패는 failed로 기록하며 두 경우 HTTP 코드와 시간은 null이다. 요청에 실패해도 하네스는 Pod 관찰과 정리를 시도한다.

`--stream`을 추가하면 같은 /completion 경로로 최대 16개 출력 토큰을 요청한다. `ttft_raw_ms`는 요청 전송 직전부터 첫 번째 비어 있지 않은 content 이벤트를 읽기까지의 시간이다. `--rtt-median-ms`에 이번 회차의 배치 노드에서 측정한 RTT 중앙값을 전달하면 `ttft_ms`에 차이를 기록한다. RTT가 없거나 원시 TTFT보다 크면 보정값은 null이다. `tpot_ms`는 종료 이벤트의 timings.predicted_per_token_ms이며 유효한 값이 없으면 null이다. 스트림이 중간에 끊기면 요청은 실패로 기록하고 이미 관측된 첫 출력 시간은 보존한다.


## 한 회차 계획

`plan-round`는 S1 배치 또는 S2 부하 회차의 GPU 목록, 모델별 수량·템플릿, 시드와 시간을 읽는다. S2는 4096 컨텍스트의 단독·동거 실측 처리량에서 GPU별 최대 합계와 Pod별 요청률을 계산한다. 입력에는 대상 GPU의 S4 측정표 전체를 제공한다. 포함되지 않은 동거 조합의 측정 여부는 파일만으로 판별할 수 없다. S1은 부하 없이 배치 순서만 계획한다.

## 결과 저장과 집계

통합 전 검증 결과는 `Harness/outputs/`에 보관한다. 기본 출력은 오프라인 데모의 경우 `Harness/outputs/demo/`, 클러스터 회차의 경우 `Harness/outputs/results/`다. 공식 실험에서는 팀이 합의한 `data/results/`를 `--out`으로 지정한다.

| 항목 | 오프라인 데모 | 클러스터 회차 (`--out` 기준) |
|---|---|---|
| 회차 요약 | 데모의 `summary.csv` | `aggregate`가 완료된 `real_gpu` S1·S2만 `summary.csv`에 추가한다. 기존 행은 보존한다. |
| 회차 메타데이터 | `mock-<구성>-s2-<시드>/meta.json` | `meta/<run_id>.json`에 배치·측정·정리 상태를 기록한다. 실패 회차도 남는다. |
| 원본 | 회차 폴더의 요청 기록과 도착 일정 | `raw/<run_id>/`에 계획·제출 명세·Pod 관측을 저장한다. S1은 정리 전 OOM 증거를 수집하고, S2는 부하 실행 시 `trace.json`과 `requests.jsonl`을 쓴다. |
| 통계·그래프 | `analyze`가 통계 CSV와 SVG를 생성한다. | 실제 회차별 요약 CSV까지 구현했다. 시드 간 통계와 그래프는 후속 범위다. |

현재 요약의 `gpu_utilization`, `extender_ms`는 미측정 null 자리표시자다.
실제 형식의 `util_max_min_ratio`, `extender_p95_ms`와 직접 호환되지 않으며,
단순히 열 이름을 바꾸는 대신 실제 이용률·extender 처리 시간으로 해당 지표를 계산해야 한다.
실제 메타데이터에는 파드 목록·배치 노드, 시작·종료 시각, 이미지 다이제스트,
프로파일 표 버전/해시, 드라이버·k3s 버전과 재현에 필요한 실행 조건을 남긴다.

`data/README.md`의 **기존 결과 보존·새 run_id 발급 규칙**을 따른다.
완료된 회차는 변경하지 않고 새 측정에는 충돌하지 않는 새 run_id를 발급하며,
공유 `summary.csv`에는 기존 행을 보존하고 신규 회차를 추가한다.
중단된 같은 실행을 이어가는 재개와 새로운 측정을 구분하고, 시드만으로 회차 ID를 재사용하지 않는다.
현재의 `mock-<구성>-s2-<시드>` ID와 출력 폴더별 지문 방식은 데모 전용이다.

## S2 부하와 반복 실행

`run-s2`는 회차별 계획에서 포아송 요청 일정을 생성해 워밍업과 측정 구간에 걸쳐 스트리밍 요청을 실행한다. 입력은 시드로 생성한 Qwen 토큰 ID 128~512개이며 출력은 256토큰을 요청한다. 완료된 S1·S2 회차는 `aggregate`로 공통 summary.csv에 집계한다. `run-series`는 구성과 시드별로 S1 또는 S2를 순차 실행하고, 완료·정리가 확인된 회차부터 이어서 집계한다. 다음 단계는 통합 검증에서 실제 입력으로 반복 실행과 재개를 점검하는 것이다.

## 실제 GPU 통합 검증 현황

- **확인 완료** — 평가 PC에서 `capstone/exp`에 접속해 Pod를 생성·조회·삭제했다. 동일한 0.5B 모델 명세를 `default-scheduler`로 제출한 대조 시험에서는 `gpu-3050` 배정, Ready, llama의 모델 로딩·8080 포트 수신 로그, 삭제를 확인했다. 이 시험이 확인한 범위는 서버 기동까지다.
- **P1 단일 Pod** — `sched-p1`으로 제출한 회차는 120초 동안 노드 미배정·Pending으로 남았고 하네스가 삭제를 확인했다. 컨테이너가 시작되지 않아 `cuda_oom=null`이었다. 배정 실패의 원인은 이 기록만으로 특정할 수 없다.
- **다음 통과 기준** — 모델 서버의 실제 completion 응답을 확인하고, P1·P2 각각 축소 S1에서 7개 Pod Ready, 완전한 OOM 증거와 `cuda_oom=0`, `cleanup=verified_absent`를 확인한 뒤 S1 본 실험으로 진행한다. P2의 실제 GPU 통과도 아직 확인 대상이다.

## 추후 구현 범위

- **시나리오 확장** — S3의 Pod 생명주기와 S5 실험 조건을 회차 계획·실행·집계에 연결한다. 현재 회차 실행기는 S1과 S2를 지원한다.
- **실제 GPU 자동 실행 검증** — `run_s1_matrix.py`에 50회 순차 실행, 장부 확인, B2·B3 전환·복구를 연결했다. 운영 권한으로 실제 클러스터에서 전환과 재개를 확인해야 한다.
- **실측 지표와 분석** — S1 본 실험의 P1·P2는 회차별 Extender 히스토그램 차이로 `extender_p95_ms`를 기록한다. 실제 GPU에서 측정값을 검증하고, GPU 이용률 기반 `util_max_min_ratio`와 구성별 평균·표준편차·95% 신뢰구간 및 비교 그래프를 추가한다.
