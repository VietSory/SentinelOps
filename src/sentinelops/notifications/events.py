"""Turn incident openings, proposals and warning episodes into notifications."""
from __future__ import annotations

from collections import Counter
from datetime import datetime, timedelta, timezone
import re
from urllib.parse import urlencode, urlsplit

from sentinelops.contracts import utc_time
from sentinelops.notifications import Notification

LOCAL = timezone(timedelta(hours=7))
OUTCOMES = {'recovered': 'Recovered', 'escalated': 'Engineer action required', 'rejected': 'Rejected',
            'obsolete': 'Closed because conditions changed'}
_REASON_CODE = re.compile(r'^[a-z0-9-]+$')
_OUTCOME_ACTIONS = {
    'recovered': 'No action is required.',
    'obsolete': 'No action is required.',
    'rejected': 'Review the incident and handle remediation manually if needed.',
    'escalated': 'Review the outcome and take manual remediation action.',
}
_FOOTER = '--\nSentinelOps automated notification. Please do not reply to this email.'


def _when(value):
    moment = value if isinstance(value, datetime) else utc_time(value)
    return (f"{moment.astimezone(timezone.utc).strftime('%Y-%m-%d %H:%M:%S')} UTC "
            f"({moment.astimezone(LOCAL).strftime('%H:%M:%S')} +07:00)")


def _subject(prefix, value, suffix=''):
    full = f'{prefix}{value}{suffix}'
    if len(full) <= 100:
        return full
    available = max(0, 100 - len(prefix) - len(suffix))
    trimmed = '' if available == 0 else ('…' if available == 1 else value[:available - 1] + '…')
    return f'{prefix}{trimmed}{suffix}'


def _body(summary, details, action, link_label, link, note=None):
    sections = [summary, '\n'.join(f'{label}: {value}' for label, value in details)]
    if note:
        sections.append(note)
    sections.append(f'Next step: {action}\n{link_label}: {link}')
    sections.append(_FOOTER)
    return '\n\n'.join(sections) + '\n'


def _reason_text(reason):
    return reason.replace('-', ' ').capitalize() if _REASON_CODE.fullmatch(reason) else reason


def _episode_time(value):
    return utc_time(value).astimezone(LOCAL).strftime('%Y-%m-%d %H:%M +07')


def incident_opened_notification(row, ui_url):
    incident = row['incident_id']
    services = ', '.join(' '.join(service.split()) for service in row['services'])[:200] or 'Unknown'
    severity = row['severity']
    # Email only structured evidence counts. Facts and source references can contain sensitive data.
    types = Counter(row['evidence_types'])
    evidence = ', '.join(f'{types[kind]} {kind}' for kind in
                         ('metric', 'log', 'trace', 'topology', 'change', 'model', 'timeline')
                         if types[kind]) or 'No evidence yet'
    url = urlsplit(ui_url)
    if url.scheme != 'https' or not url.hostname or url.username or url.password or url.query or url.fragment:
        raise ValueError('incident emails need the HTTPS operator UI URL')
    link = url._replace(fragment=urlencode({'incident': incident})).geturl()
    return Notification('incident_opened', f'incident-opened:{incident}:1',
        _subject(f'[SentinelOps] New incident ({severity}): ', services),
        _body(
            f'SentinelOps opened a new {severity} incident for {services}.',
            (
                ('Services' if len(row['services']) > 1 else 'Service', services),
                ('Severity', severity),
                ('Incident', incident),
                ('Opened at', _when(row['opened_at'])),
                ('Evidence', evidence),
            ),
            'Review the incident and its evidence in the UI.',
            'View incident',
            link,
        ))


def _outcome_phase(view):
    final = view.get('final')
    if final and final.get('phase') in ('recovered', 'escalated', 'blocked'):
        return 'recovered' if final['phase'] == 'recovered' else 'escalated'
    action = view.get('memory_action')  # present only on OOM proposal views
    if action:
        phase = action.get('phase')
        if phase in ('recovered', 'escalated', 'rejected', 'obsolete'):
            return phase
        if phase in ('blocked', 'expired'):
            return 'escalated'
    outcome = view.get('outcome')
    if outcome:
        if outcome.get('phase') == 'obsolete':
            return 'obsolete'
        return 'rejected' if outcome.get('reason') == 'approval-rejected' else 'escalated'
    return None


