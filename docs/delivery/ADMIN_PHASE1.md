# Hướng dẫn chạy Admin Phase 1 trên laptop (tiếng Việt)

Tài liệu mô tả cách chạy cục bộ cấu hình **Admin `/v1/admin`**, **Dynamic SLO runtime**, giao diện **Admin / Operations**, **OTel Collector + Prometheus** và hai dịch vụ demo độc lập ở mốc commit `47868cf`.

> [!NOTE]
> Tài liệu bám trực tiếp file cấu hình và mã nguồn thực tế trong repo. Các dịch vụ Compose, FastAPI và demo chưa được khởi chạy trong lượt viết tài liệu.

## 1. Dependency và thành phần

- **Python 3.11 hoặc 3.12** (`requires-python = ">=3.11,<3.13"` trong `pyproject.toml`), cài gói backend: `python -m pip install -e '.[dev]'`.
- **Node.js 20+ và npm** để build giao diện trong `web/`.
- **Docker + Docker Compose v2** để chạy `jaeger`, `otel-collector`, `prometheus` từ `docker-compose.yml`.
- Hai dịch vụ demo trong `scripts/admin_demo/` chỉ dùng thư viện chuẩn Python, không cần cài thêm gói.

## 2. Chạy OTel Collector và Prometheus (cấu hình sẵn)

Kiểm tra trước cổng trên `127.0.0.1` chưa bị tiến trình khác chiếm (ví dụ `ss -ltn`), rồi bật đúng cấu hình trong repo (`observability/otel-collector-config.yaml` và `observability/prometheus.yml`):

```bash
docker compose up -d jaeger otel-collector prometheus
docker compose ps
```

`otel-collector` phụ thuộc `jaeger` trong `docker-compose.yml` nên cần bật cùng. Đối chiếu binding port loopback trong `docker-compose.yml`:

| Dịch vụ | Port mapping | Vai trò |
| --- | --- | --- |
| `otel-collector` | `127.0.0.1:4317:4317` | OTLP/gRPC |
| `otel-collector` | `127.0.0.1:4318:4318` | OTLP/HTTP (`/v1/traces`, `/v1/metrics`) |
| `otel-collector` | `127.0.0.1:8889:8889` | Endpoint metrics Prometheus (`job="otel-collector"`) |
| `otel-collector` | `127.0.0.1:13133:13133` | Health check collector |
| `prometheus` | `127.0.0.1:9090:9090` | Scrape `otel-collector:8889` mỗi `5s`, `honor_labels: true` |
| `jaeger` | `127.0.0.1:16686:16686` | UI trace cục bộ |

*Lưu ý:* Các dịch vụ khác trong `docker-compose.yml` cũng bind loopback (`grafana` `3000`, `postgres` `5432`, `checkout-service` `8001:8000`, `payment-service` `8002:8000`, `inventory-service` `8003:8000`). Nếu stack local khác đang chiếm cổng `9090`, `4317`, `4318`, `8889`, `13133` hoặc `16686`, dừng stack đó trước hoặc chỉnh port tương ứng.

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

### Cấp token cục bộ an toàn (không ghi đè token đã tồn tại)

Sinh token vào thư mục quyền `0700` và file quyền `0600`. Lệnh dưới đây chỉ tạo file mới khi chưa tồn tại, không commit vào Git và không in token ra terminal:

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

*Lưu ý khi đổi token thủ công:* Nếu bạn chủ động xóa/thay file token để xoay token, phải khởi động lại tiến trình FastAPI với biến môi trường mới và **đăng nhập lại (nhập lại token mới)** trên giao diện Admin và Operations.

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

Chi tiết gốc xem [`scripts/admin_demo/README.md`](../../scripts/admin_demo/README.md). Các cờ dưới đây đã kiểm với `--help`:

```bash
# Terminal A: student-api (mặc định 127.0.0.1:8101)
python3 -m scripts.admin_demo.student_api --host 127.0.0.1 --port 8101 --otlp-endpoint http://127.0.0.1:4318

# Terminal B: shipping-service (mặc định 127.0.0.1:8102)
python3 -m scripts.admin_demo.shipping_service --host 127.0.0.1 --port 8102 --otlp-endpoint http://127.0.0.1:4318
```

