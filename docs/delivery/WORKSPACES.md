# Chạy hai workspace trên laptop

Mở [Sự cố](http://127.0.0.1:8011/ui/) hoặc [Admin](http://127.0.0.1:8011/ui/admin/). Chọn **Quản lý workspace** rồi chọn Ecommerce hoặc Education. Địa chỉ trang giữ nguyên. Tab ghi nhớ lựa chọn khi tải lại. Đổi workspace sẽ kết thúc phiên hiện tại. Đăng nhập lại bằng token đúng vai trò của workspace vừa chọn.

Ecommerce dùng kho sự cố PostgreSQL của Checkout, Payment và Inventory. Education có SQLite, Prometheus và Jaeger riêng. Trình khởi chạy vẫn cần cổng 8012 cho ứng dụng Education. Các yêu cầu Education từ giao diện chung đi qua tiền tố `/v1/workspaces/education` trên cổng 8011.

Xem [hướng dẫn AWS dev](../../scripts/aws_demo/REBUILD.md#hai-workspace-trên-eks) để dựng trên EKS với Cognito.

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

Dùng đúng địa chỉ `127.0.0.1` ở hai liên kết trên. Trình khởi chạy phục vụ cả hai ứng dụng trong một tiến trình. Nó không khởi động các dịch vụ nghiệp vụ hoặc nguồn telemetry. Đây là cấu hình thử cục bộ. Không công khai các cổng trên Internet.

## Cấu hình và kiểm tra

- **Các mục chung trên `/ui/admin/`**:
  - **Dịch vụ**: quản lý hợp nhất các endpoint đã đăng ký, lọc theo trạng thái (`Tất cả`, `Đang bật`, `Đã tắt`, `Đã lưu trữ`) và xem **Lịch sử** cấu hình (chỉ đọc).
  - **Dịch vụ lõi**: hiển thị 3 dịch vụ Ecommerce được bảo vệ gồm `checkout-service` (`POST /v1/checkout`), `payment-service` (`POST /v1/payments/charge`) và `inventory-service` (`GET /v1/inventory/{sku}`). Không thể tạm tắt hoặc lưu trữ ba dịch vụ lõi; chỉ cho phép điều chỉnh lớp phủ **SLO**.
  - **Không gian**: quản lý workspace logic (khi bật `management_enabled`).
  - **Nguồn dữ liệu**: bật/tắt nguồn telemetry ngay trong ứng dụng; trạng thái này được áp dụng trực tiếp cho luồng truy vấn telemetry và điều tra.
  - **Tùy chọn & thông báo**: sự kiện thông báo **SNS** chỉ khả dụng khi workspace gốc **Ecommerce** đã cấu hình SNS (`sns_configured = true`).
- **Lưu trữ & khôi phục (archive/restore)**: các endpoint không phải lõi có thể lưu trữ để ẩn khỏi danh sách hoạt động và khôi phục lại bất cứ lúc nào; lịch sử cấu hình vẫn được giữ nguyên.
- **Workspace logic**: workspace con kế thừa thông tin xác thực và nguồn telemetry từ workspace gốc, nhưng cô lập danh bạ endpoint, cấu hình SLO, lịch sử và tùy chọn người dùng. Không tự cấp phát hạ tầng cloud, cơ sở dữ liệu hay cổng mới. Giới hạn tối đa **12** workspace (bao gồm cả workspace đã lưu trữ). Không hỗ trợ tạo workspace con lồng nhau; các thao tác tạo, đổi tên, lưu trữ hoặc kích hoạt lại phải thực hiện từ workspace gốc.
- **Ràng buộc Cognito**: khi chạy với Cognito OIDC (ví dụ trên EKS), quyền truy cập bị giới hạn theo nhóm workspace (`cognito:groups`) và mã định danh subject không phải email (1–128 ký tự `[A-Za-z0-9._-]`).
- Trong Admin, chọn workspace và đổi tên nếu cần. Tên lưu qua lần khởi động kế tiếp. Tên trùng hoặc thay đổi đồng thời sẽ bị từ chối.
- Ở Education, chọn **Thêm** trên từng gợi ý rồi kiểm tra kết nối, đặt SLO và lưu. Bốn gợi ý gồm Student, Course, Grade và Tuition. Tạo lưu lượng thật trước khi kiểm tra kết nối. Thử `GET /v1/tuition/estimate` trên cổng Tuition. Nút **Sửa** xuất hiện khi đúng service, method và route đã được lưu.
- Để thử cửa hàng demo Ecommerce cục bộ kết nối thật tới `inventory-service` và `checkout-service`, xem [hướng dẫn Commerce Demo Storefront](../../scripts/commerce_demo/README.md).
- Dùng token Operator để xem sự cố. Khi chuyển sang Ecommerce, không mang theo token hoặc ID sự cố Education. Trang `/ready` toàn hệ thống có thể trả 503 nếu thiếu model dù `/ready/incidents` xác nhận kho sự cố Ecommerce đã sẵn sàng.
- Để thử tự động, dùng riêng dữ liệu thử. `web/scripts/check-workspaces.py --config` nhận một tệp bí mật JSON khác với tệp khởi động. Mỗi khóa `ecommerce`, `education` chứa `port`, `admin`, `op`. Giới hạn quyền đọc cho chủ sở hữu. Chạy `python web/scripts/check-workspaces.py --config "$QA_ACCESS" --out "$QA_OUT"` sau khi cài Playwright và Chromium. Bài kiểm tra đổi tên rồi khôi phục tên, có ghi lịch sử và có thể tạo endpoint Tuition.

## Lưu trữ và giới hạn

Chỉ danh mục workspace và lịch sử đổi tên nằm chung ở `directory.db`. Danh mục công khai cho trình duyệt cục bộ gồm ID, tên, loại, cổng và revision. Không dùng bí mật làm tên. Máy chủ phân luồng theo cổng nhận kết nối và kiểm tra Host. Tất cả ứng dụng vẫn dùng chung tài khoản hệ điều hành và tiến trình.

Giữ nguyên đường dẫn dữ liệu qua các lần chạy. Khi dừng ghi, sao lưu danh mục và trọn bộ `education/admin.db`, `education/admin.slo.db`, `education/admin.db.pair.json` theo [quy trình Phase 2](ADMIN_PHASE2.md), bao gồm WAL nếu có. Khôi phục đúng đường dẫn ban đầu. Nếu mất tệp, không dùng thư mục mới để thay thế dữ liệu cũ. Sao lưu PostgreSQL và telemetry riêng.

Để thêm workspace ngoài, người vận hành cấp nguồn telemetry độc lập, token riêng và mục JSON mới với `kind` là `external`, ID chữ thường như `labs`, ba cổng riêng và biến môi trường có tiền tố `SENTINELOPS_LABS_`. ID có dấu gạch ngang đổi thành dấu gạch dưới trong tên biến. Khởi động lại theo quy trình vận hành. Admin không cấp phát cơ sở dữ liệu hoặc cổng qua trình duyệt. ID, loại và cổng ứng dụng đã đăng ký là cố định. Hai cổng khác nhau vẫn có thể trỏ tới cùng một nguồn qua proxy, nên cần kiểm tra cấu hình nguồn khi cấp phát.

### Chấm điểm độ trễ cho từng endpoint

Bản triển khai tùy chọn dùng hai bộ mô hình đã ghim theo ADR-022 và ADR-023.
Dùng thư mục riêng chứa `alibaba-v2022/{manifest.json,detector.joblib,risk.json,report.json}`
và `fit/b/fit.json` làm build context. Không đưa dữ liệu mô hình vào Git.

```sh
docker build -f web/deployment/Dockerfile.latency --build-arg LIVE_IMAGE="$LIVE_IMAGE" -t "$LATENCY_IMAGE" "$MODEL_DIR"
```

Dùng ảnh này cho hai container giao diện. Bước build kiểm tra cả hai bộ mô hình bằng tài khoản chạy ứng dụng.
Khi chạy WorkspaceServer, đặt `SENTINELOPS_<WORKSPACE>_EXTERNAL_ML_BUNDLE` trỏ tới
`alibaba-v2022` và `SENTINELOPS_<WORKSPACE>_EXTERNAL_LANE_B_ROOT` trỏ tới thư mục chứa `fit/`.
Workspace con dùng chung mô hình với cha và chấm điểm khi có yêu cầu.
Sau khi thêm hoặc sửa endpoint, cần đủ cửa sổ dữ liệu liên tiếp kể từ lúc cấu hình có hiệu lực.
Trạng thái thiếu dữ liệu không đồng nghĩa với dịch vụ bình thường. Các điểm dự báo này chỉ để quan sát,
không kích hoạt khắc phục tự động.
