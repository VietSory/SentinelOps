# Lane B v17 · Rehearsal ngày 8–9 (B-8)

**Trạng thái khi soạn, 30-11-2026: `NOT_RUN`.** Quy trình dành cho operator sau khi owner bàn giao release và testbed. Theo [ADR-021](../adr/ADR-021-lane-b-v17-preregistration.md), giữ baseline IF `de38fc6b` (`KEEP`) cho đến khi đủ các gate đổi release. Dùng [kế hoạch v17](../delivery/MODEL_BENCHMARK_V17_PLAN.md) và [bàn giao Lane B local](../delivery/MODEL_BENCHMARK_LANE_B_LOCAL.md) để đối chiếu các gate.

## 1. Điều kiện vào

- [ ] Freeze Lane B v17 đã được owner duyệt. Ghi SHA-256 đầy đủ của protocol và candidates, ID ứng viên, source Git SHA 40 ký tự và release ref/manifest SHA-256 đã chọn. Ghi quyết định sau các gate local Q-04..Q-06. Kết quả xếp hạng Alibaba là bằng chứng xếp hạng. Dùng telemetry riêng của testbed trong rehearsal.
- [ ] B-5 có xác nhận nguồn gốc của owner/người triển khai hoặc hồ sơ đáp ứng giấy phép. B-6 có receipt loader và parity score runtime/replay cho đúng ứng viên, release và image digest. B-7 có rollback release của model đã kiểm chứng (host release hoặc phương án thay thế được owner duyệt). Ghim ref và digest của cả release chạy thử và release rollback của model. Known-good image của Payment có ledger phê duyệt riêng.
- [ ] Owner bàn giao cụm kind riêng, database và các store riêng, runtime/API, UI, Prometheus, Grafana, collector, luồng traffic khỏe, health worker, incident consumer, risk worker và một controller. `Target` bắt buộc `sentinelops-b-actions/payment-service`, container `payment`, nên dùng namespace đó **trên cụm rehearsal riêng**. Ghim UID của `kube-system`, namespace và Deployment. Payment có một replica/pod, zero surge, không HPA, không pause. Dùng kubeconfig local được duyệt, CA và credential riêng cho runner, observer và controller. [Testbed local](LOCAL_TESTBED.md) · [Policy rollback, review và source binding](CONTROLLED_REMEDIATION.md).
- [ ] Ghim image runtime của control plane/workers, release ref, cấu hình model, policy, evidence profile và stream. API, risk worker và controller dùng release đã bàn giao. Ghim hash cấu hình và lưu bằng chứng release thực sự được load. `/ready` xác nhận model sẵn sàng, còn B-6 và receipt runtime xác nhận đúng model được load.
- [ ] Xác nhận controller của release có đường H4 hỗ trợ dispatch với căn cứ thực. `NativeH4Authority` trong mã soạn có nhánh `dispatch_authority=qualified` khi capture v6 có deployment-change, model sẵn sàng, IER bám đúng evidence và consumer bắt kịp health; mô tả đầu [Controlled remediation](CONTROLLED_REMEDIATION.md) vẫn nói chưa cấp authority. Kiểm trên đúng release và ghi kết quả. Incident worker cần `--kubernetes-config`, `--deployment-change-store` trỏ cùng change store của runner và model đã chọn. Controller dùng incident journal của rehearsal, policy do owner bật và kill switch dùng chung. Kiểm `READY`, policy đúng và kill switch không active trước T0. Chỉ định on-call có danh tính kiểm chứng được và sẵn sàng duyệt từng proposal, ở **mọi severity**.
- [ ] Notifier của release đã khởi động trước T0, dùng luồng gửi được owner duyệt và lưu receipt gửi thật trong `$DECISION_STORE/notifier`. Cần `early_warning`, `proposal_pending`, `outcome` của từng lượt. `scripts.run_notifier` ở mốc soạn chỉ gửi qua SNS khi cấu hình, còn chế độ tắt và receipt seed bị runner loại. Nếu môi trường chỉ local và chưa có cơ chế gửi được owner duyệt cho profile đó, đánh dấu `BLOCKED`.

### Cặp Payment image

Ghim hai digest lịch sử sau trong hồ sơ bàn giao và đối chiếu provenance/cache. Deploy và ledger phải dùng hai digest khác nhau trong cùng repository. Ghim thêm platform manifest và runtime `imageID` của đúng node khi dùng OCI index đa kiến trúc.

