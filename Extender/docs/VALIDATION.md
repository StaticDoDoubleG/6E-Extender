# 로컬 검증 기록

검증은 2026-11-05부터 2026-11-10(KST)까지 진행했다. 첫 절은 사용자가 VM 콘솔에서 공유한 출력에 근거하며, 이후 직접 실행한 검증은 날짜별 후속 절에 기록했다. 최신 k3d 결과는 마지막 절을 확인한다.

## 환경과 범위

- Ubuntu 22.04, k3s v1.36.5+k3s1, kube-scheduler v1.36.5
- manager와 worker1 VM, 가짜 GPU 라벨 3070 8192 MiB와 3050 6144 MiB
- Go 1.26.2, Contracts 샘플 프로파일, 모델을 실행하지 않는 busybox 더미 파드
- Extender는 manager에서 직접 실행, 보조 스케줄러는 Docker 호스트 네트워크로 실행
- 테스트 네임스페이스는 extender-p1-check
- 테스트 설정은 GPU 자원 요청과 managedResources를 생략했다. 실제 GPU 확장 자원 경로는 검증 전이다.

## 확인 결과

| 항목 | 관측 결과 |
|---|---|
| Go 테스트 | TestProfile, TestParsePod, TestSchedulingHTTP, TestLexicographicRanking, TestGateExpiryAndStaleRelease 통과, exit=0 |
| 빌드 | Linux 실행 파일 생성 성공 |
| P1 정상 배치 | manager에서 Running, Filter·Bind 각 1회, 장부 2244 MiB |
| 삭제와 장부 정리 | 정상 삭제 후 장부 지표 행 제거 |
| 용량 제한 | 4개 중 3개 Running·1개 Pending, 장부 6732 MiB |
| 재시작 복구 | Extender 재시작 후 6732 MiB 복원, 배치 수 유지 |
| 용량 반환과 재배치 | 기존 파드 삭제 후 대기 파드 Running, 3개분 장부 유지 |
| 8개 일괄 제출 | 3개 Running·5개 Pending, 장부 6732 MiB, 락 만료 0회 |
| P2 첫 배치 | Prioritize 호출 1회·오류 0회, manager 선택 |
| P2 동거 손실 반영 | 두 번째 파드는 worker1 선택, 누적 Prioritize 2회·오류 0회, 장부 2244/2158 MiB |
| 잘못된 표 | 빈 배열 거부 로그, 기존 2244/2158 MiB 유지 |
| 갱신 보류 | 정상 수정 표를 넣어도 기존 파드가 있는 동안 2244/2158 MiB 유지 |
| 정상 갱신 | 장부가 빈 후 새 파드의 manager VRAM이 2344 MiB로 변경 |
| 원본 복원 | 원본 파일 복원 명령 실행 확인. 마지막 원본 재적용 로그는 추가 확인 필요 |

P2 선택 변화는 샘플의 TPS 손실 비교를 실제 스케줄러로 확인한 결과다. TPOT 100ms 초과에 따른 선택 역전과 VRAM 사용률 동률 해소의 클러스터 시나리오는 별도로 수행하지 않았다. 세 비교 기준 자체는 단위 테스트로 확인했다.

## 관측한 환경 문제

처음 VM 테스트는 1시간 이상 출력 없이 진행되어 사용자가 중단했다. 당시 로그가 재부팅 후 사라져 원인을 확정하지 못했다. 이후 Go를 홈 디렉터리에 설치하고 GOMAXPROCS=2, -p 1로 실행해 통과했다.

Docker 컨테이너 정리 중 VM의 CPU soft lockup과 watch 연결 끊김이 관측됐다. 이후 명령 응답과 노드 Ready 상태를 확인하고 검증을 재개했다. 지연의 원인은 확정하지 않았다.

## 다음 검증 (2026-11-05 시점)

- F 확정 후 락 만료, 늦은 Bind, 불확실한 Bind 결과와 재시도
- 팀 배포 매니페스트, ServiceAccount, Service DNS 및 ConfigMap 볼륨 갱신
- 실제 GPU 자원 요청과 시분할 환경
- 실측 프로파일의 VRAM 및 TPOT 예측 오차, CUDA OOM, 처리 시간 목표
- 강제 삭제와 Extender 재시작이 겹치는 경우의 장부 유지 전략

## 2026-11-10 영속 장부 변경 검증

Windows에서 SQLite 파일과 모의 Kubernetes API를 사용한 자동 테스트를 추가했다. 예약 저장 후 비정상 프로세스 종료, Bind 전 종료 후 재개, 응답 유실, 중복 요청·용량 경쟁, 저장 실패, 초기 API 실패, 강제 삭제 후 재시작, 재시도 상한, UID 재생성과 수동 해제 조건을 검증한다.

client-go의 실제 List/Watch/Get/Bind HTTP 경로로 서버를 기동·종료·재기동하는 테스트도 포함한다. 이 결과를 이전 VM 결과와 합쳐 새 영속 볼륨 배포까지 통과했다고 해석하지 않는다. 새 구현의 로컬 VM 절차는 [RECOVERY.md](RECOVERY.md)에 있다.

최종 검사에서 24개 테스트가 통과했다. 별도 프로세스용 TestCrashWriter는 일반 실행에서 건너뛰고 상위 테스트가 직접 실행해 종료 코드와 장부를 검사한다. go vet, Windows 빌드와 CGO 없는 Linux/amd64 교차 빌드, 배포 YAML의 구문·주요 연결 검사도 수행했다.

race detector는 설치된 C 컴파일러의 64비트 모드 미지원으로 실행하지 못했다. 동시 요청은 결정적인 경합 테스트로 검증했다. 이후 수행한 새 구현의 VM·컨테이너·PV/PVC 결과는 다음 절에 구분해 기록한다.

복구 Bind의 GPU 슬롯 초과를 막기 위해 활성 예약의 GPU 요청 수도 영속 저장·집계한다. GPU 자원 요청이 있는 경우 노드 Ready·스케줄 가능 여부와 allocatable 슬롯을 함께 확인한다. GPU 요청이 없는 기존 더미 테스트는 이 검사를 생략한다. 이 추가 경계 검증은 전용 실험 노드 전제를 사용한다.

## 2026-11-10 SSH 직접 검증

기존 Linux/amd64 실행 파일로 distroless static-debian12 런타임 이미지를 만들었다. 저장소 Dockerfile의 Go 빌드 단계 전체를 VM에서 다시 실행한 결과는 아니다. Docker 실행은 UID/GID 1000, 읽기 전용 루트 파일시스템, capabilities 제거, 기존 `state/ledger.db`를 사용했다.

| 항목 | 관측 결과 |
|---|---|
| 정상 컨테이너 재시작 | 활성 1개 2244 MiB 복원, ready=1, storage_errors=0 |
| 장부 중복 소유 | 실행 중 같은 장부를 여는 별도 프로세스 거부 |
| 식별자 오연결 | 서버 정지 후 잘못된 ID로 열면 identity/format mismatch로 종료 |
| 없는 장부 | 정상 실행 모드에서 생성하지 않고 오류 종료 |
| 수동 해제 기록 | 이전 사용자 검증의 released tombstone이 재기동 후에도 유지 |
| 4개 제출 | 3개 Running, 1개 Pending, 6732 MiB만 점유 |
| SIGKILL 후 재기동 | confirmed 3개·6732 MiB 복원, storage_errors=0 |
| 정상 삭제 후 재배치 | 삭제된 1개분을 반환하고 대기 파드 배치, 6732 MiB 유지 |

### Kubernetes 배포와 ConfigMap

