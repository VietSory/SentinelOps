# Render manifest EKS (offline)

Payment image evidence Job `review`: see [README.review.md](README.review.md).

Chạy trong bản sao repo đã `chown`, bằng `python:3.11-slim-bookworm`; cài package
repo trước. Không cần AWS CLI, Terraform, kubectl hoặc Docker socket trong
container. Chuẩn bị OpenAPI Kubernetes 1.36.0 trên máy có mạng một lần rồi
chuyển tệp vào môi trường render. Bộ kiểm tra xác minh SHA-256 mỗi lần chạy.

```bash
curl -fsSL --retry 3 https://raw.githubusercontent.com/kubernetes/kubernetes/v1.36.0/api/openapi-spec/swagger.json -o swagger-1.36.0.json
echo 'dcede2063da1d7ad62ecb5af8adb6d7fabd0b52385a7fa0048afb491dac90450  swagger-1.36.0.json' | sha256sum --check -
```

Trong môi trường offline, đặt đường dẫn tới bản sao hoặc truyền `--k8s-schema`.

```bash
export SENTINELOPS_K8S_136_SPEC="$PWD/swagger-1.36.0.json"
bash scripts/aws_demo/render_all.sh images.json terraform-outputs.json runtime.json
# Hoặc chọn thư mục MỚI cho lần render sau:
bash scripts/aws_demo/render_all.sh images.json terraform-outputs.json runtime.json \
  --output artifacts/aws-demo/k8s-next
```

- `images.json`: flat map bảy key như `k8s-images.example.json`; tất cả là
  registry digest. ECR application/control-plane phải khớp Terraform outputs.
  `push_images_ecr.py` chỉ xuất hai image: lấy `images.<key>.pinned` rồi bổ sung
  năm image phụ trợ. Docker image inspect JSON không dùng trực tiếp được.
  Khi bật `early_warning` trong runtime, thêm key `operator-ui` trỏ tới digest
  lớp React/API trong cùng ECR repo control-plane theo [REBUILD.md](REBUILD.md).
- Terraform outputs: JSON đã xuất sẵn theo định dạng `terraform output -json`,
  hoặc map giá trị trực tiếp. Ví dụ cấu trúc trong `k8s-terraform.example.json`.
  Lấy exporter role từ `collector_bindings.exporter_role_arn`, kiểm tra đối chiếu
  `workload_role_arns.telemetry-exporter`; không dùng reader role.
- `runtime.json`: theo `k8s-runtime.example.json`. `cluster_uid` là UID namespace
  `kube-system`, không phải EKS ARN/tên cluster. Namespace/deployment UID phải là
  UID thật của tài nguyên đang chạy, không tự tạo UUID. Health stream lấy từ
  health worker đã được chấp nhận; SHA-256 giả chỉ dành cho kiểm tra offline.
  Worker URL Kubernetes dùng Terraform endpoint, thêm port 443 khi chưa có.
  API cần OIDC HTTPS công khai; audience claim có thể `aud` hoặc `client_id`.
  `early_warning: true` cần model PVC/release và các output Terraform
  `edge_domain`, `edge_api_node_port`, `operator_oidc_binding`, `operator_login_domain`,
  `demo_alerts_topic_arn`. Lúc đó `30-api.yaml` cấp ConfigMap OIDC và NodePort
  cho `operator-ui` cùng pod/PVC với controller.

**Mọi digest/UID/OIDC trong example đều là dữ liệu thử; không apply kết quả thử.**
Pipeline từ chối ghi đè thư mục đích, render vào staging và chỉ xuất kết quả
khi toàn bộ YAML qua kiểm tra OpenAPI 1.36.0. Thiếu schema, sai checksum,
loại tài nguyên không xác định hoặc trường ngoài schema đều làm lệnh dừng.

## Thứ tự apply để operator thực hiện sau khi được phép

Không chạy các bước dưới đây trong tác vụ render này.

