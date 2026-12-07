# ADR-023 — Kết quả Lane B v17 trên Alibaba và quyết định chuyển demo EKS sang ADSketch

**Trạng thái** **Accepted** ngày 07/12/2026, owner duyệt. Đề xuất ngày 30/11/2026. `verify-report` trả `status: ready` cho report Alibaba. Owner giữ kết quả benchmark bên dưới và quyết định chuyển detector của demo EKS dev sang ADSketch, xem [Quyết định của owner](#quyết-định-của-owner-chuyển-demo-eks-sang-adsketch).

**Liên quan** [ADR-021](ADR-021-lane-b-v17-preregistration.md), [kế hoạch v17](../delivery/MODEL_BENCHMARK_V17_PLAN.md), [runbook](../delivery/MODEL_BENCHMARK_RUNBOOK.md), [Lane B local](../delivery/MODEL_BENCHMARK_LANE_B_LOCAL.md).

## Bối cảnh và freeze

Lane B so ADSketch + MAD với Isolation Forest theo [ADR-021](ADR-021-lane-b-v17-preregistration.md). Freeze khóa `lanes = ["b"]` tại clean commit `db84210ad330bed1361e5be6a2b68287ae2d66df`. Commit này được dùng thay cho `794225b` để đưa vào freeze hai bản sửa của #109 (thứ tự reason trước onset và availability theo thành phần combo đang bật) cùng refactor persistence của #110.

Đường dẫn dưới đây tính từ `bench/lane-b-v17-final/` ngoài Git.

| Artifact | SHA-256 của tệp |
| --- | --- |
| `freeze/protocol.json` | `d26c1d2fe423b3fde2263816221dd0b5499c427e44007dad1d7ee9d2c0630589` |
| `freeze/candidates.json` | `b250bd1f2540b782e45e732497cd3537d61e89a647283e76eda92a69074e1e09` |
| `fit/b/fit.json` | `113e847de028b371cb47f5470c26a9b3cd9578bfcd396b8ae2d7987a124ab076` |
| `calibration/b/calibration.json` | `22b2b1f9e8705560ce35afe4a5501db819badb79e11ba8541bed7a04a5dbabe9` |
| `report/b/alibaba-proxy/replay/manifest.json` | `9a03191cba2ee801d8fcefb7003c3436c07881d6db99e1ab01afd18ecf330861` |

F5 round-trip qua JSON có sai số tuyệt đối lớn nhất **0,0** trên 5.901 score (dung sai `1e-6`). Mỗi dòng dùng 17/1.784 negative flag ở calibration (0,953%, trong budget 1%). Tìm kiếm 9.486 cặp ngưỡng chọn `t_ads = null`, `t_mad = 25.618396982867424` và ngưỡng combo 1,0. Ngưỡng MAD bằng ngưỡng solo, nên combo cho cùng cờ, availability và alert với Median/MAD. Persistence cần hai bucket.

## Xếp hạng trên split evaluation Alibaba

Split evaluation là bucket 8–9, phút 324–352, với warmup nhân quả từ phút 259. Nhãn proxy từng phút theo `alibaba-proxy-event/v1` dùng latency > 2,0 × median của 5–60 phút trước. Report lấy số từ `detector.csv` và `summary.json` dưới `report/b/alibaba-proxy/replay/`. Receipt windows, projection, admission và descriptor score nằm dưới `input/alibaba-eval/`. `run-log/verify.json` và `run-log/alibaba/verify-report.json` ghi kết quả verify freeze và verify report.

### Support D1

Có **494 event eligible trên 377 service**. Ledger có 2.129 event trên 777 service, gồm 1.635 event ineligible.

| Reason ineligible | Event |
| --- | ---: |
| `onset-before-scoring-range` | 1.471 |
| `insufficient-pre-onset-history` | 0 |
| `unknown-pre-onset-history` | 50 |
| `insufficient-follow-up` | 114 |

Trong cửa sổ chấm có 60.488 phút-service quan sát được trên 2.204 service, gồm 58.157 có nhãn và 2.331 row `UNKNOWN`. Input kể cả warmup có 196.129 row trên 2.264 service. Oracle có 49.779 phút-service khỏe (829,65 giờ).

### Bảng B

| Model | TP | FP | FN | Precision | Recall | Event F1 | False incident / giờ-service khỏe có score | False incident | Giờ-service khỏe có score | Alert censored |
| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| Isolation Forest (`isolation_forest`) | 47 | 84 | 447 | 0,358779 | 0,095142 | 0,150400 | 0,060968 | 50 | 820,1 | 40 |
| Median/MAD (`median_mad`) | 167 | 76 | 327 | 0,687243 | 0,338057 | 0,453189 | 0,062188 | 51 | 820,1 | 51 |
| ADSketch, biến thể tìm kiếm giới hạn (`adsketch`) | 145 | 67 | 349 | 0,683962 | 0,293522 | 0,410765 | 0,051213 | 42 | 820,1 | 49 |
| ADSketch + MAD (`adsketch_mad_or`) | 167 | 76 | 327 | 0,687243 | 0,338057 | 0,453189 | 0,062188 | 51 | 820,1 | 51 |

FP của event F1 đếm mọi alert unmatched ngoài vùng censor. `false_incidents_per_healthy_service_hour` chỉ đếm alert unmatched phát tại phút khỏe. Mỗi model có score cho 57.389/60.488 row trong cửa sổ chấm, 3.099 row thiếu score. Cả 57.389 row có score chung đều có nhãn. Warmup có 110.661/135.641 row có score ở mỗi model.

### Coverage và so sánh theo cặp

Coverage lấy giá trị nhỏ hơn giữa tỷ lệ phút khỏe cùng có score và tỷ lệ event eligible mà cả hai model có ít nhất một score trong cửa sổ match.

| Cặp (vế trái − vế phải) | Phút khỏe cùng có score | Event eligible cùng có score | Coverage |
| --- | ---: | ---: | ---: |
| `adsketch_mad_or` − `isolation_forest` | 49.206/49.779 | 494/494 | 0,988489 |
| `median_mad` − `isolation_forest` | 49.206/49.779 | 494/494 | 0,988489 |
| `adsketch_mad_or` − `median_mad` | 49.206/49.779 | 494/494 | 0,988489 |
| `adsketch` − `isolation_forest` | 49.206/49.779 | 494/494 | 0,988489 |
| `adsketch` − `median_mad` | 49.206/49.779 | 494/494 | 0,988489 |

Bootstrap ghép cặp theo nguyên service trên 2.264 nhóm, gồm 377 service có event eligible. Mỗi CI 95% có **1.000 replicate hợp lệ và 0 undefined**, seed 42. Trong từng ô, số sau CI là mẫu số quan sát của vế trái / vế phải. Mẫu số của precision là TP + FP, của recall là TP + FN, của F1 là 2 × TP + FP + FN, và của Δ rate là giờ-service khỏe có score.

| Cặp (vế trái − vế phải) | Δ precision | Δ recall | Δ event F1 | Δ false incident / giờ-service khỏe có score |
| --- | --- | --- | --- | --- |
| `adsketch_mad_or` − `isolation_forest` | [+0,235256 đến +0,418930] (243 / 131) | [+0,191284 đến +0,295094] (494 / 494) | [+0,241606 đến +0,361619] (737 / 625) | [−0,018269 đến +0,020647] (820,1 / 820,1) |
| `median_mad` − `isolation_forest` | [+0,235256 đến +0,418930] (243 / 131) | [+0,191284 đến +0,295094] (494 / 494) | [+0,241606 đến +0,361619] (737 / 625) | [−0,018269 đến +0,020647] (820,1 / 820,1) |
| `adsketch_mad_or` − `median_mad` | [0 đến 0] (243 / 243) | [0 đến 0] (494 / 494) | [0 đến 0] (737 / 737) | [0 đến 0] (820,1 / 820,1) |
| `adsketch` − `isolation_forest` | [+0,240301 đến +0,404177] (212 / 131) | [+0,154301 đến +0,241454] (494 / 494) | [+0,205914 đến +0,309376] (706 / 625) | [−0,025500 đến +0,006078] (820,1 / 820,1) |
| `adsketch` − `median_mad` | [−0,053477 đến +0,045674] (212 / 243) | [−0,076624 đến −0,015964] (494 / 494) | [−0,079903 đến −0,010942] (706 / 737) | [−0,025415 đến +0,002464] (820,1 / 820,1) |

### Đóng góp ADSketch và nhãn proxy

`adsketch_increment` so với Median/MAD solo ghi `combo_only_matched_events = []`, `mad_only_matched_events = []`, `delta_tp = 0`, `delta_fp = 0` và `delta_false_incidents_per_healthy_service_hour = 0`. Đối chứng `mad_at_combo_threshold` (`t_ads = null`, cùng `t_mad`) có TP/FP/FN = 167/76/327 và 51 false incident trên 820,1 giờ-service khỏe có score (0,062188). Phần quy cho ADSketch là `attributable_matched_events = []` (0 event) và `attributable_false_incidents = 0`.

Ba cách dùng nhãn proxy theo [ADR-021 §2](ADR-021-lane-b-v17-preregistration.md#2-ứng-viên-adsketch_mad_or-hiệu-chuẩn-chung-và-tên-hàng-adsketch).

1. Cả ba detector lọc normal reference bằng nhãn train.
2. ADSketch dùng nhãn dương để xác nhận pattern discovery.
3. Ngưỡng combo `adsketch_mad_or` tối đa hóa trực tiếp số positive calibration bị flag. IF và MAD solo ràng buộc budget theo negative, lấy tập ngưỡng ứng viên từ mọi score calibration có nhãn (kể cả positive) theo `calibrate()` và không tối ưu số positive bị flag.

Oracle D1 dùng cùng họ nhãn 2,0×, tạo lợi thế cấu trúc cho model học từ nhãn này. Novel là `NA` (`insufficient-support`, 6 positive). MTTD không được dùng làm ưu điểm xếp hạng vì replay dùng bucket 60 s và Q-06 cần clock arrival-aware.

## Quyết định đề xuất

1. **KEEP Isolation Forest trong xếp hạng Alibaba** (`higher-false-incident-cost`). Cặp chính qua điều kiện support, coverage, bootstrap và biên F1 không kém hơn. Nhánh 6 trả `KEEP` vì combo có rate cao hơn IF theo điểm ước lượng, 51 so với 50 false incident trên cùng 820,1 giờ-service khỏe có score. Δ event F1 có CI 95% [+0,241606 đến +0,361619]. Δ rate có CI 95% [−0,018269 đến +0,020647], chứa 0. Hai khoảng này được báo kèm kết quả gate theo thứ tự đã khóa.
2. **Giữ release `de38fc6b`**. Report ghi `scope = alibaba-proxy-ranking`, `release = KEEP`, `activation_allowed = false`, `runtime_parity = NOT_RUN` và `uses_proxy_positive_labels = true`.
3. **Gate local không đổi quyết định release.** Kết quả capture đã seal ở dưới cho thấy cả bốn model đều FAIL Q-04; IF cũng FAIL Q-05 so với MAD. Q-06 arrival-aware của IF INCONCLUSIVE vì không match event nào. Các trạng thái PASS Q-06 của ba hàng còn lại chỉ dựa trên 4/24 event được match mỗi hàng, không chứng minh đường pipeline vận hành đạt gate.

## Gate local Q-04..Q-06

Report `sealed-local-latency-holdout` chấm phạm vi **S1/S3** trên 24 event eligible, 8 event bị loại; 2.124 window eligible, 2.084 window cùng có score và 204 phút-service khỏe cùng có score. Hai clock dùng cùng ledger event và kết quả phân loại; arrival-aware đưa thêm thời gian nguồn đến vào MTTD. Nguồn: `summary.json`, `detector.csv`, `manifest.json` dưới `D:/year4/AI4life/bench/lane-b-v17-sealed-report/report/b/sealed-local-latency-holdout/{replay,arrival-aware}/`; SHA-256 manifest lần lượt `72d5936f7459aa3397c777a9cf808343571c08a4030751be1ab6ec60c9bb7c1a` và `f7e252522cfe2b5778d0a83c8c9cf41a4f2de1a8f738150b07e4a6fbd7783993` (danh sách hash ở `run-log/report-sha256.txt`). Scorer `d495a72248aef4475cee6e85f02e24f0fff4a41c`, Docker Python 3.12.16; pin freeze candidates `b250bd1f…`, capture candidates `72edc9d5…`, registration `5070c24a…`, seal `302ab168…`. Ngưỡng theo [runbook](../delivery/MODEL_BENCHMARK_RUNBOOK.md) và [hợp đồng gate](../architecture/CONSTRAINTS_AND_GATES.md).

| Clock | Model | TP/FP/FN | Precision | Recall | Event F1 | False incident / giờ-service khỏe có score (số incident / giờ) | MTTD p50/p90 (s) | Miss | Q-04 | Q-06 |
| --- | --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | --- | --- |
| replay | Isolation Forest (`isolation_forest`) | 0/53/24 | 0 | 0 | 0 | 15,588235 (53 / 3,4) | NA/NA | 24 | FAIL | NOT_RUN |
| replay | Median/MAD (`median_mad`) | 4/50/20 | 0,074074 | 0,166667 | 0,102564 | 14,705882 (50 / 3,4) | 120/120 | 20 | FAIL | NOT_RUN |
| replay | ADSketch, biến thể tìm kiếm giới hạn (`adsketch`) | 4/51/20 | 0,072727 | 0,166667 | 0,101266 | 15,000000 (51 / 3,4) | 120/120 | 20 | FAIL | NOT_RUN |
| replay | ADSketch + MAD (`adsketch_mad_or`) | 4/50/20 | 0,074074 | 0,166667 | 0,102564 | 14,705882 (50 / 3,4) | 120/120 | 20 | FAIL | NOT_RUN |
| arrival-aware | Isolation Forest (`isolation_forest`) | 0/53/24 | 0 | 0 | 0 | 15,588235 (53 / 3,4) | NA/NA | 24 | FAIL | INCONCLUSIVE |
| arrival-aware | Median/MAD (`median_mad`) | 4/50/20 | 0,074074 | 0,166667 | 0,102564 | 14,705882 (50 / 3,4) | 150,087761/150,087809 | 20 | FAIL | PASS |
| arrival-aware | ADSketch, biến thể tìm kiếm giới hạn (`adsketch`) | 4/51/20 | 0,072727 | 0,166667 | 0,101266 | 15,000000 (51 / 3,4) | 150,087761/150,087809 | 20 | FAIL | PASS |
| arrival-aware | ADSketch + MAD (`adsketch_mad_or`) | 4/50/20 | 0,074074 | 0,166667 | 0,102564 | 14,705882 (50 / 3,4) | 150,087761/150,087809 | 20 | FAIL | PASS |

`local_gates` giống nhau ở hai clock đối với Q-04/Q-05:

- **Q-04 FAIL** cho IF (và trường `q04_status` của cả bốn hàng đều FAIL): ngưỡng recall ≥0,85, precision ≥0,80 và false incident ≤1/giờ-service khỏe có score. IF có TP/FP/FN = 0/53/24, precision 0, recall 0, 53 false incident / 3,4 giờ = 15,588235. Ba model còn lại cũng không đạt các ngưỡng. `local_gates['Q-04']` ghi `model = isolation_forest`, `status = FAIL`.
- **Q-05 FAIL:** IF F1 = 0 so với MAD = 0,102564; Δ F1 IF − MAD = −0,102564, CI 95% [−0,269663; 0] với 1.000 replicate hợp lệ, 0 undefined, mẫu số F1 IF/MAD = 77/78. Budget calibration 0,01. `pair_coverage` IF–MAD = 1,0: 204/204 phút khỏe và 24/24 event eligible cùng có score. Trường `reason = null` và `missing_reason = null` trong CI; thất bại do F1 của IF thấp hơn MAD, không phải do thiếu coverage.
- **Q-06:** `local_gates['Q-06']` áp cho IF: replay `NOT_RUN`, arrival-aware `INCONCLUSIVE`; 24 event eligible, 0 match, 24 miss, p90 `null` so với ngưỡng ≤300 s. Ba model còn lại có `q06_status = PASS` trên arrival-aware với 4 match và 20 miss mỗi model, p90 = 150,087809 s. `mttd_scope = matched-within-300s-conditional`: p90 chỉ tính event match trong cửa sổ 300 s, nên bị chặn bởi chính cửa sổ đó; miss được đếm riêng. Phép đo chỉ xét detector offline, chưa đo pipeline vận hành gộp và nguồn trigger của nó. Vì thế PASS này có điều kiện và không bù cho Q-04 FAIL. Replay không phải clock hợp lệ để quyết định Q-06 dù có MTTD trong bảng.

Lần chạy thử Python 3.11 bị từ chối **trước khi chấm**: replay nguồn tái tạo normalization manifest `7dad7d1b…` thay vì `80f89dad…`, do `p95_latency_ms_mean_5m` khác ở bit cuối (6.2966810966810955 so với 6.296681096681096); Python 3.12 đã đổi thuật toán `sum()` số thực. Capture và Lane A chấm bằng Python 3.12.3, nên lần chấm Lane B dùng Python 3.12.16. PR #116 (overlay trong bộ nhớ) xuất phát từ chẩn đoán ban đầu sai rằng thiếu file; thay đổi đó vô hại vì kiểm normalization manifest vẫn bắt lỗi, nhưng không giải thích sai khác Python. Kết quả local giữ `release = KEEP` với baseline `de38fc6b`, `activation_allowed = false` và `runtime_parity = NOT_RUN`.

## Trạng thái B-1..B-8

| # | Trạng thái | Bằng chứng hoặc việc còn mở |
| --- | --- | --- |
| B-1 | **Xong** | Support D1 đạt 494 event eligible trên 377 service. Fit sạch tại `db84210`, F5 = 0,0, budget 17/1.784. Verify freeze trả `ready`. Gate local trên capture seal đã chấm riêng: 24 event eligible S1/S3; Q-04 FAIL cả bốn model. |
| B-2 | **Xong** | Fit đã freeze với `window_length=5`, 8 pattern normal, 8 anomalous, `max_fit_windows=512`, seed 42. |
| B-3 | **Xong** | Fixture benchmark khớp 456/536 gán pattern với reference, lệch bán kính tuyệt đối 11,20480550. Bảng dùng tên **ADSketch, biến thể tìm kiếm giới hạn** theo ADR-021. |
| B-4 | **Xong** | Report đã verify ghi novel `NA` (`insufficient-support`). |
| B-5 | Chờ chữ ký | Hồ sơ đã merge (#112). Người triển khai hoặc owner cần ký xác nhận lịch sử phát triển trước khi đưa vào image. [Hồ sơ B-5](../reports/LANE_B_V17_B5_ADSKETCH_PROVENANCE.md) |
| B-6 | Loader đã merge, parity image thật **NOT_RUN** | #110 có loader kiểm digest và kiểm thử parity tổng hợp. Cần receipt parity từ đúng image phục vụ và fit đã freeze. [Runbook runtime](../runbooks/MODEL_PIPELINE.md) |
| B-7 | Chờ owner chốt rollback | #111 thêm verify bằng SHA-256 ghim. Cần khôi phục artifact gốc hoặc chốt bản thay thế và xác minh trên máy phục vụ. [Runbook host](../runbooks/HOST_PROCESSES.md) |
| B-8 | **NOT_RUN** | Runbook đã merge (#113). Image `766dd5f5…` là regression đổi bậc. Rehearsal cần cặp Payment gradual có provenance được owner duyệt, receipt API/UI/Grafana và CI đúng SHA. [Runbook rehearsal](../runbooks/LANE_B_V17_REHEARSAL.md) |

## Quyết định của owner: chuyển demo EKS sang ADSketch

Ngày 05/12/2026 owner quyết định thay Isolation Forest bằng ADSketch + MAD cho demo. Căn cứ là Δ event F1 của combo so với IF trên Alibaba, CI 95% [+0,241606 đến +0,361619], và gate local nơi IF có F1 = 0 còn ADSketch + MAD có F1 = 0,102564. Quyết định này vượt kết quả `KEEP` của xếp hạng đã khóa. Kết quả đó do luật thứ tự ưu tiên chi phí false incident (51 so với 50, CI của Δ rate chứa 0). Số liệu và trạng thái gate ở trên giữ nguyên.

**Phạm vi.** Chỉ áp cho demo EKS dev. Release `de38fc6b` không đổi: `activation_allowed = false`, Q-04 vẫn FAIL cho cả bốn model, B-5..B-8 vẫn mở. Không dùng quyết định này làm bằng chứng đạt gate.

**Trạng thái chạy ngày 07/12/2026.**

- Container `risk-worker` của `sentinelops-incident-worker` chạy `--lane-b-detector adsketch_mad_or --lane-b-fit-sha256 113e847de028b371cb47f5470c26a9b3cd9578bfcd396b8ae2d7987a124ab076`. Fit lấy từ handoff Lane B v17, trùng SHA `fit/b/fit.json` ở bảng freeze. Loader kiểm digest, cấu hình đăng ký trước và operating point `ready`; persistence 2.
- Renderer EKS nhận `lane_b_detector` và `lane_b_fit_sha256` từ runtime JSON (e4bcae1), nên render lại không làm mất cấu hình.
- Điểm combo thay `anomaly_score` mà risk worker công bố lên metrics và dashboard. Cảnh báo sớm XGBoost không đổi.
- Incident vẫn mở bằng luật SLO của health worker; không detector nào mở incident. Container `incident-worker` vẫn dùng Isolation Forest của release `de38fc6b` để chấm `anomaly_strength` trong xếp hạng RCA. Incident worker chưa có tùy chọn Lane B, nên thay IF trong RCA cần sửa code. Owner quyết định ngày 07/12/2026 giữ phạm vi này cho demo.
- Kiểm tra chỉ đọc ngày 07/12/2026 từ 07:58Z đến 12:49Z: 292 receipt combo, mọi dòng `median_mad_only`, không có cờ bật. Có 873 kết quả `model_name=xgboost`. Incident gần nhất có fact "Validated Isolation Forest inference" trong RCA.
- Ngày 07/12/2026 demo chuyển từ `adsketch` đơn sang `adsketch_mad_or` theo đúng quyết định. Receipt `lane-b-detector/v1` đầu tiên của combo có bucket 07:59Z với ngưỡng thành phần `adsketch = null`, `median_mad = 25,618397`. Theo calibration, combo vì thế cho cùng cờ với Median/MAD.

**Rollback.** Bỏ hai khóa `lane_b_*` khỏi runtime JSON rồi render lại, hoặc gỡ hai cờ trên khỏi container `risk-worker`. Release `de38fc6b` không bị thay nên không cần khôi phục model.
