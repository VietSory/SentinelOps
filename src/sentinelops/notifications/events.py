"""Turn proposal state and warning episodes into notifications with stable keys."""
from __future__ import annotations

from datetime import timedelta, timezone

from sentinelops.contracts import utc_time
from sentinelops.notifications import Notification

LOCAL = timezone(timedelta(hours=7))
OUTCOMES = {'recovered': 'Đã hồi phục', 'escalated': 'Cần kỹ sư xử lý', 'rejected': 'Đã từ chối',
            'obsolete': 'Đã đóng do tình trạng thay đổi'}


def _when(value):
    moment = utc_time(value)
    return (f"{moment.astimezone(timezone.utc).strftime('%Y-%m-%d %H:%M:%S')} UTC "
            f"({moment.astimezone(LOCAL).strftime('%H:%M:%S')} +07:00)")


def _subject(text):
    return text if len(text) <= 100 else text[:99] + '…'


def _episode_time(value):
    return utc_time(value).astimezone(LOCAL).strftime('%Y-%m-%d %H:%M +07')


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
            _subject(f"[SentinelOps] 2/3 Cần duyệt {short_incident}: {service}"),
            f"Giai đoạn 2/3 — Đề xuất xử lý. Mã sự cố: {short_incident}.\n"
            f"Sự cố {incident} có đề xuất xử lý cần quyết định của người trực.\n"
            f"Dịch vụ: {service}\n"
            f"Runbook: {proposal['runbook_id']}\n"
            f"Tạo lúc: {_when(proposal['created_at'])}\n"
            "Đề xuất chờ tới khi có quyết định, không có hạn giờ.\n"
            f"Xem bằng chứng và duyệt tại: {ui_url}\n"))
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
                label = 'Đã hồi phục SLO'
            values.append(Notification('outcome', f'outcome:{pid}:{phase}',
                _subject(f"[SentinelOps] 3/3 {label} {short_incident}: {service}"),
                f"Giai đoạn 3/3 — Kết quả xử lý. Mã sự cố: {short_incident}.\n"
                f"Kết quả xử lý sự cố {incident}: {label}.\n"
                + (f"Kết quả được ghi nhận lúc: {_when(event_at)}\n" if event_at else '')
                + ("Đợt cảnh báo dự báo và kiểm chứng SLO có timeline độc lập; "
                   "trạng thái dự báo có thể đóng muộn hơn.\n" if slo_recovered else '')
                + (f"Lý do: {reason}\n" if reason and phase != 'recovered' else '')
                + f"Chi tiết: {ui_url}\n"))
    return values


def warning_notifications(active, dispatcher, ui_url):
    """`active` maps service -> episode start (ISO) or None when no episode is open."""
    values = []
    for service, started in sorted(active.items()):
        if started:
            values.append(Notification('early_warning', f'warning:{service}:{started}',
                _subject(f"[SentinelOps] 1/3 Cảnh báo sớm {_episode_time(started)}: {service}"),
                f"Dự báo: {service} có nguy cơ vi phạm SLO trong khoảng 5 phút tới.\n"
                "Đây là dự báo, chưa phải sự cố. Chưa có hành động nào được thực hiện.\n"
                f"Bắt đầu cảnh báo: {_when(started)}\n"
                f"Theo dõi tại: {ui_url}\n",
                (('service', service), ('started_at', started))))
            continue
        for record in dispatcher.records('early_warning'):
            if record.get('service') != service:
                continue
            key = f"warning-cleared:{service}:{record['started_at']}"
            if dispatcher.sent(key):
                continue
            values.append(Notification('warning_cleared', key,
                _subject(f"[SentinelOps] Hết nguy cơ dự báo {_episode_time(record['started_at'])}: {service}"),
                f"Đợt cảnh báo dự báo cho {service} (bắt đầu {_when(record['started_at'])}) đã kết thúc.\n"
                "Timeline dự báo và timeline kiểm chứng SLO độc lập; "
                "thông báo này chỉ ghi nhận đợt dự báo đã đóng.\n"
                f"Theo dõi tại: {ui_url}\n"))
    return values
