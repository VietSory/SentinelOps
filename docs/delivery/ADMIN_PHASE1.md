# Hướng dẫn chạy Admin Phase 1 trên laptop

Tài liệu mô tả cách chạy cục bộ cấu hình **Admin `/v1/admin`**, **Dynamic SLO runtime**, giao diện **Admin / Operations**, **OTel Collector + Prometheus** và hai dịch vụ demo độc lập.

## 1. Dependency và thành phần

- **Python 3.11 hoặc 3.12** (`requires-python = ">=3.11,<3.13"` trong `pyproject.toml`), cài gói backend: `python -m pip install -e '.[dev]'`.
- **Node.js 20+ và npm** để build giao diện trong `web/`.
- **Docker + Docker Compose v2** để chạy `jaeger`, `otel-collector`, `prometheus` từ `docker-compose.yml`.
- Hai dịch vụ demo trong `scripts/admin_demo/` chỉ dùng thư viện chuẩn Python, không cần cài thêm gói.

## 2. OTel Collector, Prometheus và quy ước metric

Kiểm tra trước các cổng trên `127.0.0.1` chưa bị tiến trình khác chiếm (ví dụ `ss -ltn`), rồi bật đúng cấu hình trong repo (`observability/otel-collector-config.yaml` và `observability/prometheus.yml`):

```bash
docker compose up -d jaeger otel-collector prometheus
docker compose ps
```

`otel-collector` phụ thuộc `jaeger` trong `docker-compose.yml` nên cần bật cùng. Port mapping loopback:

| Dịch vụ | Port mapping | Vai trò |
| --- | --- | --- |
| `otel-collector` | `127.0.0.1:4317:4317` | OTLP/gRPC |
| `otel-collector` | `127.0.0.1:4318:4318` | OTLP/HTTP (`/v1/traces`, `/v1/metrics`) |
| `otel-collector` | `127.0.0.1:8889:8889` | Endpoint metrics Prometheus |
| `otel-collector` | `127.0.0.1:13133:13133` | Health check collector |
| `prometheus` | `127.0.0.1:9090:9090` | Scrape `otel-collector:8889` mỗi `5s`, `honor_labels: true` |
| `jaeger` | `127.0.0.1:16686:16686` | UI trace cục bộ |

*Lưu ý cổng:* Các dịch vụ khác trong `docker-compose.yml` cũng bind loopback (`grafana` `3000`, `postgres` `5432`, `checkout-service` `8001:8000`, `payment-service` `8002:8000`, `inventory-service` `8003:8000`). Nếu stack local khác đang chiếm cổng `9090`, `4317`, `4318`, `8889`, `13133` hoặc `16686`, hãy dừng stack đó trước hoặc chỉnh port tương ứng.

### Quy ước OTLP cumulative đầu vào và series xuất Prometheus

Pipeline `metrics` trong `observability/otel-collector-config.yaml` giữ `processors: []` để tránh gom batch làm lệch cửa sổ SLO 60 giây. Ứng dụng ngoài phải xuất **cumulative temporality** (mặc định của OTel SDK):

| Tên OTLP đầu vào | Kiểu / đơn vị | Tên series xuất Prometheus |
| --- | --- | --- |
| `sentinelops_http_requests` | Counter, `{request}` | `sentinelops_http_requests_total` |
| `sentinelops_http_request_duration_ms` | Histogram, `ms`, 19 bound `0..10000` + `+Inf` | `sentinelops_http_request_duration_ms_milliseconds_bucket` |
| `sentinelops_http_errors` (tùy chọn) | Counter, `{error}` | `sentinelops_http_errors_total` (truy vấn lỗi hiện lấy từ `sentinelops_http_requests_total{status_code=~"5[0-9][0-9]"}`) |

Nhãn bắt buộc trên **mỗi datapoint**:
- `service`: slug chữ thường, không thuộc 3 service lõi (`checkout-service`, `payment-service`, `inventory-service`).
- `method`: HTTP method chữ hoa.
- `route`: template bắt đầu bằng `/`, không chứa `/health`, `/ready`, `/metrics`, `/internal`, `__unmatched__`.
- `status_code`: mã HTTP dạng số (ví dụ `200`, `503`).

### Quy tắc `job` khi bật `honor_labels: true`

