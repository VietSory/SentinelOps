# Chấm điểm độ trễ bằng model đã huấn luyện

Operations và công cụ dòng lệnh dùng chung đường suy luận trên Python 3.12 với các phụ thuộc ML đã khóa. Kết quả chỉ dùng để đối chiếu. Không kích hoạt release, tạo sự cố hay tự khắc phục.

Bản de38fc6b dùng Isolation Forest cho bất thường và XGBoost cho nguy cơ vượt mức trung bình 750 ms trong 300 giây. Đây là ngưỡng của model, khác p95 tùy chỉnh của endpoint. Không lấy p95 thay trung bình. ADR-022 giữ XGBoost. ADR-023 đổi detector trên demo EKS sang ADSketch + MAD. Khi có `--lane-b-root`, công cụ chấm thêm tổ hợp theo ADR-023 và ADSketch độc lập. Bỏ tùy chọn này để chỉ chạy de38fc6b.

## Lane B v17

Đặt LANE_B_ROOT trỏ tới thư mục `lane-b-v17-final-handoff` chứa `fit/b/fit.json`. Bộ nạp yêu cầu đúng SHA-256 của ADR-023. Bản pilot bị từ chối.

- `combo_flag` là quyết định từng phút của tổ hợp đã hiệu chuẩn. Ngưỡng ADSketch trong tổ hợp là null nên chỉ Median/MAD có quyền bật cờ.
- `adsketch_flag` dùng điểm và ngưỡng độc lập của ADSketch đã huấn luyện. Đây là đối chứng, không thay đổi cấu hình demo.
- `*_entered` đánh dấu bắt đầu một đợt sau hai cờ liên tiếp. Cần hai phút liên tiếp không bật cờ để kết thúc. Chỉ replay có các mốc này. Lệnh live đọc một lần nên chỉ xuất điểm và cờ của phút mới nhất.
- Mốc phút trong replay là thời gian tương đối của dữ liệu. Không dùng để báo cáo thời gian phát hiện trực tiếp.

## Dữ liệu lịch sử

Đặt BUNDLE trỏ đến bundle de38fc6b. Đặt MINUTES trỏ tới thư mục chứa các cặp JSON và Parquet Alibaba MSRTMCR liên tiếp từ archive 0. Đặt REPORT trỏ tới report.json của lần fit. Chạy tại gốc checkout.

```bash
export PYTHONPATH=src:.
python -m scripts.score_external_latency --bundle "$BUNDLE" --lane-b-root "$LANE_B_ROOT" replay \
  --minutes "$MINUTES" --report "$REPORT" > inference.json
python -m scripts.check_external_latency_replay --bundle "$BUNDLE" --lane-b-root "$LANE_B_ROOT" \
  --minutes "$MINUTES" inference.json
```

Chọn tối đa mười dịch vụ có đủ các phút, theo thứ tự tên trên split evaluation. Kiểm tra digest manifest, trọng số, báo cáo và từng tệp Parquet. Thời gian tính bằng phút tương đối của bộ dữ liệu. Kiểm tra lại mỗi 35 cửa sổ với dữ liệu bị cắt ở phút dự đoán. Không dùng điểm này để suy ra mức chính xác, số khách hàng hay số sự cố. Chỉ dùng dữ liệu Alibaba trong phạm vi giấy phép nghiên cứu.

## Một endpoint đang chạy

Dùng môi trường Phase 2 đã cấu hình SENTINELOPS_ADMIN_DATABASE_PATH và SENTINELOPS_ADMIN_PROMETHEUS_URL. Chọn ID endpoint thật đã bật ở Admin. Chạy sau giây 30 của phút UTC để có cửa sổ mới nhất sau watermark. Đây là lệnh chẩn đoán thủ công cho một endpoint. Không chạy vòng lặp trên danh sách dịch vụ.

```bash
PYTHONPATH=src:. python -m scripts.score_external_latency --bundle "$BUNDLE" --lane-b-root "$LANE_B_ROOT" live --endpoint-id "$ENDPOINT_ID"
```

