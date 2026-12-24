"""The Home page's to-do list: one line per thing this person has to do, most urgent first."""

import datetime
from dataclasses import dataclass

from django.db.models import Q
from django.urls import reverse
from django.utils import timezone
from django.utils.translation import gettext as _

from accounts.models import Role

from . import services
from .models import (
    ChangeRequest, Event, EventReport, EventStatus, FlyerPlan, FlyerStatus, TeamRequest,
)
from .periods import submission_period


@dataclass
class Task:
    icon: str
    text: str          # what to do, in a few words
    event: Event
    url: str
    tone: str = "info"  # danger, warning, info
    due: datetime.date | None = None


@dataclass
class Group:
    title: str
    tasks: list


def _task(icon, text, event, tone="info", anchor="", due=None, urlname="events:detail"):
    return Task(icon, text, event, reverse(urlname, args=[event.pk]) + anchor, tone, due)


def _church(user, today):
    mine = Event.objects.filter(church=user.church).select_related("church", "event_type")
    tasks = []
    for e in mine.filter(status=EventStatus.CHANGES):
        tasks.append(_task("alert", _("Fix it and send it again"), e, "danger"))
    for req in TeamRequest.objects.filter(
            event__church=user.church, kind=TeamRequest.Kind.FUNDS, status=TeamRequest.Status.FORM_SENT,
            event__status=EventStatus.APPROVED).select_related("event__church", "event__event_type"):
        tasks.append(_task("money", _("Fill in the sponsorship form"), req.event, "warning", "#funds"))
    for e in mine.filter(status__in=[EventStatus.SUBMITTED, EventStatus.APPROVED], date__gte=today,
                         flyer_plan=FlyerPlan.OWN, flyer_status=FlyerStatus.NONE):
        # Nobody needs to see a flyer reminder months early: it shows up a month before it's due.
        if e.flyer_due_date - datetime.timedelta(days=30) <= today:
            tasks.append(_task("image", _("Upload the flyer"), e, "danger" if e.flyer_alert == "overdue" else "warning",
                               "#flyer", e.flyer_due_date))
    for e in mine.filter(status=EventStatus.APPROVED, date__lt=today).exclude(
            report__status=EventReport.Status.SUBMITTED):
        tasks.append(_task("file", _("Tell us how it went (results)"), e, "warning", urlname="events:report_edit"))
    for e in mine.filter(status=EventStatus.DRAFT, date__gte=today):
        tasks.append(_task("send", _("Not sent yet: review it and send it"), e, "warning"))
    return tasks


def to_approve(user):
    """Events this person can approve: the ones only the Overseer can approve aren't listed for the others."""
    waiting = Event.objects.filter(status=EventStatus.SUBMITTED)
    if user.role != Role.OVERSEER and services.overseers().exists():
        waiting = waiting.exclude(needs_funds=True).exclude(event_type__needs_overseer=True)
    return waiting


def _reviewer(user):
    live = Event.objects.select_related("church", "event_type")
    tasks = []
    for e in to_approve(user).select_related("church", "event_type"):
        text = _("Approve this event (it asks for an exception)") if e.exception_requested else _("Approve this event")
        tasks.append(_task("check-circle", text, e, "warning"))
    for c in ChangeRequest.objects.filter(status=ChangeRequest.Status.PENDING,
                                          event__status=EventStatus.APPROVED).select_related(
            "event__church", "event__event_type"):
        text = _("The church asks to cancel it") if c.cancel else _("The church asks to change it")
        tasks.append(_task("edit", text, c.event, "warning", "#change"))
    # A new event's flyer is approved together with the event, so it isn't listed twice.
    for e in live.filter(flyer_status=FlyerStatus.PENDING, status=EventStatus.APPROVED,
                         date__gte=timezone.localdate()):
        tasks.append(_task("image", _("Review the flyer"), e, "warning", "#flyer", e.flyer_due_date))
    if services.can_assign_baptizer(user):
        # Approved by somebody else. Routine events approved automatically aren't listed.
        for e in live.filter(status=EventStatus.APPROVED, reviewed_by__isnull=False, date__gte=timezone.localdate(),
                             baptizer=None, baptizer_name="", no_baptizer=False):
            tasks.append(_task("drop", _("Choose who baptizes"), e, "info", "#baptizer"))
    for e in live.filter(status=EventStatus.DRAFT, created_by=user):
        tasks.append(_task("send", _("Not sent yet: review it and send it"), e, "info"))
    return tasks