Đã xác minh với `otel-collector 0.162.0` và `prometheus 3.5.0`:
- Resource attribute `service.name` **phải trùng** nhãn datapoint `service`.
- Nếu đặt `service.namespace`, dùng giá trị `sentinelops`.
- Với `honor_labels: true`, series metric OTLP giữ nhãn `job` do collector xuất:
  - Không đặt `service.namespace` → `job="<service>"`.
  - Có đặt `service.namespace="sentinelops"` → `job="sentinelops/<service>"`.
- Chỉ metric `up` của Prometheus giữ `job="otel-collector"`.
- `PrometheusAdminTelemetry` từ chối `unknown_service:*`, `job` giả mạo, 3 service lõi, route probe/unmatched và nhãn ngoài quy ước.

## 3. Biến môi trường và phân quyền

### Biến môi trường FastAPI (`src/sentinelops/api_settings.py`)

| Biến | Mặc định | Yêu cầu |
| --- | --- | --- |
| `SENTINELOPS_ENV` | `local` | Static bearer token chỉ hợp lệ ở `local` hoặc `test` |
| `SENTINELOPS_ENABLE_ADMIN` | `false` | Đặt `true` để bật `/v1/admin/*`, `SENTINELOPS_ADMIN_UI_DIST` và Dynamic SLO runtime |
| `SENTINELOPS_ADMIN_DATABASE_PATH` | không đặt | Đường dẫn file SQLite cục bộ (không nhận `:memory:` hoặc URI `://`). Evaluator tự tạo `<stem>.slo.db` cùng thư mục |
| `SENTINELOPS_ADMIN_PROMETHEUS_URL` | không đặt | URL HTTP(S) sạch (không credential, query, fragment), ví dụ `http://127.0.0.1:9090` |
| `SENTINELOPS_ADMIN_UI_DIST` | không đặt | Đường dẫn thư mục build React cục bộ (ví dụ `web/dist`), chỉ dùng khi `SENTINELOPS_ENABLE_ADMIN=true` |
| `SENTINELOPS_ADMIN_TOKEN` | không đặt | Tối thiểu 32 ký tự, khác producer và operator |
| `SENTINELOPS_OPERATOR_TOKEN` | không đặt | Tối thiểu 32 ký tự, khác producer và admin |
| `SENTINELOPS_API_TOKEN` | không đặt | Tối thiểu 32 ký tự (producer), tùy chọn nếu chỉ thử Admin/Operations |

### Phân quyền

- **Admin** (`SENTINELOPS_ADMIN_TOKEN` hoặc OIDC `sentinelops/admin.write`): gọi `/v1/admin/*`. Token producer/operator bị từ chối `403`.
- **Operator** (`SENTINELOPS_OPERATOR_TOKEN` hoặc OIDC `sentinelops/incidents.read`): gọi `GET /v1/operations/external-incidents` và `GET /v1/operations/external-incidents/{incident_id}`. Ở chế độ static bearer (`manual`), thiếu/sai bearer hoặc dùng `SENTINELOPS_ADMIN_TOKEN` bị từ chối `401` (`unauthorized`), còn `SENTINELOPS_API_TOKEN` (producer) bị từ chối `403` (`operator_required`). Ở chế độ OIDC, token hợp lệ nhưng thiếu scope `sentinelops/incidents.read` bị từ chối `403` (`insufficient_scope`).
- **Producer** (`SENTINELOPS_API_TOKEN` hoặc OIDC `sentinelops/incidents.write`): không truy cập được Admin và `external-incidents`.
- **OIDC** (ngoài `local`/`test`, không trộn với static bearer token): cấu hình `SENTINELOPS_OIDC_ISSUER`, `SENTINELOPS_OIDC_AUDIENCE`, `SENTINELOPS_OIDC_JWKS_URL` và các scope `SENTINELOPS_OIDC_ADMIN_SCOPE`, `SENTINELOPS_OIDC_OPERATOR_SCOPE`, `SENTINELOPS_OIDC_PRODUCER_SCOPE`, `SENTINELOPS_OIDC_APPROVAL_SCOPE`.

### Cấp token cục bộ an toàn (không ghi đè token hiện có)

Sinh token vào thư mục quyền `0700` và file quyền `0600`. Lệnh dưới đây giữ nguyên file nếu đã tồn tại, không commit vào Git và không in token ra terminal:

```bash
TOKEN_DIR="$HOME/.config/sentinelops/admin-p1"
mkdir -p -m 700 "$TOKEN_DIR"
for name in admin-token operator-token; do
  target="$TOKEN_DIR/$name"
  if [ -f "$target" ]; then
    echo "Giữ nguyên token hiện có: $target"
  else
    (umask 077 && python3 -c 'import secrets; print(secrets.token_urlsafe(32))' > "$target")
    chmod 600 "$target"
    echo "Đã tạo token mới: $target"
  fi
done
```

Nạp vào shell chạy FastAPI:

```bash
export SENTINELOPS_ADMIN_TOKEN="$(cat "$HOME/.config/sentinelops/admin-p1/admin-token")"
export SENTINELOPS_OPERATOR_TOKEN="$(cat "$HOME/.config/sentinelops/admin-p1/operator-token")"
```

### Nhập token trên UI (không lưu vào trình duyệt)

Ở chế độ `manual`, ô nhập token trên `/ui/` và `/ui/admin/` là `type="password"` với `autoComplete="off"`. Sau khi bấm **Kết nối**, giao diện xóa ngay giá trị trong ô input và chỉ giữ token trong bộ nhớ tạm của phiên hiện tại — **không ghi vào `localStorage`, `sessionStorage` hay cookie**.

Vì vậy bạn cần nhập lại token khi:
- Tải lại trang.
- Chuyển giữa `/ui/` (dùng `SENTINELOPS_OPERATOR_TOKEN`) và `/ui/admin/` (dùng `SENTINELOPS_ADMIN_TOKEN`).
- Chủ động xoay/đổi token thủ công (cần khởi động lại FastAPI với biến môi trường mới rồi đăng nhập lại).

## 4. Build UI

`src/sentinelops/ui/routes.py` phục vụ `/ui/`, `/ui/admin/` và asset tại `/ui/assets/{name}`, nên cần truyền `VITE_BASE_PATH=/ui/` khi build:

```bash
cd web
npm ci
VITE_BASE_PATH=/ui/ npm run build
cd ..
```

Đầu ra mặc định nằm tại `web/dist`.

## 5. Chạy FastAPI thủ công

Từ thư mục gốc repo (đã kích hoạt venv có cài `.[dev]` và đã nạp 2 token ở mục 3):

```bash
export SENTINELOPS_ENV=local
export SENTINELOPS_ENABLE_ADMIN=true
export SENTINELOPS_ADMIN_DATABASE_PATH="$PWD/artifacts/admin-p1/admin.db"
export SENTINELOPS_ADMIN_PROMETHEUS_URL="http://127.0.0.1:9090"
export SENTINELOPS_ADMIN_UI_DIST="$PWD/web/dist"
python -m uvicorn sentinelops.main:app --host 127.0.0.1 --port 18000
```

Đường dẫn trên trình duyệt:
- Admin: `http://127.0.0.1:18000/ui/admin/`
- Operations: `http://127.0.0.1:18000/ui/`

## 6. Chạy 2 dịch vụ demo và kịch bản đo đầy đủ

Chi tiết gốc xem [`scripts/admin_demo/README.md`](../../scripts/admin_demo/README.md):

```bash
# Terminal A: student-api (mặc định 127.0.0.1:8101)
python3 -m scripts.admin_demo.student_api --host 127.0.0.1 --port 8101 --otlp-endpoint http://127.0.0.1:4318

# Terminal B: shipping-service (mặc định 127.0.0.1:8102)
python3 -m scripts.admin_demo.shipping_service --host 127.0.0.1 --port 8102 --otlp-endpoint http://127.0.0.1:4318
```

Có thể đặt `OTEL_EXPORTER_OTLP_ENDPOINT=http://127.0.0.1:4318` thay cho `--otlp-endpoint`.

### 6.1. Smoke check discovery (KHÔNG đủ 30 request/endpoint/phút)

Lệnh `--target both --count 30` chia ngẫu nhiên 30 request giữa `student-api` (2 route: `/v1/student/grades`, `/v1/student/courses`) và `shipping-service` (1 route: `/v1/shipping/quote`). Kết quả chỉ kiểm kết nối và discovery, **không đủ** ngưỡng `minimum_requests=30` cho từng endpoint trong 1 bucket `60s`:

```bash
python3 -m scripts.admin_demo.traffic --target both --count 30 --seed 42 \
  --student-url http://127.0.0.1:8101 --shipping-url http://127.0.0.1:8102
```

### 6.2. Sinh lưu lượng đều để `verify` trước khi đăng ký