1. `00-namespaces.yaml`.
2. Tạo dependencies từ kênh cấp phát riêng: commerce Secret trong
   `sentinelops-b-actions` (`commerce-credentials`: `password`, `database-url`);
   bootstrap/migrate RDS; `control-runtime` trong **cả hai namespace** (worker
   cần `database-url` không chứa credential và `password` riêng);
   API action reader Secret riêng trong `sentinelops`; CA ConfigMap
   (`ca-bundle.crt`), các PVC `health-artifacts`, `incident-artifacts`,
   `deployment-change-artifacts`, `model-artifacts`, `remediation-artifacts` và
   `review-artifacts` trong `sentinelops-b-actions`.
   Renderer worker hiện cũng xuất remediation-controller (policy tắt mặc định):
   controller còn cần Secret `remediation-runtime` với `action-database-url`,
   `known-good-ledger-ref`, `approved-by` được cấp riêng. Pipeline không bật policy.
   Health worker, incident worker và controller cùng dùng PVC health. Khi có
   `workspace_binding`, renderer mặc định đặt cả ba trên cùng một node cho EBS
   ReadWriteOnce. Cần kiểm tra các volume cũ cùng AZ và node còn đủ tài nguyên.
   Nếu tất cả volume dùng chung đều hỗ trợ RWX, có thể đặt `colocate_rwo: false`
   trong runtime. Với bản không dùng workspace và có EBS chung, đặt `colocate_rwo: true`.
   Đối chiếu sáu tên claim với PVC đã cấp. Mẫu `artifact-pvcs-kms.yaml` có hậu tố
   `-kms` và không bao gồm PVC model. Không tạo PVC trống thay dữ liệu hiện có.
   Worker đã đặt `SSL_CERT_FILE`; API cần runtime TLS DSN/CA hợp lệ riêng.