Có thể đặt `OTEL_EXPORTER_OTLP_ENDPOINT=http://127.0.0.1:4318` thay cho `--otlp-endpoint`.

### 6.1. Smoke check discovery (KHÔNG đủ 30 request/endpoint/phút)

Lệnh `--target both --count 30` chia ngẫu nhiên 30 request giữa `student-api` (2 route: `/v1/student/grades`, `/v1/student/courses`) và `shipping-service` (1 route: `/v1/shipping/quote`). Kết quả chỉ dùng kiểm kết nối và discovery, **không đủ** ngưỡng `minimum_requests=30` cho từng endpoint trong 1 bucket `60s`:

```bash
python3 -m scripts.admin_demo.traffic --target both --count 30 --seed 42 \
  --student-url http://127.0.0.1:8101 --shipping-url http://127.0.0.1:8102
```

### 6.2. Đăng ký dịch vụ trước khi đo

`DynamicSloRuntime` **không hồi tố** bucket bắt đầu trước `history.at` của revision hiện tại. Sau khi `POST /v1/admin/verify` trả `ready`, hãy tạo/bật `shipping-service` (`GET /v1/shipping/quote`, `enabled: true`) qua UI `/ui/admin/` hoặc `PUT /v1/admin/services/shipping-service` với `revision: 0` (hoặc revision hiện hành nếu đã tồn tại), rồi chờ sang đầu phút UTC kế tiếp trước khi chạy lưu lượng đo.

### 6.3. Vòng lặp hữu hạn đủ lưu lượng mở incident (2 bucket vi phạm liên tiếp)

Bật lỗi `503` chỉ trên `shipping-service`, giữ `student-api` bình thường để đối chiếu cách ly. Vòng lặp dưới đây chạy **4 vòng** (mỗi vòng gửi `40` request vào đúng `GET /v1/shipping/quote` rồi `sleep 60`) để phủ trọn tối thiểu 2 bucket `60s` UTC hoàn tất sau `history.at` dù bắt đầu giữa phút:

```bash
# Bật lỗi 503 trên shipping-service
curl -sS -X POST http://127.0.0.1:8102/_demo/fault \
  -H 'Content-Type: application/json' \
  -d '{"enabled": true, "error_rate": 1.0, "delay_ms": 0, "route": "/v1/shipping/quote"}'

# Gửi 40 request/vòng × 4 vòng (chỉ vào shipping-service)
for round in 1 2 3 4; do
  echo "=== fault round $round/4 ($(date -u +%H:%M:%SZ)) ==="
  python3 -m scripts.admin_demo.traffic --target shipping --count 40 --seed "$((100 + round))" \
    --shipping-url http://127.0.0.1:8102 --timeout 2.0
  if [ "$round" -lt 4 ]; then sleep 60; fi
done

# Chờ bucket cuối hoàn tất + watermark 30s + chu kỳ poll runtime 30s
sleep 90
```

Nếu muốn `student-api` cũng đủ `>= 30` request/phút trên cả 2 route trong cùng thời điểm, chạy song song `--target student --count 90` ở một vòng lặp tương tự (do `--target student` phân phối ngẫu nhiên cho 2 route).

Kiểm tra incident mở (cần `SENTINELOPS_OPERATOR_TOKEN` đã nạp):

```bash
curl -sS -H "Authorization: Bearer $SENTINELOPS_OPERATOR_TOKEN" \
  'http://127.0.0.1:18000/v1/operations/external-incidents?service=shipping-service&status=open'
```

### 6.4. Gỡ lỗi và chờ 2 bucket khỏe liên tiếp để phục hồi

