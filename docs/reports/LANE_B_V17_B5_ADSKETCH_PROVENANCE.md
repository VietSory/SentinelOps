# Lane B v17 — Hồ sơ nguồn gốc ADSketch (B-5)

**Trạng thái ngày 30-11-2026.** Hồ sơ rà soát mã nguồn tại `794225be108c48108e58801a1ee46bcd374f581d`, chờ người triển khai hoặc owner xác nhận lịch sử phát triển trước khi đưa ứng viên vào image release. [ADR-021](../adr/ADR-021-lane-b-v17-preregistration.md) · [Kế hoạch v17](../delivery/MODEL_BENCHMARK_V17_PLAN.md)

## 1. Phạm vi và phương pháp

Đối chiếu ranh giới giữa mã SentinelOps (MIT), mã tham chiếu ADSketch (GPLv3 theo runbook) và dữ liệu đầu ra dùng trong test. Rà cây Git, import trong `src/` và `services/`, lịch sử từng file bằng `git log --follow`, khai báo setuptools và các đường `COPY`/cài đặt của Docker. Kiểm tra cục bộ dùng cache Docker và fixture tổng hợp. [Giấy phép SentinelOps](../../LICENSE) · [Runbook Lane B](../delivery/MODEL_BENCHMARK_RUNBOOK.md)

## 2. Mã SentinelOps và đối chứng tác giả

| Phạm vi trong `src/sentinelops/ml/` | Vai trò |
| --- | --- |
| `model_benchmark_detector.py` | Thuật toán **ADSketch, biến thể tìm kiếm giới hạn**, gồm `fit_detectors`, `_score_sketch` và chế độ đối chứng `compare_offline_sketch` của SentinelOps |
| `model_benchmark_detector_fit.py`, `model_benchmark_detector_stage.py` | Chuẩn bị cửa sổ, fit, đóng băng, hiệu chuẩn, score và báo cáo |
| `model_benchmark_detector_combo.py`, `model_benchmark_detector_evaluation.py`, `model_benchmark_protocol.py` | Hiệu chuẩn và score ADSketch + MAD, đánh giá và khai báo protocol |
| `model_benchmark_detector_archive.py`, `model_benchmark_alibaba_events.py` | Chiếu archive development và tạo event oracle cho pipeline detector |

Rà import và các điểm nạp module động trong `src/` và `services/` cho thấy đường sản phẩm dùng module `sentinelops` và `sklearn.cluster.AffinityPropagation`. Hai import `adsketch.motif_operations` và `adsketch.utils` trong cây Git đều nằm trong `scripts/generate_adsketch_parity_fixture.py`. Script yêu cầu checkout ngoài repo ở đúng revision `f7bd642c93ff25612514ed711f47cc095a6a66fd`, kiểm các file tracked của checkout, rồi thêm thư mục đó vào `sys.path` của tiến trình tạo fixture. `tests/fixtures/adsketch_parity/author.json` ghi revision, phiên bản thư viện, thống kê pattern và gán pattern dùng cho đối chứng. Test parity đọc JSON. [Detector](../../src/sentinelops/ml/model_benchmark_detector.py) · [Trình tạo fixture](../../scripts/generate_adsketch_parity_fixture.py) · [Test parity](../../tests/test_model_benchmark_detector_parity.py)