Cần ít nhất 10 phút liên tiếp sau khi phiên bản cấu hình có hiệu lực. Đọc tối đa 65 phút. Hệ thống đối chiếu số lượt với histogram và dùng tổng thời lượng chia cho số lượt. Nếu nguồn thiếu hoặc phiên bản thay đổi, lệnh dừng. Khi dự báo hết hạn, hai trường risk_state và xgboost_score trả về null. Điểm trên endpoint ngoài chưa được hiệu chuẩn cho quyết định vận hành.

## Bật trong Operations

Dùng một tiến trình FastAPI với phụ thuộc ML. Hoàn tất cấu hình [Admin Phase 2](ADMIN_PHASE2.md) và build giao diện trước khi khởi động API. Bật cả hai biến trong môi trường máy chủ. Thư mục BUNDLE chứa manifest.json, detector.joblib và risk.json. Thư mục LANE_B_ROOT chứa fit/b/fit.json.

```bash
export SENTINELOPS_EXTERNAL_ML_BUNDLE="${BUNDLE:?Thiếu thư mục de38fc6b}"
export SENTINELOPS_EXTERNAL_LANE_B_ROOT="${LANE_B_ROOT:?Thiếu thư mục Lane B v17}"
python -m uvicorn sentinelops.main:app --host 127.0.0.1 --port 18000
```

1. Trong Admin, bật endpoint đã gửi dữ liệu về Collector. Mỗi phút cần tối thiểu 30 yêu cầu, đủ 80% lượt scrape và số lượt đo thời lượng khớp bộ đếm yêu cầu. Sử dụng các series có hậu tố `_sum` và `_count` của histogram. Dữ liệu trước khi phiên bản mới có hiệu lực không được sử dụng.
2. Trong Operations, chọn **Sự cố**, mở **Sự cố dịch vụ ngoài** và chọn endpoint trong **Phát hiện bất thường độ trễ**. Có thể xem khi chưa có sự cố. Mục này cần quyền Operator. Token Admin riêng không đủ quyền. Chỉ máy chủ cấu hình đường dẫn model và nguồn Prometheus.
3. Đối chiếu điểm ADSketch độc lập và điểm MAD của cấu hình v17 với ngưỡng tương ứng. Nhãn bất thường trong danh sách nguồn dựa trên cờ ADSketch độc lập. Cờ này chỉ phản ánh một cửa sổ. Người trực kiểm tra thêm diễn biến SLO và trace trước khi báo sự cố.
4. Đọc trạng thái XGBoost cho mức trung bình 750 ms. Hệ thống không chuyển điểm dự báo thành xác suất sự cố. Dự báo chỉ được công bố trong phút tính từ mốc cuối cửa sổ. Với watermark 30 giây, trạng thái hết hạn có thể xuất hiện khoảng 30 giây trước khi có điểm mới.
5. Nếu thiếu dữ liệu, xem số phút liên tiếp. Nếu không tải được điểm, kiểm tra tình trạng nguồn, quyền, phiên bản thư viện và checksum. Không tự chuyển sang trọng số thử nghiệm hoặc dữ liệu lịch sử.

Server đọc theo từng phút UTC sau watermark, kể cả khi chưa mở giao diện. Các phiên dùng chung kết quả của một phút. Hai API GET `/v1/operations/latency-signals` và `/v1/operations/latency-signals/{endpoint_id}` trả danh sách endpoint đang bật và kết quả mới nhất. Tắt endpoint hoặc đổi phiên bản làm mất hiệu lực điểm cũ. Dữ liệu điểm chỉ lưu trong bộ nhớ của tiến trình. Khi khởi động lại, hệ thống đọc lại lịch sử từ Prometheus.

Để quay lại chế độ SLO và trace, bỏ hai biến rồi khởi động lại API. Không cần sửa dữ liệu Admin, model hoặc cấu hình của ba dịch vụ lõi.
