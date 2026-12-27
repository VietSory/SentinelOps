# Hướng dẫn chạy Admin Phase 1 trên laptop (tiếng Việt)

Tài liệu mô tả cách chạy cục bộ cấu hình **Admin `/v1/admin`**, **Dynamic SLO runtime**, giao diện **Admin / Operations**, **OTel Collector + Prometheus** và hai dịch vụ demo độc lập ở mốc commit `47868cf`.

> [!NOTE]
> Phần phối hợp cấu hình collector bổ sung từ `t1y` sẽ được HQ cập nhật sau. Tài liệu này chỉ bám file cấu hình và mã nguồn thực tế trong repo; các lệnh dịch vụ chưa được chạy thử trong lượt viết tài liệu.

## 1. Dependency và thành phần

- **Python 3.11 hoặc 3.12** (`requires-python = ">=3.11,<3.13"` trong `pyproject.toml`), cài gói backend: `python -m pip install -e '.[dev]'`.
- **Node.js 20+ và npm** để build giao diện trong `web/`.
- **Docker + Docker Compose v2** để chạy `jaeger`, `otel-collector`, `prometheus` từ `docker-compose.yml`.
- Hai dịch vụ demo trong `scripts/admin_demo/` chỉ dùng thư viện chuẩn Python, không cần cài thêm gói.

## 2. Chạy OTel Collector và Prometheus (cấu hình sẵn)

Dùng đúng cấu hình trong repo (`observability/otel-collector-config.yaml` và `observability/prometheus.yml`):

```bash
docker compose up -d jaeger otel-collector prometheus
```

`otel-collector` phụ thuộc `jaeger` trong `docker-compose.yml` nên cần bật cùng. Các cổng bind loopback:

| Dịch vụ | Cổng | Vai trò |
| --- | --- | --- |
| `otel-collector` | `127.0.0.1:4317` | OTLP/gRPC |
| `otel-collector` | `127.0.0.1:4318` | OTLP/HTTP (`/v1/traces`, `/v1/metrics`) |
| `otel-collector` | `127.0.0.1:8889` | Endpoint metrics Prometheus (`job="otel-collector"`) |
| `otel-collector` | `127.0.0.1:13133` | Health check collector |
| `prometheus` | `127.0.0.1:9090` | Scrape `otel-collector:8889` mỗi `5s`, `honor_labels: true` |
| `jaeger` | `127.0.0.1:16686` | UI trace cục bộ |

Pipeline `metrics` giữ `processors: []` để tránh gom batch làm lệch cửa sổ SLO 60 giây. Quy ước metric bắt buộc cho dịch vụ ngoài:
- `sentinelops_http_requests_total` (Counter, đơn vị `{request}`)
- `sentinelops_http_request_duration_ms_milliseconds_bucket` (Histogram `ms`, 19 bound `0..10000` + `+Inf`)
- Tùy chọn `sentinelops_http_errors_total` (Counter, lỗi lấy từ `status_code=~"5[0-9][0-9]"`)
- Nhãn trên **mỗi datapoint**: `service` (slug chữ thường, không thuộc 3 service lõi), `method` (chữ hoa), `route` (template bắt đầu bằng `/`, không chứa `/health`, `/ready`, `/metrics`, `/internal`, `__unmatched__`), `status_code`.

## 3. Biến môi trường và quyền truy cập

### Biến môi trường FastAPI (`src/sentinelops/api_settings.py`)