팀 배포와 분리된 `extender-durable-system`/`extender-durable-work`에서 배포 매니페스트 사본을 적용했다. 충돌 방지를 위해 일부 리소스명에 `vmcheck-` 접두사를 붙였다. local PV 경로는 `/home/ngds/extender-p1-check/container-check/pv-ledger`, 노드는 manager, 이미지 배포는 기존 VM 레지스트리 `10.0.2.10:5000`을 사용했다. 실제 GPU가 없으므로 사본의 scheduler 설정에서 managedResources만 생략했다.

UID/GID/fsGroup 65532, 읽기 전용 컨테이너, ServiceAccount, Role/ClusterRole, Service DNS, ConfigMap 일반 볼륨, Recreate 전략은 배포 설정을 사용했다.

| 항목 | 관측 결과 |
|---|---|
| local PV/PVC | 1Gi·RWO·Retain, Bound |
| 명시적 초기화 Job | 비루트 UID 65532에서 Completed |
| Extender·스케줄러 Deployment | 정상 기동, informer와 스케줄러 인증 정보 조회에 권한 오류 없음 |
| Service DNS 경유 배치 | 더미 파드 Running, Filter/Bind 각각 1회, 2244 MiB |
| Deployment 교체 | 같은 PVC에서 confirmed 1개·2244 MiB 복원 |
| 잘못된 ConfigMap | 투영된 빈 배열을 거부한 로그 확인, 2244 MiB 유지 |
| 정상 변경 보류 | 활성 점유가 있는 동안 2244 MiB 유지 |
| 빈 장부에서 갱신 | 갱신 로그와 새 파드의 2344 MiB 확인 |
| 원본 복원 | 샘플 원본 ConfigMap 재적용 및 profile updated 로그 확인 |

Deployment 교체 직후 readiness가 올라온 뒤에도 Service 연결이 잠시 거부됐다. 이후 동일 Service IP에서 복원 지표를 확인했다. readiness 완료와 호출 측의 Service 경로 전환이 동시에 끝난다고 가정하지 않는다.

### 실제 API에 대한 Bind 장애 주입

`extender-bind-check` 네임스페이스의 전용 파드에만 수행했다. 로컬 kubectl proxy 앞의 테스트 프록시로 Bind 요청 또는 응답을 지연시키고 Extender를 SIGKILL한 뒤, 같은 SQLite 파일로 재기동했다. client-go의 List/Watch/Get/Bind는 실제 k3s API를 사용했다. 보조 스케줄러는 중지하고 테스트 호출자가 Bind 엔드포인트를 직접 호출했다. 세 테스트는 Kubernetes API 서버나 노드를 중단하지 않는다.

| 종료 지점 | 재기동 후 결과 |
|---|---|
| 예약 저장, API로 전달 전 | 자동 재시도 1회, API 201, confirmed·2244 MiB |
| API 처리 완료, 응답 반환 전 | 기존 배치 대조, 자동 재시도 0회, confirmed·2244 MiB |
| 원래 요청 전달을 재기동 이후까지 지연 | 자동 재시도 1회가 201로 성공, 원래 요청은 뒤늦게 409, confirmed·2244 MiB |

모든 경우 동일 UID의 점유가 중복 증가하지 않았고, 호출자는 연결 종료를 관측했다. 각 회차의 정상 삭제 후 released 전환도 확인했다. 두 번째 경우에는 API watch가 응답보다 먼저 성공을 알릴 수 있으므로 종료 직전 장부 상태를 reserved로 한정하지 않는다.

증거는 VM의 `~/extender-p1-check/results/`에 있다. Bind 장애 주입 결과는 `bind-fault-1794292644/summary.json`, 실행 스크립트는 `container-check/bind_recovery_check.py`에 보관했다.

### 수동 해제 검증의 중단 지점

PVC 장부에 테스트 파드 `extender-durable-work/pvc-manual-review`를 직접 Bind하고 Running을 확인했다. 이어 Extender Deployment를 replicas=0으로 내려 오프라인 관리 절차를 준비했다. 컨테이너 안에서 PID 1에 신호를 보내는 방법으로는 종료를 확인하지 못했으며, 파드는 마지막 조회에서 Running이었다. 이 시도는 수동 해제 성공으로 계산하지 않는다.

테스트 전용 finalizer로 API 객체를 잠시 유지하면서 kubelet의 종료 상태를 수집하는 대체 절차를 준비했으나, 그 SSH 연결 자체가 타임아웃되어 적용을 확인하지 못했다. 이후 여러 차례의 SSH 재접속도 실패했다. VirtualBox 콘솔 캡처에서 `watchdog: BUG: soft lockup`과 `rcu_sched ... starved`/RCU stall을 확인했다. VM이나 기존 k3s·Docker·업무 파드를 강제 재시작하지 않았다.

마지막으로 확인한 상태는 다음과 같다. 재접속 시 실제 상태를 다시 조회하고 이어간다.

- `extender-durable-system`의 Extender와 scheduler-p1 Deployment는 replicas=0이다.
- `extender-durable-work/pvc-manual-review`와 그 confirmed 예약 2244 MiB가 남아 있다. UID는 VM의 `state/pvc-review.uid`에 저장했다.
- Docker의 `extender-durable-check`, `extender-p1-scheduler`는 정지 상태다.
- Bind 장애 주입 스크립트는 PASS 후 종료했고, 테스트용 native Extender와 API 프록시도 종료했다.
- local PV/PVC와 초기화 Job, 전용 RBAC·네임스페이스는 정리 전이며 장부 데이터는 유지한다.

재개 시 테스트 파드의 UID·finalizer·상태를 확인하고, kubelet의 종료 보고를 확보한 뒤 API 삭제를 완료한다. Extender를 재개해 needs_review 점유 보존을 확인하고 다시 정지한다. 같은 PVC를 마운트한 관리 Pod에서 운영자 보류·해제·감사 기록·released tombstone을 확인한 뒤 테스트 리소스를 정리한다. API NotFound만으로 예약을 해제하지 않는다. 이전에 사용자가 native 실행으로 검증한 수동 보류·실제 CRI 조회·해제 결과와, 이번 PVC 관리 Pod 경로의 미완료 결과를 구분한다.

### 재부팅 후 수동 해제 검증 재개

사용자가 manager VM을 재부팅한 뒤 SSH로 검증을 재개했다. 초기 SSH 타임아웃 후 접속에 성공했고, manager Ready, 같은 PV/PVC Bound, 기존 테스트 UID와 장부 보존을 확인했다. Extender와 스케줄러의 replicas=0 설정도 유지됐다.

전용 finalizer로 테스트 파드 객체를 유지한 채 정상 삭제를 요청해 kubelet 종료 상태를 수집했다. 종료 기록은 exitCode 255·reason Unknown이었으므로 이 값만으로 수동 해제하지 않았다. 객체 삭제 후 재기동에서 needs_review 1개·2244 MiB·ready=1·storage_errors=0이 확인됐다.

추가로 manager의 실제 CRI 소켓에 대해 UID별 조회를 수행해 컨테이너와 샌드박스가 모두 0개임을 확인했다. 조회 도구와 런타임 소켓은 전용 임시 Docker 컨테이너에 마운트했으며 CRI 변경 명령은 실행하지 않았다.

Extender를 정지한 뒤 같은 PVC를 마운트한 비루트 UID 65532 관리 Pod에서 `review`, `release`, `list`를 순서대로 실행했다. 세 Pod가 모두 Succeeded였고, 해당 UID는 released·ManualHold=true로 남았다. 서버가 정지된 상태의 장부 사본에 SQLite quick_check를 수행해 ok를 확인했고, history에 작업자 vm-validation의 보류·해제 두 기록과 CRI 종료 확인 근거가 보존된 것을 확인했다. 이후 Extender Deployment의 정상 재기동도 확인했다.