Để tránh dồn request một lần hoặc dừng traffic trước khi `verify` chọn bucket, phát **lưu lượng đều mỗi 3 giây** qua trọn **1 bucket UTC hoàn chỉnh** (`[FULL_START, FULL_END)`) và giữ lưu lượng tiếp tục chạy cho tới khi qua watermark `30s` (+ scrape `5s`):
- `shipping-service`: `4` req / `3s` ≈ `80` req/phút vào `GET /v1/shipping/quote`.
- `student-api`: `6` req / `3s` ≈ `120` req/phút chia cho 2 route (≈ `60` req/phút/route).

```bash
START_TS="$(date -u +%s)"
FULL_START="$(( (START_TS / 60 + 1) * 60 ))"
FULL_END="$(( FULL_START + 60 ))"
VERIFY_AT="$(( FULL_END + 35 ))" # watermark 30s + scrape 5s

step=0
while [ "$(date -u +%s)" -lt "$VERIFY_AT" ]; do
  step=$((step + 1))
  python3 -m scripts.admin_demo.traffic --target shipping --count 4 --seed "$((10 + step))" \
    --shipping-url http://127.0.0.1:8102 --timeout 2.0 >/dev/null
  python3 -m scripts.admin_demo.traffic --target student --count 6 --seed "$((10 + step))" \
    --student-url http://127.0.0.1:8101 --timeout 2.0 >/dev/null
  sleep 3
done

# Gọi verify ngay khi lưu lượng vừa duy trì qua trọn [FULL_START, FULL_END) + watermark 30s
curl -sS -X POST http://127.0.0.1:18000/v1/admin/verify \
  -H "Authorization: Bearer $SENTINELOPS_ADMIN_TOKEN" \
  -H 'Content-Type: application/json' \
  -d '{"name": "shipping-service", "method": "GET", "route": "/v1/shipping/quote"}'
```

`FULL_START` luôn bắt đầu ở phút `:00` UTC kế tiếp nên lưu lượng đã chạy đều trước khi bucket mở. Nếu bấm **Verify** thủ công trên UI `/ui/admin/` thay vì chạy `curl` ngay trong block trên, đổi `VERIFY_AT="$(( FULL_END + 85 ))"` để giữ traffic ổn định trong lúc thao tác (trước khi `verify` chuyển sang phút kế tiếp).

Khi kết quả là `{"status": "ready", ...}`, đăng ký/bật `shipping-service` (`enabled: true`, `revision: 0` khi tạo mới) qua UI `/ui/admin/` hoặc `PUT /v1/admin/services/shipping-service`. `DynamicSloRuntime` **không hồi tố** bucket bắt đầu trước `history.at` của revision hiện tại.

### 6.3. Bật lỗi 503 trên `shipping-service` (giữ `student-api` chạy đều)

Tính ranh giới phút UTC sau khi bật lỗi (và sau `history.at`) để phủ trọn tối thiểu **2 bucket `60s` UTC hoàn chỉnh liên tiếp**, đồng thời giữ lưu lượng khỏe đều trên `student-api` để kiểm cách ly:

```bash
# Bật lỗi 503 chỉ trên shipping-service
curl -sS -X POST http://127.0.0.1:8102/_demo/fault \
  -H 'Content-Type: application/json' \
  -d '{"enabled": true, "error_rate": 1.0, "delay_ms": 0, "route": "/v1/shipping/quote"}'

# Phát lưu lượng đều 4 req/3s (shipping) và 6 req/3s (student) qua trọn 2 phút UTC + watermark
START_TS="$(date -u +%s)"
FULL_START="$(( (START_TS / 60 + 1) * 60 ))"
SECOND_FULL_END="$(( FULL_START + 120 ))"
STOP_AT="$(( SECOND_FULL_END + 35 ))" # watermark 30s + scrape 5s

step=0
while [ "$(date -u +%s)" -lt "$STOP_AT" ]; do
  step=$((step + 1))
  python3 -m scripts.admin_demo.traffic --target shipping --count 4 --seed "$((100 + step))" \
    --shipping-url http://127.0.0.1:8102 --timeout 2.0 >/dev/null
  python3 -m scripts.admin_demo.traffic --target student --count 6 --seed "$((100 + step))" \
    --student-url http://127.0.0.1:8101 --timeout 2.0 >/dev/null
  sleep 3
done

# Chờ thêm 1 chu kỳ poll mặc định của DynamicSloRuntime (30s + biên 5s)
sleep 35
```

Kiểm tra incident mở (chỉ có `shipping-service`, không có `student-api`):

