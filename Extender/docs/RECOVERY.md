# 영속 장부 실행과 장애 복구 검증

## 실행

Go 1.26 이상을 사용한다. SQLite 드라이버는 순수 Go 구현이며 CGO를 사용하지 않는다. 아래는 Linux VM에서 기존 소스를 갱신한 뒤 실행하는 예다.

```bash
cd ~/extender-p1-check/Extender
GOMAXPROCS=2 go test -p 1 ./...
GOMAXPROCS=2 go build -p 1 -o ../gpu-extender .
cd ..

mkdir -p state
# 설치별로 고유한 값을 정하고 이후 기동에도 같은 값을 사용한다.
export LEDGER_ID=local-vm-2026-11-10

# 첫 설치에서 한 번만 실행한다. 기존 파일을 덮어쓰지 않는다.
./gpu-extender -init-ledger -ledger state/ledger.db -ledger-id "$LEDGER_ID"

./gpu-extender \
  -listen 127.0.0.1:18080 \
  -namespace extender-p1-check \
  -profile Contracts/sample_profile.json \
  -ledger state/ledger.db -ledger-id "$LEDGER_ID"
```

같은 장부 경로와 기대 식별자를 다음 실행에도 명시한다. 식별자 파일을 장부와 함께 잘못된 볼륨에서 읽으면 오연결을 감지할 수 없으므로, 기대 식별자는 배포 설정에서 관리한다.

`-init-ledger` 없이 없는 파일을 열면 실패한다. 잘못된 식별자·스키마·무결성, 저장 오류, 활성 프로파일과 장부가 참조하는 프로파일 버전 불일치도 배치를 차단한다. 기존 메모리 구현에서 업그레이드하는 첫 실행은 실험 파드를 비우고 수행한다.

## 재시도와 지표

- Extender는 API Bind를 직접 재전송하지 않는다. kube-scheduler가 기본 배치 검사를 다시 거친 뒤 Filter·Bind를 재호출한다.
- `-recheck-interval=30s`, `-warn-after=1m`. 백그라운드는 API 조회와 상태 대조·경고만 수행한다.
- 미완료 예약을 점유하고 원래 노드로 제한한다. 재시도 횟수나 시간 경과만으로 해제하지 않는다.
- 이전 retry-base/retry-limit 옵션·자동 재전송 지표는 제거했다. 기존 JSON의 Attempts/NextAttempt 필드는 무시하며, 기존 needs_review·운영자 보류는 자동 해제하지 않는다.
- 503·통신·Bind 오류의 백오프와 Filter 후보 0개 뒤의 이벤트/주기 재평가를 구분한다. 내부 장부 변경이 스케줄러를 즉시 깨운다고 가정하지 않는다.
- API 오류는 Bind 실패 확정으로 해석하지 않는다. UID가 미배치이고 삭제 중이 아닌지 확인한 뒤 원래 노드에만 Bind한다.
- 동일 UID의 미완료 예약은 Filter 후보를 원래 노드로 제한한다. 다른 UID는 해당 공간을 점유로 계산한다.
- 실제 GPU 자원 요청이 있는 파드는 GPU allocatable 슬롯도 예약한다. 실험 노드를 전용으로 사용하고, 실험 네임스페이스 밖의 GPU 작업을 동시에 실행하지 않는다.
- 활성 점유가 남아 있으면 프로파일 갱신을 보류한다.
- P2는 대체값까지 성능을 계산할 수 없는 후보를 Filter에서 제외하고 Bind 직전에도 재검사한다. TPOT가 100 ms를 넘는 후보 자체를 금지하는 정책은 아니며, 그 값은 Prioritize의 순위에 반영한다.

온라인 조회는 `/metrics`와 로그를 사용한다.

```bash
curl --max-time 5 -fsS http://127.0.0.1:18080/metrics |
  grep -E 'extender_ready|extender_storage_errors|extender_ledger_entries|extender_unresolved_age|extender_initial_recovery'
```

복구 중 `/healthz`는 503이며 Filter·Bind도 일시 오류를 반환한다. 장부 병합 후 200으로 바뀐다. 실행 중 영속 저장 실패가 발생하면 준비 상태를 내리고 새 배치를 막는다. 파일·저장소 문제를 해결한 뒤 재시작해 복구한다.

## 수동 확인과 해제

관리 명령은 같은 장부 파일 소유권 잠금을 사용한다. 따라서 실행 중인 Extender를 먼저 정상 종료해야 한다. 관리자용 무인증 HTTP 해제 경로는 제공하지 않는다. 이 방식은 수동 처리 동안 전체 신규 배치를 잠시 중단하는 운영 선택이다.

```bash
# 서버를 종료한 뒤 기록 조회
./gpu-extender -ledger state/ledger.db -ledger-id "$LEDGER_ID" -list-ledger

# 실제 조회한 UID를 사용
./gpu-extender -ledger state/ledger.db -ledger-id "$LEDGER_ID" \
  -review-uid POD_UID -actor OPERATOR
```