증거는 VM의 `results/pvc-after-host-reboot.txt`, `pvc-runtime-terminated.json`, `pvc-cri-containers.json`, `pvc-cri-sandboxes.json`, `pvc-admin-*.txt`, `pvc-ledger-snapshot.db`에 있다. 이 재부팅으로 기존 장부와 local PV 데이터가 유지된 것은 확인했지만, 모든 쓰기 타이밍의 전원 장애 원자성이 검증된 것은 아니다.

마지막으로 해제 후 재기동 지표 확인과 테스트 리소스 삭제를 시작하려던 SSH 연결이 타임아웃되어 해당 명령의 적용을 확인하지 못했다. 이후 여러 차례의 재접속도 실패했고, 재부팅 이후 콘솔에도 CPU soft lockup이 다시 발생했다. 마지막 확인 상태는 Extender Deployment replicas=1, scheduler-p1 replicas=0이며 관리 Pod 3개는 Succeeded다. 테스트 워크로드는 삭제됐고 그 UID의 장부는 released다. PV/PVC·테스트 네임스페이스·RBAC·정지된 Docker 테스트 컨테이너는 정리 전이다. API 및 실제 CRI 종료 확인과 장부 해제는 통과했지만, 최종 재기동 지표와 리소스 정리까지 완료한 것으로 기록하지 않는다.

이후 VM 원인 진단 중 SSH가 회복되어 남은 절차를 완료했다. 해제 후 재기동에서 ready=1, storage_errors=0이며 활성 VRAM·장부 항목 지표 행이 없음을 확인했다. 전용 네임스페이스 3개, Deployment·Service·ConfigMap·ServiceAccount·RBAC 및 Docker extender-durable-check를 제거했다. 네임스페이스와 전용 권한 부재를 확인하고 Released 상태의 테스트 PV 객체도 삭제했다. Retain 정책의 호스트 장부 디렉터리와 results 증거 파일은 보존했다. 기존 extender-p1-check 및 다른 업무 네임스페이스는 유지했다. 따라서 이번 PVC 수동 해제·재기동 확인·테스트 리소스 정리는 완료됐다.

### 호스트 가상화 진단

VirtualBox 7.2.16 로그에 `Attempting fall back to NEM: VT-x is not available`과 `WHvCapabilityCodeHypervisorPresent is TRUE`가 있다. Windows의 HypervisorPresent=true, VBS 상태=2도 확인했다. VirtualBox는 Hyper-V 기반 백엔드를 사용하고 있다. VM 타이머 catch-up 포기 기록의 지연은 약 74초와 99초였으며, guest heartbeat가 수십 초 끊기는 기록과 Linux soft lockup이 함께 관측됐다.

점검 시 호스트 CPU 사용률은 12%, 여유 RAM은 약 2GiB였고 게스트는 available 약 2.3GiB, swap 0이었다. 호스트 여유 메모리가 넉넉하지는 않지만 이 표본만으로 메모리 부족이 원인이라고 단정하지 않는다. Hyper-V/VBS와 VirtualBox 조합을 우선 비교할 후보로 정했으며 인과관계는 아직 확정하지 않았다. Windows 부팅·가상화·보안 설정은 변경하지 않았다.

