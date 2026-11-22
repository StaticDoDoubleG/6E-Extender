# 팀 클러스터의 Extender·스케줄러 배포

이 폴더의 YAML을 팀 클러스터에 직접 적용한다. 인프라 담당과 스케줄러 담당이 같은 파일과 순서를 사용한다. Extender 이미지와 저장 노드는 원본에 지정돼 있으며, 별도 생성 스크립트나 파일 교체 단계 없이 `kubectl apply -f`로 배포한다.

## 파일과 관리 범위

| 파일 | 적용할 리소스 |
|---|---|
| `extender.yaml` | Extender Service와 Deployment. 기존 `team-sched/gpu-extender` 계정 사용 |
| `ledger-storage.yaml` | 기존 `gpu-extender-ledger` PV에 연결하는 `team-sched` PVC |
| `ledger-init.yaml` | 최초 설치 때 SQLite 장부를 생성하는 Job |
| `scheduler-baselines.yaml` | 기존 `exp-scheduler` 계정을 사용하는 B1·B2·B3 스케줄러 |
| `scheduler-p1.yaml`, `scheduler-p2.yaml` | 기존 `exp-scheduler` 계정을 사용하는 P1·P2 스케줄러 |

PV·노드 디렉터리는 인프라의 [ledger-pv.yaml](../../Deploy/storage/ledger-pv.yaml), 계정·RBAC은 [extender-rbac.yaml](../../Deploy/rbac/extender-rbac.yaml)과 [scheduler-rbac.yaml](../../Deploy/rbac/scheduler-rbac.yaml)에서 관리한다. 이슈 #5에서 준비한 설정이다.

Extender와 초기화 Job은 다음 설정을 함께 사용한다.

- 이미지 `ghcr.io/dowon03/gpu-extender@sha256:428305972b0551616ed4816e442600172d0b4e8d6b76f033b0a63156e374263e`
- 저장 노드 `gpu-3070`, PVC `gpu-extender-ledger`
- 실행 UID/GID 및 fsGroup `65532`
- 이미지 다운로드 Secret `team-sched/gpu-extender-ghcr`
- 장부 ID ConfigMap `team-sched/gpu-extender-ledger-settings`

새 이미지를 배포할 때 두 파일의 `image:`를 같은 GHCR 다이제스트로 갱신하고 실험 메타데이터에도 기록한다. 현재 다이제스트는 11/22 QPS 50·Burst 100 반영본이며 race 테스트와 go vet를 통과했다. 실제 클러스터 배포와 축소 S1 P1·P2의 Bind P95 재측정은 아직 수행하지 않았다. 검증 기록의 11/19 팀 배치·복구 결과는 당시 이미지로 수행한 이력이다. [검증 기록](../docs/VALIDATION.md)을 확인한다.

## 기존 설치의 통합 배포

현재 팀 클러스터는 장부 초기화와 v1 프로파일 ConfigMap 적용이 완료된 상태다. 저장소 루트의 PowerShell에서 배포 담당자의 kubeconfig 경로를 지정하고 다음 순서로 적용한다. 각 명령이 실패하면 원인을 확인한 뒤 다음 단계로 진행한다.

실험 회차 사이에 `exp`의 실험 Pod와 Extender의 활성 장부 점유가 비었는지 확인한다. 인프라가 준비한 GPU 시분할·라벨을 사용하며, B2·B3 전환은 평가·인프라 담당이 관리한다. 기존 PVC가 `Bound`이고 필요한 실행 계정·ConfigMap·다운로드 Secret이 있는지 확인한다.

