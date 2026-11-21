# 비교용 스케줄러·P1·P2 배포 검토본

Extender와 실험용 스케줄러의 배포 구성이다. 로컬 k3s VM·k3d 검증 후, 2026-11-19 팀 클러스터에서 GHCR 이미지, 인프라 계정·RBAC·local PV, GPU 자원을 요청하는 더미 Pod로 배치와 재시작 복구를 확인했다. 팀용 설정은 [팀 배포 절차](team/README.md)로 생성하며, 적용 차이와 실제 모델·성능 평가의 남은 범위는 [검증 기록](../docs/VALIDATION.md)을 따른다.

## 현재 팀 클러스터에 배포할 때

**인프라 담당과 스케줄러 담당 모두 [팀 클러스터 배포 안내](team/README.md)의 생성·적용 명령을 사용한다.** 이슈 #5에서 준비된 PV·계정·RBAC을 사용하며, 원본 YAML은 팀용 파일을 생성하는 템플릿이다.

아래의 영속 장부 첫 설치와 전체 원본 적용 명령은 별도 클러스터에 저장소·RBAC부터 새로 준비할 때 사용한다. 현재 팀의 통합 테스트에서는 팀 안내의 **기존 설치의 통합 배포** 절차로 진행한다. 원본 파일을 손으로 교체하거나 원본 폴더 전체를 일괄 적용하는 단계는 없다.

## 사전 조건

이슈 #5·#6의 팀 클러스터에서는 기존 PV·계정·RBAC을 사용하는 [팀 배포 절차](team/README.md)를 따른다. 아래 전체 매니페스트 적용 순서는 저장소와 RBAC을 직접 준비하는 초기 설치용이다.

