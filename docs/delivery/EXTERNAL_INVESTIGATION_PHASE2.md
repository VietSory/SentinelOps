# Phase 2 — Điều tra sự cố cho dịch vụ bên ngoài

**Trạng thái** — Đã qua bước A sau khi phản biện độc lập kiểm được thay đổi riêng SLO trong WAL. Bản triển khai cục bộ đã tới bước D. Xem [biên bản thiết kế](PHASE2_DESIGN_REVIEW.md) và [hướng dẫn vận hành](ADMIN_PHASE2.md).

**Mốc đối chiếu** — `main` tại `1a275dc`, sau [Phase 1](ADMIN_PHASE1.md). Dùng [hướng dẫn phát hành Phase 1](ADMIN_RELEASE.md) để đối chiếu quyền truy cập, hành vi khi tắt tính năng và quy trình quay lui.

## 1. Người dùng cần làm được gì?

Người quản trị chọn nhiều endpoint của cùng một dịch vụ và đặt ngưỡng riêng. Khi một chức năng bị lỗi, người vận hành mở sự cố trong Operations để biết chức năng nào bị ảnh hưởng, dịch vụ nào đáng kiểm tra trước và bằng chứng nào dẫn đến nhận định đó. Người vận hành có thể xuất hồ sơ HTML và đọc ngoại tuyến.

Ca nghiệm thu chính dùng ứng dụng sinh viên. Khi Course Service chậm, thao tác đăng ký học phần bị ảnh hưởng nhưng xem điểm vẫn bình thường. Khi thiếu trace, giao diện phải giữ thông tin sự cố và nói rõ phần chưa thể kết luận.

**Phạm vi giữ nguyên** — Admin chỉ quản lý cấu hình. Operations quản lý sự cố. Tái sử dụng OpenTelemetry, Prometheus, Jaeger và Grafana. Giữ nguyên ba dịch vụ lõi, model, benchmark và chính sách xử lý hiện tại của chúng. Hoãn đa môi trường, đa khách hàng, ứng dụng di động, nguồn MCP mới và tự động khắc phục dịch vụ ngoài.

## 2. Phân công và trách nhiệm

HQ chịu trách nhiệm chốt hợp đồng dữ liệu, tiếp nhận phản biện, quyết định phạm vi sửa và kiểm tra bản tích hợp. Bảng dưới đây là phân công vòng khảo sát. Cột phản biện áp dụng ở vòng kế tiếp. Tác giả không tự nghiệm thu phần mình viết.

| Mã | Phụ trách | Phản biện | Tệp hoặc luồng cần rà | Đầu ra và phép kiểm đầu tiên |
| --- | --- | --- | --- | --- |
| P2-01 | t24 | t25 | `src/sentinelops/admin/{registry,evaluation,runtime,routes}.py` | `storage.md`. Thử nâng cấp bản sao hai SQLite, kiểm lịch sử, xung đột ghi và sự cố đang mở. |
| P2-02 | t23 | t22 | `src/sentinelops/{trace_query,trace_evidence,admin/telemetry}.py`, `scripts/aws_demo/jaeger_compat.py` | `telemetry.md`. Đối chiếu định dạng trace, hướng gọi, dữ liệu thiếu, giới hạn truy vấn và timeout. |
| P2-03 | t22 | t26 | `src/sentinelops/incidents/{rca,native_rca}.py`, `configs/rca_policy.json` | `rca.md`. Phản ví dụ cho xếp hạng nguyên nhân, tiêu chí từ chối kết luận và khả năng tái lập. |
| P2-04 | t25 | t24 | `src/sentinelops/{api,oidc,api_settings}.py`, `admin/routes.py`, luồng xuất HTML | `security.md`. Ma trận quyền, giới hạn nguồn, cách ly sự cố, thử dữ liệu nhạy cảm giả. |
| P2-05 | t26 | t23 | `scripts/admin_demo/`, `tests/test_admin_demo.py` | `demo.md`. Kiểm lưu lượng thật, truyền trace qua tiến trình, dữ liệu đối chứng và kịch bản phục hồi. |
| P2-06 | t27 | t25 | `web/src/admin/`, `web/src/live/{LiveApp,ExternalIncidents}.tsx`, `verificationExport.ts`, `verificationRecord.ts` | `ux.md`. Luồng VI/EN, trạng thái thiếu dữ liệu, quyền xem và đối chiếu hồ sơ ngoại tuyến. |

