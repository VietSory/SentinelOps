# AWS demo evidence — 29 November 2026

This bundle publishes the finite acceptance evidence needed to review the AWS
demo, without the former operator's private checkout. It does not certify a new
deployment or complete the outstanding fresh gradual run.

Read [evidence-manifest.json](evidence-manifest.json) for case identifiers, source
revisions, exact CI references, limits, and the source SHA-256/size of each copied
receipt. The eleven JSON receipts were copied byte-for-byte. Summary entries for
excluded artifacts are identified separately; they are not original receipt files.

| Scenario | Verified result | Evidence and limit |
| --- | --- | --- |
| Gradual, original run | Actual rollback/recovery; original round checker fails | [Original round](receipts/gradual/original-round-1.json) and [original receipt](receipts/gradual/original-1.json) remain unchanged. The old producer omitted the bound SLO onset. |
| Gradual, reconstruction | Reconstructed checker PASS | [Reconstructed round](receipts/gradual/reconstructed-round-1.json) and [provenance](receipts/gradual/reconstruction-provenance.json). This is a read-only reconstruction of the old run, not a fresh invocation of the corrected producer. |
| Fresh main gradual after notifier fix | NOT ACCEPTED | A proposal was created, but no approval was recorded during the driver's wait. The driver timed out. The collector also read the historical abrupt status before finding no receipt. No fresh native round exists to publish. |
| Abrupt, first attempt | FAIL | The prolonged preceding Reject fault contaminated the rolling baseline. The model abstained; the original result remains in the manifest. |
| Abrupt, clean-baseline retry | Native recovery PASS | [Original receipt](receipts/abrupt-retry/1.json) and [acceptance](receipts/abrupt-retry/acceptance.json): one owner-approved dispatch and three eligible healthy buckets. This uses the abrupt contract, not the gradual early-warning checker. |
| OOM, first manual-mode run | Recovery verified; UI mode caveat | [Receipt](receipts/oom/final-receipt.json). The older UI selected manual mode implicitly; this does not prove the operator explicitly chose manual recovery. |
| OOM, corrected normal approval | PASS | [Receipt](receipts/oom-normal/final-receipt.json): normal approval, fresh OOM evidence, one dispatch and native recovery probes. |
| Reject | PASS | [Receipt](receipts/reject/final-receipt.json): the declared observation window completes without a remediation mutation or dispatch. |

The manifest also retains the initial failed model-parity attempt and the later
EKS parity result. Neither changes the accepted model release. SNS publish records
prove publication, not mailbox arrival order. Forecast closure and SLO recovery
are separate events; a forecast can close later than recovery.

The operator tooling now lives in
[scripts/aws_demo/operator_tools](../../../scripts/aws_demo/operator_tools/README.md). Its
collector reads the gradual script status and checks native originals directly.
Publishing that fix does not retroactively turn a timed-out run into PASS.

## Recheck the published evidence

From the repository root, the reconstructed round passes the unchanged checker:

```bash
python -m scripts.check_demo_round docs/reports/aws-demo-20261129/receipts/gradual/reconstructed-round-1.json
```

Running that command on `original-round-1.json` is expected to fail. Do not edit the
original, lower thresholds, or count the reconstruction as another native round.
The abrupt receipt intentionally has a different scenario and must not be tested
with the gradual-only checker. No three-round L3 claim is made.

Only reviewed terminal evidence is published. Credentials, kubeconfig, Terraform
state/plan, login invitations, Secret-bearing manifests, full logs and repeated
poll snapshots remain outside Git. The selected raw receipts still contain
nonsensitive incident IDs, UIDs, image registry references and release hashes;
they are not anonymized records.
