"""Local dev drill records. Truth is never included in observations passed to RCA."""
from __future__ import annotations

from datetime import datetime, timezone
import json
import os
from pathlib import Path
import re
import time
from uuid import uuid4


def now():
    return datetime.now(timezone.utc).isoformat()


def write(path, data):
    temp = path.with_suffix('.tmp')
    with temp.open('w', encoding='utf-8') as f:
        json.dump(data, f, allow_nan=False)
    temp.replace(path)


def event(folder, phase, **values):
    if folder and not (folder / 'closed').exists():
        row = json.dumps(dict(at=now(), phase=phase, **values), allow_nan=False)
        with (folder / 'events.jsonl').open('a', encoding='utf-8') as f:
            f.write(row + '\n')


def script_event(phase, **values):
    path = os.environ.get('DEMO_CONSOLE_ACTIVE_DRILL')
    if path:
        try:
            event(Path(path), phase, **values)
        except OSError:
            print('Drill evidence unavailable. Verify recovery manually.', flush=True)


class Recorder:
    def __init__(self, root):
        self.root = Path(root)
        if not self.root.is_absolute():
            raise ValueError('Use an absolute local directory for drill evidence')
        self.root.mkdir(mode=0o700, parents=True, exist_ok=True)
        self.latest = self.root / 'latest.json'

    def current(self):
        if self.latest.exists():
            name = json.loads(self.latest.read_text())['id']
            if re.fullmatch('[0-9a-f]{32}', name):
                return self.root / name
        return None

    def begin(self, action, targets):
        previous = self.current()
        if action in ('recover', 'reset-demo'):
            return previous if previous and not (previous / 'closed').exists() else None
        if previous and not (previous / 'closed').exists():
            event(previous, 'superseded')
            from .drill_score import score
            write(previous / 'report.json', score(previous))
            (previous / 'closed').touch()
        folder = self.root / uuid4().hex
        folder.mkdir(mode=0o700)
        write(folder / 'truth.json', dict(id=folder.name, action=action, targets=list(targets),
                                          started=now(), expires=time.time() + 3600))
        event(folder, 'requested')
        write(self.latest, {'id': folder.name})
        return folder

    def summary(self):
        folder = self.current()
        if not folder:
            return None
        report = folder / 'report.json'
        if report.exists():
            return json.loads(report.read_text())
        from .drill_score import score
        return score(folder)


def record_change(folder, result, recovering):
    if not folder:
        return
    states = {name: result['services'][name]['observed_at']
              for name, value in result['results'].items() if value['acknowledged']}
    if states:
        event(folder, 'cleared' if recovering else 'effect', observed=states)
    if not result['verified']:
        event(folder, 'unconfirmed')