| Vai trò lịch sử | Digest đầy đủ |
| --- | --- |
| Known-good | `sha256:e520e70255f4763de7c7ad4bb9053452e5b93ec0716fc5a5e1ea7a24caabb28c` |
| Regression đổi bậc | `sha256:766dd5f5a32eba9950c4854451f6f6891483d82df735ac93c7046597af7584e0` |

Nguồn ghi `766dd5f5…` chờ 130 giây rồi thêm 950 ms, breach đầu sau 158,810 giây trong KB3. `check_demo_round` đòi `gradual-regression` với warning sau deploy và lead ít nhất 180 giây. Riêng cờ `--scenario` chỉ đặt tên trong receipt. Trước khi chạy bộ ba lượt, cần owner duyệt digest **gradual** có provenance, các tham số ramp thực của image và cùng repository với known-good được duyệt. Nếu cặp lịch sử là bắt buộc cho tập receipt B-8, báo `BLOCKED` để owner chốt đầu vào. Bất kỳ lượt abrupt riêng được duyệt chỉ ghi theo hợp đồng abrupt. [Handover KB3](../delivery/HANDOVER_2026-11-19.md) · [R0/R5](../delivery/DEMO_UPGRADE_SPEC.md) · [Bằng chứng lịch sử 29-11](../reports/aws-demo-20261129/README.md).

## 2. Ghim target, stream và known-good

Các lệnh dưới đây dành cho Bash với Python 3.11–3.12, `kind`, `kubectl`, `jq`, `psql` và `curl` sau khi testbed đã được bàn giao. Khai báo từ phiếu bàn giao các biến theo bảng. Dùng đường dẫn tuyệt đối cho store, credential và output. Giữ credential và thông tin kết nối ngoài thư mục evidence.

| Biến | Giá trị từ bàn giao |
| --- | --- |
| `CI_REPO`, `SOURCE_SHA`, `FREEZE_FILE`, `RELEASE_REF`, `MODEL_STORE` | Repo GitHub `OWNER/REPO`, Git SHA của release, manifest freeze đã xác minh, model release đã chọn và store |
| `KIND_NAME`, `KUBE_CONTEXT`, `KUBECONFIG_PATH`, `SERVER` | Tên cụm, context `kind-$KIND_NAME`, kubeconfig riêng và endpoint Kubernetes HTTPS loopback của đúng context |
| `EVIDENCE`, `TARGET`, `ENVIRONMENT`, `HEALTH_STREAM`, `HEALTH_POLICY`, `SOURCE_STORE` | Thư mục evidence mới, đường dẫn `target.json` mới trong đó, environment `local`, stream ID READY, policy và source store gốc |
| `REVIEW_STORE`, `KNOWN_GOOD_BY`, `KNOWN_GOOD_IMAGE`, `GRADUAL_IMAGE`, `IMAGE_PARAMS` | Review store riêng, approver được tin cậy, hai ref `repository@sha256:…` đã duyệt và JSON tham số `start_delay_s`, `ramp_s`, `max_ms` từ build receipt |
| `RUNNER_TOKEN_FILE`, `RUNNER_CA_FILE`, `OBSERVER_TOKEN_FILE`, `OBSERVER_CA_FILE` | Credential Kubernetes giới hạn đúng vai trò và target |
| `DECISION_STORE`, `CONTROLLER_STORE`, `CHANGE_STORE`, `KILL_SWITCH` | Store controller nhìn từ runner, path tương ứng nhìn từ pod controller, store deployment-change riêng và kill switch dùng chung |
| `SENTINELOPS_IMAGE_REVIEW_DATABASE_URL` | DSN loopback `127.0.0.1`, có port, user và password vào `sentinelops_control`, không query string. Dùng role SELECT riêng cho image review theo migration `006-quarantine-review.sql`. |
| `SENTINELOPS_ACTION_READ_DATABASE_URL` | DSN SELECT-only vào `sentinelops_control` với `sslmode=verify-full`. Role runner cần đọc action journal và bảng health/incident mà runner dùng, gồm checkpoint/step để đối chiếu ở dưới. Xác nhận grants đã bàn giao. |
| `PROM`, `API`, `GRAFANA`, `API_HEADER_FILE`, `OPERATOR_TOKEN_FILE` | Các URL của testbed, file riêng chứa header `Authorization: Bearer …` và file token để UI đọc |

