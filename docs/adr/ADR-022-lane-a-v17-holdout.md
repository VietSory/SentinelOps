# ADR-022 — Kết quả holdout Lane A v17: giữ XGBoost

**Trạng thái:** Đề xuất ngày 30/11/2026. `verify-report` đã xác minh report (`verified: true`). Chờ owner duyệt. Thay phần quyết định tạm thời của [ADR-020](ADR-020-ltfp-development.md) đối với Lane A.

**Liên quan:** [kế hoạch v17](../delivery/MODEL_BENCHMARK_V17_PLAN.md), [runbook](../delivery/MODEL_BENCHMARK_RUNBOOK.md), [kết quả Lane A](../delivery/MODEL_BENCHMARK_LANE_A_LOCAL.md), [evidence](../reports/evidence/lane-a-v17-holdout.json).

## Bối cảnh

Lane A so LTFP graph với XGBoost theo tiêu chí ở mục 2 của kế hoạch v17. Gate tuyệt đối Q-07 và gate thay model được kiểm trên holdout local. Xếp hạng được làm trên split evaluation Alibaba, phần chưa dùng cho ứng viên v17.

Protocol `70ac0da3…`, candidates `72edc9d5…` và thiết kế 35 lượt `e97484b3…` được khóa trước khi thu dữ liệu. Registration `5070c24a…` tại commit `374da5b` thu đủ 5 group × 7 slot từ 28/11 đến 29/11. Mỗi group qua `verify-group`, sau đó capture được seal với `verified_slots: 35`, mã `302ab168…`. Hai registration trước bị hỏng do máy sleep và do đồng hồ WSL. Dữ liệu của chúng nằm trong `attempts/` và không được dùng để chấm.

## Kết quả holdout local

Có 20 event gradual eligible, 4 event abrupt và 10 lượt gradual không breach. Phần healthy gồm 3,4 giờ-service. Forecast phải bắt đầu một episode cảnh báo trong khoảng [onset − 300 s, onset). Đây là luật H03 đã khai báo trước.

| Model | AP gradual | Recall lead ≥60 s | Lượt không breach bị cảnh báo | False warning / giờ khỏe |
| --- | ---: | ---: | ---: | ---: |
| XGBoost | 0,864 | 0/20 | 10/10 | 0 |
| LTFP graph | 0,551 | 0/20 | 10/10 | 0 |
| LTFP self-only | 0,241 | 1/20 | 10/10 | 0 |
| Slope | 0,386 | 0/20 | 10/10 | 0 |

Prevalence của gradual là 0,097. Δ recall của LTFP graph so với XGBoost là 0, CI 95% [0; 0], bootstrap 1.000 lần theo 5 group. **Q-07: FAIL** vì recall ≥60 s nhỏ hơn 0,70. Report ghi `benchmark: KEEP`, `reason: q07-failed`, `release: KEEP`.

**Chẩn đoán, phân tích sau khi xem dữ liệu.** XGBoost cảnh báo trước cả 20 event, nhưng episode bắt đầu sớm 330–450 s, tức ngoài cửa sổ 300 s. Vì episode còn kéo dài nên không có episode mới trong cửa sổ, và event bị tính là miss. LTFP graph chỉ cảnh báo trước 10/20 event, sớm 450–570 s. Ngay cả khi tính mọi cảnh báo đang hoạt động trước onset, LTFP graph vẫn kém XGBoost. Phân tích này không thay luật đã khóa và không đổi kết quả gate.

## Xếp hạng trên split evaluation Alibaba

Split evaluation (bucket 8–9), phút 324–352, K=16, ngưỡng lấy nguyên từ freeze. Có 55.901 window chung với 96 positive trên 21 service. Cả 621 window có hàng xóm đều không có positive.

| Model | AP | Recall tại ngưỡng | Flag trên negative |
| --- | ---: | ---: | ---: |
| LTFP self-only | 0,026 | 0,260 | 1,15% |
| LTFP graph | 0,018 | 0,229 | 1,48% |
| XGBoost | 0,0056 | 0,125 | 1,08% |
| Slope | 0,0063 | 0,188 | 12,5% |

CI 95% theo service, 1.000 lần, seed 42: LTFP graph − XGBoost ΔAP [+0,003; +0,037], Δ recall [+0,034; +0,182]. Graph − self-only ΔAP [−0,022; −0,002]. LTFP xếp trên XGBoost trên nhãn proxy Alibaba nhưng flag nhiều negative hơn. Tác dụng riêng của graph là NA. Đã chấm lại 300 window qua đường inference tham chiếu, sai số 0.

## Quyết định đề xuất

1. **KEEP XGBoost.** Release tiếp tục dùng bundle đã kiểm chứng `de38fc6b` (manifest `d52df584…`). Không đổi model trên AWS.
2. **Không thay bằng LTFP.** Gate local thất bại, và LTFP graph kém XGBoost trên holdout local kể cả theo chẩn đoán. Ưu thế trên Alibaba chỉ là xếp hạng trên nhãn proxy.
3. **Graph: INCONCLUSIVE.** Cả Alibaba lẫn testbed local đều không có bằng chứng về giá trị tăng thêm của graph.
4. **Claim cảnh báo sớm.** Không model nào đạt Q-07 theo luật H03. Không được trình bày lead time của XGBoost như một kết quả holdout đã kiểm chứng. Trên testbed, cảnh báo của XGBoost đến sớm hơn horizon 5 phút.

## Hệ quả và việc cho lần sau

- Mọi lần đổi luật khớp, ví dụ tính episode còn hoạt động trong horizon, phải nằm trong protocol mới và holdout mới. Không áp lại luật mới cho dữ liệu `302ab168…`.
- Cả bốn model đều cảnh báo 10/10 lượt không breach. Chi phí cảnh báo sai trên ramp chậm cần được đo riêng trước khi đặt claim.
- Đồng hồ WSL vẫn nhảy khoảng 32 s một lần (issue #0085). Lần capture này có 1 lần nhảy lùi và không làm fail slot. Không tìm thấy cách sửa trên máy này.
- Lane B tự freeze và chấm riêng. ADR này không quyết định cho detector.