Vòng khảo sát ghi bằng chứng tạm tại `/tmp/sentinelops-p2-review/<ID>/`. HQ đưa kết luận đã kiểm chứng vào tài liệu trong repo trước khi chuyển vòng. Ghi rõ commit, lệnh chạy, kết quả, phần dùng dữ liệu mô phỏng, phần dùng dịch vụ thật và giới hạn. Không lưu token hay dữ liệu cá nhân vào báo cáo.

## 3. Trình tự thực hiện và điều kiện chuyển bước

### A. Khảo sát và duyệt thiết kế

Sáu nhóm khảo sát song song trên cùng mốc. HQ chốt các câu hỏi sau bằng bằng chứng và ghi lại quyết định trước khi sửa mã dùng chung.

1. Định danh endpoint theo dịch vụ, phương thức và route chuẩn hóa như thế nào? Khi đổi route hoặc khôi phục cấu hình, sự cố cũ và lịch sử thuộc endpoint nào?
2. API cũ trả gì khi một dịch vụ có nhiều endpoint? Làm sao để ứng dụng cũ không vô tình ghi đè cấu hình khác?
3. Từ incident, có cách nào tìm đúng trace trong cửa sổ xảy ra lỗi nếu chỉ có metrics tổng hợp? Phải thử truy vấn trên Jaeger thật trước khi cam kết khả năng liên kết.
4. Khi nào một cạnh chỉ chứng minh có lời gọi? Cần thêm bằng chứng nào để xếp hạng nguyên nhân? Trường hợp nào phải từ chối kết luận?
5. Giới hạn thời gian, số trace, số truy vấn, kích thước dữ liệu, thời hạn lưu và danh sách trường được xuất là gì? Nếu nguồn chậm hoặc mất, luồng phát hiện sự cố vẫn phải hoạt động.

**Điều kiện qua bước A** — Có ví dụ yêu cầu và phản hồi API, phương án di chuyển và quay lui dữ liệu, mẫu bằng chứng, ma trận quyền, quy tắc RCA và ca kiểm thử đối chứng. Mọi bất đồng ảnh hưởng dữ liệu hoặc kết luận phải được giải quyết.

### B. Dữ liệu, nguồn bằng chứng và ứng dụng mẫu

- **B1, phụ thuộc P2-01 và P2-04.** Cho phép cấu hình nhiều endpoint. Kiểm hai route cùng service, hai method cùng route, thay đổi ngưỡng, tạm dừng, khôi phục và khởi động lại. Giữ độc lập các chuỗi vi phạm và phục hồi. Thử nâng cấp hai lần trên dữ liệu tạm để phát hiện di chuyển trùng.
- **B2, phụ thuộc P2-02 và P2-05.** Dựng Student API gọi Course Service và Grade Service ở tiến trình riêng. Xác minh trace thực sự nối các lời gọi trước khi đánh giá RCA. Chỉ hiển thị truy vấn cơ sở dữ liệu khi có span tương ứng. Dùng dữ liệu sinh viên giả trong môi trường cô lập.
- **B3, phụ thuộc P2-02 và P2-04.** Đọc metrics và trace từ nguồn do phía máy chủ cấu hình. Ghép theo endpoint, thời gian và định danh trace phù hợp. Ghi nguồn, thời điểm, độ đầy đủ, lỗi đọc và các giới hạn. Kiểm trường hợp thiếu span cha, trace trùng, lệch thời gian, request song song và nguồn không phản hồi.

B1 và B2 có thể chạy song song. B3 có thể phát triển bằng fixture sau khi chốt hợp đồng, nhưng chỉ được nghiệm thu sau khi đối chiếu với B2.

### C. Điều tra, giao diện và hồ sơ

