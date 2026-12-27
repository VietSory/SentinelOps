# Phase 2 — Biên bản kiểm chứng thiết kế vòng 2

**Quyết định** — Giữ bước A mở. Chưa cho chuyển dữ liệu thật. Trên bản thử, quay lui khi chỉ DB SLO thay đổi có thể làm mất bằng chứng mới. Cần người thứ hai kiểm lại cách chặn bên dưới. Mốc đối chiếu là `dd9bebb` trên nhánh `work/phase2-investigation`. Xem [kế hoạch và phân công](EXTERNAL_INVESTIGATION_PHASE2.md).

## 1. Từ đăng ký học phần tới nhận định

Hai tiến trình Student API và Course Service dùng SQLite tạm. Mỗi lượt chạy thử một endpoint, GET danh sách môn hoặc POST đăng ký. Mỗi tình huống có ba yêu cầu tới endpoint đó và ba GET xem điểm. Grade hiện là route trong Student API. Các số sau cộng hai lượt GET và POST.

| Tình huống | Phản hồi nghiệp vụ | Trace / span kể cả xem điểm | Kết quả quy tắc |
| --- | --- | --- | --- |
| Bình thường | 6 lần 200 | 12 / 30 | Không chọn dịch vụ |
| Course trả lỗi | 6 lần 503 | 12 / 24 | Course Service |
| Course chậm thêm 320 ms | 6 lần 200 | 12 / 30 | Course Service |
| Course trả lỗi, thiếu span Course | 6 lần 503 | 12 / 18 | Từ chối, `unobserved-peer-boundary` |
| Gỡ lỗi | 6 lần 200 | 12 / 30 | Không chọn dịch vụ |

Cả 30 yêu cầu xem điểm trả 200. Prometheus ghi đúng 9 lần 200 và 6 lần 503 cho từng endpoint thử và lời gọi Course tương ứng. Đăng ký INT305 lặp lại chỉ tăng từ 38 lên 39 chỗ. Cả hai lượt đều kiểm tra thiếu thời điểm nhận, thời điểm tương lai, timeout và phản hồi bị cắt. Không trường hợp nào cho phép hành động.

Dùng OTel Collector 0.162.0 với batch 2 giây, Jaeger 2.21.0 lưu trong RAM và Prometheus 3.5.0 scrape mỗi 5 giây. Tìm theo dịch vụ và khoảng thời gian qua `/api/v3/traces`, không cần biết trước trace ID. Lần tìm đầu có thể trả 404 trước khi batch tới. Thử lại có hạn trong cửa sổ thu thập. Trên POST, lọc thuộc tính HTTP bằng số 503 trả 400, chuỗi "503" trả đúng ba trace. Vì vậy lọc method, route và trạng thái sau giải mã. Nếu chạm giới hạn tìm kiếm, đánh dấu dữ liệu có thể thiếu.

**Giới hạn** — Đây là kiểm chứng bằng ứng dụng thử, bộ đếm và trace thật. Chưa chạy histogram p95 và chu kỳ mở hoặc đóng incident SLO. Chưa có Grade Service độc lập. Không suy ra thời gian khôi phục từ lần GET thành công.

## 2. Hợp đồng cần dùng chung

- Tạo bằng `POST /v1/admin/endpoints`. Ví dụ thân yêu cầu là `{"name":"student-api","method":"POST","route":"/v1/student/enroll","p95_ms":200,"error_rate_pct":5,"enabled":true}`. Phản hồi 201 giữ các trường trên và thêm `{"endpoint_id":"ep-a17c771c05b66559801ec96b4f754953","revision":1}`.
- Máy chủ lấy 128 bit đầu từ `stable_id` của name, method và route đã kiểm tra. Giữ dấu gạch chéo cuối. Không đổi bộ ba khi sửa. Đối chiếu cả bộ ba khi ID trùng.
- Sửa bằng `PUT /v1/admin/endpoints/{id}` với cùng dữ liệu và endpoint_id, dùng `If-Match: "1"` thay cho revision trong thân. Thiếu điều kiện trả 428, revision cũ trả 412. Thành công trả revision 2. Khôi phục tạo revision mới. API cũ trả 409 khi tên mơ hồ. Kiểm tra số endpoint và ghi trong cùng giao dịch. B1 phải thử hai người cùng sửa hoặc thêm route cùng lúc.
- Không có quyền thì không đọc hai trang. Chỉ Admin được quản lý cấu hình. Chỉ Operator được đọc sự cố. Có cả hai quyền được dùng cả hai trang. Kiểm riêng đăng nhập OIDC chỉ có Admin vì client hiện yêu cầu quyền đọc. Khi 401 hoặc 403 do thiếu scope, xóa phiên và cache liên quan. Không gửi token Admin thủ công sang Operations.
- Bằng chứng gắn incident, endpoint, revision, cửa sổ UTC, nguồn và phiên bản chính sách. Giữ `received_at_ns` trên `external-trace-bundle/v1`. Bộ chuyển đổi gắn thời điểm nhận cho từng trace, ánh xạ service_name, parent_span_id, hai mốc ns và status_code. Chỉ xét một span server đầu vào khớp đầy đủ định danh và bắt đầu trong cửa sổ. Ví dụ khi mất span Course, vẫn lưu 503 của Student, không xác nhận cạnh bằng peer đơn lẻ, trả `{"qualified_root":null,"abstained":true,"abstention_reasons":["unobserved-peer-boundary"],"actions_allowed":false}`.
- Quy tắc thử dùng ngưỡng 200 ms, ít nhất hai trace vi phạm, đồng thuận 70% và chênh lệch phiếu 25 điểm phần trăm. Đây là tham số thử chưa hiệu chuẩn. Tính hợp các khoảng chờ, tách lỗi phụ khỏi chậm ở request 200. Chưa suy ra retry chỉ từ hai lời gọi cùng route nếu thiếu dấu hiệu thử lại. Bản thử trả `insufficient-traces` cả khi mọi yêu cầu khỏe. C1 phải phân biệt không có vi phạm với thiếu dữ liệu.