Oracle은 [VirtualBox와 Hyper-V의 동시 사용 성능 문제](https://docs.oracle.com/en/virtualization/virtualbox/7.2/user/Troubleshooting.html)를 문서화하고 있다. 다음 비교 검증은 사용자와 Windows 재부팅 및 보안·WSL2 영향 범위를 확인한 뒤 Hyper-V가 동작하지 않는 부팅에서 동일 VM의 soft lockup·SSH 지연·VirtualBox 백엔드를 대조하는 것이다.

### 환경 제약과 남은 범위

VM에서 load average가 30~40까지 상승하고 SSH 타임아웃·노드 NotReady·watch 재연결이 반복됐다. 응답 회복 후 적용 여부를 확인하고 재개했으며, 원인을 Extender로 확정하지 않았다. 이 환경의 소수 호출로 처리 지연 P95 목표를 판정하지 않는다.

- 이 VM 회차의 Ready 노드는 manager 1대였다. 이후 새 영속 구현의 P2 다중 노드 선택은 아래 k3d 회차에서 검증했다.
- 실제 device plugin·시분할 슬롯·VRAM·CUDA OOM·TPOT 정확도는 미검증이다. GPU 자원 요청과 managedResources 연결은 이후 가짜 확장 자원으로 검증했다.
- 재부팅 후 기존 SQLite 장부·local PV 보존은 확인했다. 쓰기 도중의 디스크 전원 장애, 노드 단절의 fencing 및 팀 저장소에서는 별도 검증이 필요하다.
- 이 VM 회차에서 남았던 race detector는 마지막 절의 Linux 컨테이너 검사에서 통과했다. 저장소 Dockerfile의 전체 빌드도 이후 k3d 회차에서 통과했다.

## 커밋 전 검토 반영 후 검증 (2026-11-10)

앞 절의 자동 Bind 재전송·횟수 상한 테스트는 변경 전 구현의 이력이다. 최종 구현은 Extender가 직접 Bind를 재전송하지 않고 kube-scheduler의 재시도로 기본 배치 검사를 다시 거친다. 영속 예약·동일 UID 중복 방지·원래 노드 제한·API 대조·경고·수동 해제는 유지했다. 자동 재전송 옵션, 장부 횟수·다음 시도 시각과 지표는 제거했다. 이전 장부 JSON의 해당 필드는 무시하고 기존 보류 상태를 임의 해제하지 않는다.

동시에 ContainerStatusUnknown·Unknown 합성 종료 상태의 자동 해제를 막았다. Failed 파드의 종료가 불확실하면 needs_review로 점유를 유지한다. P2 Filter는 Prioritize와 같은 계산으로 신규·기존 파드 및 3070 단독 기준값을 모두 확인하고, 대체값까지 없는 후보를 제외한다. Bind 직전에도 성능 계산 가능 여부를 재확인한다. P1은 VRAM 판단만 수행한다. 비교용 스케줄러 A의 세 프로필 매니페스트도 추가했다.

### 로컬 자동 검사

- Go 1.26.2: 상위 테스트 28개 통과, 별도 프로세스 도우미 TestCrashWriter는 일반 실행에서 skip하고 부모 테스트가 직접 호출한다.
- 기존 장부·경합·장애 테스트를 유지하면서 백그라운드 Bind 금지, 스케줄러의 반복 요청·원래 노드 후보 복귀, 불확실한 종료, P2 성능 누락을 검증했다.
- go vet, Windows 빌드, CGO 없는 Linux/amd64 빌드 통과.
- 모든 배포 YAML과 내장 스케줄러 설정의 구문·프로필명·B2 GPU 점수 자원·Extender 연결 관계 확인.
- git diff --check 통과. 당시 미검증이던 race detector는 마지막 절에서 통과했다. 실제 GPU 평가는 남아 있다.

### 실제 kube-scheduler v1.36.5 재시도

기존 VM에 전용 네임스페이스 extender-scheduler-retry-check, 새 장부와 테스트용 HTTP/API 프록시, Docker 보조 스케줄러를 사용했다. GPU는 가짜 라벨과 샘플 프로파일이며 실제 GPU 자원 요청은 생략했다. 기본 k3s 스케줄러·업무 워크로드는 변경하지 않았다.

| 시나리오 | 관측 결과 |
|---|---|
| 예약 저장 후 API Bind 전달 전 SIGKILL | 재기동에서 reserved·2244 MiB 유지 |
| 재기동 시 원래 노드가 nodeSelector와 불일치 | 실제 스케줄러의 FailedScheduling 관측, 미배치 유지, 추가 API Bind 없음 |
| 선택 조건 복원 후 Extender VRAM 후보 0개 | requires/MiB 탈락 이벤트 확인, reserved 유지, 추가 API Bind 없음 |
| GPU memory 라벨 복원 이벤트 | 기본 큐 재시도로 같은 UID·같은 노드 배치, confirmed·2244 MiB 한 번만 점유 |
| Extender 경로에서 HTTP 503 | 미배치·신규 예약 없음, 경로 복구 후 기본 백오프로 배치 |
| 비교용 스케줄러 A | 실제 스케줄러가 최종 설정의 B1·B2·B3 프로필을 로드하고 각 이름의 더미 파드를 배치 |

이 회차에서 라벨 복원 명령부터 배치 확인까지 약 1.389초, 503 경로 복원부터 확인까지 약 1.003초였다. 소수 기능 검증 표본이며 VM 시간 지연이 관측된 환경이므로 지연 상한이나 G9 성능 보장으로 사용하지 않는다. 이번 장애 복구 및 노드 변경 이벤트 경로에서는 별도의 재시도 유도 없이 진행됐다. CPU·메모리·taint 각각의 변경 시나리오를 별도로 실행한 것은 아니며, 기본 스케줄러 필터를 다시 거친다는 점을 nodeSelector로 확인했다. 이벤트 없는 내부 장부 변경만으로 즉시 재처리되는지, 무이벤트 대기의 주기 재평가 지연은 이번 시험으로 보장하지 않는다.

결과는 VM의 results/scheduler-retry-1794297764/summary.json과 results/scheduler-retry-check.log, 실행 스크립트는 container-check/scheduler_retry_check.py에 보관했다. 종료 후 전용 네임스페이스·스케줄러 컨테이너·native Extender·API 프록시 제거, 임시 선택 라벨 제거와 GPU memory=8192 원상 복원을 확인했다. 결과와 장부 파일은 보존했다.

## k3d 3개 가짜 GPU 노드 검증 (2026-11-10)

### 환경과 적용 차이

Windows Docker Desktop 4.27.1, Docker Engine 25.0.2 (desktop-linux), k3d 5.9.0, kubectl/kube-scheduler 1.36.5, k3s v1.36.5-k3s1을 사용했다. 서버 1개·에이전트 3개가 모두 Ready였다. 서버 메모리 상한은 2g, 에이전트는 각각 768m였다. 구형 Docker의 cgroup v1에서 Kubernetes 1.36이 기동을 거부해 검증 노드에만 `--kubelet-arg=fail-cgroupv1=false`를 추가했다. 호스트 가상화·보안 설정은 변경하지 않았다.

저장소 Dockerfile 전체 빌드가 통과했다. 이미지 `gpu-extender:k3d-check`의 로컬 ID는 `sha256:0250f9f34e66ae25f7020aab4e7998a46ace4ab2bd5e0c6be8275e759fe31ad7`이다. Extender와 kube-scheduler 이미지를 k3d 노드에 import했다.

`Extender/deploy`의 매니페스트를 사용하되 저장 노드를 `k3d-gpu-sim-server-0`, Extender 이미지를 위 테스트 태그로 치환했다. team-sched/exp, local PV/PVC, 초기화 Job, 비루트 UID 65532, ServiceAccount/RBAC, Service DNS 및 읽기 전용 루트 파일시스템을 유지했다. P1/P2의 managedResources도 유지했고, 모든 더미 파드는 `nvidia.com/gpu: 1`을 요청했다. 에이전트마다 GPU 4칸과 VRAM 라벨을 광고했다. 실제 device plugin은 설치하지 않았다.

Contracts 원본은 변경하지 않았다. 세 번째 GPU의 P2 후보를 만들기 위해 샘플 표의 사본에 다음 **합성 테스트 행**만 추가했다. 실측값 또는 팀 프로파일로 사용하지 않는다.

```json
{"model":"qwen2.5-3b","gpu":"gtx1050ti","ctx":4096,"vram_mib":2250,"corunners":[],"tok_per_s":60.0,"tpot_ms":160.0,"ttft_ms":500.0}
```

### 관측 결과

| 항목 | 결과 |
|---|---|
| 새 클러스터 생성 | up → 4개 노드 Ready → GPU allocatable 반영 완료 |
| 배포 | 초기화 Job Complete, Extender·비교용·P1·P2 Deployment 모두 rollout 성공 |
| 비교용 스케줄러 | sched-b1/b2/b3 파드 각각 Running; B2 분산 정책 전체나 B3 VRAM 요청 성능 평가를 의미하지 않음 |
| P1 8개 일괄 제출 | 6 Running·2 Pending, 3070에 3개·3050에 2개·1050 Ti에 1개 |
| P1 장부 | 각각 6732/4316/2250 MiB, confirmed 6개, storage_errors=0, 락 만료 0 |
| Extender Deployment 재시작 | 새 Pod UID 확인, 같은 PVC에서 6732/4316/2250 MiB·confirmed 6개 복원 |
| 용량 반환 | Running 1개 정상 삭제 후 Pending 1개가 해당 노드에 배치, 다시 6 Running·1 Pending |
| 정상 정리 | 더미 파드 삭제 후 활성 VRAM·장부 항목 지표 행 없음 |
| P2 빈 노드 점수 | 실제 HTTP Prioritize 응답: 3070=10, 3050=5, 1050 Ti=0 |
| P2 실제 스케줄러 배치 | 첫 파드 3070, 두 번째 파드 3050; 장부 2244/2158 MiB |
| P2 호출 | 재시작 이후 Prioritize 4회 중 직접 점수 조회 2회·실제 스케줄러 2회, prioritize_errors=0 |
| 최종 상태 | ready=1, storage_errors=0, 활성 점유 없음 확인 후 테스트 클러스터 삭제 |

P2에서는 세 노드 모두 성능 표가 있어 후보가 될 수 있었고, TPOT=160ms인 합성 1050 Ti 후보도 0점을 반환했다. SLO 위반 예측은 점수 요소이며 그 자체로 Filter 거부 조건이 아님을 확인했다. 동거 상태의 1050 Ti 조합은 표에 없으므로 이 회차로 해당 조합의 점수까지 검증한 것은 아니다.

재시작 후 기존 port-forward가 종료된 Pod를 계속 가리켜 첫 지표 요청이 실패했다. 기존 연결 종료 후 새 Pod로 port-forward를 다시 열어 복원 값을 확인했다. Extender 장부 복구 실패는 아니었다.

### 재현 순서와 증거

별도 KUBECONFIG 파일과 Docker context desktop-linux를 사용해 개인 kubeconfig context를 바꾸지 않았다. 핵심 순서는 다음과 같다.

1. `python dev/k3d/k3d.py up --allow-cgroup-v1 --servers-memory 2g --agents-memory 768m` (cgroup v2에서는 호환 옵션 생략).
2. Dockerfile 빌드와 `k3d image import`, 위 합성 프로파일 ConfigMap 생성.
3. 배포 안내대로 전용 저장 디렉터리 준비, PV/PVC·장부 ID·초기화 Job·Extender·스케줄러 적용.
4. GPU를 요청하는 busybox 파드의 schedulerName을 전환하며 위 표의 배치·지표를 대조.
5. 정상 삭제와 빈 활성 장부 확인 후 `python dev/k3d/k3d.py down`.

실행 스크립트는 로컬 작업공간의 `tmp/k3d_check.py`, 원본 증거는 Windows 임시 폴더의 `extender-k3d-check`에 보관했다. `p1-burst.json`, `p1-burst.metrics`, `p1-restart.metrics`, `p1-replacement.json`, `p2-scores.json`, `p2-placement.json`, `p2.metrics`, `synthetic-profile.json`, `extender-final.log`를 포함한다. 임시 폴더의 kubeconfig는 접속 정보이므로 커밋하지 않는다. 클러스터 삭제로 테스트 장부 볼륨은 제거했으며 팀·VM의 기존 장부는 변경하지 않았다.

### 남은 범위

이 결과는 스케줄링·영속 복구 기능 검증이다. 실제 GPU/device plugin/시분할 할당, 모델 로딩과 CUDA OOM, VRAM 오차 및 TPOT 예측 정확도, 팀 저장소의 장애 복구와 G9 처리 지연 평가는 남아 있다. race detector는 아래 후속 검사에서 통과했다. 첫 P1 burst에서 Bind 6회 중 5회만 100ms 이하였고 1회는 250ms 초과·1초 이하였다. 작은 표본이므로 P95나 G9 통과로 판정하지 않으며 실제 평가 환경에서 측정해야 한다.

## Linux race detector 검사 (2026-11-10)

Docker Desktop의 Linux/amd64 컨테이너에서 Go 1.26.2, GCC 12.2.0, CGO_ENABLED=1로 실행했다. Windows의 32비트 MinGW는 변경하지 않았다. 저장소를 `/workspace`에 읽기 전용으로 연결하고 `/workspace/Extender`에서 다음 명령을 수행했다.

```bash
CGO_ENABLED=1 GOMAXPROCS=2 go test -race -p 1 -count=1 -timeout=10m -v ./...
```

- 상위 테스트 28개 PASS, subprocess 도우미 TestCrashWriter 1개 SKIP, 패키지 결과 PASS·exit=0·6.983초.
- 도우미는 TestLedgerSurvivesAbruptExit가 같은 race 계측 실행 파일의 별도 프로세스로 호출한다.
- 동시 스케줄러 재시도, 동시 Bind, API 응답 유실, 영속 장부·재기동 복구, 프로파일 갱신을 포함했다. 데이터 레이스 보고는 없었다.
- 최초 이미지 빌드에서는 배포용 `.dockerignore`가 테스트 파일을 제외하여 `[no test files]`가 출력됐다. 이를 통과 근거로 사용하지 않고, 테스트와 Contracts를 포함한 실제 저장소 마운트로 재실행한 위 결과를 사용했다.

검사용 이미지는 golang:1.26.2-bookworm 기반 `gpu-extender:race-check`이며 실행 컨테이너에는 CPU 2개·메모리 3g 상한을 적용하고 종료 후 자동 제거했다. 원본 로그는 로컬 작업공간의 `tmp/extender-race-check.log`에 보관했다. 실행된 테스트 경로에서 레이스가 검출되지 않았다는 결과이며, 모든 실행 순서에 대한 무경합 증명이나 처리 지연 평가를 의미하지 않는다. GPU·팀 클러스터 통합 검증 범위는 그대로 남아 있다.

## 팀 클러스터 GHCR 배포와 단독 검증 (2026-11-19)

이슈 #5에서 인프라가 준비한 ServiceAccount와 RBAC, local PV를 사용했다. gpu-3070의 PVC gpu-extender-ledger는 Bound였다. 이슈 #6의 GHCR 방식으로 dowon03 계정에서 이미지를 게시했다. 익명 GHCR 접근은 HTTP 401로 거부됐으며, team-sched의 gpu-extender-ghcr Secret으로 노드 다운로드에 성공했다. 토큰 값은 결과 파일에 기록하지 않았다.

초기화 Job과 Extender Deployment에 같은 다이제스트를 사용했다.

```text
ghcr.io/dowon03/gpu-extender@sha256:8829a1253914ef35950f870cff946d57bfc96cc4c9fdfc0159060911f68c6b43
```

실제 GTX 1660 SUPER에 맞춰 GPU 라벨 해석, 프로파일 검증 및 JSON 스키마에 gtx1660super를 추가했다. 빌드와 전체 go test -race가 통과했다. 샘플 표 사본에 합성 행을 추가했으며 값은 VRAM 2250 MiB, TPS 60, TPOT 160ms, ctx 4096, 동거자 없음이다. 실측 표는 이후 서빙·프로파일러 통합에서 적용한다.

팀용 YAML 사본에서는 인프라 소유 PV·ServiceAccount·RBAC 정의를 제외했다. 초기화 Job과 Extender를 gpu-3070에 고정하고 UID/GID 65532를 유지했다. 실험용 스케줄러에는 비루트 실행, 권한 상승 금지, capabilities ALL 제거와 RuntimeDefault seccomp를 추가해 restricted PodSecurity 경고를 해소했다.

| 검증 | 관측 결과 |
|---|---|
| GHCR 배포 | gpu-3070에서 다이제스트 이미지 다운로드 성공 |
| 장부 초기화 | Bound PVC에 초기화 Job Complete, UID 65532로 장부 생성 |
| 기동 | Extender와 baseline/P1/P2 스케줄러 Deployment 각각 1/1 Ready |
| 비교용 프로필 | sched-b1/b2/b3로 요청한 더미 GPU Pod 각각 Running |
| P1 용량 제한 | 9개 제출, 7 Running·2 Pending; 3070 3개·3050 2개·1660 SUPER 2개 |
| VRAM 거부 | 3050/1660 SUPER 후보의 GPU 슬롯이 남아 있어도 VRAM 부족으로 탈락한 FailedScheduling 이벤트 확인. 별도 후보의 GPU 슬롯 부족도 이벤트에 구분돼 기록됨 |
| 재시작 복구 | Extender Pod UID 교체 후 confirmed 7개, 장부 3070=6732·3050=4316·1660 SUPER=4500 MiB 복원 |
| 반환과 재배치 | Running Pod 1개 정상 삭제 후 대기 Pod가 같은 노드에 배치, 총 Running 7개 유지 |
| P2 | 첫 Pod gpu-3070, 두 번째 Pod gpu-3050; 실제 스케줄러 Prioritize 2회, 오류 0 |
| 종료 정리 | exp 테스트 Pod 모두 정상 삭제, 활성 장부 지표 행 없음, storage_errors=0·ready=1 확인 |

더미 Pod는 busybox sleep으로 GPU 1칸을 실제 요청했다. B1/B2/B3 검증은 스케줄러 이름별 기동·배치 확인이며 B2 인프라 슬롯 전환과 B3 VRAM 요청 비교 평가는 별도다. 저장 노드 재부팅이나 전원 장애는 이번 검증 범위 밖이다.

검증 종료 후 합성 표가 실험에 사용되지 않도록 이번에 올린 Extender와 baseline/P1/P2 Deployment 4개를 replicas=0으로 내렸다. PVC, 장부 파일, 초기화 Job, ConfigMap, 다운로드용 Secret과 GHCR 이미지는 유지했다. 다음 실행에서는 장부를 재초기화하지 않고 같은 ledger-id와 PVC를 사용한다. 실제 모델·실측 프로파일·VRAM/OOM/TPOT 정확도 및 G9 P95 평가는 통합 단계에 남아 있다.

로컬 증거는 작업공간 tmp/team-extender-deploy의 image-digest.txt, p1-burst.json, p1-burst.metrics, p1-restart.metrics, p1-replacement.json, p2-placement.json, p2.metrics, empty-ledger.metrics, extender-final.log에 보존했다. 실행 스크립트는 tmp/team-extender-check.py다.

### 커밋 전 재검토의 중간 배포안

팀에서 검증한 YAML의 수정 사항을 저장소에서 재현하도록 deploy/team/render.py를 추가했다. 기본 템플릿에서 PVC·초기화 Job·Service·Deployment와 스케줄러 설정을 생성하며, 인프라 소유 PV·계정·RBAC은 포함하지 않는다. 다이제스트와 pull Secret, 저장 노드 값을 적용한다. 검증한 스케줄러의 보안 설정도 원본 템플릿에 반영했다. 생성 결과 10개 리소스가 실제 사용한 팀용 사본과 일치함을 대조하고 서버 dry-run으로 재확인했다. 태그만 지정한 입력은 생성 전에 거부했다.

이 생성 스크립트 방식은 아래 최종 배포 구성에서 원본 YAML 직접 적용으로 대체했다.

현재 3종 GPU의 라벨이 프로파일 키로 변환되고 해당 VRAM 행을 조회할 수 있는 회귀 검사를 추가했다. 11/21 재검토에서 공유 Contracts의 gtx1660super 추가안을 제외하고, 이후 사용자 요청으로 Extender 내부의 1660 SUPER 호환 처리도 제거했다. 기존 11/19 검증 결과는 당시 이미지로 실행한 이력이다. 현재 지원 범위는 RTX 3070, RTX 3050 6GB, GTX 1050 Ti다.

재검토 후 Linux/amd64·Go 1.26.2에서 전체 go test -race가 통과했다. 상위 테스트 29개와 subprocess 도우미 1개로 구성되며 도우미는 부모 테스트에서 실행한다. go vet -p 1 ./...도 exit=0이었다. 원본 샘플과 팀 검증용 합성 표는 변경한 JSON 스키마를 통과했고, 변경 문서의 로컬 링크와 git diff --check를 확인했다. 서버 dry-run 후 Deployment 4개의 replicas=0이 유지됨을 확인했다.

## 최신 main 통합 전 대조 (2026-11-21)

기준은 main의 26d31be6560dd7b7ae4130050f737ebc4a98b8e8이다. 미커밋 스케줄러 변경을 보존하며 작업 브랜치를 이 커밋까지 fast-forward했다. v1 프로파일 원본은 수정하지 않았다. 아래 검사는 로컬에서 수행했으며 exp의 기존 Pod나 노드 설정을 변경하지 않았다.

- v1 표 157행은 JSON 스키마와 중복 행·양수 성능값 검사를 통과했다. 그중 성능값이 있는 4096 컨텍스트 121행은 신규·동거 Pod의 TPOT와 RTX 3070 단독 기준을 포함한 P2 순위 계산을 모두 통과했다.
- Profiler의 실제 모델 템플릿 3개는 `-m`, `-c`, GPU 요청 1개가 Extender에서 해석되고, 3 GPU 각각의 VRAM 프로파일과 연결됐다. 추가된 `--cache-ram 0`은 기존 파서와 호환됐다.
- TestPublishedProfileAndServingTemplates를 추가해 최신 main의 실제 표와 템플릿을 대상으로 위 인터페이스를 회귀 검사한다. 검토 사본에 현재 Extender 소스를 대입한 전체 race 테스트와 go vet가 통과했다.
- 최신 Profiler 테스트는 14개 중 13개 통과, 로컬 Go 실행 파일 부재로 파서 검사 1개가 skip이었다. 해당 실제 표 파서·순위 계산은 Linux Go 검사에서 별도로 통과했다. Harness 테스트는 37개 모두 통과했다. 최초 샌드박스 실행에서는 로컬 HTTP 서버 접근이 WinError 10013으로 실패했으며, 네트워크가 허용된 실행에서 다시 통과한 결과를 사용했다.
- B3는 최신 main에 따라 `fdda.io/vram-mib`를 사용한다. k3d 광고·조회, Contracts와 상세 설계의 이름 및 B3 실행 전후 자원 apply/remove 절차를 최신 main과 동기화했다. 이 변경으로 P1/P2의 GPU 자원 이름 `nvidia.com/gpu`는 바뀌지 않는다.

### 평가·통합 담당과 확인할 항목

확인 시점의 main에는 다음 범위가 남아 있다. 서빙·프로파일러와 하네스 구현은 이번 검토에서 직접 수정하지 않았다.

| 확인 항목 | main의 현재 코드와 영향 |
|---|---|
| B2·B3 템플릿과 전환 | Profiler/model-*.yaml에는 공통 서빙 템플릿만 있다. Harness는 외부 템플릿을 읽지만 B2 affinity/분산, B3 자원 요청과 노드 전환 스크립트를 자동으로 연결하지 않는다. 평가 담당이 공지의 템플릿 연결 작업을 마무리해야 한다. |
| S1 OOM 판정 | Harness/k3d_deploy.py의 measurements에서 cuda_oom은 null로 초기화되고 실측 집계가 없다. deploy-s1은 120초 안의 Running/Ready 배치를 확인한다. 공지의 OOM 0건 판정에는 컨테이너 상태·로그에 대한 별도 수집 또는 담당자의 명시적인 확인이 필요하다. |
| 회차 전환과 장부 | 하네스는 API에서 해당 회차 Pod가 삭제됐는지를 확인한다. P1/P2는 그 뒤 Extender의 활성 장부도 비어야 다음 회차로 넘어갈 수 있다. API 삭제만 확인되면 종료 불확실 예약이 남을 수 있으므로 Extender 지표도 대조한다. |
| 실험 메타데이터·지표 | 하네스는 profile_sha256을 남기지만 Extender 이미지 다이제스트와 드라이버·k3s 버전 기록, Extender P95·GPU 이용률 수집은 아직 연결되지 않았다. data/README.md의 결과 조건과 맞춰 평가 담당이 수집한다. |

프로파일은 11/21 커밋을 v1으로 고정하며 12/6까지 보완 사항은 별도로 기록한다. 이번 검토 결과로 표를 다시 생성하거나 값을 변경하지 않았다. 실제 모델 응답·CUDA OOM·지연·GPU 이용률 평가는 통합 실행에서 확인한다.

### 1660 SUPER 지원 제거 (2026-11-21)

사용자 요청에 따라 노드 라벨 해석과 프로파일 파서의 gtx1660super 허용을 제거했다. 현재 지원하는 키는 Contracts와 동일한 rtx3070, rtx3050-6g, gtx1050ti다. 기존 기종의 라벨·행 연결과 레거시 노드·프로파일 거부 검사, v1의 모든 성능 조합·서빙 템플릿 검사를 포함해 전체 race 테스트와 go vet가 통과했다.

정리한 이미지 integration-20261121을 GHCR에 게시했다. 새 다이제스트는 `ghcr.io/dowon03/gpu-extender@sha256:9e9c3aff76901ddd57b936aeba71ea0ae6fecddfb25ef7e26e12f2f7edb3605e`다. 팀 배포 안내와 로컬 생성 YAML을 이 값으로 갱신했다. 조회 시 exp에 기존 Pending 실험 Pod가 남아 있어, 팀의 회차 사이 이미지 교체 규칙에 따라 실제 Deployment의 참조 변경은 대기한다. 11/19 검증 이력과 당시 이미지 다이제스트는 보존한다. v1 프로파일 내용은 유지한다.

### 최종 배포 구성

사용자 검토에 따라 Extender/deploy의 원본 YAML을 팀 클러스터에 직접 적용하도록 정리했다. extender.yaml에는 Service·Deployment, ledger-storage.yaml에는 PVC를 남겼다. 초기화 Job과 Deployment에 새 GHCR 다이제스트, gpu-extender-ghcr Secret, 저장 노드 gpu-3070을 직접 지정했다. 계정·RBAC과 PV는 인프라의 Deploy/rbac 및 Deploy/storage 정의를 사용한다. 중복 scheduler-rbac.yaml과 team/render.py·team/README.md는 제거했다.

현재 배포 경로와 기존 설치·최초 설치의 순서는 Extender/deploy/README.md 한 곳에 있다. 기존 설치에서는 초기화 Job을 반복하지 않고 Extender와 실험용 스케줄러 4개 YAML을 개별 적용한다. 원본 10개 리소스가 이전 팀용 사본과 일치하고 이미지·Secret·노드가 지정돼 있음을 확인했다. 기존 Deployment·PVC의 서버 dry-run이 통과했고 초기화 Job은 검증용 이름으로 server dry-run create를 통과했다. 문서 링크와 git diff --check도 통과했다. 실제 클러스터 배포는 통합 실행 때 진행한다.

## 2026-11-21 race detector 검증

Windows에서 64비트 MinGW-w64 gcc 16.1.0(x86_64-ucrt-posix-seh)과 Go 1.26.3으로 `CGO_ENABLED=1 go test -race -count=1 ./...`를 실행해 통과했다. 데이터 경합 보고는 없었다. `go vet ./...`도 통과했다. 2026-11-10 Linux 컨테이너 race 검사에 더해 Windows 네이티브 환경에서도 확인한 결과다.

## 2026-11-21 팀 클러스터 실 GPU 검증

team-sched의 gpu-extender, scheduler-p1, scheduler-p2를 replicas 1로 올려 검증하고, 끝난 뒤 원래대로 0으로 되돌렸다. 검증 전후로 exp 네임스페이스에 다른 실험 파드가 없음을 확인했다. 실제 llama.cpp 파드(`ghcr.io/ggml-org/llama.cpp:server-cuda`, Contracts 인자, `-c 4096`, model-store 읽기 전용, `nvidia.com/gpu: 1`)를 exp에 만들었다. 노드는 gpu-3070(8192), gpu-3050(6144), gpu-1050ti(4096 MiB)이고 시분할 replicas는 4다. 노드 라벨은 GFD의 `nvidia.com/gpu.product`, `nvidia.com/gpu.memory`를 사용했다.

### P1 실제 GPU 자원 요청 경로

| 항목 | 관측 결과 |
|---|---|
| qwen2.5-3b 5개 일괄 제출 | 5개 모두 Running(3070 2, 3050 2, 1050ti 1). Filter 5회, Bind 5회 |
| 추가 2개 제출 | 6번째는 3070에 배치, 7번째는 세 노드 모두 VRAM 예산 초과로 Pending |
| 장부 대 NVML | 장부 3070 6732, 3050 4316, 1050ti 2114 MiB. NVML 3070 전체 사용량 6751 MiB |
| 예측 VRAM 오차 | 프로세스별 NVML 2244 / 2158 / 2114 MiB가 프로파일 vram_mib와 일치(오차 0 MiB) |
| 기타 | lock_expirations 0, storage_errors 0, profile_fallback 0, 삭제 후 장부 행 제거 |

### TPOT 예측 오차

Profiler와 같은 조건(파드마다 동시 요청 4개, 60초, n_predict 128, ignore_eos, cache_prompt false, 같은 프롬프트)으로 같은 노드의 파드 전체에 동시에 부하를 걸었다. 기준값은 서버 timings.predicted_per_token_ms의 P95다.

| 구성 (qwen2.5-3b) | 프로파일 TPOT | 실측 P95 | 오차 |
|---|---|---|---|
| gtx1050ti 단독 | 54.3 ms | 53.8 ms | -0.9% |
| rtx3050-6g, 3b 동거 1 | 48.6 ms | 43.3 ms | -10.9% |
| rtx3070, 3b 동거 2 | 29.1 ms | 27.3~27.6 ms | -5.2~-6.2% |

세 경우 모두 프로파일 값이 실측보다 크거나 같아 SLO 판단은 보수적인 쪽이다. 각 구성은 1회 측정이다.

### P2 TPOT 100ms 초과에 따른 선택 역전

프로파일로 구성을 골랐다. 1050ti에 0.5b 2개, 3050에 0.5b 1개를 sched-p2와 nodeSelector로 먼저 배치한 뒤, 3070을 nodeAffinity로 제외하고 3b 1개를 sched-p2로 제출했다. 프로파일 계산상 1050ti는 손실 1.087이지만 3b의 TPOT 107.5 ms로 위반 1건, 3050은 손실 1.106이고 위반 0건이다. 손실만 보면 1050ti가 우선이지만, 위반 수가 먼저 비교되므로 3050이 선택돼야 한다.

결과는 gpu-3050에 배치됐다. Prioritize 1회, 오류 0회였고 장부 3050은 2710 MiB(552+2158)였다. 노드별 점수는 로그에 남지 않으므로, 역전 여부는 위 프로파일 계산과 배치 결과로 판단했다. 1050ti에 실제로 넣었을 때의 TPOT는 측정하지 않았다. VRAM 사용률 동률 해소는 클러스터에서 재현하지 않았다.

## 2026-11-22 실제 GPU 통합 검증 (축소 S1, ignorable:false, G9)

관리자 PC에서 관리자 kubeconfig로 실행했다(docs/cluster-access.md). 코드는 main 689f1cc(축소 S1 --run-config 반영)다. 시작 상태는 B1(4/4/4), `fdda.io/vram-mib` 광고 없음, exp 파드 0개, 활성 장부 지표 행 없음, ready=1이다. 실행 전 gpu-extender Deployment의 이미지를 저장소 매니페스트의 `sha256:9e9c3aff…`로 교체했다. 기존 `8829a125…`에서 바꿨고, exp가 비어 있는 회차 사이에 교체했다. gpu-extender, scheduler-p1, scheduler-p2는 replicas 1로 올렸다.

`real_gpu_reduced_s1.ps1`의 단계와 통과 기준을 그대로 차례로 실행했다. 회차 사이 장부 확인을 대화형 입력 대신 지표 조회로 했기 때문이다. 결과는 `Harness/outputs/real-reduced-s1-20261122184437`에 있다.

| 단계 | 결과 |
|---|---|
| 사전 점검 | 통과(api_identity system:admin, GPU 슬롯 4/4/4, exp 0) |
| 0.5B 단일 파드 | gpu-3050 Ready, /completion HTTP 200(51 ms), cleanup verified_absent |
| P1 (sched-p1) | 7/7 Ready, oom_evidence.complete=true, cuda_oom=0, cleanup verified_absent. capacity 거절 노드 2회 |
| P2 (sched-p2) | 7/7 Ready, oom_evidence.complete=true, cuda_oom=0, cleanup verified_absent |
| 회차 후 장부 | 매 회차 뒤 활성 VRAM·장부 항목 지표 행 없음, storage_errors 0, lock_expirations 0 |

### ignorable:false

P1과 P2 사이에 gpu-extender를 replicas 0으로 내렸다. 이 상태에서 sched-p1으로 0.5B 파드 1개를 제출했다. 파드는 Pending으로 남았고, FailedScheduling 이벤트에는 `/p1/filter` connection refused가 기록됐다. 기본 노드로 우회 배치되지 않았다. Extender를 다시 올려 Ready가 된 뒤 8초 후 gpu-3050에 배치됐고, 다시 2.5초 뒤 Ready가 됐다. 이때 Filter 1회, Bind 1회가 기록됐다. 파드를 지운 뒤 활성 장부 행이 없음을 확인했다.

### G9 처리 시간

각 회차 전후의 `extender_processing_seconds` 히스토그램 차이로 계산했다. 버킷 상한값을 쓴 값이다. 재시작으로 카운터가 초기화되므로 P2는 재시작 후 기준값부터 계산했다.

| 회차 | Filter P95 | Prioritize P95 | Bind P95 | Bind 분포 |
|---|---|---|---|---|
| P1 | ≤5 ms (n=7) | – | ≤1 s (n=7) | 5회 ≤25 ms, 2회 250 ms 초과·1 s 이하 |
| P2 | ≤1 ms (n=7) | ≤1 ms (n=5) | ≤1 s (n=7) | 5회 ≤25 ms, 2회 250 ms 초과·1 s 이하 |

Filter와 Prioritize는 G9 기준인 100 ms 이하다. Bind는 두 회차 모두 7회 중 2회가 250 ms를 넘었다. Bind 합계는 P1 1.207 s, P2 0.816 s이고, 이 2회의 평균은 각각 약 0.59 s, 0.40 s다. 따라서 P95 기준으로 Bind는 G9를 충족하지 못한다. 이 지표는 락 대기를 제외한 값이다. Filter의 락 대기 누적은 P1 0.397 s, P2 0.392 s였다. Bind 지연에는 API 서버 바인딩 호출과 장부 쓰기가 포함되며, 원인 분석은 Extender 담당 몫으로 남긴다.

종료 후 exp 파드 0개를 확인했고, gpu-extender와 scheduler-p1·p2를 replicas 0으로 되돌렸다.

## 2026-11-22 API 클라이언트 처리량 설정 (issue #10)

실제 GPU 축소 S1에서 보고된 Bind 지연에 대응해, API 클라이언트 생성 전에 QPS 50·Burst 100을 지정했다. Pod 조회와 Bind가 공유하는 client-go의 기본 요청 제한으로 연속 배치가 지연되는 것을 줄이기 위한 변경이다. 배치 판단, 예약·복구 절차와 동결된 v1 프로파일은 변경하지 않았다.

원격 클러스터는 실험 기간 중 접근이 어려워 이번 작업에서는 배포와 재측정을 진행하지 않는다. 새 이미지 적용은 회차 사이에 exp Pod와 활성 장부 점유가 비었음을 확인한 뒤 수행하며, 기존 장부와 ledger-id를 유지하고 초기화 Job을 재실행하지 않는다. 이후 축소 S1 P1·P2 각각에 대해 7/7 Ready, CUDA OOM 0, 정리 완료와 Bind P95 100ms 이하를 다시 확인해야 한다. 메트릭은 회차 전후 차이로 비교하며 누적값을 새 회차 결과로 사용하지 않는다.
Linux 컨테이너에서 전체 go test -race -p 1 -count=1 -timeout=10m ./...가 통과했고, Docker 엔진 재시작 후 단독으로 실행한 go vet -p 1 ./...도 종료 코드 0으로 통과했다.

새 이미지 api-qps-20261122를 GHCR에 게시하고 실행 인자 출력을 확인했다. Extender와 최초 초기화 Job, 배포 안내의 이미지 참조를 ghcr.io/dowon03/gpu-extender@sha256:428305972b0551616ed4816e442600172d0b4e8d6b76f033b0a63156e374263e 로 갱신했다. 실제 클러스터 리소스는 변경하지 않았다.

### 클러스터 적용과 재측정 (2026-11-22, 관리자 PC)

적용 전 exp 파드 0개, 활성 장부 지표 행 없음, B1(4/4/4)이고 `fdda.io/vram-mib` 광고가 없음을 확인했다. 이 상태에서 Extender/deploy/extender.yaml만 적용했다. 차이는 이미지(`9e9c3aff…` → `42830597…`)와 replicas뿐이었다. 기존 장부와 ledger-id는 유지했고 ledger-init은 실행하지 않았다. 실행 중인 파드의 imageID가 새 다이제스트와 같고, 재기동 후 ready=1, storage_errors 0임을 확인했다. 이어 scheduler-p1·p2를 replicas 1로 올리고, 지난번과 같은 방식으로 축소 S1 P1·P2를 실행했다. 결과는 `Harness/outputs/real-reduced-s1-20261122204827`에 있다.

| 회차 | 결과 | Bind P95 (n=7) | Bind 합계 | Filter P95 | Scheduled 간격 (1→7번째) |
|---|---|---|---|---|---|
| P1 | 7/7 Ready, cuda_oom 0, verified_absent | ≤25 ms | 0.133 s | ≤5 ms | 118 ms (약 20 ms 간격) |
| P2 | 7/7 Ready, cuda_oom 0, verified_absent | ≤25 ms | 0.127 s | ≤1 ms | 122 ms (약 20 ms 간격) |

P2의 Prioritize P95는 1 ms 이하(n=5)였다. P95는 회차 전후 `extender_processing_seconds` 히스토그램의 차이에서 버킷 상한값으로 구했다. 이전에는 7회 중 2회가 250 ms~1 s였는데, 이번에는 두 회차 모두 7회 전부 25 ms 버킷 안에 들어 G9 기준(100 ms 이하)을 충족했다. events.json의 Scheduled 시각을 보면, 이전에 6·7번째 파드가 +400 ms, +800~1200 ms에 배치되던 지연이 없어지고 7개가 거의 연속으로 배치됐다. 각 회차 뒤 활성 장부 행 없음, lock_expirations 0, storage_errors 0을 확인했다.

종료 후 exp 파드 0개를 확인했고, gpu-extender와 scheduler-p1·p2를 replicas 0으로 되돌렸다.

## 2026-11-23 S3·S5 Extender 로컬 검증

로컬 k3d에서 QPS 조정 이미지와 v1 프로파일을 사용했다. P1·P2 각각 모의 RTX 3050 6GB 노드에 3B 인자를 가진 더미 파드를 제출하고, 스케줄러 이벤트와 SQLite 장부를 대조했다.

| 항목 | P1·P2 관측 결과 |
|---|---|
| S5 정확한 행 (32768) | Bind 후 UID당 3174 MiB를 기록했다. 두 번째 32K 파드는 여유분을 포함한 요구량 6604 MiB가 예산 5888 MiB를 초과해 Filter에서 제외됐다. |
| S5 보간 (6144) | 모의 예산 2322 MiB에서 요구량 2360 MiB로 Filter가 제외했다. 원래 예산을 복원한 뒤 Bind에 성공했고 장부에는 2232 MiB를 기록했다. |
| S3 반복 교체 | 구성별 3회 교체했다. 종료 지연 구간에서 기존 UID의 확정 점유가 유지되고 대기 파드는 미배치 상태였다. 종료 후 기존 UID가 해제되고 대기 파드가 같은 노드에 배치됐다. |
| S3 최종 정리 | 구성별 시험 UID 5개가 모두 released 상태였다. exp 파드와 활성 장부 지표가 없고 저장 오류는 0이었다. |

프로파일 계산, 종료 증거가 불확실할 때의 점유 유지, 재시작 시 예약 복원, 장부 트랜잭션 실패 시 API Bind 차단을 다루는 기존 Go 테스트 4개를 race detector와 함께 다시 실행해 통과했다. 이번 k3d 시험은 모의 GPU의 배치와 장부 경로를 확인했다.
