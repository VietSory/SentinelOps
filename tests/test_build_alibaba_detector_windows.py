from hashlib import sha256
import json

import pyarrow as arrow
import pyarrow.parquet as parquet
import pytest

from scripts.build_alibaba_detector_windows import run
from scripts.project_alibaba_detector_events import run as project_events
from sentinelops.ml.alibaba_training import MINUTE_MS, split_of
from sentinelops.ml.model_benchmark_alibaba_events import verify_alibaba_projection
from sentinelops.public_data.alibaba import AGGREGATE_VERSION


def _fixture(root):
    services = [f'fixture-{i}' for i in range(100)]
    service, outside, warmup_only = [name for name in services if split_of(name) == 'evaluation'][:3]
    train = next(name for name in services if split_of(name) == 'train')
    values = {minute: 10.0 for minute in range(258, 354) if minute != 337}
    values.update({324: 30.0, 335: None, 345: 20.01, 346: 20.0, 352: 30.0})
    aggregates = root / 'minutes'
    aggregates.mkdir()
    entries = []
    for index, rows in enumerate((
        [(service, minute, value) for minute, value in reversed(list(values.items()))]
        + [(train, 324, 30.0), (outside, 358, 10.0), (warmup_only, 260, 10.0)],
        [(service, 324, 20.0)],
    )):
        path = aggregates / f'MCRRTUpdate_{index}.parquet'
        parquet.write_table(arrow.Table.from_pylist([
            {'msname': name, 'timestamp': minute * MINUTE_MS, 'http_rt_ms': value, 'http_mcr_sum': 1.0}
            for name, minute, value in rows
        ]), path)
        entry = {'archive': path.stem + '.tar.gz', 'archive_sha256': '1' * 64,
                 'parquet_sha256': sha256(path.read_bytes()).hexdigest()}
        path.with_suffix('.json').write_text(json.dumps({'aggregate_version': AGGREGATE_VERSION, **entry}))
        entries.append(entry)
    provenance = root / 'fit-report.json'
    provenance.write_text(json.dumps({'source_archives': list(reversed(entries))}))
    return service, aggregates, provenance, sha256(provenance.read_bytes()).hexdigest()


def test_build_pinned_windows_with_causal_replay_and_project_events(tmp_path):
    service, aggregates, provenance, digest = _fixture(tmp_path)
    output = tmp_path / 'built'
    receipt = run(aggregates, provenance=provenance, provenance_sha256=digest, output=output)
    path = output / 'windows.parquet'
    rows = parquet.read_table(path).to_pylist()
    assert receipt == json.loads((output / 'receipt.json').read_bytes())
    assert receipt['windows'] == {'path': path.name, 'sha256': sha256(path.read_bytes()).hexdigest()}
    assert receipt['minute_zero'] == '1970-01-01T00:00:00Z'
    assert receipt['evaluation_services_in_snapshot'] == 3
    assert receipt['evaluation_services_in_input'] == 2
    assert receipt['evaluation_services_in_scoring_range'] == 1
    assert (receipt['warmup_rows'], receipt['scoring_rows']) == (66, 28)
    timeline = {row['relative_minute']: row for row in rows if row['service'] == service}
    assert set(timeline) == set(range(259, 353)) - {337}
    assert list(timeline) == sorted(timeline)
    assert all(row['group_id'] == row['run_id'] == service for row in timeline.values())
    assert all(row['available_at'] == row['decision_at'] == row['bucket_end'] for row in rows)
    assert not timeline[323]['eligible'] and timeline[323]['reason'] == 'causal-warmup'
    assert timeline[324]['eligible'] and timeline[324]['reason'] is None
    assert (timeline[324]['bucket_end'], timeline[324]['value'], timeline[324]['y']) == (
        '1970-01-01T05:24:00Z', 25.0, 1,
    )
    assert all(timeline[minute]['y'] is None for minute in (259, 263, 335, 336, 338, 342))
    assert timeline[335]['value'] is None and timeline[335]['label_reason'] is not None
    assert [timeline[minute]['y'] for minute in (264, 343, 345, 346, 352)] == [0, 0, 1, 0, 1]
    assert timeline[330]['healthy'] and not timeline[329]['healthy']

    descriptor = tmp_path / 'projection-input.json'
    descriptor.write_text(json.dumps({'schema_version': 'detector-score-input/development-v1',
                                      'dataset': 'alibaba-proxy', 'clock': 'replay', 'fit_sha256': '0' * 64,
                                      'windows': {**receipt['windows'], 'path': 'built/windows.parquet'},
                                      'events': {}, 'admission': {}}))
    projected = tmp_path / 'projected'
    projection = project_events(tmp_path, descriptor=descriptor, output=projected, minute_zero=receipt['minute_zero'])
    assert projection['eligible_events'] == 1
    assert projection['ineligible_by_reason'] == {'unknown-pre-onset-history': 1, 'insufficient-follow-up': 1}
    assert projection['healthy_windows'] == sum(row['healthy'] for row in rows)
    verify_alibaba_projection(rows, parquet.read_table(projected / 'events.parquet').to_pylist())
    assert run(aggregates, provenance=provenance, provenance_sha256=digest, output=tmp_path / 'repeat') == receipt


def test_builder_rejects_unpinned_report_and_archives(tmp_path):
    _, aggregates, provenance, digest = _fixture(tmp_path)
    output = tmp_path / 'built'
    with pytest.raises(ValueError, match='report SHA-256'):
        run(aggregates, provenance=provenance, provenance_sha256='0' * 64, output=output)
    (aggregates / 'MCRRTUpdate_1.json').unlink()
    with pytest.raises(ValueError, match='archives differ'):
        run(aggregates, provenance=provenance, provenance_sha256=digest, output=output)
    assert not output.exists()