```bash
set -euo pipefail
umask 077
test "$(git rev-parse HEAD)" = "$SOURCE_SHA"
test -z "$(git status --porcelain)"
test "$ENVIRONMENT" = local
mkdir "$EVIDENCE"
git rev-parse HEAD > "$EVIDENCE/source-sha.txt"
sha256sum "$FREEZE_FILE" "$HEALTH_POLICY" > "$EVIDENCE/input-sha256.txt"
printf '%s\n' "$RELEASE_REF" > "$EVIDENCE/model-release-ref.txt"

docker images --digests > "$EVIDENCE/docker-images.txt"
kind get clusters > "$EVIDENCE/kind-clusters.txt"
grep -Fx "$KIND_NAME" "$EVIDENCE/kind-clusters.txt"
test "$KUBE_CONTEXT" = "kind-$KIND_NAME"
k() { kubectl --kubeconfig "$KUBECONFIG_PATH" --context "$KUBE_CONTEXT" "$@"; }
ns=sentinelops-b-actions
test "$(k config view --minify -o jsonpath='{.clusters[0].cluster.server}')" = "$SERVER"
k -n "$ns" get deployment payment-service -o json | jq \
  '{metadata:{uid:.metadata.uid,generation:.metadata.generation},
    spec:{replicas:.spec.replicas,paused:.spec.paused,strategy:.spec.strategy,
      template:{spec:{containers:[.spec.template.spec.containers[] | {name,image}]}}},status}' \
  > "$EVIDENCE/payment-before.json"
k -n "$ns" get pods -o json | jq '[.items[] | {name:.metadata.name,uid:.metadata.uid,
  owners:.metadata.ownerReferences,containers:.status.containerStatuses}]' > "$EVIDENCE/pods-before.json"
k -n "$ns" get hpa -o json | jq '[.items[] | {name:.metadata.name,target:.spec.scaleTargetRef}]' \
  > "$EVIDENCE/hpa-before.json"
cluster_uid=$(k get namespace kube-system -o jsonpath='{.metadata.uid}')
namespace_uid=$(k get namespace "$ns" -o jsonpath='{.metadata.uid}')
deployment_uid=$(jq -er '.metadata.uid' "$EVIDENCE/payment-before.json")
jq -n --arg cluster "$cluster_uid" --arg ns "$ns" --arg nsuid "$namespace_uid" \
  --arg deployuid "$deployment_uid" \
  '{cluster_uid:$cluster,namespace:$ns,namespace_uid:$nsuid,deployment:"payment-service",
    deployment_uid:$deployuid,container:"payment"}' > "$TARGET"
test "$(jq -er '.spec.template.spec.containers[] | select(.name=="payment") | .image' \
  "$EVIDENCE/payment-before.json")" = "$KNOWN_GOOD_IMAGE"
test "$KNOWN_GOOD_IMAGE" != "$GRADUAL_IMAGE"
test "${KNOWN_GOOD_IMAGE%@*}" = "${GRADUAL_IMAGE%@*}"

export SENTINELOPS_IMAGE_REVIEW_DATABASE_URL SENTINELOPS_ACTION_READ_DATABASE_URL
psql "$SENTINELOPS_ACTION_READ_DATABASE_URL" -X -v ON_ERROR_STOP=1 \
  -v stream="$HEALTH_STREAM" > "$EVIDENCE/stream.txt" <<'SQL'
BEGIN READ ONLY;
SELECT h.stream_id, h.identity, h.last_bucket_end, h.last_batch_ref,
       c.consumer_id, s.bucket_end AS consumed_bucket_end
FROM sentinel_control.health_streams h
JOIN sentinel_control.incident_consumers c ON c.health_stream_id = h.stream_id
JOIN sentinel_control.incident_consumer_checkpoints p ON p.consumer_id = c.consumer_id
JOIN sentinel_control.incident_consumer_steps s
  ON s.consumer_id = p.consumer_id AND s.state_ref = p.last_state_ref
WHERE h.stream_id = :'stream' AND h.last_batch_ref IS NOT NULL;
COMMIT;
SQL
```

Kiểm đúng một stream/consumer của target đã bàn giao, watermark tiến khi đọc lại, source root/hash, environment, policy và evidence profile khớp. Đối chiếu `last_batch_ref` trong store gốc. Kiểm digest cache và sự có mặt trên node rehearsal hoặc trong registry được duyệt mà node đọc được. Đối chiếu pod UID, owner chain và `status.containerStatuses[].imageID` của Payment. Nếu nguồn chưa commit hoặc binding chưa khớp, dừng trước review.

