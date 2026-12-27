# Chấm điểm độ trễ bằng model đã huấn luyện

Công cụ dòng lệnh chạy riêng với Python 3.12 và các phụ thuộc ML đã khóa. Kết quả chỉ dùng để đối chiếu. Không kích hoạt release, tạo sự cố hay tự khắc phục.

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

Cần ít nhất 10 phút liên tiếp sau khi phiên bản cấu hình có hiệu lực. Đọc tối đa 65 phút. Hệ thống đối chiếu số lượt với histogram và dùng tổng thời lượng chia cho số lượt. Nếu nguồn thiếu, phiên bản thay đổi hoặc dự báo hết hạn, lệnh dừng mà không tự chọn dữ liệu thay thế. Điểm trên endpoint ngoài chưa được hiệu chuẩn cho quyết định vận hành.