Runbook đặt checkout ở `$BENCH/reference/ADSketch` và môi trường Python tham chiếu ở `$BENCH/reference/env`, cùng nằm ngoài source đóng gói. Script tạo fixture còn ghi đường dẫn lịch sử `/tmp/sentinelops-b-evidence/reference/ADSketch`. Không tìm thấy checkout ở các đường dẫn đó trên máy kiểm tra, trong worktree, artifacts được chỉ dẫn hoặc bundle handoff được phép đọc. Git cũng chưa có object revision tác giả. Bằng chứng trực tiếp của lần này gồm code SentinelOps và fixture đã ghim. Nhận xét về code tác giả dưới đây dựa trên runbook và các lời gọi trong script tạo fixture. [Lane B local](../delivery/MODEL_BENCHMARK_LANE_B_LOCAL.md) · [Bài báo ICSE 2022](https://doi.org/10.1145/3510003.3510085) · [Revision tác giả được ghim](https://github.com/OpsPAI/ADSketch/tree/f7bd642c93ff25612514ed711f47cc095a6a66fd)

| Bước | Đối chứng tác giả theo runbook và fixture | Triển khai SentinelOps trong source đã rà |
| --- | --- | --- |
| Chuẩn hóa | Script tạo fixture gọi `scale_two_metrics` với hai chuỗi | `_fit_scaler` lấy min/max từ normal reference áp cho cả hai tập |
| Profile và phát hiện | Script gọi `anomaly_pattern_discovery`; runbook ghi percentile trên toàn chuỗi discovery trong chế độ offline | `_nearest` tính khoảng cách Euclid trực tiếp; fit lấy mẫu có giới hạn và chỉ nhận cửa sổ discovery bất thường khi có nhãn proxy dương |
| Gom pattern và suy luận | Đầu ra offline gồm số lượng, tâm và bán kính cluster | `_components` gom bằng cấu trúc hợp các tập rời nhau; `_affinity_groups` gọi scikit-learn; fit giới hạn số pattern, tạo thư viện `FrozenDetectors` và score theo mẫu đã đóng băng |

ADR-021 ghi nhận lần rà soát trước hỗ trợ kết luận triển khai độc lập theo bài báo. Lịch sử Git, import và ranh giới phân phối dưới đây bổ sung bằng chứng để người triển khai hoặc owner xác nhận. So sánh trực tiếp cấu trúc từng file của tác giả cần checkout đã ghim. Lần chạy lại `python -m pytest -q tests/test_model_benchmark_detector_parity.py` trong image test cục bộ với scikit-learn 1.7.2 đạt 1 test. Fixture tổng hợp ghi nhận 456/536 cửa sổ discovery khớp loại pattern gần nhất và sai số bán kính tuyệt đối 11,20480550 theo thang đã chuẩn hóa. [ADR-021](../adr/ADR-021-lane-b-v17-preregistration.md)

## 3. Lịch sử phát triển trong Git

Thứ tự dưới đây theo ngày tác giả (`%aI`, UTC+07:00). Lệnh `git log --follow --format='%h | %an | %aI | %s' -- <file>` được chạy riêng cho từng file trong bảng phạm vi.

| Commit | Tác giả | Ngày giờ | Message |
| --- | --- | --- | --- |
| `3470153` | Vietsory | 25-11-2026 16:37:25 | `feat: add development LTFP benchmark tools` |
| `9bda554` | nvtank | 25-11-2026 21:46:58 | `feat(benchmark): add local Lane B detector workflow` |
| `9b1219f` | vietlh-dev | 26-11-2026 16:15:07 | `feat(benchmark): add Lane A development evidence` |
| `5ac49bb` | vietlh-dev | 26-11-2026 23:05:51 | `fix: bind detector fitting to protocol splits` |
| `c819636` | vietlh-dev | 26-11-2026 23:16:50 | `fix: bind worker parity evidence to protocol source` |
| `f65b088` | vietlh-dev | 26-11-2026 23:22:43 | `fix: bind worker replay to protocol commit` |
| `b78ae05` | vietlh-dev | 27-11-2026 17:03:04 | `feat(benchmark): freeze one lane without waiting for the other` |
| `7d32069` | nvtank | 28-11-2026 22:44:30 | `feat(benchmark): pre-register Lane B v17 events, ADSketch+MAD candidate and gate` |
| `f966bb8` | nvtank | 28-11-2026 22:44:30 | `test(benchmark): pin ADSketch benchmark-path parity against the author reference` |
| `f1d3ad4` | nvtank | 29-11-2026 09:59:41 | `fix(benchmark): keep Lane B false-incident metrics and event ledgers honest` |

| File | Chuỗi commit từ cũ đến mới |
| --- | --- |
| `model_benchmark_detector.py`, `model_benchmark_detector_archive.py` | `9bda554` |
| `model_benchmark_detector_fit.py` | `9bda554`, `5ac49bb`, `7d32069` |
| `model_benchmark_detector_stage.py` | `9bda554`, `5ac49bb`, `7d32069`, `f1d3ad4` |
| `model_benchmark_detector_evaluation.py` | `9bda554`, `7d32069`, `f1d3ad4` |
| `model_benchmark_detector_combo.py` | `7d32069` |
| `model_benchmark_alibaba_events.py` | `7d32069`, `f1d3ad4` |
| `model_benchmark_protocol.py` | `3470153`, `9b1219f`, `c819636`, `f65b088`, `b78ae05`, `7d32069` |

Mã thuật toán và chế độ đối chứng offline xuất hiện tại `9bda554`. Commit `f966bb8` thêm script, dữ liệu và test parity, giữ nguyên các file trong `src/`. Git ghi dấu hai mốc này, còn trình tự làm việc trước khi commit cần người triển khai hoặc owner xác nhận.

## 4. Wheel và image

- **Wheel.** `pyproject.toml` tìm package dưới `src`. `MANIFEST.in` liệt kê schema, config Alibaba và asset UI. `setup.py` đưa schema và config vào package đã build. `adsketch` không nằm trong danh sách dependency. Wheel cục bộ `sentinelops-0.2.1-py3-none-any.whl` có 199 mục, chứa `sentinelops/ml/model_benchmark_detector.py`, không chứa package tác giả, checkout, script tạo fixture hay dữ liệu fixture. SHA-256 của lần build kiểm tra là `b2b65986e397b56eb32ee9ed8653ed5d822eb75e09ce083e9cc3b5bc34f294bc`. Build offline thiếu setuptools ghim nên dùng Python 3.11.18 và build tools trong cache (`setuptools 79.0.1`, `wheel 0.46.3`). [Cấu hình wheel](../../pyproject.toml) · [Manifest](../../MANIFEST.in) · [Bước build](../../setup.py)
- **Image control-plane.** Builder chép `src`, metadata đóng gói, schema và config Alibaba, build wheel `.[ml]` rồi cài vào venv. Runtime chép venv, các script chạy dịch vụ và config được liệt kê. Dockerfile-specific `.dockerignore` dùng danh sách cho phép. Các đường `COPY` và cấu hình build không đưa checkout GPLv3, script tạo fixture hoặc `tests/fixtures/adsketch_parity/` vào image. [Dockerfile control-plane](../../docker/Dockerfile.control-plane) · [Danh sách build context](../../docker/Dockerfile.control-plane.dockerignore)
- **Image service.** Dockerfile cài cùng package rồi chép `services/`. Các đường `COPY` không bao gồm checkout tham chiếu. `.dockerignore` ở root cũng loại `artifacts/`. [Dockerfile service](../../docker/Dockerfile.service) · [Danh sách loại khỏi build context](../../.dockerignore)
- **Kiểm tra image cục bộ.** Image control-plane lịch sử `git-45b07bb` (`sha256:1b38c333da6de074789b0093f022c0cb01c451347395bfd114d1dc7dce866f66`) trả `None` cho cả module và distribution `adsketch`. Image từ `794225b` và base digest ghim của control-plane đều vắng mặt trong cache. Rà tĩnh còn thấy `run_risk_worker.py` và `run_notifier.py` được chỉ định trong `COPY` nhưng thiếu trong danh sách cho phép của Dockerfile-specific `.dockerignore`. Cần đối chiếu filesystem của image release theo đúng SHA khi image đó có sẵn.

## 5. Xác nhận B-5

Người ký xác nhận lịch sử phát triển của phần mã SentinelOps nêu trên, gồm việc triển khai độc lập theo bài báo và cách sử dụng checkout GPLv3 trong đối chứng. ADR-021 yêu cầu xác nhận nguồn gốc trước khi đưa ứng viên vào image release.

**Xác nhận của người triển khai: Nguyễn Văn Tuấn Anh (`@nvtank`), ngày 06-12-2026 (UTC+7).**

Nguyễn Văn Tuấn Anh xác nhận phần mã SentinelOps nêu trên được triển khai độc lập theo bài báo, và checkout ADSketch GPLv3 chỉ được dùng để đối chứng. Dot ghi lại xác nhận theo yêu cầu của người triển khai.

Xác nhận này chỉ áp dụng cho lịch sử phát triển. Việc kiểm tra filesystem của image release theo đúng SHA vẫn chưa được xác minh.
