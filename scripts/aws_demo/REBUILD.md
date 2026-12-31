# Dựng mới SentinelOps AWS dev

Quy trình này bắt đầu từ repo vừa clone và tạo DB, PVC, image ECR cùng Terraform
state mới cho tài khoản của người triển khai. Mẫu cấu hình và các bước runtime
đều có trong repo. Với môi trường đang hoạt động, lưu state của môi trường đó
trong backend riêng có quyền truy cập hạn chế. Terraform state và plan có thể
chứa credential do provider tạo.

## Hạ tầng AWS

Trong Linux/WSL, cài Python 3, AWS CLI và Terraform theo
[`versions.tf`](../../infra/aws/versions.tf). Từ thư mục gốc repo, tạo file
riêng từ [mẫu AWS dev](demo.tfvars.example.json):

```bash
test -e "$HOME/sentinelops-demo.tfvars.json" ||
  install -m 600 scripts/aws_demo/demo.tfvars.example.json "$HOME/sentinelops-demo.tfvars.json"
```

Điền AWS account ID đã được cấp quyền, email nhận cảnh báo ngân sách, và
`name_prefix`/VPC CIDR phù hợp tài khoản. Xác minh quota, loại instance và phiên
bản EKS, RDS cùng addon trong region. Mẫu bật endpoint riêng. Để dùng kubectl
từ WSL bên ngoài VPC, dùng đường kết nối riêng đã cấp hoặc bật
`cluster_public_access` với CIDR quản trị giới hạn trong
`cluster_public_access_cidrs`. Mẫu dựng mới dùng EKS 1.36 với chính sách
`STANDARD`. Khi hết hỗ trợ tiêu chuẩn, EKS có thể tự nâng phiên bản. Theo dõi
lịch hỗ trợ và lên lịch nâng cấp trước hạn. Với cụm 1.34 đang chạy, nâng từng
bước qua 1.35 rồi 1.36 và kiểm tra add-on, node và workload ở mỗi bước.

Dùng profile đã đăng nhập để kiểm tra tài khoản, thời hạn hỗ trợ và phiên bản
EBS CSI, Pod Identity, CoreDNS, kube-proxy cùng VPC CNI khi bật workspace.
Dùng AWS CLI v2 có lệnh `eks describe-cluster-versions` (đã thử với 2.37.12).
Profile phải gọi được STS GetCallerIdentity và có quyền
`eks:DescribeClusterVersions` cùng `eks:DescribeAddonVersions`. Bộ kiểm tra
đối chiếu add-on cho node EC2 x86-64 của demo khi AWS trả thông tin nền tảng.
Lệnh sau chỉ đọc AWS, không tạo thư mục, state hay chạy Terraform.

```bash
python3 scripts/aws_demo/rebuild_infra.py --profile your-aws-profile \
  --inputs "$HOME/sentinelops-demo.tfvars.json" --preflight-only
```

Nếu AWS từ chối phiên bản ghim, đối chiếu `aws eks describe-addon-versions`
tại đúng region và cập nhật tệp input riêng trước khi thử lại. Kiểm tra này
cũng chạy trước mỗi lần lập plan hoặc apply. Để lập plan, chạy lệnh sau.

```bash
python3 scripts/aws_demo/rebuild_infra.py --profile your-aws-profile \
  --inputs "$HOME/sentinelops-demo.tfvars.json" \
  --work-dir "$HOME/sentinelops-dev-rebuild"
```

Lệnh đọc AWS và tạo Terraform plan trong thư mục riêng. Khi đã kiểm tra plan
và được phép tạo tài nguyên trong tài khoản đó, thêm `--apply`. Lệnh kiểm tra account,
từ chối dùng một cụm đang tồn tại bên ngoài state của lần dựng và dừng nếu plan
có thao tác xóa/thay thế. Khi apply thành công, `outputs.json` chứa các endpoint,
ECR URI và OIDC binding mới. Dùng lại thư mục này để tiếp tục nếu lần apply đầu
dừng giữa chừng. Giữ file state của thư mục này ở nơi có quyền truy cập hạn chế.