- **C1, phụ thuộc B1, B3 và P2-03.** Tạo kết quả điều tra gắn đúng sự cố và phiên bản cấu hình. Phân biệt điểm phát sinh triệu chứng với nguyên nhân nghi ngờ. Mỗi nhận định phải trỏ được tới bằng chứng. Không suy ra quan hệ nhân quả chỉ từ độ trễ lớn nhất hoặc hai lỗi xảy ra cùng lúc.
- **C2, phụ thuộc B1 và P2-06.** Admin cho phép chọn, sửa, tắt và khôi phục từng endpoint. Kiểm xung đột hai người sửa, đổi biểu mẫu trong khi tải và quyền Operator. Không làm thay đổi endpoint khác.
- **C3, phụ thuộc C1, P2-04 và P2-06.** Operations hiển thị chuỗi lời gọi có bằng chứng, diễn biến, nhận định, nội dung còn thiếu và phục hồi. Báo cáo HTML cùng dữ liệu với màn hình, có tóm tắt dễ hiểu và phụ lục kỹ thuật. Kiểm mở ngoại tuyến, không chạy script, không gọi mạng, không lộ trường nhạy cảm.

### D. Nghiệm thu độc lập và phát hành

Người phản biện chạy lại ca lỗi trên bản cũ và bản sửa khi có thể. HQ kiểm diff, tệp mới, phụ thuộc và bằng chứng trước khi tích hợp nguyên commit. Sau tích hợp, chạy trên cùng một SHA sạch.

| Ca kiểm tra | Kết quả bắt buộc |
| --- | --- |
| Hệ thống khỏe | Có đủ lưu lượng cho từng endpoint, không phát sinh sự cố giả. |
| Chỉ Course Service chậm | Đăng ký học phần vi phạm SLO. Xem điểm vẫn hoạt động. Nếu bằng chứng đủ, xếp Course Service trước các dịch vụ chỉ bị ảnh hưởng. |
| Lỗi nội bộ Student API | Không tự động quy lỗi cho Course Service chỉ vì nó xuất hiện trong trace. |
| Hai nguyên nhân khó phân biệt | Trình bày các nghi vấn và phần còn thiếu, không khẳng định một nguyên nhân duy nhất. |
| Mất Jaeger, thiếu trace hoặc mất metrics | Không bịa cạnh hay số đo. Không coi mất dữ liệu là phục hồi. Giữ đường xem sự cố và thông báo giới hạn. |
| Gỡ lỗi khi có đủ dữ liệu | Cùng sự cố phục hồi sau hai cửa sổ khỏe liên tiếp đúng endpoint theo chính sách Phase 1. |
| Đổi cấu hình và khởi động lại | Lịch sử và bằng chứng cũ còn truy xuất được. Không dùng dữ liệu từ endpoint khác để đóng sự cố. |
| Phân quyền và xuất báo cáo | Kiểm các vai trò với API và Chromium. Không trộn thông tin giữa các sự cố. Hồ sơ đọc được khi ngắt mạng. |
| Hồi quy và quay lui | Nâng cấp và quay lui trên bản sao, kiểm toàn vẹn cả hai DB. Ba dịch vụ lõi, UI cũ và cấu hình tắt tính năng vẫn hoạt động. |

Chạy kiểm tra hợp đồng, pytest, Node, TypeScript, build với `VITE_BASE_PATH=/ui/`, Chromium và demo với OTel Collector, Prometheus, Jaeger thật. Đo tải so với mốc Phase 1, ghi riêng độ trễ nguồn và thời gian xử lý. Báo rõ test bỏ qua, lỗi dự kiến, kết quả CI và giới hạn còn lại.

Không phát hành nếu sai quyền, mất dữ liệu, quy sai sự cố, kết luận không có bằng chứng hoặc chưa chứng minh quay lui. Người dùng duyệt riêng thao tác push, merge và triển khai theo đúng đích. Không thay đổi dịch vụ đang chạy trong quá trình thử nghiệm.

## 4. Kết quả khảo sát và phương án đưa ra phản biện

Đây là kết quả của các thử nghiệm độc lập ở mốc Phase 1. Chúng chưa chứng minh rằng các thành phần mới hoạt động cùng nhau.