| Biến | Mặc định | Yêu cầu |
| --- | --- | --- |
| `SENTINELOPS_ENV` | `local` | Static bearer token chỉ hợp lệ ở `local` hoặc `test` |
| `SENTINELOPS_ENABLE_ADMIN` | `false` | Đặt `true` để bật `/v1/admin/*`, `SENTINELOPS_ADMIN_UI_DIST` và Dynamic SLO runtime |
| `SENTINELOPS_ADMIN_DATABASE_PATH` | không đặt | Đường dẫn file SQLite cục bộ (không chấp nhận `:memory:` hoặc URI `://`). Evaluator tự tạo file `<stem>.slo.db` cùng thư mục |
| `SENTINELOPS_ADMIN_PROMETHEUS_URL` | không đặt | URL HTTP(S) sạch (không credential, query, fragment), ví dụ `http://127.0.0.1:9090` |
| `SENTINELOPS_ADMIN_UI_DIST` | không đặt | Đường dẫn thư mục build React cục bộ (ví dụ `web/dist`), chỉ dùng khi `SENTINELOPS_ENABLE_ADMIN=true` |
| `SENTINELOPS_ADMIN_TOKEN` | không đặt | Tối thiểu 32 ký tự, khác producer và operator |
| `SENTINELOPS_OPERATOR_TOKEN` | không đặt | Tối thiểu 32 ký tự, khác producer và admin |
| `SENTINELOPS_API_TOKEN` | không đặt | Tối thiểu 32 ký tự (producer), tùy chọn nếu chỉ thử Admin/Operations |

### Phân quyền

- **Admin** (`SENTINELOPS_ADMIN_TOKEN` hoặc OIDC `sentinelops/admin.write`): gọi `/v1/admin/*`. Token producer/operator bị từ chối `403`.
- **Operator** (`SENTINELOPS_OPERATOR_TOKEN` hoặc OIDC `sentinelops/incidents.read`): gọi `GET /v1/operations/external-incidents` và `GET /v1/operations/external-incidents/{incident_id}`. Token producer/admin bị từ chối `403` (hoặc `401` nếu thiếu/sai bearer).
- **Producer** (`SENTINELOPS_API_TOKEN` hoặc OIDC `sentinelops/incidents.write`): không truy cập được Admin và `external-incidents`.
- **OIDC** (ngoài `local`/`test`, không trộn với static bearer token): dùng `SENTINELOPS_OIDC_ISSUER`, `SENTINELOPS_OIDC_AUDIENCE`, `SENTINELOPS_OIDC_JWKS_URL` cùng các scope `SENTINELOPS_OIDC_ADMIN_SCOPE`, `SENTINELOPS_OIDC_OPERATOR_SCOPE`, `SENTINELOPS_OIDC_PRODUCER_SCOPE`, `SENTINELOPS_OIDC_APPROVAL_SCOPE`.

### Cấp token cục bộ an toàn

Sinh token ngẫu nhiên vào thư mục quyền `0700` và file quyền `0600` (không commit vào Git, không dán trực tiếp lên dòng lệnh):

```bash
mkdir -p -m 700 ~/.config/sentinelops/admin-p1
python3 -c 'import secrets; print(secrets.token_urlsafe(32))' > ~/.config/sentinelops/admin-p1/admin-token
python3 -c 'import secrets; print(secrets.token_urlsafe(32))' > ~/.config/sentinelops/admin-p1/operator-token
chmod 600 ~/.config/sentinelops/admin-p1/admin-token ~/.config/sentinelops/admin-p1/operator-token
```

Nạp vào shell chạy FastAPI:

```bash
export SENTINELOPS_ADMIN_TOKEN="$(cat ~/.config/sentinelops/admin-p1/admin-token)"
export SENTINELOPS_OPERATOR_TOKEN="$(cat ~/.config/sentinelops/admin-p1/operator-token)"
```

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

## 6. Chạy 2 dịch vụ demo và sinh lưu lượng

Chi tiết đầy đủ xem tại [`scripts/admin_demo/README.md`](../../scripts/admin_demo/README.md). Các cờ dưới đây đã kiểm với `--help`:

```bash
# Terminal A: student-api (mặc định 127.0.0.1:8101)
python3 -m scripts.admin_demo.student_api --host 127.0.0.1 --port 8101 --otlp-endpoint http://127.0.0.1:4318

# Terminal B: shipping-service (mặc định 127.0.0.1:8102)
python3 -m scripts.admin_demo.shipping_service --host 127.0.0.1 --port 8102 --otlp-endpoint http://127.0.0.1:4318

# Terminal C: tạo lưu lượng tái lập (mặc định --count 20 --seed 42 --timeout 2.0)
python3 -m scripts.admin_demo.traffic --target both --count 30 --seed 42 \
  --student-url http://127.0.0.1:8101 --shipping-url http://127.0.0.1:8102
```