VPC origin CloudFront bắt đầu ở chế độ bootstrap với distribution tắt. Bật edge
sau khi NodePort, API/UI, Grafana và OAuth đã qua kiểm tra, theo [EDGE.md](EDGE.md).
Tham chiếu [bản kiểm kê trước teardown](../../docs/delivery/AWS_TERRAFORM_STATE_REDACTED.md)
khi cần đối chiếu lịch sử triển khai.
Khi xóa cụm cũ, xử lý riêng bảo vệ xóa RDS/Cognito và giữ bucket chứa state cho
đến khi các bước teardown cần state đã hoàn thành.

Khi chạy thử song song trong cùng tài khoản, dùng `name_prefix` và VPC CIDR riêng.
Chỉ bật `database_skip_final_snapshot` và tắt `database_deletion_protection` cùng
`operator_deletion_protection` cho môi trường bỏ đi. Khi bootstrap DB thử, truyền
`--runtime-secret-name` khớp tên trong Terraform. Kiểm tra image bằng cùng UID
10001 mà EKS dùng trước khi rollout.

## Từ hạ tầng tới demo chạy được

1. Tạo EKS access entries cho principal của môi trường mới. Quyền demo tham
   chiếu là `AmazonEKSViewPolicy` toàn cụm và `AmazonEKSEditPolicy` giới hạn
   namespace `sentinelops-b-actions`. Dùng principal bootstrap đã được cấp quyền tạo
   namespace, StorageClass và RBAC cho bước đầu. Dùng kubeconfig mới.
2. Build từ Git bằng [build_images.sh](build_images.sh) và publish qua
   [push_images_ecr.py](../push_images_ecr.py). Dùng digest mới của application
   làm `BASE` để build image Payment regression. Build console EKS bằng
   [Dockerfile của Fault Console](../demo_console/deployment/Dockerfile).
   [Mẫu cấu trúc image](k8s-images.example.json) minh họa các key của renderer
   và có digest giả để test offline. Với bản dựng thật, lấy digest ECR từ
   lượt push mới. Dùng `docker buildx imagetools inspect <image:tag>` để tra
   digest các image công khai theo tag đã duyệt, rồi điền các trường còn lại.
   [Runbook Grafana](README.grafana.md) có pin riêng cho Grafana.
3. Bootstrap RDS trắng và tạo credential mới theo [CONTROL_RUNBOOK.md](CONTROL_RUNBOOK.md).
   Khi cấp login demo, truyền `--expires-at` với mốc UTC đã được owner duyệt.
   Dựng volume trống và mount đúng đường dẫn. Dựng model bằng quy trình
   [train, package, review và cấp release](../../docs/runbooks/MODEL_PIPELINE.md)
   rồi nạp vào PVC theo [MODELWIRE.md](MODELWIRE.md).
4. Render lại với Terraform outputs, digest mới và
   [mẫu runtime](k8s-runtime.example.json) theo [README.render.md](README.render.md).
   Lấy namespace/Deployment UID và health stream từ cụm mới. Với cấu hình
   health và incident dùng subPath trên PVC review và model, tạo thư mục mới
   và xác minh quyền ghi của worker trước khi rollout.
   Tạo known-good mới từ baseline Payment đã kiểm tra, bind tới UID thật, rồi
   cấp lại các runtime Secret, Grafana OAuth, tài khoản Cognito operator và quyền demo.
5. Nghiệm thu 14 Deployment sẵn sàng, PVC `Bound`, Grafana nhận p95 và 5xx mới,
   UI/Grafana đăng nhập qua Cognito, Fault Console local kết nối đúng context.
   Chạy một lượt regression được cấp quyền và xác nhận incident, proposal,
   đúng một lần rollback sau khi duyệt, rồi telemetry xác nhận phục hồi.

### Cảnh báo sớm, email và Payment v2 (nâng cấp demo 11/2026)

Thêm vào các bước trên, theo [DEMO_UPGRADE_PLAN](../../docs/delivery/DEMO_UPGRADE_PLAN.md):

1. **Email nhận cảnh báo.** Thêm trường `"demo_alert_emails": ["<địa chỉ>"]` vào
   JSON riêng truyền qua `rebuild_infra.py --inputs`. Kiểm tra plan có đúng số
   subscription, topic SNS và Pod Identity association. Sau apply, mở hộp thư
   và bấm **Confirm subscription**.
