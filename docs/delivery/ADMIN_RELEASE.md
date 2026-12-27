# Phát hành Admin giai đoạn 1

**Phạm vi hỗ trợ** là bản chạy trên laptop với một tiến trình API, hai tệp SQLite và nguồn số liệu Prometheus tin cậy. Tính năng mặc định tắt. Xem [hướng dẫn cấu hình và chạy thử](ADMIN_PHASE1.md).

## Thay đổi

- Admin tại `/ui/admin/` quản lý dịch vụ, khám phá endpoint, kiểm tra kết nối, ngưỡng SLO và lịch sử cấu hình. Khôi phục tạo phiên bản mới.
- Operations tại `/ui/` hiển thị sự cố dịch vụ ngoài cùng bằng chứng. Hai phút liên tiếp vi phạm mở sự cố. Hai phút liên tiếp đạt yêu cầu trên cùng phương thức và đường dẫn mới xác nhận phục hồi.
- Mỗi tên dịch vụ có một endpoint được giám sát tại một thời điểm. Khi chuyển endpoint, sự cố cũ vẫn mở. Muốn kiểm chứng phục hồi, hãy giám sát lại endpoint cũ và thu đủ dữ liệu mới.
- Dịch vụ ngoài chỉ dùng SLO. Chưa hỗ trợ tách môi trường, đa khách hàng, dự báo bằng model hoặc tự động khắc phục.

## Trước khi bật

1. Ghi lại phiên bản ứng dụng, cấu hình và vị trí dữ liệu hiện tại. Chạy một tiến trình API trên bộ lưu trữ cục bộ có quyền ghi. Đặt tệp ngoài thư mục phục vụ web.
2. Xác nhận thiết lập nhận dạng. Token Admin và Operator cục bộ phải khác nhau. Với OIDC, nhà cung cấp phải cấp đúng quyền theo vai trò. Cấu hình Cognito trong `infra/aws/operator_identity.tf` hiện chưa cấp quyền Admin. Không bật trên AWS khi chưa kiểm chứng phân quyền với nhà cung cấp thật.
3. Dùng nguồn telemetry được kiểm soát. Việc đối chiếu nhãn dịch vụ không xác thực danh tính bên gửi.
4. Build với `VITE_BASE_PATH=/ui/`. Thiết lập biến theo hướng dẫn, bật `SENTINELOPS_ENABLE_ADMIN=true` trong môi trường đã được duyệt và khởi động API theo quy trình vận hành.

## Nghiệm thu người dùng

| Thao tác | Kết quả cần thấy |
| --- | --- |
| Mở trực tiếp Admin và tải lại trang | Có thể đăng nhập, cấu hình đã lưu vẫn còn |
| Dùng token Operator mở Admin | Bị từ chối và không ghi được cấu hình |
| Kết nối hai ứng dụng mẫu | Cả hai được khám phá. Kiểm tra kết nối báo sẵn sàng khi đủ dữ liệu |
| Đổi ngưỡng ở hai cửa sổ cùng phiên bản | Lần ghi sau nhận 409 và yêu cầu nạp lại |
| Tắt, bật rồi khôi phục cấu hình | Lịch sử giữ cả phiên bản cũ và mới |
| Mô phỏng 503 ở Shipping | Chỉ Shipping mở sự cố trong Operations. Student vẫn hoạt động |
| Gỡ lỗi và duy trì lưu lượng | Cùng sự cố được xác nhận phục hồi với đủ hai cửa sổ khỏe |

Ghi lại commit, người nghiệm thu, thời điểm, kết quả và mã sự cố. Không đưa token vào ảnh chụp hoặc biên bản.

## Giám sát và giới hạn

Kiểm tra `GET /health`, lần cuối nhận dữ liệu, lịch sử thay đổi và lỗi đọc nguồn. Khi mất telemetry, kiểm tra nguồn trước khi kết luận dịch vụ đã phục hồi. Chu kỳ xử lý đọc tối đa năm cửa sổ, hiện dùng 35 truy vấn Prometheus cho mỗi dịch vụ đang bật. Thời gian xử lý tăng khi nguồn chậm. Đo với tải thực trước khi tăng số dịch vụ.

## Quay lui

Quay lui khi có truy cập sai quyền, sự cố gắn nhầm dịch vụ, mất dữ liệu hoặc ảnh hưởng Operations. Chỉ thực hiện trên đích đã được phê duyệt.

1. Ghi nhận mã lỗi và thời điểm. Tạm dừng chỉnh cấu hình. Sao lưu SQLite bằng cơ chế backup nhất quán cho cả tệp cấu hình và tệp `<stem>.slo.db`. Nếu sao chép trực tiếp, dừng mọi tiến trình ghi trước và bảo toàn cả các tệp WAL tương ứng.
2. Đặt `SENTINELOPS_ENABLE_ADMIN=false` rồi khởi động lại API. Nếu cần, trở về bản ứng dụng và cấu hình đã ghi nhận. Giữ nguyên các tệp dữ liệu.
3. Kiểm tra `/health` và `/ui/` trả 200. Kiểm tra `/ui/admin/`, `/v1/admin/services` và `/v1/operations/external-incidents` trả 404. Kiểm tra lại một tác vụ Operations đang sử dụng.
4. Trước khi bật lại, kiểm tra tính toàn vẹn của bản sao, số phiên bản và danh sách sự cố. Chỉ bật sau khi nguyên nhân đã được xử lý. Đối chiếu lịch sử và xác nhận dữ liệu mới từ đúng endpoint.