def proposal_notifications(views, ui_url):
    values = []
    for view in views:
        proposal = view['proposal']
        pid, incident = proposal['proposal_id'], proposal['incident_id']
        short_incident = incident[:20]
        service = proposal.get('target', {}).get('deployment') or proposal['runbook_id']
        values.append(Notification('proposal_pending', 'proposal:' + pid,
            _subject('[SentinelOps] Approval needed: ', service, f' ({short_incident})'),
            _body(
                f'A remediation proposal for {service} is waiting for your decision.',
                (
                    ('Service', service),
                    ('Incident', incident),
                    ('Runbook', proposal['runbook_id']),
                    ('Created at', _when(proposal['created_at'])),
                ),
                'Review the evidence and approve or reject the proposal.',
                'Review proposal',
                ui_url,
                note='This proposal stays pending until you decide. It has no deadline.',
            )))
        phase = _outcome_phase(view)
        if phase:
            reason = (view.get('outcome') or {}).get('reason') or (view.get('memory_action') or {}).get('reason')
            event_at = None
            for key in ('final', 'memory_action', 'outcome'):
                record = view.get(key) or {}
                if _outcome_phase({key: record}) == phase:
                    event_at = record.get('recorded_at') or record.get('updated_at')
                    if event_at:
                        break
            label = OUTCOMES[phase]
            slo_recovered = phase == 'recovered' and proposal.get('executor_runbook') == 'payment-rollback-known-good/v1'
            if slo_recovered:
                label = 'SLO recovered'
            details = [('Service', service), ('Incident', incident)]
            if event_at:
                details.append(('Recorded at', _when(event_at)))
            if reason and phase != 'recovered':
                details.append(('Reason', _reason_text(reason)))
            note = ('Forecast warnings and SLO verification follow separate timelines. '
                    'The forecast warning may clear later.' if slo_recovered else None)
            values.append(Notification('outcome', f'outcome:{pid}:{phase}',
                _subject(f'[SentinelOps] {label}: ', service, f' ({short_incident})'),
                _body(
                    f'Remediation outcome for {service}: {label}.',
                    details,
                    _OUTCOME_ACTIONS[phase],
                    'View details',
                    ui_url,
                    note=note,
                )))
    return values


def warning_notifications(active, dispatcher, ui_url):
    """`active` maps service -> episode start (ISO) or None when no episode is open."""
    values = []
    for service, started in sorted(active.items()):
        if started:
            values.append(Notification('early_warning', f'warning:{service}:{started}',
                _subject('[SentinelOps] Early warning: ', service, f' ({_episode_time(started)})'),
                _body(
                    f'{service} is at risk of breaching its SLO within the next 5 minutes.',
                    (
                        ('Service', service),
                        ('Warning started', _when(started)),
                    ),
                    'Monitor the service in the UI.',
                    'View details',
                    ui_url,
                    note='This is a forecast, not an incident. No action has been taken.',
                ),
                (('service', service), ('started_at', started))))
            continue
        for record in dispatcher.records('early_warning'):
            if record.get('service') != service:
                continue
            key = f"warning-cleared:{service}:{record['started_at']}"
            if dispatcher.sent(key):
                continue
            values.append(Notification('warning_cleared', key,
                _subject('[SentinelOps] Forecast warning cleared: ', service, f" ({_episode_time(record['started_at'])})"),
                _body(
                    f'The forecast warning for {service} has ended.',
                    (
                        ('Service', service),
                        ('Warning started', _when(record['started_at'])),
                    ),
                    'No action is required.',
                    'View details',
                    ui_url,
                    note=('Forecast warnings and SLO verification follow separate timelines. '
                          'This email confirms only that the forecast warning ended.'),
                )))
    return values