| Phát hiện | Hướng xử lý đề xuất | Điều phải chứng minh trước khi ghép |
| --- | --- | --- |
| Discovery trả về từng bộ service, method và route, nhưng bảng cấu hình lấy tên dịch vụ làm khóa. | Dùng định danh endpoint bất biến do máy chủ cấp. Giữ riêng các route có dấu gạch chéo cuối nếu hệ thống nguồn phân biệt chúng. Tạo endpoint mới khi đổi danh tính. | Một client cũ chỉ biết tên dịch vụ không được ghi nhầm endpoint. Hai client cùng sửa một bản phải nhận một thành công và một xung đột. |
| Trên SQLite tạm, chuyển hai DB có thể dừng giữa chừng. Thử nghiệm ban đầu phát hiện lệch phiên bản và chạy tiếp được. | Giữ revision gốc để đối chiếu. Chỉ cấu hình đang hoạt động trước nâng cấp mới được tiếp tục giám sát. Ghi rõ nguồn của bản ghi tạm dừng do chuyển đổi. | Sao lưu nhất quán cả hai DB. Khi phiên bản lệch, khóa ghi và đánh giá dữ liệu chưa chuyển xong. Kiểm dữ liệu mới phát sinh sau nâng cấp trước khi chọn cách quay lui. |
| Demo đang tạo trace mới cho mỗi request. Bộ giải mã đọc được span đơn nhưng không có liên kết giữa các dịch vụ. | Truyền W3C Trace Context qua HTTP. Gắn span client và server. Chỉ coi quan hệ cha con đã đối chiếu là cạnh quan sát được. Nhãn peer đơn lẻ chỉ là gợi ý. | Từ một lần đăng ký, truy xuất được trace cùng ID qua hai tiến trình. Lọc đúng cửa sổ và endpoint. Không dùng tổng hợp Prometheus để suy ra một trace cụ thể. |
| Thử nghiệm RCA với 12 tình huống mô phỏng chạy được độc lập. Các ngưỡng trong thử nghiệm chưa được hiệu chỉnh. | Tách chính sách cho dịch vụ ngoài. Tính thời gian không trùng nhau khi có nhánh song song. Không quy lỗi cho lần thử lại đã thành công. Chưa đủ căn cứ tại ranh giới không quan sát được thì từ chối kết luận. | Phản biện bằng dữ liệu chưa dùng để thiết kế quy tắc. Không biến tỷ lệ đồng thuận thành xác suất. Không gắn tên model cho kết luận từ quy tắc. |
| Đọc dữ liệu lịch sử, telemetry và trace có thể làm tăng tải theo số endpoint. | Chỉ dùng địa chỉ nguồn do máy chủ cấu hình. Giới hạn kích thước phản hồi, thời gian và số truy vấn đồng thời. Phân trang dữ liệu dài và ghi rõ phần thiếu. | Thử nguồn chậm, phản hồi lớn, gián đoạn và dữ liệu ngoài phạm vi. Báo cáo HTML chỉ dùng trường đã cho phép. Không mở thêm quyền AWS hoặc quyền khắc phục. |
| Luồng đăng ký chưa được tạo tải bởi script mẫu. Thử 30 lượt GET theo seed 42 cho 9 lượt học phần và 21 lượt điểm. | Dùng lưu lượng xác định cho từng endpoint, giữ thao tác đăng ký trên dữ liệu giả riêng. Tách lỗi giao diện từng chức năng. Ưu tiên SQLite cục bộ cho demo. | Đủ mẫu từng cửa sổ. Đăng ký lặp không phát sinh lỗi nghiệp vụ giả. Chờ xác nhận xuất telemetry trước khi kết thúc bài thử. |

### Luồng API và giao diện để kiểm tra chéo

- Admin thao tác từng endpoint. Phương án đầu tiên dùng `POST /v1/admin/endpoints` để tạo, `PUT /v1/admin/endpoints/{id}` để sửa có revision, và `GET /v1/admin/endpoints/{id}/history` để xem lịch sử. Không thêm API ghi theo lô trong vòng đầu. Nếu nhiều endpoint làm yêu cầu cũ mơ hồ, trả lỗi rõ ràng trước khi ghi.
- Operations tiếp tục dùng `/v1/operations/external-incidents`. Máy chủ thu thập và lọc bằng chứng. Trình duyệt không nhận địa chỉ nguồn tùy ý hay khóa truy cập telemetry. Kết quả phải gắn với incident, endpoint, phiên bản cấu hình, cửa sổ đo và phiên bản chính sách.
- Tái sử dụng luồng xuất hồ sơ hiện có với nguồn dữ liệu dịch vụ ngoài riêng. Không suy ra người phê duyệt, hành động hay chỉ số chưa có. Số liệu và lý do từ chối kết luận phải khớp trên màn hình và trong tệp.
- Bước tiếp theo là phản biện chéo theo bảng phân công, sau đó thử một đường đi hoàn chỉnh từ request đến bằng chứng. Chỉ mở rộng giao diện khi đã kiểm chứng được nguồn dữ liệu cần hiển thị.