def _designer(today):
    return [_task("brush", _("Fix the flyer") if e.latest_flyer else _("Make the flyer"), e, "warning", "#flyer",
                  e.flyer_due_date)
            for e in Event.objects.filter(flyer_status=FlyerStatus.DESIGNER, date__gte=today).exclude(
                status__in=[EventStatus.CANCELLED, EventStatus.DECLINED]).select_related("church", "event_type")]


def _requests(kind, today):
    return TeamRequest.objects.filter(kind=kind, event__status=EventStatus.APPROVED, event__date__gte=today
                                      ).select_related("event__church", "event__event_type").prefetch_related(
        "replies").order_by("event__date")


def _media(user, today, fallback):
    tasks = []
    for req in _requests(TeamRequest.Kind.MEDIA, today).filter(status=TeamRequest.Status.WAITING):
        replies = {r.user_id: r for r in req.replies.all()}
        mine = replies.get(user.pk)
        if user.is_media and (mine is None or mine.available is None):
            tasks.append(_task("camera", _("Can you go with the media team?"), req.event, "warning", "#media"))
        elif any(r.available for r in replies.values()) or fallback:
            tasks.append(_task("camera", _("Pick who goes from the media team"), req.event, "info", "#media"))
    return tasks


def _funds(today):
    tasks = []
    for req in _requests(TeamRequest.Kind.FUNDS, today):
        if req.status == TeamRequest.Status.WAITING:
            tasks.append(_task("money", _("Asks for funds: send the form or answer"), req.event, "warning", "#funds"))
        elif req.status == TeamRequest.Status.FORM_BACK:
            tasks.append(_task("money", _("The form is back: approve the funds?"), req.event, "warning", "#funds"))
    return tasks


def groups_for(user):
    """Tasks by job, so somebody with two jobs sees which hat they're wearing."""
    today = timezone.localdate()
    groups = []

    def add(title, tasks):
        if tasks:
            order = {"danger": 0, "warning": 1, "info": 2}
            tasks.sort(key=lambda t: (order[t.tone], t.due or t.event.date))
            groups.append(Group(title, tasks))

    add(_("You're the baptizer"), [
        _task("drop", _("Be there to baptize"), e) for e in Event.objects.filter(
            baptizer=user, status=EventStatus.APPROVED, date__gte=today).select_related("church", "event_type")])
    if user.is_reviewer:
        add(_("Waiting for your approval"), _reviewer(user))
    if user.is_church_user and user.church_id:
        add(_("Your church's events"), _church(user, today))
    # If nobody has a job yet, its tasks go to the reviewers instead of getting lost.
    no_designer = user.is_reviewer and not services.designers().exists()
    no_media = user.is_reviewer and not services.media_team().exists()
    no_funds = user.is_reviewer and not services.funds_team().exists()
    if user.is_designer or no_designer:
        add(_("Flyers and invitations"), _designer(today))
    if user.is_media or no_media:
        add(_("Media team"), _media(user, today, no_media))
    if user.is_funds or no_funds:
        add(_("Funds (patrocinio)"), _funds(today))
    return groups


def helping_out(user):
    """Other churches' coming events that asked for a hand."""
    if not (user.is_church_user and user.church_id):
        return []
    return Event.objects.filter(status=EventStatus.APPROVED, needs_support=True, date__gte=timezone.localdate()).exclude(
        church=user.church).select_related("church")[:5]


def next_period_card(user):
    """How far this church is with the next period's plan."""
    period = submission_period(timezone.localdate()).next()
    events = Event.objects.filter(date__gte=period.start, date__lte=period.end).exclude(
        status__in=[EventStatus.CANCELLED, EventStatus.DECLINED])
    if user.is_church_user and user.church_id:
        events = events.filter(church=user.church)
    else:
        events = events.exclude(~Q(created_by=user), status=EventStatus.DRAFT)  # other churches' drafts are private
    sent = events.exclude(status=EventStatus.DRAFT).count()
    return {"period": period, "sent": sent, "drafts": events.filter(status=EventStatus.DRAFT).count(),
            "days_left": (period.deadline - timezone.localdate()).days}


def coming_up(user, limit=5):
    qs = Event.objects.filter(date__gte=timezone.localdate()).select_related("church", "event_type").prefetch_related(
        "team_requests")
    if user.is_church_user and user.church_id:
        return qs.filter(church=user.church).exclude(
            status__in=[EventStatus.CANCELLED, EventStatus.DECLINED])[:limit]
    if user.sees_all_churches:
        return qs.filter(status=EventStatus.APPROVED)[:limit]
    return qs.none()
