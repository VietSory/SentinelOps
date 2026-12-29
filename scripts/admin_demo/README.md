# Demo dịch vụ ngoài cho SentinelOps

Thư mục này chứa các dịch vụ demo chạy độc lập trên laptop để kiểm thử discovery, verification và cấu hình `/v1/admin` mà không gắn cứng vào SentinelOps. Chỉ dùng thư viện chuẩn Python 3.11+ (không thêm dependency, không gọi mạng ngoài).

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

## Education và học phí

Chạy các lệnh dưới đây trong bốn terminal riêng để dùng chung dữ liệu đăng ký môn. Chọn đường dẫn SQLite thử riêng cho Course. Đặt `OTEL_EXPORTER_OTLP_ENDPOINT` của Education trước khi chạy.

```bash
python3 -m scripts.admin_demo.student_api --service course-service --port 8112 --database ./courses.db
python3 -m scripts.admin_demo.student_api --service grade-service --port 8113
python3 -m scripts.admin_demo.student_api --port 8111 --course-port 8112 --grade-port 8113
python3 -m scripts.admin_demo.student_api --service tuition-service --port 8114 --course-port 8112
```

Mở web sinh viên tại `http://127.0.0.1:8111/`. API `GET http://127.0.0.1:8114/v1/tuition/estimate` đọc số tín chỉ đang đăng ký từ Course và nhân với đơn giá thử 450.000 đồng. Đăng ký rồi hủy INT312 trên dữ liệu mới để kiểm tra kết quả 5 → 8 → 5 tín chỉ. Khi Course không khả dụng, API trả lỗi và không báo học phí bằng 0.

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

## Phase 2 — Điều tra thao tác đăng ký học phần

Chạy các tiến trình trong ba terminal riêng từ gốc repo. Dùng dữ liệu giả và cổng loopback. Các API điều khiển demo không có xác thực. Không công khai các cổng đó. Nếu có Collector nhận OTLP/HTTP, đặt `OTEL_EXPORTER_OTLP_ENDPOINT=http://127.0.0.1:4318` trong cả ba terminal.

```bash
# Terminal 1. Chọn tệp SQLite riêng cho demo.
DEMO_DIR=$(mktemp -d)
python -m scripts.admin_demo.student_api --service course-service --port 8103 --database "$DEMO_DIR/courses.db"

# Terminal 2
python -m scripts.admin_demo.student_api --service grade-service --port 8104

# Terminal 3
python -m scripts.admin_demo.student_api --port 8101 --course-port 8103 --grade-port 8104
```

Mở `http://127.0.0.1:8101/`. Cổng sinh viên truyền W3C `traceparent` cho từng lời gọi. Chế độ đơn tiến trình của Phase 1 vẫn dùng được khi bỏ cả hai tham số cổng phụ.

| Thao tác | Student API | Dịch vụ tiếp nhận |
| --- | --- | --- |
| Xem điểm | GET /v1/student/grades | grade-service GET /v1/grades |
| Danh sách môn | GET /v1/student/courses | course-service GET /v1/courses |
| Đăng ký hoặc hủy | POST /v1/student/enroll | course-service POST /v1/courses/enroll |

Mỗi lần đăng ký thành công tạo bốn span gồm server Student, client Student, server Course và thao tác SQLite. Lặp lại đăng ký INT305 chỉ chiếm một chỗ. Xem điểm tạo ba span và hoạt động độc lập với Course Service.

### Tái hiện lỗi

```bash
# Luân phiên xem điểm, danh sách môn và đăng ký hoặc hủy INT305
python -m scripts.admin_demo.traffic --target academic --count 9

# Chỉ làm chậm đăng ký học phần
curl -fsS -H 'Content-Type: application/json' -d '{"enabled":true,"route":"/v1/courses/enroll","error_rate":0,"delay_ms":320}' http://127.0.0.1:8103/_demo/fault

# Gửi 40 yêu cầu mỗi phút. Căn thời điểm chạy theo cửa sổ SLO cần kiểm tra.
python -m scripts.admin_demo.traffic --target enroll --count 120 --interval 1.5

# Chuyển Course Service sang lỗi 503 và kiểm tra thiếu span
curl -fsS -H 'Content-Type: application/json' -d '{"enabled":true,"route":null,"error_rate":1,"delay_ms":0}' http://127.0.0.1:8103/_demo/fault
curl -fsS -H 'Content-Type: application/json' -d '{"drop_traces":true}' http://127.0.0.1:8103/_demo/telemetry-control
python -m scripts.admin_demo.traffic --target academic --count 9

# Chờ ứng dụng gửi dữ liệu xong trước khi gỡ lỗi
for port in 8101 8103 8104; do curl -fsS "http://127.0.0.1:$port/_demo/flush"; done
curl -fsS -H 'Content-Type: application/json' -d '{"drop_traces":false}' http://127.0.0.1:8103/_demo/telemetry-control
curl -fsS -H 'Content-Type: application/json' -d '{"enabled":false}' http://127.0.0.1:8103/_demo/fault
```

`/_demo/flush` chờ tối đa 5 giây cho các request đang xử lý. Hai bộ đếm `trace_errors` và `metric_errors` phản ánh lỗi gửi OTLP. `traces_dropped` đếm lần bỏ trace có chủ đích. Collector và Prometheus còn cần thời gian xử lý batch và scrape. Để kiểm tra hồi phục, tiếp tục gửi lưu lượng khỏe qua ít nhất hai cửa sổ đầy đủ của cùng endpoint sau khi gỡ lỗi.

### Kiểm chứng tự động với dịch vụ thật

Dùng môi trường Python của dự án và thư mục chứa ba binary Linux `jaeger` 2.21.0, `otelcol` 0.162.0 và `prometheus` 3.5.0. Thay đường dẫn mẫu bằng thư mục thực.

```bash
PYTHONPATH=src:. python -m scripts.admin_demo.check_academic --bin-dir /path/to/binaries
```

Bộ kiểm tra tự dựng sáu tiến trình với cổng ngẫu nhiên, SQLite và kho telemetry tạm. Bộ kiểm tra đối chiếu trace, bộ đếm, histogram và quy tắc RCA cho sáu ca bình thường, Course 503, Course chậm, mất span Course, Student 503 và gỡ lỗi. Bộ kiểm tra dừng các tiến trình do nó khởi động khi kết thúc. Chạy riêng bài nghiệm thu incident theo cửa sổ SLO để kiểm tra mở và đóng sự cố.

Để kiểm tra việc mở và tự phục hồi sự cố, dùng `python -m scripts.admin_demo.check_investigation --bin-dir "$BIN_DIR"`. Thêm `--slow` để kiểm tra độ trễ khi HTTP vẫn trả 200. Xem [chạy Phase 2](../../docs/delivery/ADMIN_PHASE2.md) để cấu hình `SENTINELOPS_ENABLE_ENDPOINTS`, `SENTINELOPS_ADMIN_JAEGER_URL`, cặp SQLite và quyền truy cập.
