"""Turn incident openings, proposals and warning episodes into notifications."""
from __future__ import annotations

from collections import Counter
from datetime import datetime, timedelta, timezone
from urllib.parse import urlencode, urlsplit

from sentinelops.contracts import utc_time
from sentinelops.notifications import Notification

LOCAL = timezone(timedelta(hours=7))
OUTCOMES = {'recovered': 'Recovered', 'escalated': 'Engineer action required', 'rejected': 'Rejected',
            'obsolete': 'Closed because conditions changed'}


def _when(value):
    moment = value if isinstance(value, datetime) else utc_time(value)
    return (f"{moment.astimezone(timezone.utc).strftime('%Y-%m-%d %H:%M:%S')} UTC "
            f"({moment.astimezone(LOCAL).strftime('%H:%M:%S')} +07:00)")


def _subject(text):
    return text if len(text) <= 100 else text[:99] + '…'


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
        _subject(f'[SentinelOps] New incident ({severity}): {services}'),
        f'Services: {services}\n'
        f'Severity: {severity}\n'
        f'Opened at: {_when(row["opened_at"])}\n'
        f'Evidence at opening: {evidence}\n'
        f'View incident: {link}\n')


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
            _subject(f"[SentinelOps] 2/3 Approval needed {short_incident}: {service}"),
            f"Stage 2/3 — Remediation proposal. Incident ID: {short_incident}.\n"
            f"The on-call operator needs to decide on the remediation proposal for incident {incident}.\n"
            f"Service: {service}\n"
            f"Runbook: {proposal['runbook_id']}\n"
            f"Created at: {_when(proposal['created_at'])}\n"
            "The proposal stays pending until a decision is made and has no deadline.\n"
            f"Review the evidence and proposal in the UI: {ui_url}\n"))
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
            values.append(Notification('outcome', f'outcome:{pid}:{phase}',
                _subject(f"[SentinelOps] 3/3 {label} {short_incident}: {service}"),
                f"Stage 3/3 — Remediation outcome. Incident ID: {short_incident}.\n"
                f"Remediation outcome for incident {incident}: {label}.\n"
                + (f"Outcome recorded at: {_when(event_at)}\n" if event_at else '')
                + ("Forecast warnings and SLO verification follow separate timelines. "
                   "The forecast warning may clear later.\n" if slo_recovered else '')
                + (f"Reason: {reason}\n" if reason and phase != 'recovered' else '')
                + f"Details: {ui_url}\n"))
    return values


def warning_notifications(active, dispatcher, ui_url):
    """`active` maps service -> episode start (ISO) or None when no episode is open."""
    values = []
    for service, started in sorted(active.items()):
        if started:
            values.append(Notification('early_warning', f'warning:{service}:{started}',
                _subject(f"[SentinelOps] 1/3 Early warning {_episode_time(started)}: {service}"),
                f"Forecast: {service} is at risk of breaching its SLO within the next 5 minutes.\n"
                "This is a forecast, not an incident. No action has been taken.\n"
                f"Warning started: {_when(started)}\n"
                f"Track it at: {ui_url}\n",
                (('service', service), ('started_at', started))))
            continue
        for record in dispatcher.records('early_warning'):
            if record.get('service') != service:
                continue
            key = f"warning-cleared:{service}:{record['started_at']}"
            if dispatcher.sent(key):
                continue
            values.append(Notification('warning_cleared', key,
                _subject(f"[SentinelOps] Forecast warning cleared {_episode_time(record['started_at'])}: {service}"),
                f"The forecast warning for {service} (started {_when(record['started_at'])}) has ended.\n"
                "Forecast warnings and SLO verification follow separate timelines. "
                "This email confirms only that the forecast warning ended.\n"
                f"Track it at: {ui_url}\n"))
    return values