```bash
curl -sS -H "Authorization: Bearer $SENTINELOPS_OPERATOR_TOKEN" \
  'http://127.0.0.1:18000/v1/operations/external-incidents?service=shipping-service&status=open'
```

### 6.4. Gỡ lỗi 503 và chờ 2 bucket khỏe liên tiếp để phục hồi

```bash
# Tắt lỗi 503 trên shipping-service
curl -sS -X POST http://127.0.0.1:8102/_demo/fault \
  -H 'Content-Type: application/json' \
  -d '{"enabled": false}'

# Phát lưu lượng khỏe đều trên cả 2 dịch vụ qua trọn 2 phút UTC + watermark
START_TS="$(date -u +%s)"
FULL_START="$(( (START_TS / 60 + 1) * 60 ))"
SECOND_FULL_END="$(( FULL_START + 120 ))"
STOP_AT="$(( SECOND_FULL_END + 35 ))" # watermark 30s + scrape 5s

step=0
while [ "$(date -u +%s)" -lt "$STOP_AT" ]; do
  step=$((step + 1))
  python3 -m scripts.admin_demo.traffic --target shipping --count 4 --seed "$((200 + step))" \
    --shipping-url http://127.0.0.1:8102 --timeout 2.0 >/dev/null
  python3 -m scripts.admin_demo.traffic --target student --count 6 --seed "$((200 + step))" \
    --student-url http://127.0.0.1:8101 --timeout 2.0 >/dev/null
  sleep 3
done

# Chờ thêm 1 chu kỳ poll mặc định của DynamicSloRuntime (30s + biên 5s)
sleep 35
```

Kiểm tra trạng thái `recovered` qua `GET /v1/operations/external-incidents/{incident_id}` hoặc lọc `?service=shipping-service&status=recovered`.

*Lý do chờ watermark:* `PrometheusAdminTelemetry` giữ `watermark_seconds=30` (chỉ đọc bucket sau khi đóng 30 giây), Prometheus scrape mỗi `5s`, và `DynamicSloRuntime` poll mặc định mỗi `30s`. Vòng lặp giữ traffic tới `FULL_END + 35` (mục 6.2) hoặc `SECOND_FULL_END + 35` (mục 6.3/6.4) nên bucket cuối đã đóng và qua watermark trước khi vòng dừng; `sleep 35` tiếp theo đảm bảo runtime kịp đánh giá chu kỳ poll kế tiếp.

## 7. Endpoint Admin và Operations

- **Admin** (`Authorization: Bearer $SENTINELOPS_ADMIN_TOKEN`):
  - `GET /v1/admin/services` → `{items: Service[]}`
  - `PUT /v1/admin/services/{name}` → body `Service` (`revision=0` tạo mới, sai revision trả `409`, thành công trả header `ETag`)
  - `GET /v1/admin/services/{name}/history` → `{items: [{config, actor, at}]}` mới trước (restore bằng PUT giá trị cũ kèm `revision` hiện hành)
  - `GET /v1/admin/discovery` → `{items: [{name, method, route, last_seen}]}`
  - `POST /v1/admin/verify` → body `{name, method, route}`, trả `{status: ready|waiting|insufficient, last_seen, requests}`
- **Operations** (`Authorization: Bearer $SENTINELOPS_OPERATOR_TOKEN`):
  - `GET /v1/operations/external-incidents?service=&status=open|recovered&limit=100&offset=0` → `{items, total, limit, offset}`
  - `GET /v1/operations/external-incidents/{incident_id}` → summary kèm `config_snapshot` và `evidence[]`

## 8. Hành vi khi tắt tính năng (`feature off`)

Khi `SENTINELOPS_ENABLE_ADMIN=false` (mặc định):
- Mọi endpoint `/v1/admin/*` trả `404` (`admin_disabled`).
- `SENTINELOPS_ADMIN_UI_DIST` bị bỏ qua; `/ui/` giữ giao diện legacy và `/ui/admin/` không được đăng ký.
- `DynamicSloRuntime` không khởi tạo; `/v1/operations/external-incidents*` không được gắn (`404`).

## 9. Cửa sổ đo và giới hạn