Giữ Payment ở trạng thái khỏe để thu known-good. Chờ ít nhất ba bucket khỏe đầy đủ, có traffic và đã commit sau `open`. `complete` cần chạy trong hạn review 600 giây. Sau khi operator xem evidence và xác nhận physical binding, ghi ledger phê duyệt **trước** lần đổi image đầu tiên.

```bash
review=(python -m scripts.review_payment_image --target "$TARGET" --health-stream "$HEALTH_STREAM"
  --source-store "$SOURCE_STORE" --review-store "$REVIEW_STORE" --health-policy "$HEALTH_POLICY"
  --server "$SERVER" --ca-file "$OBSERVER_CA_FILE" --token-file "$OBSERVER_TOKEN_FILE")
"${review[@]}" open | tee "$EVIDENCE/known-good-open.json"
REVIEW_REF=$(jq -er '.review_ref' "$EVIDENCE/known-good-open.json")
# Đợi đủ bucket và watermark trước lệnh complete.
"${review[@]}" complete --review-ref "$REVIEW_REF" | tee "$EVIDENCE/known-good-evidence.json"
EVIDENCE_REF=$(jq -er 'select(.status=="AWAITING_OPERATOR_REVIEW") | .evidence_ref' \
  "$EVIDENCE/known-good-evidence.json")
# Chạy lệnh approve sau khi operator review evidence.
python -m scripts.approve_known_good --review-store "$REVIEW_STORE" --evidence-ref "$EVIDENCE_REF" \
  --approved-by "$KNOWN_GOOD_BY" --environment "$ENVIRONMENT" --confirm-operator-approval \
  | tee "$EVIDENCE/known-good-approval.json"
LEDGER_REF=$(jq -er '.ledger_ref' "$EVIDENCE/known-good-approval.json")
```

