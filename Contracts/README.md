# Contracts: 역할 사이의 약속

이 폴더는 팀원끼리 서로를 기다리지 않고 동시에 개발하기 위한 **고정된 약속**이다. **10주차 시작 전에 확정**하고, 이후 바꾸려면 아래 규칙을 따를 것.

---

## 0. 사전 정의 요소

### 변경 규칙
1. 바꾸고 싶은 사람은 이유와 영향을 적어 팀 채널에 올릴 것.
2. 영향받는 역할 담당자 **전원**이 확인할 것. (A: 최준원·이도원·조보연 / B: 최준원·이도원·조보연 / C: 이도원·조보연)
3. 합의 후 이 폴더 파일을 수정하는 PR을 올리고 아래 변경 이력에 날짜를 적을 것.

---

## 1. 약속 A. 모델 서버 실행 방식
- 제공: 최준원 → 사용: 이도원, 조보연
- 모든 llama.cpp 파드는 아래 인자로 실행할 것.
```
llama-server -m <모델> -c <컨텍스트 길이> -np 4 -ngl all --fit off -fa on -ub 512 --metrics --cache-ram 0
```
- 스케줄러는 인자에서 `-m`(모델)과 `-c`(컨텍스트, 없으면 4096)를 읽음. **인자 순서나 형식을 바꾸면 스케줄러가 못 읽는다.**
- 파드 자원은 고정: CPU 요청 500m, 메모리 요청 1Gi·한도 2Gi, `nvidia.com/gpu: 1`

## 2. 약속 B. 프로파일 표
- 제공: 최준원 → 사용: 이도원, 조보연
- 형식: `profile.schema.json` (검증), `sample_profile.json` (가짜 숫자 예시)
- 위치: `data/profiles/profile.json`
- **개발 중에는 `sample_profile.json`으로 먼저 개발**하고, 실제 표가 나오면 교체할 것.

## 3. 약속 C. 스케줄러 이름
- 제공: 이도원 → 사용: 조보연
- 이름 5개: `sched-b1`, `sched-b2`, `sched-b3`, `sched-p1`, `sched-p2`
- 평가는 실험 파드의 `schedulerName`으로 방식을 고른다. B2는 배치 규칙(nodeAffinity, PodTopologySpread), B3는 `fdda.io/vram-mib` 요청이 파드 템플릿에 추가로 들어간다.
- 띄우는 스케줄러는 3개(A: b1·b2·b3 / B: p1 / C: p2).
- `fdda.io/request-rate` annotation: Pod의 계획 요청률(req/s), S2·S3·S5에서 하네스가 설정, 없으면 0으로 본다.

---

## 4. 참고 자료
- 스키마 문법: [JSON Schema 입문](https://json-schema.org/understanding-json-schema)
- 스케줄러 이름과 다중 스케줄러: [Configure Multiple Schedulers](https://kubernetes.io/docs/tasks/extend-kubernetes/configure-multiple-schedulers/)
- llama.cpp 서버 인자: [llama.cpp 서버 README](https://github.com/ggml-org/llama.cpp/blob/master/tools/server/README.md)

---

## 5. 변경 이력
| 날짜 | 약속 | 내용 | 합의자 |
|---|---|---|---|
| (초안) | A·B·C | 최초 작성 | |
| 2026-12-03 | B | `cap_rps` 추가: 실험 요청 형태(입력 128~512 토큰 ID, 출력 256, `ignore_eos`, `cache_prompt` false)로 파드마다 동시 4개를 포화시켰을 때의 초당 성공 요청 수. ctx 4096 성능 행에만 채우고 VRAM만 잰 행은 null. 같은 측정으로 `tok_per_s`·`tpot_ms`·`ttft_ms`도 다시 잼. 이전 표는 `data/profiles/profile-v1.json` | |