2. **Image.** Build control-plane của đúng commit rồi build lớp React/API trên
   digest vừa xuất. Dùng tag mới trong cùng ECR repo control-plane:

   ```bash
   npm --prefix web ci
   VITE_BASE_PATH=/ui/ npm --prefix web run build
   docker build --platform linux/amd64 -f web/deployment/Dockerfile.live \
     --build-arg OPERATOR_IMAGE="$CONTROL_PLANE_PIN" --build-arg OPERATOR_USER=10001:10001 \
     --build-arg SOURCE_REVISION="$(git rev-parse HEAD)" -t "$OPERATOR_UI_TAG" web
   docker push "$OPERATOR_UI_TAG"
   ```

   Ghi digest ECR của lớp React/API vào `operator-ui` trong `images.json`,
   giữ digest gốc ở `control-plane`. Build Payment v2 bằng
   `docker/Dockerfile.payment-gradual-regression` với `--build-arg BASE=<digest application>`
   và push vào cùng repo `sentinelops/application`.
3. **Render demo đầy đủ.** Sau bootstrap model và edge, đặt
   `"early_warning": true` trong runtime JSON đã có `model_claim` và
   `model_release_ref`. Tạo Secret `remediation-read` bằng
   `python scripts/aws_demo/control.py action-read … --execute` **trước** khi apply
   `40-workers.yaml`: `operator-ui` và `notifier` tham chiếu Secret này dạng optional,
   nên pod khởi động trước khi có Secret sẽ chạy với biến rỗng (UI báo "Action
   history is unavailable") cho tới khi restart. Muốn risk-worker chấm bằng ADSketch
   Lane B, chép fit đã freeze vào `fit/b/fit.json` trên PVC model rồi thêm
   `"lane_b_detector": "adsketch"` và `"lane_b_fit_sha256": "<sha256 của fit.json>"`
   vào runtime JSON (xem [MODEL_PIPELINE](../../docs/runbooks/MODEL_PIPELINE.md));
   incident worker vẫn dùng release đã chọn. Chạy lại `render_all.sh` với Terraform outputs của
   work-dir mới và `images.json` có cả hai digest. `30-api.yaml` tạo OIDC
   ConfigMap và NodePort cho controller. `40-workers.yaml` thêm `risk-worker`
   vào incident-worker, `operator-ui` và `notifier` vào controller. Chờ
   `notifier identity arn:aws:sts::…:assumed-role/<prefix>-alerts-publisher/…`
   trước khi bắt đầu đo. Khi đã kiểm known-good và được phép chạy rollback trên
   AWS dev, render với `"policy_enabled": true` để on-call có thể duyệt proposal.
4. **Fault Console:** đặt `DEMO_CONSOLE_GRADUAL_SCRIPT` (script deploy Payment v2 bằng
   runner với `--scenario gradual-regression --prometheus <url> --image-params '<json>'`)
   và `DEMO_CONSOLE_RESET_SCRIPT` (đưa Payment về known-good, tắt fault, chờ khỏe).
   Làm theo [runbook nối lại console](../../docs/runbooks/FAULT_CONSOLE_REDEPLOY.md)
   để gắn đúng cluster/health root mới, kiểm clock và quyền node sau thu hồi admin.
   Chuẩn bị không chạy fault; mọi remediation vẫn cần người vận hành Approve.
5. **Nghiệm thu L2/L3** theo [DEMO_UPGRADE_SPEC](../../docs/delivery/DEMO_UPGRADE_SPEC.md) §1.5:
   một giờ khỏe rồi `python -m scripts.check_risk_quiet --prometheus <url> --minutes 60`;
   sau đó chạy runner trong pod có mount chung PVC remediation để đọc xác nhận
   gửi SNS của từng lượt. L2 kiểm một receipt bằng
   `python -m scripts.check_demo_round <out>/round-1.json`; L3 kiểm ba receipt
   từ cùng runner bằng `python -m scripts.check_demo_round <out>/round-*.json --require 3`.
   Panel "SentinelOps — Cảnh báo sớm" trên Grafana phải có số liệu, UI hiện
   "Chờ duyệt từ …" thay cho đồng hồ.

Lệnh hiện tự động hóa phần hạ tầng. Các bước runtime trên cần được chạy qua
trên môi trường sạch trước khi coi demo dựng lại đã nghiệm thu.

Các adapter console, idle runner, kiểm CI, rollout notifier và thu receipt gốc
được lưu trong [operator_tools/README.md](operator_tools/README.md). Dùng các lệnh này với
runtime directory và context của môi trường hiện tại; không cần thư mục vận hành
riêng của người triển khai trước. Bản ghi nghiệm thu đã chọn lọc nằm ở
[aws-demo-20261129](../../docs/reports/aws-demo-20261129/README.md), có phân biệt
receipt native, kết quả tái dựng và các lượt chưa đạt.

## Tái tạo dữ liệu và model từ nguồn

- **Model AWS/dev:** dùng bảng MSRTMCR của
  [Alibaba Cluster Trace 2022](https://github.com/alibaba/clusterdata/tree/master/cluster-trace-microservices-v2022).
  [Model pipeline](../../docs/runbooks/MODEL_PIPELINE.md) có lệnh aggregate,
  fit, package và các cổng duyệt. [Báo cáo G3 của `de38fc6b`](../../docs/reports/G3_CANDIDATE_ALIBABA_DE38FC6B.md)
  ghi manifest và phạm vi 240 archive của lượt đã đo. Nếu cần lặp đúng lượt đó,
  phải có danh sách archive và checksum của lượt gốc. Dùng release đã duyệt và
  checksum xác minh khi cần chạy đúng bundle cũ.
- **RCAEval:** dùng revision đã pin trong [catalog nguồn public](../../configs/public_datasets.json).
  Từ repo đã cài dependency, chạy `python -m scripts.download_public_data --dataset rcaeval`
  cho các ca mặc định, rồi xem [runbook đánh giá RCA](../../docs/runbooks/RCAEVAL_NATIVE.md)
  và [partition đã khóa](../../docs/runbooks/RCAEVAL_PARTITIONS.md).
- **Dữ liệu lịch sử:** GAMMA và SMD phục vụ đối chiếu lịch sử. Nguồn, vai trò
  và giới hạn sử dụng được ghi trong [hướng dẫn dữ liệu](../../docs/guide/02_AI_TRAINING_DATA.md).
  SMD có lệnh `python -m scripts.download_public_data --dataset smd --historical-reproduction`.
  [Báo cáo và receipt](../../docs/reports/README.md) ghi các kết quả cần trích dẫn.

### Reading demo notification order

Run the main gradual demo alone, after the quiet-baseline preflight. Warning subjects include the forecast episode date and time (+07); proposal and outcome subjects share a short incident ID. The numbered stages describe the main gradual flow; OOM and abrupt incidents do not require a preceding forecast warning. The full incident ID and event timestamps remain in the message body.

The notifier attempts warnings before proposals within a polling cycle and publishes an outcome only after the matching proposal notification has a successful publish record. A retry of a failed proposal cannot be overtaken by its outcome. Existing notification keys and persistent records are retained, so a rollout does not resend history.

A forecast episode can close after SLO recovery. “Hết nguy cơ dự báo” closes that forecast episode; it is distinct from “Đã hồi phục SLO”. SNS Standard and mailbox threading do not guarantee inbox arrival order. Verify the incident ID and event timestamps, and check publish receipts separately from actual inbox delivery.

## Hai workspace trên EKS

Mẫu demo mới bật `workspaces_enabled`. Terraform mặc định vẫn tắt tính năng này cho các cấu hình cũ. Với file đầu vào riêng, chọn rõ `workspaces_enabled = true`, `edge_enabled = true`, `operator_identity_enabled = true` và NodePort Education riêng (mẫu dùng 30083). Kiểm tra chi phí CloudFront, EBS, tài nguyên trống trên node và giới hạn số pod trước khi duyệt plan. Giữ distribution tắt trong lúc bootstrap.

- **Kiểm tra CNI trước khi nâng cấp.** Xác minh phiên bản VPC CNI hỗ trợ NetworkPolicy và tương thích phiên bản EKS. Nếu cụm đã có add-on, kiểm tra `aws eks describe-addon --cluster-name "$CLUSTER" --addon-name vpc-cni` và quyền sở hữu trong state. Đừng apply nếu chưa đối chiếu cấu hình tùy chỉnh. Import tài nguyên đã quản lý vào đúng state và hợp nhất cấu hình sau khi được duyệt riêng. Cấu hình add-on có thể thay thế toàn bộ JSON. Kiểm tra policy agent đang chạy và từ chối truy vấn Prometheus, Jaeger và Collector Education từ namespace khác trước khi mở edge.
- **Dựng từ cùng commit.** Build lại cả control-plane và operator-ui theo mục trên. Lấy đầu ra Terraform mới gồm `workspace_binding`, `operator_oidc_binding` và hai tên miền CloudFront. Dùng `early_warning: true` với model và hai digest khác nhau. Renderer không nhận một binding Education khi thiếu lớp UI. Không dùng token local, dữ liệu thử trên laptop hay DNS của môi trường cũ.
- **Kiểm tra lưu trữ.** Xác minh StorageClass `sentinelops-gp3-kms` đã dùng khóa KMS đúng môi trường. Sau namespaces và trước controller, dùng `25-workspaces.yaml` cùng các file trong [thứ tự render](README.render.md). PVC riêng lưu danh mục của từng ứng dụng, cấu hình và sự cố Education, đăng ký môn học và Prometheus. Jaeger giữ trace gần đây trong RAM. Không xóa PVC khi cập nhật. Sao lưu cặp SQLite và manifest nhất quán, khôi phục cùng đường dẫn `/workspace`. Mỗi ứng dụng dùng một replica ghi dữ liệu và chiến lược Recreate.
- **Phân quyền.** Hai client Cognito độc lập cùng cho phép callback tại `https://<edge_domain>/ui/callback`. Client Education vẫn chấp nhận callback cũ trong quá trình chuyển đổi. Sau khi được duyệt, người quản trị danh tính cấp nhóm `ecommerce-operators`, `ecommerce-admins`, `education-operators` hoặc `education-admins` theo nhiệm vụ. Không tự cấp thành viên. API kiểm client, nhóm và scope. Nhóm Admin có thể đọc Operations trong cùng workspace. Client Education không nhận quyền phê duyệt remediation. Kiểm tra cả trường hợp sai nhóm, sai client và thiếu quyền trước demo.
- **Nghiệm thu.** Kiểm tra ALB target healthy, sau đó kiểm tra HTTPS trên cả `edge_domain` và `workspace_binding.education_domain` sau khi được phép mở edge. Dùng hai liên kết trên `edge_domain` cho người dùng, `/ui/` cho Sự cố và `/ui/admin/` cho Admin. Chọn **Quản lý workspace** và đổi workspace. Kiểm tra địa chỉ giữ nguyên và phiên cũ đã đóng. ALB chuyển yêu cầu Education có tiền tố `/v1/workspaces/education` đến ứng dụng Education. Khi nâng cấp, cập nhật Cognito, quy tắc ALB và ứng dụng Education trước giao diện Ecommerce. Ecommerce dùng ba dịch vụ và kho sự cố gốc. Education khởi tạo bốn endpoint với ngưỡng demo p95 300 ms và lỗi 1%. Kiểm tra lại SLO theo nhu cầu. Cấu hình đã sửa, kể cả endpoint tắt, được giữ khi khởi động lại.
- **Web sinh viên.** Chỉ dùng đường hầm được phép từ máy quản trị. Ví dụ `kubectl -n sentinelops-education port-forward deployment/student-api 8101:8101 8104:8104`. Mở `http://127.0.0.1:8101/` và thử `GET http://127.0.0.1:8104/v1/tuition/estimate` trước và sau đăng ký môn. Không công khai `/_demo/`. Kiểm tra dữ liệu thật từ các yêu cầu này trong Education. Sự cố, trace và lịch sử cũ trên laptop không được nhập tự động.