Controller và runner phải cùng dùng `LEDGER_REF` của ledger `approved-payment-images/v1` vừa duyệt, approver, stream, policy, source store và target UID. Owner xác nhận process API, risk worker, notifier và controller sẵn sàng trước khi bắt đầu baseline. [Luồng review và phê duyệt known-good](CONTROLLED_REMEDIATION.md#record-the-operators-known-good-approval).

## 3. Baseline khỏe và ba lượt cùng release

Giữ traffic bình thường liên tục ít nhất 60 phút sau warmup, ba service đều đủ traffic, đang có score và khỏe theo health ledger. Ghi UTC đầu/cuối, stream watermark và ảnh dashboard. Đọc readiness và chạy gate ngay trước T0 trên cùng Prometheus của runner. Mỗi service phải có episode max = 0, ít nhất 55 lần timestamp score đổi trong 60 phút, score cuối mới dưới 180 giây.

```bash
api_get() { curl -fsS -H "@$API_HEADER_FILE" "$API$1"; }
curl -fsS "$API/ready" > "$EVIDENCE/model-ready.json"
api_get /ready/incidents > "$EVIDENCE/incidents-ready.json"
api_get /ready/actions > "$EVIDENCE/actions-ready.json"
date -u +%FT%TZ > "$EVIDENCE/baseline-check-at.txt"
python -m scripts.check_risk_quiet --prometheus "$PROM" --minutes 60 \
  | tee "$EVIDENCE/risk-quiet.log"

ROUND_DIR="$EVIDENCE/rounds"
test ! -e "$ROUND_DIR"
test ! -e "$KILL_SWITCH"
python -u -m scripts.run_runbook_demo \
  --regression-image "$GRADUAL_IMAGE" --scenario gradual-regression --image-params "$IMAGE_PARAMS" \
  --rounds 3 --prometheus "$PROM" --require-quiet-baseline --output "$ROUND_DIR" \
  --target "$TARGET" --server "$SERVER" --token-file "$RUNNER_TOKEN_FILE" --ca-file "$RUNNER_CA_FILE" \
  --observer-token-file "$OBSERVER_TOKEN_FILE" --observer-ca-file "$OBSERVER_CA_FILE" \
  --health-stream "$HEALTH_STREAM" --health-policy "$HEALTH_POLICY" --environment "$ENVIRONMENT" \
  --source-store "$SOURCE_STORE" --review-store "$REVIEW_STORE" --store "$DECISION_STORE" \
  --deployment-change-store "$CHANGE_STORE" --ledger-ref "$LEDGER_REF" --approved-by "$KNOWN_GOOD_BY" \
  --controller-store "$CONTROLLER_STORE" --kill-switch "$KILL_SWITCH" \
  --timeout 1200 --poll-seconds 10 | tee "$EVIDENCE/runner.log"
```

Chạy một invocation cho cả ba lượt. Runner kiểm lại quiet gate, bắt đầu mỗi lượt từ known-good và chờ cooldown 600 giây sau mỗi lần phục hồi trước lượt kế tiếp. Giữ nguyên release, cấu hình, target UID, stream và cặp image cho cả ba. Dùng terminal thứ hai để thu bằng chứng khi proposal đang chờ. On-call đối chiếu proposal mới, incident/revision, RCA `as_of` và freshness của policy, UID và image, ledger và runbook. Ghi receipt chờ duyệt và dispatch count trước duyệt. Duyệt qua UI bằng danh tính on-call đã bàn giao hoặc chạy lệnh dự phòng sau trên đúng cụm. Dùng `PROPOSAL_ID` từ lượt đang chạy và `ONCALL` là danh tính của người trực tiếp xác nhận.

```bash
k -n "$ns" exec deploy/remediation-controller -- python -m scripts.approve_runbook \
  --store "$CONTROLLER_STORE" --proposal-id "$PROPOSAL_ID" --approved-by "$ONCALL" \
  --decision approve --reason 'on-call reviewed proposal' --confirm-oncall-approval
```

Giữ runner ở chế độ chờ on-call, bỏ `--approve-as`. Controller đọc approval rồi kiểm lại bằng chứng/policy trước dispatch. Trong khi chờ recovery hoặc khi có lỗi, giữ độc quyền điều khiển ở controller. Nếu runner lỗi, proposal obsolete/blocked, on-call từ chối hoặc rollout chưa phục hồi, dừng bộ ba, lưu log/ledger và báo owner ngay. Chỉ chuyển quyền khôi phục thủ công theo runbook khi owner đã xác minh runner dừng và không còn action đang thực thi. Gắn nhãn khôi phục thủ công trong báo cáo. Mọi retry dùng thư mục mới và baseline khỏe mới. [Xử lý lỗi và khôi phục](DEMO_FLOW.md#7-dọn-sau-demo-và-xác-nhận-hồi-phục).

## 4. Receipt và gate kết thúc

Giữ file gốc `1.json`–`3.json` (decision, change ref, ledger, action, journal và telemetry) và `round-1.json`–`round-3.json` (receipt v2). Trong từng lượt lưu thêm thời điểm UTC và ID kết nối các nguồn sau.

| Nguồn | Bằng chứng từng lượt |
| --- | --- |
| Kubernetes | Deployment UID/generation, desired digest, pod UID/owner và runtime imageID trước đổi, khi regression Ready và khi known-good Ready trở lại. Đối chiếu deployment-change và telemetry recovery refs. |
| API/ledger | IER và context ở revision proposal, proposal pending, approval với danh tính và thời điểm on-call, action ID/revision/outcome, dispatch count trước/sau và recovery evidence. Giữ response headers và body trong evidence có quyền đọc phù hợp. |
| UI | Ảnh warning, incident/revision và RCA Payment top 1, proposal pending trước duyệt, quyết định đã ghi và action recovered. Mở đúng incident của lượt tại `$API/ui/`. |
| Grafana/Prometheus | Ảnh dashboard risk và SLO cho cửa sổ UTC từng lượt, thấy warning trước breach, Payment Ready và telemetry khỏe lại. Lưu query/raw payload, stream và khoảng thời gian. Giữ receipt notifier của ba loại theo khóa warning/proposal/outcome. |
| Release | SHA-256 freeze/candidate, Git SHA, model release/digest, digest runtime và rollback, image đã quan sát, target và stream. Đối chiếu các giá trị này giữa cả ba lượt. |

Sau mỗi lượt có thể dùng `ROUND=1` (hoặc `2`, `3`) với đoạn Bash sau để tải lại snapshot đã ghim. Lưu thêm snapshot Payment/grafana **trong** các mốc nêu trên, vì ảnh sau cùng không phục dựng được mọi trạng thái trung gian.

```bash
receipt="$ROUND_DIR/$ROUND.json"
api_out="$EVIDENCE/api-$ROUND"
mkdir "$api_out"
id=$(jq -er '.decision.incident_id' "$receipt")
rev=$(jq -er '.decision.incident_revision' "$receipt")
proposal=$(jq -er '.decision.proposal_id' "$receipt")
action=$(jq -er '.action_id' "$receipt")
save_api() {
  curl -fsS -H "@$API_HEADER_FILE" -D "$api_out/$1.headers" \
    -o "$api_out/$1.json" "$API$2"
}
save_api incident "/v1/incidents/$id?revision=$rev"
save_api context "/v1/incidents/$id/context?revision=$rev"
save_api proposal "/v1/runbook-proposals/$proposal"
save_api actions "/v1/incidents/$id/actions?revision=$rev"
save_api action "/v1/actions/$action"
python -m scripts.check_operator_ui --base-url "$API" --incident-id "$id" \
  --token-file "$OPERATOR_TOKEN_FILE" --output "$EVIDENCE/ui-$ROUND"

# Chạy một lần cho cả bộ, sau lượt 3.
python -m scripts.check_grafana_dashboards --base-url "$GRAFANA" --output "$EVIDENCE/grafana.json"
python -m scripts.check_demo_round --require 3 \
  "$ROUND_DIR/round-1.json" "$ROUND_DIR/round-2.json" "$ROUND_DIR/round-3.json" \
  | tee "$EVIDENCE/demo-round-check.log"
```

Owner bàn giao `CI_RUN_ID` của workflow `.github/workflows/ci.yml` chạy trên **chính** `SOURCE_SHA`. Chờ kết thúc, lưu kết quả và kiểm các job áp dụng theo workflow, gồm các job native/UI khi thay đổi chạm các phần đó. Chỉ nhận skip đúng theo điều kiện workflow đã đối chiếu với thay đổi thực. [Workflow CI](../../.github/workflows/ci.yml).

```bash
gh run watch "$CI_RUN_ID" --repo "$CI_REPO" --interval 60 --exit-status
gh run view "$CI_RUN_ID" --repo "$CI_REPO" \
  --json databaseId,workflowName,headSha,status,conclusion,url,jobs > "$EVIDENCE/ci.json"
jq -e --arg sha "$SOURCE_SHA" \
  '.workflowName == "ci" and .headSha == $sha and .status == "completed" and .conclusion == "success"' \
  "$EVIDENCE/ci.json"
(cd "$EVIDENCE" && find . -type f ! -name SHA256SUMS -print0 | sort -z \
  | xargs -0 sha256sum > SHA256SUMS && sha256sum -c SHA256SUMS)
```

- **PASS** khi cả hai checker exit 0, đủ đúng ba receipt v2 gốc với cùng invocation và release, và đối chiếu API/UI/Grafana/Kubernetes/ledger và CI đúng SHA đều đạt. Mỗi lượt có warning lead ≥180 giây, breach trong `(0, 600]` giây tính từ deploy, RCA Payment top 1, proposal v2 không có `expires_at`, on-call duyệt trước đúng một dispatch, phase `recovered`, `telemetry_verified=true` và đủ ba loại notification. Checker JSON chưa kiểm thứ tự approval/dispatch, binding release hoặc UI/Grafana. Đối chiếu các mục đó với journal và receipt gốc.
- **FAIL** nếu đã chạy nhưng trượt một gate, chỉ có một phần bộ receipt, phải phục hồi thủ công hoặc evidence sai danh tính/SHA. Ghi lần thử, lý do và đầu ra thật. Trước khi có lần chạy hợp lệ, dùng **`NOT_RUN`/`BLOCKED`** và ghi điều kiện còn thiếu. Receipt demo mang `q09_eligible=false` theo runner.

## 5. Blocker tại mốc soạn

- Chưa có bộ bàn giao freeze/release, xác nhận B-5, receipt B-6/B-7 và CI kết thúc trên SHA release được chọn cho B-8.
- Cặp lịch sử đã xác định được digest đầy đủ. `766dd5f5…` là regression đổi bậc. Cần owner chốt cặp chạy gradual, nguồn image và tham số ghi vào receipt.
- Hai lệnh kiểm kê `wsl.exe -d Ubuntu -- docker images --digests` và `wsl.exe -d Ubuntu -- kind get clusters` cùng exit `1`, `Wsl/E_ACCESSDENIED`. Cache và cụm local chưa xác minh. Chưa có UID target, ledger, stream và ca trực được bàn giao cho B-8.
- Cần cơ chế gửi notification hợp lệ cho profile rehearsal. Cụm/namespace, quyền H4/controller và readiness cần được owner xác nhận trên release cụ thể trước T0.