- `team-sched`, `exp` 네임스페이스와 GPU 시분할 replicas 4가 준비되어 있어야 한다.
- 영속 장부의 호스트 디렉터리와 PV/PVC가 준비되어 있어야 한다. 아래 첫 설치 절차를 따른다.
- 실제 노드에 `nvidia.com/gpu.product`, `nvidia.com/gpu.memory` 라벨이 있어야 한다.
- P1·P2 실험 파드는 Contracts의 모델 인자와 `nvidia.com/gpu: 1` 자원 요청을 사용한다. 각각 `sched-p1`, `sched-p2`를 지정한다.
- GPU 노드는 실험 전용으로 운영하고 exp 밖의 GPU 작업을 동시에 실행하지 않는다.
- 실험은 한 번에 한 구성만 실행한다. 회차 사이에 `exp`와 활성 장부 점유를 모두 비운다. 불확실한 종료의 점유는 [수동 확인·해제](../docs/RECOVERY.md#수동-확인과-해제) 후 진행하며, DB를 다시 초기화하지 않는다. Extender는 `exp`만 감시한다.
- 실측 프로파일의 VRAM 및 P2 성능값이 실험 조합을 포함하는지 먼저 확인한다. 샘플 값은 기능 확인용이다.
- `gpu-extender:review`는 로컬 검토용 이미지명이다. 이슈 #6의 팀 배포 방식은 스케줄러 담당 계정의 GHCR을 사용하며, 초기화 Job과 Deployment의 이미지를 같은 `ghcr.io/dowon03/gpu-extender@sha256:...`로 고정한다. 비공개 이미지에는 `team-sched`의 다운로드용 Secret을 두 Pod 템플릿의 `imagePullSecrets`로 연결한다.
- kube-scheduler 이미지는 로컬 VM에서 확인한 `v1.36.5`로 기재했다. 팀 API 서버 버전에 맞춰 확인한다.
- 노드나 파드 접근을 제한하는 NetworkPolicy가 있으면 스케줄러→Extender:8080, 두 구성요소→API 서버, DNS 통신을 인프라 담당과 확인한다.

## 이미지

저장소 루트에서 실행한다.

```bash
docker build -t gpu-extender:review -f Extender/Dockerfile Extender
```

Extender는 하나의 장부와 락을 사용하므로 replicas 1과 Recreate 전략을 사용한다. ledger-storage.yaml, ledger-init.yaml, extender.yaml의 REPLACE_STORAGE_NODE를 같은 실제 노드명으로 바꾸고, init Job과 Deployment에 같은 이미지 경로를 넣는다. 실험 실행 중의 Extender 또는 스케줄러 교체는 회차 사이로 미룬다.

## 영속 장부 첫 설치

저장 노드에서 장부 전용 디렉터리를 준비한다. 기존 데이터 디렉터리를 재사용하거나 소유권을 일괄 변경하지 않는다.

```bash
sudo install -d -o 65532 -g 65532 -m 0700 /var/lib/gpu-extender
```

네임스페이스가 준비된 클러스터에서 PV/PVC를 적용한다. 저장 경로·노드·Retain 정책을 인프라 담당과 확인한다. local PV는 해당 노드의 디스크가 유지되는 장애만 복구한다.

```bash
kubectl apply -f Extender/deploy/ledger-storage.yaml

# 설치별 고유 식별자를 한 번 생성한다. 같은 설치에서 다시 생성하지 않는다.
LEDGER_ID=$(python3 -c 'import uuid; print(uuid.uuid4())')
kubectl -n team-sched create configmap gpu-extender-ledger-settings \
  --from-literal=ledger-id="$LEDGER_ID"

kubectl apply -f Extender/deploy/ledger-init.yaml
kubectl -n team-sched wait --for=condition=complete \
  job/gpu-extender-ledger-init --timeout=120s
```

init Job은 기존 DB를 덮어쓰지 않는다. 이후 재시작·업데이트에서는 이 초기화 절차를 반복하지 않는다. 장부 식별자 설정을 장부와 독립적으로 보존하고, 장부가 없어졌을 때 초기화로 우회하지 않는다. DB 소유권 잠금은 같은 볼륨을 사용하는 중복 실행을 차단하며 노드 분리 상황의 fencing을 대신하지 않는다.

## 적용 순서

아래 명령은 인프라 담당이 네임스페이스, 권한, 이미지 경로를 확인한 뒤 실행한다. 저장소 루트를 작업 디렉터리로 사용한다.

```bash
# 현재 클러스터 확인
kubectl config current-context

# 기존 인프라 정의에 이미 있는 권한은 담당자와 diff 후 적용
kubectl diff -f Extender/deploy/scheduler-rbac.yaml
kubectl apply -f Extender/deploy/scheduler-rbac.yaml

# 실제 표로 경로를 지정한다. 개발 확인용은 Contracts/sample_profile.json 사용.
kubectl -n team-sched create configmap gpu-profile \
  --from-file=profile.json=data/profiles/profile.json \
  --dry-run=client -o yaml | kubectl apply -f -

kubectl apply -f Extender/deploy/extender.yaml
kubectl -n team-sched rollout status deployment/gpu-extender --timeout=120s

kubectl apply -f Extender/deploy/scheduler-baselines.yaml
kubectl apply -f Extender/deploy/scheduler-p1.yaml
kubectl apply -f Extender/deploy/scheduler-p2.yaml
kubectl -n team-sched rollout status deployment/scheduler-baselines --timeout=120s
kubectl -n team-sched rollout status deployment/scheduler-p1 --timeout=120s
kubectl -n team-sched rollout status deployment/scheduler-p2 --timeout=120s
```

Extender는 Pod의 ServiceAccount를 사용한다. kubeconfig와 개인 토큰을 이미지나 ConfigMap에 넣지 않는다. 스케줄러 권한은 저장소의 `docs/cluster-access.md` 1.6 정의를 재사용했다.

P1·P2 매니페스트에는 `managedResources`가 있으므로 GPU를 요청하지 않는 더미 파드는 Extender 호출 검증에 사용할 수 없다. 로컬 VM 검증은 이 조건을 생략한 테스트용 설정을 사용했다. 이후 k3d에서는 이 설정을 유지하고 가짜 GPU 확장 자원을 광고한 뒤 `nvidia.com/gpu: 1`을 요청하는 더미 파드로 호출·배치를 확인했다. 실제 device plugin과 GPU 할당은 별도 검증 대상이다.

## 프로파일 갱신

ConfigMap을 같은 명령으로 갱신하면 파일이 투영된 후 애플리케이션이 약 2초 간격으로 확인한다. Kubernetes의 볼륨 반영 시간은 별도로 소요된다. `subPath` 마운트를 사용하면 파일 갱신이 전달되지 않는다.

- 잘못된 표는 거부하고 마지막 정상 표를 유지한다.
- 정상 표는 장부가 비어 있고 Filter–Bind 락이 풀렸을 때 적용한다.
- `kubectl -n team-sched logs deployment/gpu-extender`에서 갱신 로그를 확인한다.
- API 호출이 성공해도 내용 오류로 애플리케이션에서 거부될 수 있다. 적용 로그와 실제 조회 결과를 확인한다.

ConfigMap 동작 근거는 [Kubernetes 볼륨 문서](https://kubernetes.io/docs/concepts/storage/volumes/)와 [ConfigMap 갱신 예제](https://kubernetes.io/docs/tutorials/configuration/updating-configuration-via-a-configmap/)를 따른다.

## 지표와 평가 연결

```bash
kubectl -n team-sched port-forward service/gpu-extender 18080:8080
# 다른 터미널
curl http://127.0.0.1:18080/metrics
```

처리 시간 histogram은 락 대기를 제외한다. `extender_processing_seconds_count`로 동사별 호출 수를 확인한다. `extender_prioritize_errors_total`, `extender_profile_fallback_total`, `extender_lock_expirations_total`도 함께 기록한다. 처리 시간 histogram의 0.1초 버킷으로 G9 임계값을 확인하고, 정밀한 P95 보고에 필요한 측정 해상도는 평가 담당과 맞춘다. 스케줄러 측 왕복 지연은 호출 측에서 별도 수집한다.

## 복구 구현과 남은 검증

- F의 Bind 직전 재검사·영속 예약, 스케줄러 재시도 시 예약 재사용·노드 제한, 초기 복구, 장기 미해결 경고와 수동 해제를 구현했다. [실행·운영 안내](../docs/RECOVERY.md)를 따른다.
- 수동 해제는 Extender가 정지된 상태에서 같은 영속 볼륨을 연결한 관리 실행으로 수행한다. 로컬 VM에서 비루트 관리 Pod의 보류·CRI 확인 후 해제·tombstone·감사 기록을 검증했다. 팀 볼륨과 운영 권한에서는 별도로 확인한다.
- 강제 삭제로 API에서 사라진 UID도 영속 장부에 남긴다. 실제 컨테이너 종료 확인은 인프라 담당에게 의존하며 API NotFound만으로 해제하지 않는다.
- 자동 장애 전환은 제공하지 않는다. 저장 노드 단절 시 이전 활성 인스턴스의 종료와 저장소 복구를 확인한 뒤 재개한다.
- 새 SQLite 저장 비용을 포함한 처리 지연, 실제 GPU의 VRAM 오차·CUDA OOM·TPOT 예측 정확도는 실제 저장소와 GPU에서 검증한다.

## 비교용 스케줄러 A

`scheduler-baselines.yaml`은 Extender 없이 sched-b1·sched-b2·sched-b3를 제공한다. B1·B3는 기본 점수 설정이고 B2는 NodeResourcesFit LeastAllocated에 CPU·메모리·nvidia.com/gpu를 같은 가중치로 포함한다. B2 파드의 affinity/분산 템플릿·시분할 replicas 전환, B3 fdda.io/vram-mib 광고·요청은 기존 역할 분담대로 평가·인프라 담당과 연동한다.

복구는 kube-scheduler 재시도를 사용하며 Extender는 직접 Bind를 재전송하지 않는다. P2는 점수 계산이 불가능한 후보를 Filter에서 제외하고 Bind에서도 재확인한다.
