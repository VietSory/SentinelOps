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
- `POST /v1/metrics` (`resourceMetrics`, histogram `http.server.request.duration`)

Thuộc tính chuẩn:
- Resource: `service.name` (`student-api`, `shipping-service`)
- Span / Metric: `http.request.method`, `http.route`, `http.response.status_code`, duration (`endTimeUnixNano - startTimeUnixNano` / `http.server.request.duration`).

Quy ước telemetry này giữ tối giản để phối hợp đồng bộ với HQ sau.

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