Có thể đặt `OTEL_EXPORTER_OTLP_ENDPOINT=http://127.0.0.1:4318` thay cho `--otlp-endpoint`. Bật/tắt lỗi 503 cục bộ bằng `POST http://127.0.0.1:8102/_demo/fault`.

## 7. Endpoint Admin và Operations

- **Admin** (dùng `Authorization: Bearer $SENTINELOPS_ADMIN_TOKEN`):
  - `GET /v1/admin/services` → `{items: Service[]}`
  - `PUT /v1/admin/services/{name}` → body `Service` (`revision=0` tạo mới, sai revision trả `409`, thành công trả header `ETag`)
  - `GET /v1/admin/services/{name}/history` → `{items: [{config, actor, at}]}` mới trước (restore bằng cách PUT giá trị cũ kèm `revision` hiện hành)
  - `GET /v1/admin/discovery` → `{items: [{name, method, route, last_seen}]}`
  - `POST /v1/admin/verify` → body `{name, method, route}`, trả `{status: ready|waiting|insufficient, last_seen, requests}`
- **Operations** (dùng `Authorization: Bearer $SENTINELOPS_OPERATOR_TOKEN`):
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
| `401` / `403` | Thiếu token, token < 32 ký tự, hoặc dùng nhầm token giữa Admin/Operator/Producer | Đối chiếu 3 biến token tách biệt; kiểm tra quyền `0600` |
| `409 service_revision_conflict` | PUT gửi `revision` cũ hoặc trùng tên khi `revision=0` | Gọi `GET /v1/admin/services` lấy `revision` mới nhất |
| `503 admin_store_unavailable` | Chưa đặt `SENTINELOPS_ADMIN_DATABASE_PATH` hoặc đường dẫn lỗi | Đặt file SQLite cục bộ, đảm bảo quyền ghi thư mục |
| `503 telemetry_provider_unavailable` | Chưa đặt `SENTINELOPS_ADMIN_PROMETHEUS_URL` hoặc Prometheus/collector chưa sẵn sàng | Kiểm `http://127.0.0.1:9090/-/ready` và `http://127.0.0.1:13133` |
| `verify` trả `waiting` / `insufficient` | Chưa đủ traffic mới, `up != 1`, `coverage < 0.8`, hoặc `< 30` request trong bucket `60s` | Tăng `--count >= 30`, chờ qua watermark `30s` rồi gọi lại |
| `/ui/admin/` trả `404` hoặc lỗi asset | Thiếu `SENTINELOPS_ADMIN_UI_DIST` hoặc build thiếu `VITE_BASE_PATH=/ui/` | Build lại bằng `VITE_BASE_PATH=/ui/ npm run build` và trỏ đúng `web/dist` |
| Không thấy incident ngoài dù có lỗi 503 | Chưa đủ 2 bucket liên tiếp `>= 30` request, hoặc bucket xảy ra trước `history.at` của revision | Kiểm `GET /v1/admin/services/{name}/history` và `GET /v1/operations/external-incidents` |

## 11. Đã kiểm và chưa kiểm trong lượt tài liệu này

- **Đã kiểm:** `python3 -m scripts.admin_demo.{student_api,shipping_service,traffic} --help`, `python -m uvicorn --help`, đọc trực tiếp `api_settings.py`, `api.py`, `oidc.py`, `admin/{registry,routes,telemetry,evaluation,runtime}.py`, `ui/routes.py`, `observability/{otel-collector-config.yaml,prometheus.yml}`, `configs/slo_health_policy.json`, `docker-compose.yml`, `web/{package.json,vite.config.ts}`.
- **Chưa kiểm:** Khởi chạy Compose, 2 demo, Uvicorn, build React thực tế, và xác nhận cấu hình collector từ `t1y`.
