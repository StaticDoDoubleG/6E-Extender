# 팀 클러스터 배포

이슈 #5에서 인프라 담당이 PV와 실행 계정·RBAC을 준비했고, 이슈 #6에서 GHCR 배포를 정했다. `render.py`는 저장소의 상위 YAML에서 팀에 필요한 리소스를 골라 배포 파일을 생성한다. 생성 결과에는 Extender Service와 Deployment, 장부 초기화 Job, PVC, 실험용 스케줄러 ConfigMap과 Deployment가 들어간다. 실행 계정은 기존 `gpu-extender`와 `exp-scheduler`를 참조한다.

**이 안내는 인프라 담당이 배포할 때도 동일하게 사용한다.** 배포 담당자가 아래 명령으로 생성해 적용하거나, 같은 커밋·다이제스트에서 생성한 파일을 전달받아 적용할 수 있다. 원본 `Extender/deploy/*.yaml`은 유지하고 `--output`으로 지정한 폴더의 파일을 적용한다. 스크립트는 파일만 생성하며 실제 반영은 kubectl 명령으로 수행한다.

## 배포 파일 생성

저장소 루트에서 실행한다. `--image`에는 게시한 이미지의 다이제스트를 지정한다. 노드의 이미지 캐시와 관계없이 초기화 Job과 Extender가 같은 빌드를 사용한다.

```powershell
python Extender/deploy/team/render.py --image ghcr.io/dowon03/gpu-extender@sha256:9e9c3aff76901ddd57b936aeba71ea0ae6fecddfb25ef7e26e12f2f7edb3605e --output ../tmp/team-extender-rendered
```

기본 저장 노드는 `gpu-3070`, 다운로드 Secret은 `team-sched/gpu-extender-ghcr`다. 변경 시 `--storage-node`, `--pull-secret`을 지정한다. 계정·RBAC은 `Deploy/rbac/extender-rbac.yaml`, PV와 노드 디렉터리는 `Deploy/storage/ledger-pv.yaml`을 기준으로 인프라 담당이 관리한다. 생성한 파일은 이 리소스들을 다시 적용하지 않는다.

## 기존 설치의 통합 배포

장부 초기화가 완료된 현재 팀 클러스터에서 사용하는 절차다. 실험 회차 사이에 기존 실험 Pod와 활성 장부 점유를 정리하고, 배포 담당자의 kubeconfig를 지정한다. 아래 예시는 저장소 루트의 PowerShell에서 실행하며 `$cfg`는 실제 설정 파일 경로로 바꾼다. 생성 명령을 먼저 실행해 두고 다음 네 파일을 적용한다.

```powershell
$cfg = 'C:\path\to\team-kubeconfig.yaml'
$generated = '../tmp/team-extender-rendered'

kubectl --kubeconfig "$cfg" -n team-sched get pvc gpu-extender-ledger
kubectl --kubeconfig "$cfg" -n team-sched get configmap gpu-extender-ledger-settings gpu-profile
kubectl --kubeconfig "$cfg" -n team-sched get secret gpu-extender-ghcr

kubectl --kubeconfig "$cfg" apply -f "$generated/extender.yaml"
kubectl --kubeconfig "$cfg" -n team-sched rollout status deployment/gpu-extender --timeout=120s

kubectl --kubeconfig "$cfg" apply -f "$generated/scheduler-baselines.yaml"
kubectl --kubeconfig "$cfg" apply -f "$generated/scheduler-p1.yaml"
kubectl --kubeconfig "$cfg" apply -f "$generated/scheduler-p2.yaml"
kubectl --kubeconfig "$cfg" -n team-sched rollout status deployment/scheduler-baselines --timeout=120s
kubectl --kubeconfig "$cfg" -n team-sched rollout status deployment/scheduler-p1 --timeout=120s
kubectl --kubeconfig "$cfg" -n team-sched rollout status deployment/scheduler-p2 --timeout=120s
```

기존 PVC가 `Bound`이고 필요한 ConfigMap과 Secret이 있는지 확인한다. 각 명령이 실패하면 원인을 확인한 뒤 다음 단계로 진행한다. 생성 폴더에는 최초 설치용 `ledger-init.yaml`도 있으므로 위 네 파일을 개별 적용한다. 기존 장부 파일과 ledger-id를 계속 사용한다.

## 처음 설치할 때의 적용 순서

모든 kubectl 명령에 팀 클러스터의 `--kubeconfig` 경로를 명시한다. 다음 순서는 [공통 안내](../README.md)의 초기 설치·프로파일 갱신 절차와 함께 사용한다.

1. PVC 파일을 적용하고 `Bound`를 확인한다. 같은 설치에서 이미 연결된 PVC는 유지한다.
2. `gpu-profile` ConfigMap에 사용할 프로파일을 넣는다. 합성 표는 더미 Pod 기능 검증에 사용한다. 실제 모델 실험에는 실측 표를 적용한다.
3. **처음 설치할 때만** 고유 ledger-id를 `gpu-extender-ledger-settings` ConfigMap에 저장하고 초기화 Job을 적용한다. Job의 `Complete`를 확인한다. 기존 설치에서는 같은 ID와 장부를 사용하며 초기화 Job을 다시 실행하지 않는다.
4. 생성한 `extender.yaml`을 적용하고 Deployment가 `Ready`인지 확인한다.
5. 생성한 `scheduler-baselines.yaml`, `scheduler-p1.yaml`, `scheduler-p2.yaml`을 적용하고 각각 rollout을 확인한다. 기존 인프라가 준비한 스케줄러 RBAC을 사용한다.
6. 실험 회차 사이에는 `exp`의 실험 Pod와 활성 장부 점유가 비었는지 확인하고 이미지와 프로파일을 교체한다. PVC와 장부 ID를 유지한다.

2026-11-19의 배포·배치·재시작 복구 검증은 검증 기록에 기재한 당시 이미지로 수행했다. 검증 종료 후 Deployment 4개는 replicas=0으로 정지했다. 위 예시 다이제스트는 11/21에 1660 SUPER 지원을 제거하고 race 테스트·go vet를 통과한 이미지다. 기존 exp Pod가 있어 클러스터 Deployment 이미지 교체는 대기 중이며, 다음 회차 시작 전 사용할 다이제스트를 적용한다. 초기화 Job은 이미 완료됐으므로 다시 실행하지 않는다. [검증 기록](../../docs/VALIDATION.md#팀-클러스터-ghcr-배포와-단독-검증-2026-11-19)을 확인한다.

2026-11-21 확인한 팀 노드는 `gpu-3070`, `gpu-3050`, `gpu-1050ti`이며 프로파일 키는 각각 `rtx3070`, `rtx3050-6g`, `gtx1050ti`다. GPU 메모리는 실제 노드의 `nvidia.com/gpu.memory` 라벨을 읽으며 1050 Ti는 4096 MiB다. 11/21 v1 표도 이 세 키를 사용하고, 해당 표를 `gpu-profile` ConfigMap에 적용했다. 현재 구현은 이 세 GPU를 지원한다.