3. `10-testbed.yaml`, chờ PostgreSQL và ba service, Prometheus/Jaeger sẵn sàng;
   Đợi `GET /ready` của Checkout trả 200 trước khi gửi giao dịch thử, kể cả
   khi port-forward đã kết nối. Port-forward có thể vào pod trước khi Payment
   và Inventory sẵn sàng. Xác minh một trace đi qua cả ba dịch vụ và metric
   tương ứng trong Prometheus trước khi mở demo. Dùng image Jaeger chính thức
   có `JAEGER_LISTEN_HOST=0.0.0.0` để Collector truy cập cổng 4317 nội bộ.

   `20-collector.yaml` sau khi role IRSA/log group/KMS đã tồn tại;
   Nếu có `workspace_binding`, dùng cấu hình demo đầy đủ ở [REBUILD.md](REBUILD.md#hai-workspace-trên-eks).
   Kiểm tra StorageClass và tạo `25-workspaces.yaml` trước `40-workers.yaml`.
   Trong pod `student-api`, container `education-traffic` chạy liên tục từ ConfigMap
   cùng tên. Mỗi giây nó gửi tối đa một GET cho từng đường dẫn nội bộ
   `/v1/student/courses`, `/v1/student/grades` và `/v1/tuition/estimate`.
   Trang môn học và ước tính học phí cùng truy vấn `/v1/courses`, nên API này
   nhận khoảng 120 yêu cầu/phút khi hệ thống khỏe. Không có POST đăng ký.
   Kiểm tra bằng `kubectl -n sentinelops-education logs deployment/student-api -c education-traffic --tail=6`.
   Mỗi khoảng 30 giây, log ghi số phản hồi theo mã HTTP hoặc loại lỗi.
   Lưu lượng giả lập được tính vào số liệu và trace của workspace dev.
   `30-api.yaml` cần OIDC, DB và Secret sẵn sàng.
   `35-traces.yaml` cùng lúc với API: cầu nối chỉ đọc `jaeger-grafana-compat`
   dịch Jaeger v3 sang JSON v1 cho các endpoint trace của API. Thiếu nó, trang
   RCA/Evidence báo trace không khả dụng (HTTP 503).
4. `50-traffic.yaml`: bắt đầu traffic trước health history. Deployment dùng image
   application đã có httpx/sentinelops, mount ConfigMap chứa đúng hàm `drive()`
   từ `scripts/run_s2_h4.py` và wrapper nhỏ. Không import/chạy harness kind/Docker,
   không cần scripts có sẵn trong image, không có service-account token.
   Mỗi entry chạy riêng, nominal 1 rps = 60 request/phút/service; Checkout còn
   tạo downstream traffic. Wrapper chấp nhận HTTP 5xx để tiếp tục quan sát lỗi,
   giữ kiểm tra trace/correlation; retry transport error sau 1 giây.
5. Ghi nhận UID thật sau bước 3. Render lại vào thư mục mới nếu UID thay đổi.
   Worker file chứa health, incident và remediation-controller: ở lần bootstrap đầu, operator tách
   resources health worker cùng shared ConfigMaps/RBAC từ `40-workers.yaml`,
   chạy health trước, lấy accepted stream, rồi
   render lại bằng stream/UID thật và apply đủ `40-workers.yaml`. Controller
   có RBAC patch đúng Payment Deployment nhưng policy vẫn tắt; không cấp ledger
   giả hay tự coi kết quả render là quyền hành động. Khi đã có
   accepted stream, apply nguyên file sau dependencies. Không dùng stream giả.
   Trên EKS, kubelet cấp token riêng cho `incident-worker` và `payment-rollback`
   qua projected volume chỉ đọc, thời hạn yêu cầu 1 giờ. Client đọc lại token cho
   mỗi yêu cầu, kể cả khi mở luồng log. Không cần tạo Secret quan sát thủ công.
   Khi nâng cấp, dùng image control-plane có client mới cùng manifest mới.
   Kiểm tra cả hai pod tiếp tục đọc được API sau khi kubelet đổi token.
   Thời hạn tài khoản PostgreSQL và phiên đăng nhập AWS vẫn độc lập.

## Giới hạn cần kiểm chứng sau deployment

- Không có load generator Deployment EKS liên tục trước thay đổi này. Driver
  `run_s2_h4.drive`, `run_g6_trial.resilient_traffic` và experiments runner là
  harness cục bộ/bounded. `experiments/traffic.py` là helpers, không phải CLI.
- 60/phút là tốc độ mục tiêu khi phản hồi đủ nhanh; driver gốc đợi request trước
  tick tiếp. Outage, latency >2 giây, pod restart/CPU throttling có thể làm số
  request quan sát được <30/bucket. Phải kiểm tra counter Prometheus thực tế
  (profile `prometheus-increase-60s-5s/v2`, full 60 giây, đủ warm-up), không lấy
  request `/health` hoặc số lượt attempted thay cho business request count.
- Collector AWS ở `sentinelops`, collector testbed ở `sentinelops-b-actions` là
  hai pipeline riêng. Testbed hiện export Prometheus/Jaeger nội bộ, **chưa gửi
  telemetry vào AWS collector**. NetworkPolicy AWS collector chỉ cho pod trong
  cùng namespace; muốn export AWS cần cấu hình routing/cross-namespace policy
  riêng đã review. Không thay collector nội bộ vì health worker cần v2 profile.
- Testbed PostgreSQL/Prometheus dùng emptyDir (mất dữ liệu khi thay Pod); dev bật
  fault injection Payment/Inventory. Manifest này dành cho demo, không production.
- Kubeconform chỉ xác nhận schema, không chứng minh image kéo được, IRSA trust,
  TLS/Secret, storage topology, network, OIDC, UID hay health/model acceptance.
  Không có model PVC/release trong pipeline mặc định; render không phê duyệt model,
  known-good image hay rollback. Controller policy luôn tắt trong wrapper này.
