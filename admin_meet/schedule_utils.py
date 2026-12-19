from datetime import date, datetime, timedelta
from decimal import Decimal

from asgiref.sync import async_to_sync
from channels.layers import get_channel_layer
from django.utils import timezone

from admin_meet.consumers import ROOMS
from admin_meet.models import Attendance, Batch, BatchEnrollment, LiveClass


DAYS_MAP = {
    'daily': ({0, 1, 2, 3, 4, 5, 6}, 'Daily'),
    'mon_fri': ({0, 1, 2, 3, 4}, 'Mon–Fri'),
    'mon_sat': ({0, 1, 2, 3, 4, 5}, 'Mon–Sat'),
    'weekend': ({5, 6}, 'Weekends'),
}


def allowed_weekdays_for_batch(batch: Batch) -> tuple[set[int], str]:
    """Return (allowed_weekday_indices, label) for a Batch."""
    if getattr(batch, 'batch_days', None) in DAYS_MAP:
        return DAYS_MAP[batch.batch_days]
    t = (batch.batch_timing or '').lower()
    if 'weekend' in t or 'sat-sun' in t:
        return DAYS_MAP['weekend']
    if 'mon-sat' in t or '6 days' in t:
        return DAYS_MAP['mon_sat']
    if 'mon-fri' in t:
        return DAYS_MAP['mon_fri']
    return DAYS_MAP['daily']


def get_session_end_datetime(live_class: LiveClass) -> datetime:
    """Return timezone-aware local datetime when this LiveClass is scheduled to end."""
    tz = timezone.get_current_timezone()
    start_naive = datetime.combine(live_class.scheduled_date, live_class.starting_time)
    end_naive = datetime.combine(live_class.scheduled_date, live_class.ending_time)
    if end_naive <= start_naive:
        end_naive += timedelta(days=1)
    return timezone.make_aware(end_naive, tz)


def finalize_live_class(live_class: LiveClass, ended_at: datetime | None = None, reason_message: str | None = None) -> None:
    """
    Mark an active LiveClass as completed, finalize Attendance for all active
    enrolled students, and notify any connected WebSocket clients.
    """
    now = ended_at or timezone.now()
    live_class.status = 'completed'
    if not live_class.actual_start_time:
        live_class.actual_start_time = now
    live_class.actual_end_time = now
    live_class.save(update_fields=['status', 'actual_start_time', 'actual_end_time'])

    session_minutes = max(1, int(round((now - live_class.actual_start_time).total_seconds() / 60.0)))
    enrollments = BatchEnrollment.objects.filter(
        batch=live_class.batch, status='active'
    ).select_related('student')

    for enr in enrollments:
        att, _ = Attendance.objects.get_or_create(
            live_class=live_class,
            student=enr.student,
            defaults={
                'attendance_status': 'absent',
                'total_attended_minutes': 0,
                'attendance_percentage': Decimal('0.00'),
            },
        )
        if att.join_date_time:
            if not att.leave_date_time:
                att.leave_date_time = now
                elapsed = max(1, int(round((now - att.join_date_time).total_seconds() / 60.0)))
                att.total_attended_minutes = max(att.total_attended_minutes or 0, elapsed)
            pct = min(100.0, round((att.total_attended_minutes / session_minutes) * 100.0, 2))
            att.attendance_percentage = Decimal(str(pct))
            if att.attendance_status != 'late':
                att.attendance_status = 'present' if pct >= 50 else 'partial'
            att.save(update_fields=['leave_date_time', 'total_attended_minutes', 'attendance_percentage', 'attendance_status'])

    if live_class.meeting_id:
        channel_layer = get_channel_layer()
        room = ROOMS.pop(live_class.meeting_id, None)
        msg = reason_message or 'The allocated session time has ended. This live class is now closed.'
        if channel_layer:
            try:
                async_to_sync(channel_layer.group_send)(
                    f'meeting_{live_class.meeting_id}',
                    {'type': 'class_ended_event', 'message': msg},
                )
                if room:
                    for wait_ch in list(room.get('waiting', {}).keys()):
                        async_to_sync(channel_layer.send)(
                            wait_ch,
                            {'type': 'class_ended_event', 'message': msg},
                        )
            except Exception:
                pass


def auto_complete_expired_sessions(now_dt: datetime | None = None) -> list[str]:
    """
    Automatically complete any active LiveClass whose allocated ending_time has passed.
    Returns list of auto-completed class_ids.
    """
    current = timezone.localtime(now_dt) if now_dt else timezone.localtime()
    active_classes = LiveClass.objects.filter(status='active').select_related('batch')
    ended_ids = []

    for lc in active_classes:
        end_dt = get_session_end_datetime(lc)
        if current >= end_dt:
            finalize_live_class(
                lc,
                ended_at=end_dt,
                reason_message=(
                    f'Session "{lc.session_title}" reached its scheduled end time '
                    f'({lc.ending_time.strftime("%I:%M %p")}) and has automatically ended.'
                ),
            )
            ended_ids.append(str(lc.class_id))

    return ended_ids


