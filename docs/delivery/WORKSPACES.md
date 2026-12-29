# Chạy hai workspace trên laptop

Để dựng trên EKS với Cognito và hai miền HTTPS, xem [hướng dẫn AWS dev](../../scripts/aws_demo/REBUILD.md#hai-workspace-trên-eks).

Mỗi workspace có một địa chỉ loopback, một ứng dụng API và hai token riêng. Chuyển workspace ở màn hình đăng nhập, Admin hoặc Operations sẽ kết thúc phiên hiện tại. Đăng nhập lại bằng token đúng vai trò ở đích.

| Workspace | Admin | Operations | Nguồn dữ liệu |
| --- | --- | --- | --- |
| Ecommerce | [8011](http://127.0.0.1:8011/ui/admin/) | [8011](http://127.0.0.1:8011/ui/) | Checkout, Payment và Inventory dùng kho sự cố PostgreSQL của hệ thống gốc |
| Education | [8012](http://127.0.0.1:8012/ui/admin/) | [8012](http://127.0.0.1:8012/ui/) | SQLite riêng cho cấu hình và sự cố, Prometheus và Jaeger riêng |

## Khởi động

1. Dùng Python 3.11 hoặc 3.12 với phụ thuộc SentinelOps, Node 24 và thư mục dữ liệu riêng trên Linux. Xem [chuẩn bị telemetry](ADMIN_PHASE1.md) và [chạy bốn dịch vụ Education](../../scripts/admin_demo/README.md#education-và-học-phí). Chỉ gửi dữ liệu Education vào cụm Collector, Prometheus và Jaeger này. Nếu cổng thực tế khác ví dụ, dùng bản sao của tệp JSON và sửa hai cổng nguồn.
2. Nạp bốn biến môi trường từ nơi quản lý bí mật. Mỗi giá trị là một token ngẫu nhiên khác nhau, tối thiểu 32 ký tự. Không ghi token trong JSON cấu hình, URL hay Git.

   - `SENTINELOPS_ECOMMERCE_ADMIN_TOKEN` và `SENTINELOPS_ECOMMERCE_OPERATOR_TOKEN`
   - `SENTINELOPS_EDUCATION_ADMIN_TOKEN` và `SENTINELOPS_EDUCATION_OPERATOR_TOKEN`

3. Để đọc sự cố Ecommerce, đặt `CONTROL_DATABASE_URL` trỏ đến PostgreSQL thử nghiệm đã khởi tạo schema SentinelOps. Khi bỏ trống, Operations vẫn xác thực người dùng và báo chưa kết nối. Danh sách ba dịch vụ chỉ mô tả cấu hình. Quyền đọc hành động và nguồn đề xuất phụ thuộc lần lượt vào `SENTINELOPS_ACTION_READ_DATABASE_URL` và `SENTINELOPS_RUNBOOK_PROPOSAL_STORE`. Những biến này và token ghi `SENTINELOPS_API_TOKEN` chỉ dành cho Ecommerce.
4. Tại gốc repo, sau khi cài phụ thuộc web, chạy các lệnh sau.

```bash
umask 077
export PYTHONPATH=src:.
VITE_BASE_PATH=/ui/ npm run build --prefix web
python -m sentinelops.workspaces --config docs/delivery/workspaces.example.json \
  --data "$HOME/.local/share/sentinelops/workspaces" --dist web/dist
```

Dùng đúng địa chỉ `127.0.0.1` trong bảng. Trình khởi chạy phục vụ cả hai ứng dụng trong một tiến trình. Nó không khởi động các dịch vụ nghiệp vụ hoặc nguồn telemetry. Đây là cấu hình thử cục bộ. Không công khai các cổng trên Internet.

## Cấu hình và kiểm tra

- Trong Admin, chọn workspace và đổi tên nếu cần. Tên lưu qua lần khởi động kế tiếp. Tên trùng hoặc thay đổi đồng thời sẽ bị từ chối. Ba dịch vụ Ecommerce chỉ đọc.
- Ở Education, chọn **Thêm** trên từng gợi ý rồi kiểm tra kết nối, đặt SLO và lưu. Bốn gợi ý gồm Student, Course, Grade và Tuition. Tạo lưu lượng thật trước khi kiểm tra kết nối. Thử `GET /v1/tuition/estimate` trên cổng Tuition. Nút **Sửa** xuất hiện khi đúng service, method và route đã được lưu.
- Dùng token Operator để xem sự cố. Khi chuyển sang Ecommerce, không mang theo token hoặc ID sự cố Education. Trang `/ready` toàn hệ thống có thể trả 503 nếu thiếu model dù `/ready/incidents` xác nhận kho sự cố Ecommerce đã sẵn sàng.
- Để thử tự động, dùng riêng dữ liệu thử. `web/scripts/check-workspaces.py --config` nhận một tệp bí mật JSON khác với tệp khởi động. Mỗi khóa `ecommerce`, `education` chứa `port`, `admin`, `op`. Giới hạn quyền đọc cho chủ sở hữu. Chạy `python web/scripts/check-workspaces.py --config "$QA_ACCESS" --out "$QA_OUT"` sau khi cài Playwright và Chromium. Bài kiểm tra đổi tên rồi khôi phục tên, có ghi lịch sử và có thể tạo endpoint Tuition.

## Lưu trữ và giới hạn

Chỉ danh mục workspace và lịch sử đổi tên nằm chung ở `directory.db`. Danh mục công khai cho trình duyệt cục bộ gồm ID, tên, loại, cổng và revision. Không dùng bí mật làm tên. Máy chủ phân luồng theo cổng nhận kết nối và kiểm tra Host. Tất cả ứng dụng vẫn dùng chung tài khoản hệ điều hành và tiến trình.

Giữ nguyên đường dẫn dữ liệu qua các lần chạy. Khi dừng ghi, sao lưu danh mục và trọn bộ `education/admin.db`, `education/admin.slo.db`, `education/admin.db.pair.json` theo [quy trình Phase 2](ADMIN_PHASE2.md), bao gồm WAL nếu có. Khôi phục đúng đường dẫn ban đầu. Nếu mất tệp, không dùng thư mục mới để thay thế dữ liệu cũ. Sao lưu PostgreSQL và telemetry riêng.

Để thêm workspace ngoài, người vận hành cấp nguồn telemetry độc lập, token riêng và mục JSON mới với `kind` là `external`, ID chữ thường như `labs`, ba cổng riêng và biến môi trường có tiền tố `SENTINELOPS_LABS_`. ID có dấu gạch ngang đổi thành dấu gạch dưới trong tên biến. Khởi động lại theo quy trình vận hành. Admin không cấp phát cơ sở dữ liệu hoặc cổng qua trình duyệt. ID, loại và cổng ứng dụng đã đăng ký là cố định. Hai cổng khác nhau vẫn có thể trỏ tới cùng một nguồn qua proxy, nên cần kiểm tra cấu hình nguồn khi cấp phát.
