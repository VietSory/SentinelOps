"""Build pinned replay windows for the Alibaba D1 oracle from verified minute aggregates."""

import argparse
from datetime import datetime, timedelta, timezone
from hashlib import sha256
import json
from pathlib import Path
from tempfile import TemporaryDirectory

from sentinelops.ml.alibaba_training import MINUTE_MS, load_minutes, split_of
from sentinelops.ml.model_benchmark_alibaba_events import (
    ALIBABA_EVENT_RULE, ALIBABA_EVENT_RULE_ID, project_alibaba_proxy_events, proxy_minute_labels,
)
from sentinelops.ml.model_benchmark_detector_evaluation import KEY_FIELDS
from sentinelops.ml.model_benchmark_detector_fit import DetectorMinute
from sentinelops.ml.model_benchmark_detector_stage import _json_bytes, _sha
from sentinelops.telemetry.core import timestamp


def run(minutes_dir, *, provenance, provenance_sha256, output):
    import pandas as pd
    import pyarrow as arrow
    import pyarrow.parquet as parquet

    output = Path(output)
    if output.exists():
        raise FileExistsError(output)
    report_bytes = Path(provenance).read_bytes()
    if sha256(report_bytes).hexdigest() != provenance_sha256:
        raise ValueError('Alibaba fit report SHA-256 differs from the pinned provenance')
    expected = sorted(json.loads(report_bytes)['source_archives'], key=lambda entry: entry['archive'])
    data, archives = load_minutes(minutes_dir)
    if sorted(archives, key=lambda entry: entry['archive']) != expected:
        raise ValueError('Alibaba minute archives differ from the pinned provenance')

    # Source timestamps already count milliseconds from trace minute zero, as in Lane A.
    if (not pd.api.types.is_integer_dtype(data.timestamp) or (data.timestamp < 0).any()
            or (data.timestamp % MINUTE_MS != 0).any()):
        raise ValueError('Alibaba aggregate timestamp must be a minute-aligned integer in milliseconds')
    warmup = ALIBABA_EVENT_RULE['warmup_start_minute']
    first, last = ALIBABA_EVENT_RULE['relative_minutes_inclusive']
    step = ALIBABA_EVENT_RULE['bucket_seconds']
    dataset = ALIBABA_EVENT_RULE['dataset']
    origin = datetime(1970, 1, 1, tzinfo=timezone.utc)
    evaluation = {service for service in data.msname.unique() if split_of(service) == 'evaluation'}
    selected = data[data.msname.isin(evaluation) & data.minute.between(warmup, last)]
    if selected.empty:
        raise ValueError('no Alibaba evaluation rows in the D1 interval')

    minutes = [DetectorMinute(service, minute * step, None if pd.isna(latency) else latency)
               for service, minute, latency in selected[['msname', 'minute', 'http_rt_ms']].itertuples(
                   index=False, name=None)]
    labels = proxy_minute_labels(minutes)
    values = {(minute.service, minute.timestamp): minute.latency_ms for minute in minutes}
    windows = []
    for label in labels:
        service, seconds, y = label['service'], label['timestamp'], label['y']
        relative_minute = seconds // step
        bucket_end = timestamp(origin + timedelta(seconds=seconds))
        eligible = relative_minute >= first
        value = values[service, seconds]
        windows.append({
            'dataset': dataset, 'group_id': service, 'run_id': service, 'service': service,
            'bucket_end': bucket_end, 'value': value, 'decision_at': bucket_end, 'available_at': bucket_end,
            'eligible': eligible, 'reason': None if eligible else 'causal-warmup',
            'y': y, 'label_reason': 'insufficient-contiguous-or-positive-baseline' if y is None else None,
            'relative_minute': relative_minute,
        })
    _, healthy_keys = project_alibaba_proxy_events(windows)
    for row in windows:
        row['healthy'] = tuple(row[field] for field in KEY_FIELDS) in healthy_keys

    schema = arrow.schema([(field, arrow.string()) for field in (*KEY_FIELDS, 'decision_at', 'available_at',
                                                               'reason', 'label_reason')]
                          + [('value', arrow.float64()), ('eligible', arrow.bool_()), ('y', arrow.int64()),
                             ('healthy', arrow.bool_()), ('relative_minute', arrow.int64())])
    scoring = [row for row in windows if row['eligible']]
    output.parent.mkdir(parents=True, exist_ok=True)
    with TemporaryDirectory(prefix='.alibaba-windows-', dir=output.parent) as temporary:
        stage = Path(temporary) / 'windows'
        stage.mkdir()
        path = stage / 'windows.parquet'
        parquet.write_table(arrow.Table.from_pylist(windows, schema=schema), path)
        receipt = {
            'schema_version': 'alibaba-detector-windows/v1',
            'dataset': dataset, 'clock': 'replay', 'rule_id': ALIBABA_EVENT_RULE_ID,
            'minute_zero': timestamp(origin), 'relative_minutes_inclusive': [first, last],
            'warmup_start_minute': warmup, 'fit_report_sha256': provenance_sha256,
            'source_archive_count': len(archives),
            'windows': {'path': path.name, 'sha256': _sha(path)},
            'evaluation_services_in_snapshot': len(evaluation),
            'evaluation_services_in_input': len({row['service'] for row in windows}),
            'evaluation_services_in_scoring_range': len({row['service'] for row in scoring}),
            'warmup_rows': len(windows) - len(scoring), 'scoring_rows': len(scoring),
        }
        (stage / 'receipt.json').write_bytes(_json_bytes(receipt))
        stage.rename(output)
    return receipt


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--minutes-dir', type=Path, required=True)
    parser.add_argument('--provenance', type=Path, required=True, help='Alibaba fit report that pins source archives.')
    parser.add_argument('--provenance-sha256', required=True)
    parser.add_argument('--output', type=Path, required=True, help='New directory for windows.parquet and receipt.json.')
    args = parser.parse_args()
    print(json.dumps(run(args.minutes_dir, provenance=args.provenance, provenance_sha256=args.provenance_sha256,
                         output=args.output), sort_keys=True))


if __name__ == '__main__':
    main()
