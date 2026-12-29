# Phase 2 — Giám sát từng endpoint và điều tra sự cố

Xem [cách chạy hai workspace Ecommerce và Education](WORKSPACES.md).

Xem [kịch bản demo đăng ký học phần và bàn giao ca](PHASE2_DEMO.md).

Xem [cách bật phát hiện bất thường bằng model trong Operations](EXTERNAL_LATENCY_ML.md#bật-trong-operations).

Bản này dành cho một tiến trình API trên laptop. Hai cờ tính năng mặc định tắt. Dùng dữ liệu giả và chỉ mở cổng loopback. Các đường dẫn `/_demo/*` điều khiển lỗi không yêu cầu đăng nhập.

## 1. Chạy nhanh bài nghiệm thu tự động

Từ gốc repo, dùng Python 3.11 hoặc 3.12 đã cài SentinelOps và các phụ thuộc kiểm thử. Đặt `BIN_DIR` trỏ tới thư mục chứa ba binary Linux có quyền thực thi gồm `jaeger` 2.21.0, `otelcol` 0.162.0 và `prometheus` 3.5.0. Mỗi lệnh tự dựng một cụm tạm trên cổng ngẫu nhiên, dùng SQLite riêng và dừng các tiến trình khi thoát.

```bash
export PYTHONPATH=src:.
export OTEL_TRACES_EXPORTER=none
python -m scripts.admin_demo.check_academic --bin-dir "$BIN_DIR"
python -m scripts.admin_demo.check_investigation --bin-dir "$BIN_DIR"
python -m scripts.admin_demo.check_investigation --bin-dir "$BIN_DIR" --slow
```

Lệnh đầu kiểm sáu tình huống ngắn. Hai lệnh sau chạy riêng lỗi 503 và độ trễ 320 ms. Mỗi lượt dài cần khoảng 5–7 phút. Biến OTEL_TRACES_EXPORTER chỉ tắt tự đo của Jaeger trong bài thử. Bộ demo gồm Student, Grade, Course và Tuition. Các dịch vụ gửi OTLP trực tiếp khi có yêu cầu nghiệp vụ. Bài thử dài gọi FastAPI qua TestClient, đăng ký hai endpoint, giữ chức năng xem điểm hoạt động, kiểm quyền đọc và xác nhận cùng sự cố phục hồi tự nhiên.

## 2. Chuẩn bị dữ liệu để dùng giao diện

Dùng Node 24, Python như mục 1 và [hướng dẫn Phase 1](ADMIN_PHASE1.md) mục 2–4 cho Collector, Prometheus, Jaeger, token Admin và Operator riêng, build React với `VITE_BASE_PATH=/ui/`. Đảm bảo đã nạp hai token trong shell chạy API. Không đưa token vào URL, báo cáo hoặc Git.

Dùng **một** trong hai lệnh chuẩn bị dưới đây. Đích phải mới và tách biệt với nguồn. Chọn ổ đĩa cục bộ hỗ trợ liên kết cứng, SQLite WAL và đồng bộ thư mục. Dùng hệ thống tệp Linux trong WSL.

```bash
export PYTHONPATH=src:.
export SENTINELOPS_ADMIN_DATABASE_PATH="$(mktemp -d)/admin.db"
python -m sentinelops.admin.migration init "$SENTINELOPS_ADMIN_DATABASE_PATH"
```

Nếu cần giữ lịch sử Phase 1, dừng tất cả tiến trình ghi trước khi sao lưu nhất quán cặp DB. Đặt `P1_DB` trỏ tới tệp Admin của bản sao. Giữ tệp SLO tương ứng bên cạnh nếu có. Dùng lệnh sau **thay cho init**.

```bash
export PYTHONPATH=src:.
export SENTINELOPS_ADMIN_DATABASE_PATH="$(mktemp -d)/admin.db"
python -m sentinelops.admin.migration migrate "$SENTINELOPS_ADMIN_DATABASE_PATH" --source "$P1_DB"
python -m sentinelops.admin.migration check-rollback "$SENTINELOPS_ADMIN_DATABASE_PATH"
```

Ghi lại đường dẫn tuyệt đối của thư mục mới. Giữ cùng nhau `admin.db`, `admin.slo.db`, `admin.db.pair.json` và WAL nếu có. Manifest gắn với đường dẫn đích. Migration giữ revision gốc của mỗi route. Route lịch sử đang bật nhưng đã bị thay thế được tạm dừng bằng revision có tác nhân `migration_pause`. Sự cố mở vẫn mở. Nếu chuyển đổi bị gián đoạn và đích thiếu manifest, giữ lại để đối chiếu và dùng thư mục mới.

## 3. Bật giao diện

```bash
export SENTINELOPS_ENV=local
export SENTINELOPS_ENABLE_ADMIN=true
export SENTINELOPS_ENABLE_ENDPOINTS=true
export SENTINELOPS_ADMIN_PROMETHEUS_URL=http://127.0.0.1:9090
export SENTINELOPS_ADMIN_JAEGER_URL=http://127.0.0.1:16686
export SENTINELOPS_ADMIN_UI_DIST="$PWD/web/dist"
python -m uvicorn sentinelops.main:app --host 127.0.0.1 --port 18000
```

1. Khởi động ba ứng dụng theo [hướng dẫn demo](../../scripts/admin_demo/README.md#phase-2--điều-tra-thao-tác-đăng-ký-học-phần). Đặt `OTEL_EXPORTER_OTLP_ENDPOINT=http://127.0.0.1:4318` cho từng tiến trình.
2. Phát lưu lượng từ mục 4. Trong Admin tại `/ui/admin/`, khám phá và kiểm tra hai endpoint của `student-api`, gồm `POST /v1/student/enroll` và `GET /v1/student/grades`. Đặt p95 bằng 200 ms, lỗi bằng 5% và bật từng endpoint. Kiểm tra cần đủ 30 request trong một phút UTC đầy đủ, cộng thời gian chờ dữ liệu 30 giây.
3. Mở Operations tại `/ui/` với token Operator. Chọn **Sự cố**, mở bằng chứng cho đúng endpoint rồi bấm **Điều tra**. Đối chiếu revision lúc mở, khoảng thời gian, dịch vụ nghi vấn và span. Bấm **Xuất HTML** để lưu bản đang xem. Có thể đổi VI/EN mà không truy vấn lại Jaeger.
4. Khi cần sửa ngưỡng, đổi riêng endpoint trong Admin. Xem lịch sử và khôi phục bằng một revision mới. Lỗi 412 nghĩa là có bản mới hơn, cần tải lại trước khi sửa. API cũ theo tên trả 409 khi thao tác không xác định duy nhất một endpoint.

## 4. Diễn tập thủ công

Trong terminal riêng, tạo lưu lượng liên tục cho hai chức năng. Mỗi lệnh dưới đây chạy trong terminal riêng. Duy trì đủ hai phút khỏe sau khi gỡ lỗi. Có thể chạy lại lệnh khi hết số lượt.

```bash
python -m scripts.admin_demo.traffic --target enroll --count 600 --interval 1.5
```

```bash
for i in $(seq 1 600); do
  curl -fsS http://127.0.0.1:8101/v1/student/grades >/dev/null
  sleep 1.5
done
```

Sau khi cả hai endpoint đã hoạt động, chỉ làm chậm đăng ký học phần. Trong cổng sinh viên ở `http://127.0.0.1:8101/`, xem điểm phải tiếp tục hoạt động.

```bash
curl -fsS -H 'Content-Type: application/json' \
  -d '{"enabled":true,"route":"/v1/courses/enroll","error_rate":0,"delay_ms":320}' \
  http://127.0.0.1:8103/_demo/fault
```

Chờ hai phút UTC vi phạm liên tiếp sau thời điểm cấu hình có hiệu lực, cộng 30 giây chờ dữ liệu và tối đa một chu kỳ đọc thông thường 30 giây. Lưu hồ sơ rồi gỡ lỗi.

```bash
curl -fsS -H 'Content-Type: application/json' -d '{"enabled":false}' http://127.0.0.1:8103/_demo/fault
```

Phải có hai phút khỏe liên tiếp để xác nhận phục hồi cùng ID. Thiếu metrics không được tính là khỏe. Muốn thử thiếu trace, bật `drop_traces` ở Course **trước khi tạo một sự cố mới** theo hướng dẫn demo. Việc tắt trace sau khi sự cố đã mở không xóa trace cũ.

## 5. Điều kiện và giới hạn

- Admin chỉ quản lý cấu hình. API điều tra yêu cầu quyền Operator. Không dùng token Admin để đọc sự cố. Với OIDC, chỉ cấp scope cần thiết và kiểm tra cả bốn tổ hợp quyền. Nguồn telemetry do máy chủ cấu hình.
- Cần `service.name`, liên kết cha con W3C, `http.request.method`, `http.route`, `http.response.status_code` và thời gian span. Cạnh quan sát được cần cặp client và server. Không suy ra cạnh từ tên peer. Một span DB không chứng minh lỗi của máy chủ DB.
- Mỗi lượt điều tra tìm lại trace trong hai phút mở sự cố. Jaeger dùng RAM trong bài thử. Sau khi dữ liệu hết hạn, kết quả cũ chỉ còn trong hồ sơ đã xuất. API không lưu payload trace. Mất Jaeger không ngăn đọc sự cố đã ghi.
- Tối đa ba lượt điều tra đồng thời. Khi bận, thử lại sau. Ngân sách mỗi lượt là 6 giây, 4 MiB và 4.096 span. Khi chạm độ sâu 100 trace mỗi phút, nguồn có thể bị cắt nên hệ thống từ chối kết luận. Giới hạn trích dẫn 200 span trong báo cáo khác với thiếu dữ liệu đầu vào. HTML tối đa 2 MiB.
- RCA dùng quy tắc thử nghiệm với ít nhất hai trace vi phạm, mức đồng thuận 70% và cách biệt 25 điểm phần trăm. Số phiếu không biểu thị xác suất. Đây là gợi ý để kiểm tra, không cấp quyền thực thi. Không thay đổi model, benchmark hay xử lý ba dịch vụ lõi.

## 6. Quay lui

Dừng mọi tiến trình ghi. Sao lưu cả hai cặp bằng SQLite backup. Chạy lại `check-rollback` ở mục 2. Chỉ khi mã thoát bằng 0 mới chuyển cấu hình về **đường dẫn Phase 1 ban đầu** và tắt `SENTINELOPS_ENABLE_ENDPOINTS`. Xác nhận danh sách và lịch sử trước khi cho ghi.

Nếu một DB đã thay đổi, thiếu manifest, sai cặp hoặc đích được tạo bằng `init`, lệnh từ chối. Giữ cả hai cặp và đối soát phần phát sinh. Để cách ly tính năng, tắt cả hai cờ và khởi động lại API khi được phép. Không trỏ binary cũ vào DB mới. Không chép đè DB. Chưa có công cụ hạ phiên bản bảo toàn các thay đổi sau nâng cấp.
