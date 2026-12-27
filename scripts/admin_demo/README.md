# Demo P1 độc lập: `student-api` và `shipping-service`

Thư mục này chứa hai dịch vụ demo chạy độc lập trên laptop để kiểm thử discovery, verification và cấu hình `/v1/admin` mà không gắn cứng vào SentinelOps. Chỉ dùng thư viện chuẩn Python 3.11+ (không thêm dependency, không gọi mạng ngoài).

## Chạy nhanh trên laptop

Mở 2 terminal riêng tại thư mục gốc repository:

```bash
# Terminal 1: Cổng thông tin sinh viên tiếng Việt (giao diện + API)
python3 -m scripts.admin_demo.student_api --port 8101

# Terminal 2: API báo giá vận chuyển
python3 -m scripts.admin_demo.shipping_service --port 8102
```

Truy cập:
- `student-api`: `http://127.0.0.1:8101/` (trang xem điểm và đăng ký học phần)
  - `GET /v1/student/grades`
  - `GET /v1/student/courses`
  - `POST /v1/student/enroll` (JSON `{"code": "INT301", "action": "enroll" | "drop"}`)
- `shipping-service`: `http://127.0.0.1:8102/v1/shipping/quote?from=HoChiMinh&to=Hanoi&weight_kg=2.0&tier=express`

## Xuất OpenTelemetry (OTLP/HTTP JSON)

Truyền `--otlp-endpoint http://127.0.0.1:4318` hoặc đặt biến môi trường `OTEL_EXPORTER_OTLP_ENDPOINT`.

Mỗi request nghiệp vụ được ghi nhận cục bộ (`GET /_demo/telemetry`) và xuất tới:
- `POST /v1/traces` (`resourceSpans`)
- `POST /v1/metrics` (`resourceMetrics`, **CUMULATIVE**, `aggregationTemporality: 2`):
  - Counter `sentinelops_http_requests` (`unit="{request}"`, `isMonotonic: true`) → `sentinelops_http_requests_total`
  - Histogram `sentinelops_http_request_duration_ms` (`unit="ms"`, 19 bounds `DURATION_HISTOGRAM_BOUNDARIES_MS`: `0..10000`) → `sentinelops_http_request_duration_ms_milliseconds_bucket`
  - Counter `sentinelops_http_errors` (`unit="{error}"`, `isMonotonic: true`, xuất khi `status_code >= 500`) → `sentinelops_http_errors_total`

Nhãn bắt buộc trên **mỗi datapoint** (khớp `sentinelops.admin.telemetry`):
- `service`: slug chữ thường (`student-api`, `shipping-service`)
- `method`: HTTP method chữ hoa (`GET`, `POST`, ...)
- `route`: template bắt đầu bằng `/` (không chứa query/ID/probe/unmatched)
- `status_code`: mã HTTP dạng số (`200`, `503`, ...)

Resource trace/metric đồng thời gắn `service.name`. Route 404 không khớp và `/_demo/*` không xuất metric để tránh rác discovery.

## Bơm lỗi 503 cục bộ có kiểm soát

```bash
# Bật lỗi 503 trên shipping-service
curl -X POST http://127.0.0.1:8102/_demo/fault \
  -H 'Content-Type: application/json' \
  -d '{"enabled": true, "error_rate": 1.0, "delay_ms": 0, "route": "/v1/shipping/quote"}'

# Tắt lỗi
curl -X POST http://127.0.0.1:8102/_demo/fault \
  -H 'Content-Type: application/json' \
  -d '{"enabled": false}'
```

## Sinh lưu lượng tái lập

```bash
python3 -m scripts.admin_demo.traffic --target both --count 30 --seed 42 \
  --student-url http://127.0.0.1:8101 \
  --shipping-url http://127.0.0.1:8102
```

Cùng `--seed` và `--count` luôn sinh cùng chuỗi route và tham số.

## Chạy test cô lập (không mạng ngoài)

```bash
python3 -m unittest tests/test_admin_demo.py
```

Hoặc khi môi trường có pytest:

```bash
pytest tests/test_admin_demo.py
```
