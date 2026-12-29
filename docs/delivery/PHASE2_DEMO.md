# Đăng ký học phần chậm, có cần dừng cả cổng sinh viên?

Một đơn vị đào tạo nhận phản ánh đăng ký học phần chậm trong đợt mở lớp. Người trực cần quyết định chuyển việc cho đội nào, chức năng nào vẫn dùng được và khi nào có thể báo phục hồi. Dùng dữ liệu sinh viên giả. Hai thao tác cùng qua Student API.

## Câu chuyện người dùng và tiêu chí đạt

| Vai trò | Tình huống và hành động | Bằng chứng để ra quyết định |
| --- | --- | --- |
| Quản trị viên | Khi mở đợt đăng ký, cấu hình riêng POST đăng ký và GET xem điểm trên cùng dịch vụ. | Hai endpoint có ID riêng. Đặt p95 200 ms và lỗi 5% cho cả hai. Nếu người khác đã lưu, tải phiên bản mới trước khi sửa. |
| Sinh viên | Đăng ký một học phần và xem điểm khi Course Service chậm. | Đăng ký thành công nhưng lâu hơn. Xem điểm trả 200. Đừng yêu cầu sinh viên đăng ký lại chỉ vì có cảnh báo. |
| Người trực | Khi nhận phản ánh, xác định phạm vi rồi tìm nơi cần kiểm tra trước. | Chỉ POST mở sự cố. Đối chiếu trace đúng hai phút mở và phiên bản cấu hình. Chuyển bằng chứng cho đội Course khi có đủ span. Nếu thiếu span, yêu cầu kiểm tra telemetry. |
| Trưởng ca | Nhận bàn giao lúc đang mở và sau khi gỡ lỗi. | Đối chiếu cùng ID, endpoint, phiên bản và thời điểm xuất. Chỉ báo phục hồi khi hai phút liên tiếp đạt SLO. Giữ hồ sơ mở để đối chiếu. |

## Trình bày trong 90 giây

Dùng ảnh và HTML lưu từ cùng một lần diễn tập. Nói rõ đây là bản phát lại. Nếu chạy trực tiếp, làm theo [hướng dẫn vận hành](ADMIN_PHASE2.md#4-diễn-tập-thủ-công).

1. **0–15 giây.** Mở cổng sinh viên. “Sinh viên đã đăng ký được. Vì sao vẫn có phản ánh?” Đối chiếu thời gian hai lần gửi và HTTP 200. Một yêu cầu riêng lẻ chưa phải p95.
2. **15–30 giây.** Mở Admin, chỉ hai dòng của student-api. “Cùng một dịch vụ nhưng hai thao tác có cam kết riêng.” Cấu hình này đã có trước khi bơm lỗi. Không sửa ngưỡng giữa sự cố.
3. **30–55 giây.** Trong Operations chọn **Sự cố**, mở **Bằng chứng** của POST rồi bấm **Điều tra**. Đọc đỉnh p95, tỷ lệ lỗi và cạnh Student API gọi Course Service. Xem điểm có tải và vẫn thành công. Ưu tiên kiểm tra Course, chưa có căn cứ dừng cả cổng.
4. **55–70 giây.** Hỏi “Nếu mất trace của Course thì sao?” Dùng ca đối chứng riêng. Khi thiếu span, giữ cảnh báo chậm và từ chối chỉ tên dịch vụ. Không thay dữ liệu của sự cố đang trình bày.
5. **70–90 giây.** Mở hai bản **Xuất HTML** ngoại tuyến. Đối chiếu thời điểm và trạng thái trên cùng sự cố. Người diễn tập gỡ lỗi ở Course. SentinelOps xác nhận hồi phục qua SLO. Giao đội Course kiểm tra vì sao thao tác chậm.

## Chạy trực tiếp

- Thực hiện [chuẩn bị và cấu hình](ADMIN_PHASE2.md#2-chuẩn-bị-dữ-liệu-để-dùng-giao-diện). Mở Admin và Operations bằng hai phiên riêng. Dùng **Thêm endpoint**, sau đó **Tạo endpoint** cho từng dòng. Tạo lưu lượng nền cho cả hai route. Chọn INT312 để thao tác tay khi tải nền dùng INT305.
- Đặt độ trễ 320 ms tại Course, giữ đến khi thấy sự cố. Mỗi chiều cần hai phút UTC đầy đủ với ít nhất 30 yêu cầu mỗi phút, thêm 30 giây chờ dữ liệu và tối đa một chu kỳ đọc thông thường 30 giây. Trong lúc chờ, kiểm tra xem điểm và quyền của hai phiên. Không dùng nút làm mới để thay thời gian đo.
- Lưu hồ sơ mở, gỡ lỗi, duy trì tải rồi làm mới danh sách. Xuất bản hồi phục vào thư mục khác để tránh ghi đè. Nếu chưa đủ dữ liệu, giữ trạng thái chưa xác nhận. Với lịch sử dài, chọn **Xem thêm bằng chứng** và kiểm tra số dòng thực xuất.
- Không ghép hai lần diễn tập chỉ bằng ID. Các DB riêng có thể sinh cùng ID nếu trùng endpoint, phút mở và phiên bản. Ghi tên lần chạy bên cạnh tệp.

## Phạm vi giá trị

Prometheus đo và cảnh báo. Grafana hiển thị xu hướng. Jaeger cho phép xem từng trace. Các dashboard có sẵn tập trung vào Checkout, Payment và Inventory. Phase 1 đã có cấu hình dịch vụ ngoài, mở và hồi phục sự cố. Phần mới là phân biệt nhiều thao tác trên cùng dịch vụ ngoài, gắn điều tra với đúng phiên bản và khoảng vi phạm, rồi bàn giao cùng bằng chứng khi mất kết nối.

p95 được nội suy từ histogram, có thể khác thời lượng span. Số phiếu không phải xác suất. Xếp hạng theo quy tắc không chứng minh nguyên nhân cuối cùng. Không suy ra số sinh viên bị ảnh hưởng từ số request. Không có tự động rollback cho dịch vụ ngoài.
