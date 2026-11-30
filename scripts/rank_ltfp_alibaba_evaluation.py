"""Rank the frozen v17 Lane A candidates on the unused Alibaba evaluation split.

The evaluation split (service hash buckets 8-9) was never read for fitting, epoch
selection or threshold calibration of the v17 candidates. Thresholds come from the
candidate freeze unchanged. This is a ranking on a proxy label, not a release gate.
"""
import argparse
from bisect import bisect_right
from datetime import datetime, timedelta, timezone
import hashlib
import json
import math
from pathlib import Path

import numpy as np
import torch
from sklearn.metrics import average_precision_score
from xgboost import XGBClassifier

from scripts.audit_ltfp_graph_support import read_graph
from scripts.calibrate_ltfp_development import score_graph
from scripts.score_ltfp_development import MODELS, project_cached
from sentinelops.ml.alibaba_training import load_config, load_minutes, service_window_arrays, split_of
from sentinelops.ml.ltfp_graph import build_graph_input
from sentinelops.ml.ltfp_model import load
from sentinelops.ml.models import ExceedanceRisk
from sentinelops.public_data.alibaba import file_sha256
from sentinelops.telemetry.core import stable_id, timestamp

COMPARISONS = (('ltfp_graph', 'xgboost'), ('ltfp_self_only', 'xgboost'), ('ltfp_graph', 'ltfp_self_only'))
REPLICATES, SEED, CHECKED_ROWS = 1000, 42, 300


def flagged(model, score, threshold):
    return score > threshold if model == 'slope' else score >= threshold


def metrics(labels, scores, flags):
    positives = int(labels.sum())
    return {'average_precision': float(average_precision_score(labels, scores)) if 0 < positives < len(labels) else None,
            'recall': float(flags[labels == 1].mean()) if positives else None,
            'negative_flag_fraction': float(flags[labels == 0].mean()) if positives < len(labels) else None}


def paired_bootstrap(services, labels, scores, flags):
    """Resample whole services; report percentile 95% CI of paired differences."""
    groups = {}
    for index, service in enumerate(services):
        groups.setdefault(service, []).append(index)
    keys = sorted(groups)
    members = [np.array(groups[key]) for key in keys]
    rng = np.random.default_rng(SEED)
    draws = {f'{a}_minus_{b}': {'average_precision': [], 'recall': []} for a, b in COMPARISONS}
    undefined = 0
    for _ in range(REPLICATES):
        index = np.concatenate([members[i] for i in rng.integers(0, len(keys), len(keys))])
        y = labels[index]
        if not 0 < y.sum() < len(y):
            undefined += 1
            continue
        values = {model: metrics(y, scores[model][index], flags[model][index]) for model in MODELS}
        for a, b in COMPARISONS:
            for metric in ('average_precision', 'recall'):
                draws[f'{a}_minus_{b}'][metric].append(values[a][metric] - values[b][metric])
    intervals = {name: {metric: {'lower': float(np.percentile(values, 2.5)), 'upper': float(np.percentile(values, 97.5)),
                                 'replicates': len(values)} for metric, values in pair.items()}
                 for name, pair in draws.items()}
    return {'groups': len(keys), 'positive_groups': int(sum(bool(labels[m].any()) for m in members)),
            'replicates': REPLICATES, 'seed': SEED,
            'unit': 'service', 'undefined_replicates': undefined, 'intervals': intervals}


