"""Reads other calendars (Google Calendar, Apple, Outlook…) so their events show next to ours.

This is the same kind of iCal link the Church Board app uses, so both apps can show the same calendars.
"""

import datetime
import logging
import re
import threading
import urllib.request
from zoneinfo import ZoneInfo

from django.conf import settings
from django.core.cache import cache
from django.db import close_old_connections, transaction
from django.utils import timezone
from django.utils.translation import gettext as _

from .models import ExternalCalendar, ExternalEvent

log = logging.getLogger(__name__)

MAX_BYTES = 10 * 1024 * 1024
SYNC_EVERY_MINUTES = 15
MAX_EVENT_DAYS = 60
# Events that started here and came back through another calendar are skipped, so nothing shows twice.
OUR_UID = re.compile(r"^event-\d+@")


class CalendarError(Exception):
    """A problem worth showing to the admin, in plain words."""


def window():
    today = timezone.localdate()
    return today - datetime.timedelta(days=62), today + datetime.timedelta(days=400)


def download(url):
    url = re.sub(r"^webcal:", "https:", url.strip(), flags=re.I)
    if not re.match(r"^https?://", url, flags=re.I):
        raise CalendarError(_("The link must start with https:// or webcal://."))
    request = urllib.request.Request(url, headers={"User-Agent": "ChurchEvents/1.0"})
    try:
        with urllib.request.urlopen(request, timeout=20) as response:
            data = response.read(MAX_BYTES + 1)
    except Exception as exc:
        code = getattr(exc, "code", None)
        if code:
            raise CalendarError(_("The calendar could not be opened (error %(code)s). Copy its iCal link again.")
                                % {"code": code}) from exc
        raise CalendarError(_("The calendar could not be reached. Check the internet, or copy its iCal link again.")) from exc
    if len(data) > MAX_BYTES:
        raise CalendarError(_("This calendar is too big."))
    if b"BEGIN:VCALENDAR" not in data[:4096]:
        raise CalendarError(_("This link is not a calendar. In Google Calendar, copy the “iCal format” address."))
    return data


def _local(value):
    """(date, time or None) in the church's time zone."""
    if not isinstance(value, datetime.datetime):
        return value, None
    if value.tzinfo is not None:
        value = value.astimezone(ZoneInfo(settings.TIME_ZONE))
    return value.date(), value.time().replace(microsecond=0)


def parse(data):
    """Every day of every event in the window, with repeating events already spread out."""
    import icalendar
    import recurring_ical_events

    start, end = window()
    try:
        found = recurring_ical_events.of(icalendar.Calendar.from_ical(data), skip_bad_series=True).between(start, end)
    except Exception as exc:
        raise CalendarError(_("This calendar could not be read.")) from exc
    rows = []
    for item in found:
        if (str(item.get("CLASS", "")).upper() in ("PRIVATE", "CONFIDENTIAL")
                or str(item.get("STATUS", "")).upper() == "CANCELLED" or OUR_UID.match(str(item.get("UID", "")))):
            continue
        first, time = _local(item["DTSTART"].dt)
        last, end_time = _local(item["DTEND"].dt) if "DTEND" in item else (first, time)
        # iCal ends are exclusive: an all-day event ends on the next day, and midnight belongs to the day before.
        if last > first and (end_time is None or end_time == datetime.time(0)):
            last -= datetime.timedelta(days=1)
        for n in range(min((last - first).days, MAX_EVENT_DAYS) + 1):
            day = first + datetime.timedelta(days=n)
            if start <= day <= end:
                rows.append({"title": str(item.get("SUMMARY", "")).strip()[:255] or "—",
                             "location": str(item.get("LOCATION", "")).strip()[:255],
                             "date": day, "start_time": time if n == 0 else None})
    return rows


def sync(cal):
    """Read one calendar again. If it fails, the events we already had stay."""
    try:
        rows = parse(download(cal.url))
    except CalendarError as exc:
        cal.last_error = str(exc)[:300]
        cal.save(update_fields=["last_error"])
        return False
    with transaction.atomic():
        cal.events.all().delete()
        ExternalEvent.objects.bulk_create([ExternalEvent(calendar=cal, **row) for row in rows])
        cal.synced_at, cal.last_error = timezone.now(), ""
        cal.save(update_fields=["synced_at", "last_error"])
    return True


def sync_all():
    for cal in ExternalCalendar.objects.filter(is_active=True):
        try:
            sync(cal)
        except Exception:
            log.exception("Could not sync calendar %s", cal.pk)


def sync_if_old():
    """Called when somebody opens a calendar: refresh in the background, without making them wait."""
    if not cache.add("calendar-sync", 1, SYNC_EVERY_MINUTES * 60):
        return
    if not ExternalCalendar.objects.filter(is_active=True).exists():
        return

    def work():
        try:
            sync_all()
        finally:
            close_old_connections()

    threading.Thread(target=work, daemon=True).start()


def events_between(start, end, public=False):
    qs = ExternalEvent.objects.filter(date__gte=start, date__lte=end, calendar__is_active=True).select_related("calendar")
    return qs.filter(calendar__show_public=True) if public else qs