```powershell
$cfg = 'C:\path\to\team-kubeconfig.yaml'

kubectl --kubeconfig "$cfg" -n team-sched get serviceaccount gpu-extender exp-scheduler
kubectl --kubeconfig "$cfg" -n team-sched get pvc gpu-extender-ledger
kubectl --kubeconfig "$cfg" -n team-sched get configmap gpu-extender-ledger-settings gpu-profile
kubectl --kubeconfig "$cfg" -n team-sched get secret gpu-extender-ghcr

kubectl --kubeconfig "$cfg" apply -f Extender/deploy/extender.yaml
kubectl --kubeconfig "$cfg" -n team-sched rollout status deployment/gpu-extender --timeout=120s

kubectl --kubeconfig "$cfg" apply -f Extender/deploy/scheduler-baselines.yaml
kubectl --kubeconfig "$cfg" apply -f Extender/deploy/scheduler-p1.yaml
kubectl --kubeconfig "$cfg" apply -f Extender/deploy/scheduler-p2.yaml
kubectl --kubeconfig "$cfg" -n team-sched rollout status deployment/scheduler-baselines --timeout=120s
kubectl --kubeconfig "$cfg" -n team-sched rollout status deployment/scheduler-p1 --timeout=120s
kubectl --kubeconfig "$cfg" -n team-sched rollout status deployment/scheduler-p2 --timeout=120s
```

기존 설치에서는 장부 파일과 ledger-id를 계속 사용한다. `ledger-init.yaml`은 최초 설치용이므로 위 네 파일을 개별 적용한다.

Extender는 Pod의 ServiceAccount로 API를 호출한다. 개인 토큰은 이미지나 ConfigMap에 넣지 않는다. P1·P2의 실험 Pod는 `schedulerName`과 `nvidia.com/gpu: 1`을 지정한다. 실제 모델은 Contracts의 고정 인자와 v1을 측정한 모델·이미지를 사용한다.

## 최초 설치 때의 준비

이 절은 새로운 설치의 순서다. 인프라에서 PV·디렉터리·RBAC을 준비하고 team-sched에 다운로드 Secret을 만든 뒤 진행한다. local PV 디렉터리 `/var/lib/gpu-extender`는 UID/GID 65532가 쓸 수 있게 준비한다.

```powershell
kubectl --kubeconfig "$cfg" apply -f Extender/deploy/ledger-storage.yaml
kubectl --kubeconfig "$cfg" -n team-sched wait --for=jsonpath='{.status.phase}'=Bound pvc/gpu-extender-ledger --timeout=120s

$ledgerId = [guid]::NewGuid().ToString()
kubectl --kubeconfig "$cfg" -n team-sched create configmap gpu-extender-ledger-settings --from-literal=ledger-id="$ledgerId"

kubectl --kubeconfig "$cfg" -n team-sched create configmap gpu-profile --from-file=profile.json=data/profiles/profile.json
kubectl --kubeconfig "$cfg" apply -f Extender/deploy/ledger-init.yaml
kubectl --kubeconfig "$cfg" -n team-sched wait --for=condition=complete job/gpu-extender-ledger-init --timeout=120s
```

초기화 Job이 Complete가 되면 위 Extender와 스케줄러 적용 순서로 진행한다. 이후에는 같은 PVC와 ledger-id를 사용한다. PVC는 Retain PV에 연결되므로 실험 전환 때 삭제하지 않는다. 초기화 Job은 기존 DB를 덮어쓰지 않는다. DB가 사라졌다면 재초기화로 우회하지 않고 인프라 담당과 복구한다.

## 프로파일 갱신

11/21 확정한 v1은 공지에 따라 12/6 실험 종료까지 유지한다. 이후 승인된 표를 갱신할 때는 다음 명령을 사용한다.

```powershell
kubectl --kubeconfig "$cfg" -n team-sched create configmap gpu-profile --from-file=profile.json=data/profiles/profile.json --dry-run=client -o yaml | kubectl --kubeconfig "$cfg" apply -f -
```

ConfigMap 파일이 투영된 후 애플리케이션이 약 2초 간격으로 확인한다. Kubernetes의 볼륨 반영 시간은 별도로 소요된다. `subPath` 마운트를 사용하면 파일 갱신이 전달되지 않는다.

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