def run(root):
    root = Path(root)
    freeze = json.loads((root / 'freeze/candidates.json').read_text())
    lane = freeze['lanes']['a']
    fit = root / 'preflight/development-k16-fit-v5'
    baseline = root / 'preflight/development-k16-xgboost-v5'
    if (freeze['activation_allowed'] is not False or lane['status'] != 'ready'
            or file_sha256(fit / 'receipt.json') != lane['fit_sha256']
            or file_sha256(baseline / 'risk.json') != lane['xgboost_sha256']
            or any(file_sha256(fit / name / 'metadata.json') != lane['ltfp_metadata_sha256'][name]
                   for name in ('graph', 'self_only'))):
        raise ValueError('scored models differ from the frozen v17 candidates')
    thresholds = lane['thresholds']
    receipt = json.loads((fit / 'receipt.json').read_text())
    models = {name: load(fit / name, metadata_sha256=entry['metadata_sha256'], expected_identity=entry['identity'])
              for name, entry in receipt['models'].items()}
    source = json.loads((root / 'preflight/development-k16-result-v5.json').read_text())
    protocol = source['protocol']
    partition, window, multiplier = protocol['calibration_partition'], protocol['calibration_window'], protocol['multiplier']
    if partition != [180, 359] or window != [324, 352] or multiplier != 16.0:
        raise ValueError('unexpected development partition')
    config = load_config()
    report_path = root / 'data/fit-20261113/report.json'
    if file_sha256(report_path) != protocol['fit_report_sha256'] or stable_id(config) != protocol['config_sha256']:
        raise ValueError('pinned Alibaba data or configuration differs')
    report = json.loads(report_path.read_text())
    data, provenance = load_minutes(root / 'minutes')
    expected = {item['archive']: item for item in report['source_archives']}
    if len(provenance) != 120 or any(item != expected.get(item['archive']) for item in provenance):
        raise ValueError('complete pinned Alibaba snapshot required')
    paths = [root / 'input/callgraph' / f'CallGraph_{index}.tar.gz' for index in range(20, 24)]
    graph, graph_receipts = read_graph(paths, role='evaluation')
    if graph_receipts != protocol['graph_archives'] or max(graph) >= window[0] - 4:
        raise ValueError('evaluation graph is not the pinned earlier topology')
    edges = set().union(*graph.values())
    pairs = edges | {(down, up) for up, down in edges}
    neighbors = {}
    for up, down in edges:
        neighbors.setdefault(up, set()).add(down)
        neighbors.setdefault(down, set()).add(up)
    data = data[(data.msname.map(split_of) == 'evaluation') & data.minute.between(*partition)]
    column = config['label']['breach_multipliers'].index(multiplier)
    features, targets = {}, []
    for service, group in data.groupby('msname'):
        series = group.set_index('minute')[['http_rt_ms', 'http_mcr_sum']].rename(
            columns={'http_rt_ms': 'rt', 'http_mcr_sum': 'rate'}).sort_index()
        valid = series[np.isfinite(series.rt) & np.isfinite(series.rate) & (series.rt > 0) & (series.rate > 0)]
        projected = service_window_arrays(valid, config)
        features[service] = {int(minute): [float(v) for v in projected['features'][index]] + [math.log(1 / multiplier)]
                             for index, minute in enumerate(projected['minute']) if minute in valid.index}
        observed = sorted(group.minute.unique())
        if len(observed) < config['splits']['min_minutes_per_service']:
            continue
        labelled = service_window_arrays(series, config)
        labels = {int(minute): int(labelled['labels'][index, column]) for index, minute in enumerate(labelled['minute'])}
        for minute in range(window[0], window[1] + 1):
            if bisect_right(observed, minute) < config['splits']['min_minutes_per_service']:
                continue
            label = labels.get(minute, -1)
            targets.append({'record_id': f'{service}:{minute}:K16', 'service': service,
                            'minute': minute, 'risk_label': None if label == -1 else label})
    risk_model = XGBClassifier()
    risk_model.load_model(baseline / 'risk.json')
    risk = ExceedanceRisk(risk_model, config['features'])
    rows, vectors, vector_indices = [], [], []
    previous_threads = torch.get_num_threads()
    try:
        torch.set_num_threads(1)
        with torch.no_grad():
            for target in targets:
                values, mask, self_mask, index, available, last, count = project_cached(
                    target['service'], target['minute'], features, neighbors, pairs)
                scores = {'slope': max(0.0, last[1]) if last is not None else None,
                          'xgboost': None, 'ltfp_self_only': None, 'ltfp_graph': None}
                if available:
                    tensor = torch.tensor(values, dtype=torch.float32)
                    scores['ltfp_graph'] = float(torch.sigmoid(models['graph'](tensor, torch.tensor(mask)))[index])
                    scores['ltfp_self_only'] = float(torch.sigmoid(models['self_only'](tensor, torch.tensor(self_mask)))[index])
                if last is not None:
                    vectors.append(last)
                    vector_indices.append(len(rows))
                rows.append({**target, 'scores': scores, 'graph_neighbor_count': count})
        probabilities = risk.predict_proba(vectors)[:, 1] if vectors else []
        for index, probability in zip(vector_indices, probabilities):
            rows[index]['scores']['xgboost'] = float(probability)
        # Re-score a label-independent sample through the reference graph-input path.
        epoch = datetime(1970, 1, 1, tzinfo=timezone.utc)
        sample = sorted((row for row in rows if row['scores']['ltfp_graph'] is not None),
                        key=lambda row: hashlib.sha256(f'{SEED}:{row["record_id"]}'.encode()).digest())[:CHECKED_ROWS]
        source_identity = {'scope': 'alibaba-evaluation-ranking', 'clock': 'relative-minute-replay'}
        grouped = {name: group for name, group in data.groupby('msname')}
        max_delta = 0.0
        for row in sample:
            nodes = sorted({row['service']} | neighbors.get(row['service'], set()))
            observations = {node: {int(m): {'rt': float(r.http_rt_ms), 'rate': float(r.http_mcr_sum),
                                            'raw_ref': f'alibaba-minute:{node}:{int(m)}',
                                            'available_at': timestamp(epoch + timedelta(minutes=int(m)))}
                                   for m, r in grouped[node].set_index('minute').iterrows()
                                   if row['minute'] - 68 <= m <= row['minute']
                                   and math.isfinite(r.http_rt_ms) and math.isfinite(r.http_mcr_sum)}
                            if node in grouped else {} for node in nodes}
            topology = {'identity': {'graph_archives': graph_receipts, 'scope': 'same-split-evaluation-graph'},
                        'observed_at': timestamp(epoch + timedelta(minutes=72)),
                        'directed_edges': sorted([list(e) for e in edges if e[0] in nodes and e[1] in nodes])}
            anchor = epoch + timedelta(minutes=row['minute'])
            projected = build_graph_input(nodes, observations, anchor=anchor, as_of=anchor, config=config,
                                          topology=topology, source_identity=source_identity,
                                          rate_unit='normalized_call_rate_sum')
            for values, validity in zip(projected['values'], projected['validity']):
                for vector, ready in zip(values, validity):
                    if ready:
                        vector[5] = math.log(1 / multiplier)
            reference, _, _ = score_graph(projected, row['service'], models, receipt['models'])
            for model in ('ltfp_graph', 'ltfp_self_only'):
                if reference[model] is None:
                    raise ValueError('reference path lacks a score the cached path produced')
                max_delta = max(max_delta, abs(reference[model] - row['scores'][model]))
    finally:
        torch.set_num_threads(previous_threads)
    if max_delta > 1e-5:
        raise ValueError(f'cached projection differs from reference inference: {max_delta}')
    common = [row for row in rows if row['risk_label'] is not None
              and all(row['scores'][model] is not None for model in MODELS)]
    services = [row['service'] for row in common]
    labels = np.array([row['risk_label'] for row in common])
    scores = {model: np.array([row['scores'][model] for row in common]) for model in MODELS}
    flags = {model: np.array([flagged(model, value, thresholds[model]) for value in scores[model]]) for model in MODELS}
    neighbor = np.array([(row['graph_neighbor_count'] or 0) > 0 for row in common])
    result = {
        'schema_version': 'lane-a-alibaba-evaluation-ranking/v1', 'scope': 'alibaba-evaluation-split-ranking',
        'activation_allowed': False, 'clock': 'relative-minute-replay', 'split': 'evaluation (service hash buckets 8-9)',
        'partition': partition, 'window': window, 'multiplier': multiplier,
        'candidates_sha256': file_sha256(root / 'freeze/candidates.json'), 'thresholds': thresholds,
        'graph_archives': graph_receipts, 'windows': len(rows),
        'labelled_windows': sum(row['risk_label'] is not None for row in rows),
        'common_windows': len(common), 'common_positives': int(labels.sum()),
        'common_positive_services': len({s for s, y in zip(services, labels) if y}),
        'neighbor_windows': int(neighbor.sum()), 'neighbor_positives': int(labels[neighbor].sum()),
        'missing': {model: sum(row['risk_label'] is not None and row['scores'][model] is None for row in rows)
                    for model in MODELS},
        'models': {model: {**metrics(labels, scores[model], flags[model]), 'threshold': thresholds[model]}
                   for model in MODELS},
        'prevalence': float(labels.mean()) if len(labels) else None,
        'bootstrap': paired_bootstrap(services, labels, scores, flags),
        'reference_rows_checked': len(sample), 'reference_max_abs_delta': max_delta,
        'limitations': ['Proxy label: Alibaba relative latency exceedance at K=16, not the local latency oracle.',
                        'Window-level ranking; windows within a service overlap in time.',
                        'Availability is simulated at bucket time; runtime parity is not shown here.',
                        'Graph effect is not identifiable when no positive window has a neighbour.']}
    return result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--root', required=True, type=Path)
    parser.add_argument('--output', required=True, type=Path)
    args = parser.parse_args()
    if args.output.exists():
        raise FileExistsError(f'ranking output already exists: {args.output}')
    result = run(args.root)
    args.output.write_text(json.dumps(result, indent=2, sort_keys=True, allow_nan=False))
    print(json.dumps({key: result[key] for key in ('common_windows', 'common_positives', 'models', 'bootstrap')},
                     indent=2, sort_keys=True))


if __name__ == '__main__':
    main()
