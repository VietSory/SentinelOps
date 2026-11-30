"""Run a digest-pinned Lane B detector on the risk worker's accepted stream."""
from __future__ import annotations

from copy import copy

from sentinelops.ml.alibaba_live import accepted_detector_minutes
from sentinelops.ml.local_evaluation import DetectorPersistence
from sentinelops.ml.model_benchmark_detector import predict_detectors
from sentinelops.ml.model_benchmark_detector_combo import COMBO_MODEL, append_combo_predictions
from sentinelops.ml.model_benchmark_detector_fit import (
    BASELINE_LOOKBACK, BUCKET_SECONDS, DetectorMinute, project_detector_run, verify_detector_fit,
)
from sentinelops.ml.registry import IncompatibleFeatures, ModelUnavailable
from sentinelops.telemetry.core import stable_id, timestamp


LANE_B_DETECTORS = ('adsketch', COMBO_MODEL)


class LaneBDetector:
    def __init__(self, fit, model_id):
        self.fit = fit
        self.model_id = model_id
        self.operating_point = fit.calibration[model_id]
        self._stream_id = None
        self._last_result = None
        self._persistence = {}
        self._protocol = {'step_seconds': BUCKET_SECONDS, 'entry_windows': fit.persistence,
                          'exit_windows': fit.persistence}

    @classmethod
    def load(cls, root, *, model_id, fit_sha256):
        try:
            if model_id not in LANE_B_DETECTORS:
                raise ValueError('a Lane B detector ID is required with the fit SHA-256')
            fit = verify_detector_fit(root, expected_fit_sha256=fit_sha256)
            config = fit.model.config
            if (config.window_length, config.normal_patterns, config.anomalous_patterns,
                    config.max_fit_windows, config.seed) != (5, 8, 8, 512, 42):
                raise ValueError('Lane B fit differs from the pre-registered ADSketch configuration')
            if fit.calibration[model_id]['status'] != 'ready':
                raise ValueError('selected Lane B detector has no frozen operating point')
        except (OSError, ValueError, OverflowError, RecursionError) as exc:
            raise ModelUnavailable(f'model_unavailable: {exc}') from exc
        return cls(fit, model_id)

    def _predict(self, *, end, stream_id, service, minutes):
        width = self.fit.model.config.window_length
        anchor = int(end.timestamp())
        history = (DetectorMinute(service, minute * BUCKET_SECONDS, values[0])
                   for minute, values in minutes.items())
        projected = project_detector_run(history, run_id=stream_id, split='inference')
        key = {'dataset': 'accepted-health', 'group_id': stream_id, 'run_id': stream_id,
               'service': service, 'bucket_end': timestamp(end)}
        rows = [dict(key, model_id=pred.model_id, score=pred.score, reason=pred.reason,
                     pattern_kind=pred.pattern_kind, pattern_id=pred.pattern_id,
                     component_availability=None)
                for pred in predict_detectors(self.fit.model, projected[-width:]) if pred.timestamp == anchor]
        if not rows:
            rows = [dict(key, model_id=model, score=None, reason='bucket-value-unavailable',
                         pattern_kind=None, pattern_id=None, component_availability=None)
                    for model in ('median_mad', 'adsketch')]
        if self.model_id == COMBO_MODEL:
            return append_combo_predictions(rows, self.operating_point)[-1]
        return next(row for row in rows if row['model_id'] == self.model_id)

    def score_batch(self, source, batch_ref, scratch, *, now):
        if self._last_result is not None and self._last_result[0] == batch_ref:
            return self._last_result[1:]
        count = BASELINE_LOOKBACK + self.fit.model.config.window_length
        history = accepted_detector_minutes(source, batch_ref, as_of=now, count=count)
        if history is None:
            raise IncompatibleFeatures('Lane B anchor is outside the accepted history cutoff')
        end, identity, minutes = history
        stream_id = stable_id(identity)
        if self._stream_id is not None and stream_id != self._stream_id:
            raise IncompatibleFeatures('Lane B persistence requires one accepted health stream')
        threshold = self.operating_point['threshold']
        decision = timestamp(now)
        next_states, detections = {}, {}
        for service, observations in minutes.items():
            row = self._predict(end=end, stream_id=stream_id, service=service, minutes=observations)
            score = row['score']
            flag = None if score is None else score >= threshold
            previous = self._persistence.get(service)
            state = copy(previous) if previous is not None else DetectorPersistence(self._protocol)
            persisted = state.update(timestamp(end), decision, flag)
            next_states[service] = state
            detections[service] = {field: row[field] for field in ('score', 'reason', 'component_availability',
                                                                 'pattern_kind', 'pattern_id')}
            detections[service].update(flag=flag, is_anomalous=persisted['active'] if score is not None else None,
                                       emitted=persisted['entered'])
        receipt = {'signal_version': 'lane-b-detector/v1', 'fit_sha256': self.fit.fit_sha256,
                   'model_id': self.model_id, 'threshold': threshold, 'persistence': self.fit.persistence,
                   'stream_id': stream_id, 'source_batch_ref': batch_ref, 'bucket_end': timestamp(end),
                   'decision_at': decision, 'detections': detections}
        if self.model_id == COMBO_MODEL:
            receipt['component_thresholds'] = self.operating_point['thresholds']
        reference = scratch.write('signals', receipt)
        self._stream_id, self._persistence = stream_id, next_states
        self._last_result = batch_ref, reference, detections
        return reference, detections