## 3. Quay lui và giới hạn tài nguyên

**#0137** — Tám ca migration v2 đạt, gồm đổi A sang B rồi về A, lịch sử thiếu, lệch phiên bản, thử lại và chặn ghi bảng cũ. Ca bổ sung có 20 dòng bằng chứng trước nâng cấp, 21 sau khi ghi tạm dừng và 22 sau một lần ghi mới. Admin đứng yên. Hàm cũ vẫn cho quay lui. Kiểm tra mới dùng SQLite backup khi đã dừng mọi writer để đối chiếu hai DB gốc và hai DB mới với mốc ngay sau chuyển đổi. Thử nghiệm cho qua bản nguyên vẹn, chặn thiếu DB, tráo DB và thay đổi riêng SLO trước và sau checkpoint WAL.

B1 phải lưu mốc nhất quán bên ngoài hai DB. Chặn mở ghi khi chuyển đổi dang dở. Chỉ chuyển về cặp cũ khi xác nhận chưa có thay đổi. Nếu có dữ liệu mới, giữ nguyên cả hai cặp và đối soát phần phát sinh. Không tự khôi phục đè. Phép thử trong RAM chưa chứng minh được khả năng khởi động lại giữa hai lần ghi mốc.

**#0134** — Thử với dữ liệu mô phỏng. Đọc 5.000 dòng tốn 1.259.547 byte, trang đầu 100 dòng tốn 25.069 byte. Giới hạn đồng thời giảm đỉnh từ 350 xuống 8 nhưng vẫn có 350 truy vấn cho 10 endpoint. B3 phải đo lại sau khi dùng chung truy vấn nguồn. Đề xuất giới hạn Prometheus 1 MiB mỗi phản hồi, Jaeger 4 MiB, 4.096 span, tối đa ba truy vấn đồng thời, 20 trace mặc định, trần 100. Giới hạn một lần đọc 5 giây và toàn lượt 6 giây. Chỉ dùng nguồn phía máy chủ. Không lưu payload trace thô lâu dài. Cần chốt thời hạn giữ bản tóm tắt trước khi lưu vào DB.

**#0136** — Renderer hiện tại giữ lại năm loại giá trị nhạy cảm giả trong phép thử. Bộ lọc thử đã loại cả năm, giới hạn 200 dòng và từ chối HTML vượt 2 MiB. C3 phải kiểm tra lại bằng tệp tải từ giao diện thật, gồm dữ liệu khác incident, revision tương lai, XSS và yêu cầu mạng khi mở ngoại tuyến.

## 4. Bằng chứng và bàn giao

Bộ thử riêng trên máy tại `artifacts/phase2-design-review/` của workspace chính, ngoài Git. Chạy trong bản sao tạm theo README của bộ thử. Không dùng DB thật. Lệnh `python -m pytest -q test_p2_01_v2.py traces.py` đạt 15 ca. `python rollback_guard.py` tái hiện lỗi cũ rồi kiểm cách chặn. `python live.py GET` và `python live.py POST` ghi kết quả theo từng tình huống. Bộ RCA độc lập `python test_external_rca_v2.py` tái hiện sáu lỗi cũ và đạt 21 ca tổng hợp. Chỉ lưu kết quả bộ RCA tổng hợp trong gói.

Người phản biện dữ liệu cần chạy lại #0137 độc lập. Sau đó ưu tiên B1 với bản sao DB và B2 với ba tiến trình. B3 cần kiểm lại mất trace trong điều kiện có tải. Chưa thay đổi runtime, model, benchmark hoặc dịch vụ đang chạy.