- **Cửa sổ thu thập (`src/sentinelops/admin/telemetry.py`):** bucket `60s` căn chỉnh UTC, `scrape_interval=5s` (12 scrape/phút), `watermark_seconds=30`, `bucket_count=5`, `max_age_seconds=120`, `minimum_requests=30`, `minimum_coverage=0.8`.
- **Đánh giá SLO (`configs/slo_health_policy.json`, `evaluation.py`, `runtime.py`):**
  - `entry_buckets=2` (2 bucket vi phạm liên tiếp mở 1 incident).
  - `recovery_buckets=2` (ghi đè giá trị `3` của policy lõi; 2 bucket khỏe liên tiếp phục hồi).
  - `maximum_lag_seconds=60`; khi `DynamicSloRuntime` dùng `policy=None` với provider có `watermark_seconds=30`, độ trễ tối đa cho phép là `90s`.
  - Chu kỳ poll mặc định `poll_interval_seconds=30.0`.
  - Ngưỡng vi phạm so sánh nghiêm ngặt (`>`), `error_rate_pct` trong `[0, 100]`, `p95_ms > 0`.
  - Không hồi tố: bỏ qua bucket có `bucket_start < effective_at` (`history.at` của revision hiện tại).
- **Giới hạn hiện tại:**
  - Chỉ quản lý service ngoài 3 service lõi (`checkout-service`, `payment-service`, `inventory-service` bị lọc ở `telemetry.py` và khóa route ở `registry.py`).
  - `DynamicSloEvaluator` chạy đơn tiến trình trên file SQLite riêng (`<stem>.slo.db`, chế độ `WAL`), tách với PostgreSQL control plane.
  - Khi tắt service (`enabled=false`), worker không gọi `provider.buckets` và không báo hồi phục giả cho incident đang mở.
  - Chưa gồm phân tách `environment`, chưa nối model/benchmark hay auto-remediation cho service ngoài.
  - Static bearer token chỉ dùng cho `local`/`test`.

## 10. Troubleshooting nhanh

| Triệu chứng | Nguyên nhân thường gặp | Cách kiểm |
| --- | --- | --- |
| `/v1/admin/*` trả `404` | `SENTINELOPS_ENABLE_ADMIN` chưa là `true` | Kiểm tra biến môi trường và restart Uvicorn |
| `401` / `403` | Thiếu token, token < 32 ký tự, token đã đổi nhưng chưa restart/nhập lại, hoặc dùng nhầm role | Đối chiếu 3 biến token tách biệt; kiểm quyền `0600`; đăng nhập lại trên UI |
| `409 service_revision_conflict` | PUT gửi `revision` cũ hoặc trùng tên khi `revision=0` | Gọi `GET /v1/admin/services` lấy `revision` mới nhất |
| `503 admin_store_unavailable` | Chưa đặt `SENTINELOPS_ADMIN_DATABASE_PATH` hoặc đường dẫn lỗi | Đặt file SQLite cục bộ, đảm bảo quyền ghi thư mục |
| `503 telemetry_provider_unavailable` | Chưa đặt `SENTINELOPS_ADMIN_PROMETHEUS_URL` hoặc Prometheus/collector chưa sẵn sàng | Kiểm `http://127.0.0.1:9090/-/ready` và `http://127.0.0.1:13133` |
| `discovery` rỗng hoặc bỏ qua service | `service.name` không trùng nhãn `service`, thiếu `service.namespace="sentinelops"` khi cần, hoặc sai `job` | Kiểm series trong Prometheus: OTLP mang `job="<service>"` hoặc `job="sentinelops/<service>"`; chỉ `up` mang `job="otel-collector"` |
| `verify` trả `waiting` / `insufficient` | Chưa phát traffic đều đủ `>= 30` req trong bucket `60s`, `up != 1`, `coverage < 0.8` | Chạy vòng lặp đều ở mục 6.2 trước khi verify, chờ qua watermark `30s` rồi gọi lại |
| `/ui/admin/` trả `404` hoặc lỗi asset | Thiếu `SENTINELOPS_ADMIN_UI_DIST` hoặc build thiếu `VITE_BASE_PATH=/ui/` | Build lại bằng `VITE_BASE_PATH=/ui/ npm run build` và trỏ đúng `web/dist` |
| Không thấy incident ngoài dù có lỗi 503 | Chưa đủ 2 bucket liên tiếp `>= 30` request, chưa qua watermark `30s` + poll `30s`, hoặc bucket trước `history.at` | Kiểm `GET /v1/admin/services/{name}/history`, chạy đủ 2 phút UTC + watermark và chờ `sleep 35` theo mục 6.3 rồi kiểm `external-incidents` |