이제 해당 UID는 영속적인 운영자 보류 상태다. 서버를 재개해도 그 UID에 대한 스케줄러의 새 Bind를 거부한다. 다른 UID는 정상 처리할 수 있다.

운영자는 같은 UID의 API 배치 상태와 노드의 실제 컨테이너를 확인한다. 미배치 파드가 남아 있으면 그 UID를 삭제해 늦은 Bind의 성공을 막는다. 이름으로 삭제하기 전에 UID를 재확인하고, 동시 재생성이 가능한 운영 도구에서는 삭제 UID 사전조건을 사용한다. 다른 UID의 파드는 별개다.

API 삭제와 실제 종료 확인이 모두 끝나면 서버가 정지된 상태에서 해제한다.

```bash
./gpu-extender -ledger state/ledger.db -ledger-id "$LEDGER_ID" \
  -release-uid POD_UID -actor OPERATOR \
  -termination-evidence "확인한 노드·컨테이너 UID·종료 근거"
```

명령은 보류 기록, 작업자, 종료 근거, API에서 원래 UID가 사라진 사실을 요구한다. API 오류나 원래 UID가 여전히 존재하면 거부한다. 실제 노드 종료 여부는 운영자의 확인·진술에 의존한다. 명령 자체가 컨테이너 런타임이나 GPU에 접속해 증명하지는 않는다.

해제 항목은 tombstone으로 남고 감사 이력도 같은 트랜잭션으로 저장한다. 늦은 이벤트가 점유를 되살리지 않도록 한다. 모든 상태 변경 이력은 SQLite의 `history` 테이블에 저장한다.

## 회차 전환과 백업 복원

회차 사이에는 실험 파드를 비우고 `/metrics`에서 활성 장부 점유가 없는지도 확인한다. API 삭제만으로 종료가 확정되지 않은 UID는 장부에 남을 수 있다. 해당 항목은 위 수동 확인·해제 절차로 정리한 뒤 다음 회차를 시작한다. released 이력은 남겨 두며 매 회차 DB를 초기화하지 않는다. 프로파일 교체도 활성 점유·진행 중 Bind·대기 게이트가 모두 없는 상태에서 이루어진다.

장부 식별자와 SQLite 무결성 검사는 잘못된 볼륨·손상 검출용이다. 동일 ID를 가진 오래된 정상 백업이 최신인지는 자동 판별하지 못한다. 백업을 복원했다면 서버를 정지한 상태에서 실제 점유와 대조하고 운영자가 재개한다.

## 로컬 검증

`go test ./...`에는 아래 검증이 포함된다.

- 별도 프로세스가 예약 커밋 후 강제 종료한 뒤 SQLite 기록과 파일 잠금 복구
- Bind 전 종료 후 스케줄러 재시도의 예약 재사용, API 응답 유실 후 실제 배정 대조
- 확정 배치 파드가 강제 삭제된 후 재시작해도 점유 보존
- 같은 UID 중복 요청·다른 노드 요청·용량 경쟁과 늦은 응답 처리
- 저장 실패·API 초기 조회 실패의 fail-closed와 HTTP 503
- 백그라운드 Bind 금지·반복 스케줄러 요청의 예약 유지·뒤늦은 배정 확인
- 합성 종료 상태의 점유 유지, P2 성능 누락 후보 제외와 Bind 재검사
- 수동 해제의 보류·삭제·종료 근거·감사 기록 조건
- 실제 client-go List/Watch/Get/Bind HTTP 경로와 SQLite를 사용한 서버 재시작

모의 API의 장애 테스트가 실제 VM과 저장 장치 검증을 대체하지는 않는다. 다음은 환경별 확인 항목이며, 로컬 VM에서 완료한 항목과 남은 팀·실제 GPU 검증은 [검증 기록](VALIDATION.md)에 구분했다.

1. 기존 P1·P2 더미 파드 시나리오를 새 실행 옵션으로 반복한다.
2. 파드가 배치된 상태에서 Extender만 재시작하고 같은 장부에서 점유 복원을 확인한다.
3. 테스트 전용 파드를 강제 삭제하고 실제 종료 확인 전 예약을 보존하는지 확인한다. 운영 워크로드를 장애 주입 대상으로 사용하지 않는다.
4. 테스트 전용 예약으로 운영자 보류·수동 해제·재시작 후 tombstone 유지를 확인한다.
5. 저장 볼륨의 호스트 재부팅 유지, 권한, 장부 식별자 오연결 차단을 확인한다.
6. 노드 단절 시 자동으로 대체 Extender를 활성화하지 않는 운영 전제를 확인한다.

새 SQLite 저장 비용이 처리 지연에 포함되므로 G9 목표는 실제 배포 저장소에서 다시 측정한다.