```bash
# Tắt lỗi 503 trên shipping-service
curl -sS -X POST http://127.0.0.1:8102/_demo/fault \
  -H 'Content-Type: application/json' \
  -d '{"enabled": false}'

# Gửi 40 request khỏe/vòng × 4 vòng để phủ trọn >= 2 bucket 60s khỏe liên tiếp
for round in 1 2 3 4; do
  echo "=== recovery round $round/4 ($(date -u +%H:%M:%SZ)) ==="
  python3 -m scripts.admin_demo.traffic --target shipping --count 40 --seed "$((200 + round))" \
    --shipping-url http://127.0.0.1:8102 --timeout 2.0
  if [ "$round" -lt 4 ]; then sleep 60; fi
done

# Chờ bucket khỏe thứ 2 hoàn tất + watermark 30s + chu kỳ poll runtime 30s
sleep 90
```

Kiểm tra trạng thái `recovered` bằng `GET /v1/operations/external-incidents/{incident_id}` hoặc lọc `?service=shipping-service&status=recovered`.

*Vì sao cần chờ ~90 giây cuối:* `PrometheusAdminTelemetry` giữ `watermark_seconds=30` (bucket vừa đóng chỉ được query sau 30 giây), `prometheus.yml` scrape mỗi `5s`, và `DynamicSloRuntime` poll mặc định mỗi `30s`. Khoảng đệm `sleep 90` tránh đọc sớm trước khi bucket cuối được đánh giá.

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
| `401` / `403` | Thiếu token, token < 32 ký tự, token đã đổi nhưng chưa restart/đăng nhập lại, hoặc dùng nhầm role | Đối chiếu 3 biến token tách biệt; kiểm quyền `0600`; đăng nhập lại trên UI |
| `409 service_revision_conflict` | PUT gửi `revision` cũ hoặc trùng tên khi `revision=0` | Gọi `GET /v1/admin/services` lấy `revision` mới nhất |
| `503 admin_store_unavailable` | Chưa đặt `SENTINELOPS_ADMIN_DATABASE_PATH` hoặc đường dẫn lỗi | Đặt file SQLite cục bộ, đảm bảo quyền ghi thư mục |
| `503 telemetry_provider_unavailable` | Chưa đặt `SENTINELOPS_ADMIN_PROMETHEUS_URL` hoặc Prometheus/collector chưa sẵn sàng | Kiểm `http://127.0.0.1:9090/-/ready` và `http://127.0.0.1:13133` |
| `verify` trả `waiting` / `insufficient` | Chưa đủ traffic mới, `up != 1`, `coverage < 0.8`, hoặc `< 30` request trong bucket `60s` | Dùng `--target shipping --count 40` (tránh `--target both --count 30`), chờ qua watermark `30s` rồi gọi lại |
| `/ui/admin/` trả `404` hoặc lỗi asset | Thiếu `SENTINELOPS_ADMIN_UI_DIST` hoặc build thiếu `VITE_BASE_PATH=/ui/` | Build lại bằng `VITE_BASE_PATH=/ui/ npm run build` và trỏ đúng `web/dist` |
| Không thấy incident ngoài dù có lỗi 503 | Chưa đủ 2 bucket liên tiếp `>= 30` request, chưa qua watermark `30s` + poll `30s`, hoặc bucket trước `history.at` | Kiểm `GET /v1/admin/services/{name}/history`, chờ `sleep 90` sau vòng cuối rồi kiểm `external-incidents` |

## 11. Đã kiểm và chưa kiểm trong lượt tài liệu này

- **Đã kiểm:** `python3 -m scripts.admin_demo.{student_api,shipping_service,traffic} --help`, `python -m uvicorn --help`, đọc trực tiếp `api_settings.py`, `api.py`, `oidc.py`, `admin/{registry,routes,telemetry,evaluation,runtime}.py`, `ui/routes.py`, `observability/{otel-collector-config.yaml,prometheus.yml}`, `configs/slo_health_policy.json`, `docker-compose.yml`, `scripts/admin_demo/traffic.py`, `web/{package.json,vite.config.ts}`.
- **Chưa kiểm:** Khởi chạy Compose, 2 demo, Uvicorn, build React thực tế và truy vấn Prometheus live.