## 5. Biên bản phản biện vòng 1

HQ giữ bước A mở. Các lỗi trong bản thử di chuyển dữ liệu và RCA dưới đây chưa tồn tại trong mã sản phẩm Phase 1. Không dùng kết quả kiểm thử nguyên mẫu để tuyên bố tính năng đã sẵn sàng.

| Hạng mục | Phát hiện | Quyết định và điều kiện kiểm lại |
| --- | --- | --- |
| P2-01, #0133 | Khi đổi A sang B rồi về A, trạng thái lưu chậm có thể làm mất bằng chứng tắt B. Bản cũ có thể ghi vào bảng đã ngừng sử dụng. Dữ liệu thiếu lịch sử có thể bị bỏ sót. | Giữ revision gốc. Dừng chuyển đổi nếu không đối soát được dữ liệu. Kiểm cả hai chiều lệch phiên bản. Chặn ghi bằng phiên bản cũ. Không khôi phục đè lên dữ liệu mới. Phải diễn tập cách giữ và đối soát các thay đổi sau nâng cấp. |
| P2-02 và P2-05, #0131 | Bộ truy vấn cũ không nhận dịch vụ sinh viên. Thiếu trace ID đầu vào, span có thể nằm ở nhiều phần phản hồi và mã HTTP có cả kiểu số lẫn chuỗi. Phép thử đọc ngay thấy 0/3 trace, sau 500 ms thấy 3/3. | Dùng truy vấn chỉ đọc phía máy chủ, tách khỏi bộ lọc ba dịch vụ lõi. Phân biệt chậm xuất với mất dữ liệu. Kiểm tra theo số lượng đã nhận và thời hạn, không coi chờ cố định là thành công. Không suy ra cạnh từ span thiếu cha. |
| P2-03, #0132 | Sáu ca mới phát hiện nhận nhầm retry, lỗi phụ lấn át độ trễ chính, tính thiếu các lần gọi nối tiếp, quy oan caller khi timeout và thiếu tham chiếu span. | Thử lại cần cùng đích, method, route và bằng chứng cùng thao tác. Phân tích theo triệu chứng của sự cố. Hợp khoảng thời gian, tránh cộng trùng. Nếu không phân biệt được timeout, trả chưa đủ bằng chứng. Kiểm lại cả 12 ca cũ và 6 ca mới. |
| P2-04, #0134 | Bản đo cục bộ trả gần 1,95 MB cho 5.000 dòng bằng chứng. Một chu kỳ hiện có thể cần 35 truy vấn mỗi endpoint. | Đo giới hạn byte, đồng thời, phân trang và thời gian. Kiểm khi truy vấn bị giới hạn vẫn phân biệt được dữ liệu thiếu. Không cho trình duyệt nhập URL nguồn. Ghi riêng rủi ro hạ tầng AWS ngoài phạm vi laptop. |
| P2-06 | Đề xuất ghi theo lô và khóa theo tên xung đột với mô hình nhiều endpoint. Một số trạng thái quyền và lý do từ chối kết luận chưa được mô tả. | Thống nhất tạo bằng POST, sửa theo ID bằng PUT, từng endpoint một. Kiểm đủ Producer, Operator, Approver và Admin. Hồ sơ VI/EN nêu rõ suy luận từ quy tắc, có tham chiếu nguồn và không lẫn sự cố lõi. |

Chỉ chuyển sang B khi người phản biện xác nhận lại bằng phép thử độc lập. Nếu chưa có Jaeger thật, ghi rõ phần chưa kiểm chứng và giữ điều kiện nghiệm thu truy vấn thật cho B2/B3.