def evaluate_batch_slot(batch: Batch, enrolled_count: int | None = None, now_dt: datetime | None = None) -> dict:
    """
    Evaluate whether a trainer is allowed to launch / go live for a batch right now
    based on:
      1) Students allocated (> 0)
      2) Batch start_time and end_time configured
      3) Current local system day & time matching [start_time, end_time)
    """
    current = timezone.localtime(now_dt) if now_dt else timezone.localtime()
    tz = timezone.get_current_timezone()

    if enrolled_count is None:
        enrolled_count = BatchEnrollment.objects.filter(batch=batch, status='active').count()

    has_students = enrolled_count > 0
    has_schedule = bool(batch.start_time and batch.end_time)
    allowed_days, days_label = allowed_weekdays_for_batch(batch)
    is_today_scheduled = current.weekday() in allowed_days

    start_time_str = batch.start_time.strftime('%I:%M %p') if batch.start_time else ''
    end_time_str = batch.end_time.strftime('%I:%M %p') if batch.end_time else ''
    start_dt = timezone.make_aware(datetime.combine(current.date(), batch.start_time), tz) if batch.start_time else None
    end_dt = timezone.make_aware(datetime.combine(current.date(), batch.end_time), tz) if batch.end_time else None
    if start_dt and end_dt and end_dt <= start_dt:
        end_dt += timedelta(days=1)

    can_start = False
    slot_status = 'locked'
    lock_reason = ''
    seconds_until_start = None
    seconds_until_end = None

    if batch.batch_status == 'completed':
        slot_status = 'completed_batch'
        lock_reason = 'Batch is marked completed'
    elif not has_students:
        slot_status = 'no_students'
        lock_reason = 'No students allocated yet (read-only until admin adds students)'
    elif not has_schedule:
        slot_status = 'no_schedule'
        lock_reason = 'Batch start & end time not configured by admin'
    elif not is_today_scheduled:
        slot_status = 'not_today'
        lock_reason = f'Scheduled on {days_label} only'
    else:
        if current < start_dt:
            slot_status = 'upcoming_today'
            seconds_until_start = max(0, int((start_dt - current).total_seconds()))
            lock_reason = f'Opens at {start_time_str}'
        elif start_dt <= current < end_dt:
            slot_status = 'in_window'
            can_start = True
            seconds_until_end = max(0, int((end_dt - current).total_seconds()))
            lock_reason = ''
        else:
            slot_status = 'ended_today'
            lock_reason = f'Today\'s slot ended at {end_time_str}'

    return {
        'enrolled_count': enrolled_count,
        'has_students': has_students,
        'has_schedule': has_schedule,
        'is_today_scheduled': is_today_scheduled,
        'days_label': days_label,
        'start_time_str': start_time_str,
        'end_time_str': end_time_str,
        'start_dt_iso': start_dt.isoformat() if start_dt else '',
        'end_dt_iso': end_dt.isoformat() if end_dt else '',
        'can_start': can_start,
        'slot_status': slot_status,
        'lock_reason': lock_reason,
        'seconds_until_start': seconds_until_start,
        'seconds_until_end': seconds_until_end,
    }


def evaluate_scheduled_session_slot(live_class: LiveClass, enrolled_count: int | None = None, now_dt: datetime | None = None) -> dict:
    """
    Evaluate whether a specific scheduled LiveClass can be started right now.
    Requires enrolled students > 0 AND local system date/time inside [starting_time, ending_time).
    """
    current = timezone.localtime(now_dt) if now_dt else timezone.localtime()
    tz = timezone.get_current_timezone()

    if enrolled_count is None:
        enrolled_count = BatchEnrollment.objects.filter(batch=live_class.batch, status='active').count()

    if enrolled_count <= 0:
        return {
            'can_start': False,
            'lock_reason': 'No students allocated to this batch yet',
        }

    start_dt = timezone.make_aware(datetime.combine(live_class.scheduled_date, live_class.starting_time), tz)
    end_dt = get_session_end_datetime(live_class)

    if current < start_dt:
        return {
            'can_start': False,
            'lock_reason': f'Available on {live_class.scheduled_date.strftime("%b %d")} at {live_class.starting_time.strftime("%I:%M %p")}',
        }
    if current >= end_dt:
        return {
            'can_start': False,
            'lock_reason': f'Scheduled time ended at {live_class.ending_time.strftime("%I:%M %p")}',
        }

    return {'can_start': True, 'lock_reason': ''}
