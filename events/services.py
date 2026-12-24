"""Business rules for events and flyers. Views call these; they handle permissions first."""

from django.core.files.base import ContentFile
from django.db import transaction
from django.db.models import Q
from django.utils import timezone, translation
from django.utils.translation import gettext_lazy as _

from accounts.models import Role, User

from . import emailing, images, push
from .models import (
    SLOT_STATUSES,
    Activity,
    BlockedDate,
    ChangeRequest,
    Event,
    EventReport,
    EventStatus,
    EventTemplate,
    Flyer,
    FlyerPlan,
    FlyerStatus,
    MediaReply,
    Notification,
    Question,
    ReportPhoto,
    SiteSettings,
    TeamRequest,
)
from .periods import submission_period


class DayFull(Exception):
    """The day has no room: it already has the most events allowed, or an admin blocked it."""

    def __init__(self, date, events, blocked=None):
        self.date = date
        self.events = events
        self.blocked = blocked
        super().__init__(f"{date} is full")


class NotAllowed(Exception):
    pass


class OverseerOnly(NotAllowed):
    """Big events, and events that ask for funds, are approved by the Overseer."""


# --- messages ---------------------------------------------------------------

def both_languages(text, **params):
    out = {}
    for lang in ("es", "en"):
        with translation.override(lang):
            values = {k: (str(v) if not callable(v) else v()) for k, v in params.items()}
            out[lang] = str(text) % values if values else str(text)
    return out["es"], out["en"]


def fmt_date(date):
    return date.strftime("%d/%m/%Y")


def fmt_time(time):
    return f"{time:%I:%M %p}".lstrip("0")


def log(event, actor, text, /, **params):
    es, en = both_languages(text, **params)
    Activity.objects.create(event=event, user=actor, text_es=es, text_en=en)


def notify(users, event, text, /, exclude=None, **params):
    es, en = both_languages(text, **params)
    seen = set()
    recipients = []
    for user in users:
        if user.pk in seen or (exclude is not None and user.pk == exclude.pk) or not user.is_active:
            continue
        seen.add(user.pk)
        recipients.append(user)
        Notification.objects.create(user=user, event=event, text_es=es, text_en=en)
    site = SiteSettings.load()
    if recipients:
        transaction.on_commit(lambda: push.send(recipients, es, en, event))
    if recipients and site.email_ready and site.email_notifications:
        # Send after the database change is saved, so a slow or failing email never breaks the action.
        transaction.on_commit(lambda: emailing.send_in_background(
            recipients, ("Eventos: aviso", "Church Events: update"), es, en, event=event, site=site))


def reviewers():
    return User.objects.filter(is_active=True, role__in=[Role.REGIONAL_REP, Role.OVERSEER])


def can_approve(user, event):
    """Any reviewer, except that big events and events asking for funds need the Overseer (if there is one)."""
    if not user.is_reviewer:
        return False
    return user.role == Role.OVERSEER or not event.needs_overseer or not overseers().exists()


def overseers():
    return User.objects.filter(is_active=True, role=Role.OVERSEER)


def approvers(event):
    return overseers() if event.needs_overseer and overseers().exists() else reviewers()


def designers():
    return User.objects.filter(is_active=True).filter(Q(role=Role.DESIGNER) | Q(also_designer=True))


def media_team():
    return User.objects.filter(is_active=True).filter(Q(role=Role.MEDIA) | Q(also_media=True))


def funds_team():
    return User.objects.filter(is_active=True).filter(Q(role=Role.FUNDS) | Q(also_funds=True))


def baptizers():
    return User.objects.filter(is_active=True).filter(Q(role=Role.BAPTIZER) | Q(also_baptizer=True))


def baptizer_assigners():
    """The Overseer picks who baptizes. Without an Overseer, the Regional Events Rep does."""
    return overseers() if overseers().exists() else reviewers()


def can_assign_baptizer(user):
    return user.is_reviewer and (user.role == Role.OVERSEER or not overseers().exists())


def or_reviewers(team):
    """If nobody has this job yet, the Regional Events Rep and the Overseer get its messages and tasks."""
    return team if team.exists() else reviewers()


def church_users(church):
    return User.objects.filter(is_active=True, church=church, role__in=[Role.CHURCH_LEADER, Role.CHURCH_REP])


# --- the daily limit --------------------------------------------------------

def events_on_day(date, exclude=None):
    qs = Event.objects.filter(date=date, status__in=SLOT_STATUSES).select_related("church", "event_type")
    if exclude is not None and exclude.pk:
        qs = qs.exclude(pk=exclude.pk)
    return list(qs)


def blocked_on(date):
    return BlockedDate.objects.filter(first__lte=date, last__gte=date).first()


def day_is_full(date, exclude=None):
    return (len(events_on_day(date, exclude)) >= SiteSettings.load().max_events_per_day
            or blocked_on(date) is not None)


def day_full(date, exclude=None):
    """The error to raise for a day with no room."""
    return DayFull(date, events_on_day(date, exclude), blocked_on(date))


def clear_day_exception(event):
    """An exception to the daily limit is for one specific day; it doesn't follow the event to a new date."""
    event.limit_override = False
    event.override_by = None
    event.exception_requested = False
    event.exception_reason = ""


# --- permissions ------------------------------------------------------------

def can_view(user, event):
    if user.sees_all_churches or is_own_church(user, event) or event.baptizer_id == user.pk:
        return True
    # Someone from a church who also designs, does media or handles funds can open the events that need them.
    return event.status == EventStatus.APPROVED and (user.is_designer or user.is_media or user.is_funds)


def is_own_church(user, event):
    return user.is_church_user and user.church_id == event.church_id


def can_edit(user, event):
    if user.is_reviewer:
        return event.status not in (EventStatus.CANCELLED,)
    return is_own_church(user, event) and event.status in (EventStatus.DRAFT, EventStatus.CHANGES)


def can_submit(user, event):
    """The church sends its own events; the Regional Rep or Overseer sends the ones they created."""
    mine = is_own_church(user, event) or (user.is_reviewer and event.created_by_id == user.pk)
    return mine and event.status in (EventStatus.DRAFT, EventStatus.CHANGES)


def can_design(user, event):
    return event.flyer_status == FlyerStatus.DESIGNER and (user.is_designer or user.is_reviewer)


def can_upload_flyer(user, event):
    if event.status in (EventStatus.CANCELLED, EventStatus.DECLINED):
        return False
    return is_own_church(user, event) or user.is_reviewer


# --- event workflow ---------------------------------------------------------

@transaction.atomic
def submit_event(event, user, exception_reason=""):
    if not can_submit(user, event):
        raise NotAllowed
    if day_is_full(event.date, exclude=event):
        if not exception_reason.strip():
            raise day_full(event.date, event)
        event.exception_requested = True
        event.exception_reason = exception_reason.strip()
    first_time = event.submitted_at is None
    event.status = EventStatus.SUBMITTED
    event.submitted_at = timezone.now()
    if timezone.localdate() > submission_period(event.date).deadline:
        event.is_late = True
    event.save()
    if can_approve(user, event):
        # They are the ones who approve, so their own events don't wait for anybody.
        review_event(event, user, "approve", override=event.exception_requested)
        return
    if (event.event_type.auto_approve and not event.needs_overseer and not event.exception_requested
            and event.reviewed_at is None):  # once somebody sent it back, a person looks at it again
        _approve_automatically(event, user)
        return
    if event.exception_requested:
        log(event, user, _("Sent for approval, asking for an exception because the day is full: %(reason)s"),
            reason=event.exception_reason)
    else:
        log(event, user, _("Sent for approval."))
    msg = (_("%(church)s sent “%(title)s” (%(date)s) for approval.") if first_time
           else _("%(church)s sent “%(title)s” (%(date)s) again after making changes."))
    notify(approvers(event), event, msg, exclude=user, church=event.church, title=event.title,
           date=fmt_date(event.date))


def _approve_automatically(event, user):
    """A routine kind of event on a free day: nobody has to press anything, but everybody is told."""
    event.status, event.reviewed_by, event.reviewed_at = EventStatus.APPROVED, None, timezone.now()
    event.review_comment = ""
    event.save()
    log(event, user, _("Sent and approved automatically (%(type)s)."), type=lambda: str(event.event_type))
    _after_approval(event, user)
    notify(reviewers(), event, _("“%(title)s” (%(church)s, %(date)s) was approved automatically."), exclude=user,
           **_about(event))
    if event.flyer_status == FlyerStatus.PENDING:
        notify(reviewers(), event, _("New flyer from %(church)s for “%(title)s” (%(date)s) to review."), exclude=user,
               **_about(event))


def _after_approval(event, user):
    start_team_requests(event, user)
    if event.needs_support:
        others = User.objects.filter(is_active=True, role__in=[Role.CHURCH_LEADER, Role.CHURCH_REP]).exclude(
            church=event.church)
        notify(others, event, _("%(church)s needs help with “%(title)s” (%(date)s): %(notes)s"), exclude=user,
               notes=event.support_notes, **_about(event))


@transaction.atomic
def withdraw_event(event, user):
    if not is_own_church(user, event) or event.status != EventStatus.SUBMITTED:
        raise NotAllowed
    event.status = EventStatus.DRAFT
    event.exception_requested = False
    event.save()
    log(event, user, _("Taken back to draft to make changes."))


@transaction.atomic
def review_event(event, user, decision, comment="", override=False, baptizer=None):
    """decision: approve | changes | decline | cancel. baptizer: what baptizer_choice() returned."""
    if not user.is_reviewer:
        raise NotAllowed
    if decision == "approve":
        if not can_approve(user, event):
            raise OverseerOnly
        if event.status not in (EventStatus.SUBMITTED, EventStatus.CHANGES):
            raise NotAllowed
        if day_is_full(event.date, exclude=event) and not (override or event.limit_override):
            raise day_full(event.date, event)
        if override and day_is_full(event.date, exclude=event):
            event.limit_override = True
            event.override_by = user
        event.status = EventStatus.APPROVED
        text = _("Approved.")
        church_msg = _("“%(title)s” (%(date)s) was approved by %(user)s.")
    elif decision == "changes":
        if event.status not in (EventStatus.SUBMITTED, EventStatus.APPROVED):
            raise NotAllowed
        event.status = EventStatus.CHANGES
        text = _("Changes requested.")
        church_msg = _("%(user)s asked for changes to “%(title)s” (%(date)s). Open it to see what to fix.")
    elif decision == "decline":
        if event.status not in (EventStatus.SUBMITTED, EventStatus.CHANGES):
            raise NotAllowed
        event.status = EventStatus.DECLINED
        text = _("Declined.")
        church_msg = _("“%(title)s” (%(date)s) was declined by %(user)s.")
    elif decision == "cancel":
        if event.status in (EventStatus.CANCELLED, EventStatus.DRAFT):
            raise NotAllowed
        event.status = EventStatus.CANCELLED
        text = _("Cancelled.")
        church_msg = _("“%(title)s” (%(date)s) was cancelled by %(user)s.")
    else:
        raise NotAllowed
    event.review_comment = comment.strip()
    event.reviewed_by = user
    event.reviewed_at = timezone.now()
    event.save()
    if decision == "approve":
        _after_approval(event, user)
    elif decision == "cancel":
        tell_teams(event, user, _("“%(title)s” (%(date)s, %(church)s) was CANCELLED. You don't need to do anything more."))
    if comment.strip():
        log(event, user, _("%(action)s Comment: %(comment)s"), action=text, comment=comment.strip())
    else:
        log(event, user, text)
    notify(church_users(event.church), event, church_msg, exclude=user,
           title=event.title, date=fmt_date(event.date), user=user)
    if decision == "approve":
        if baptizer:
            set_baptizer(event, user, baptizer, just_approved=True)
        elif event.baptizer_id:
            _tell_baptizer(event, user)  # approved again after changes: the date may be another one
        elif not event.baptizer_decided and not can_assign_baptizer(user):
            notify(baptizer_assigners(), event,
                   _("“%(title)s” (%(church)s, %(date)s) was approved. Please choose who baptizes."), exclude=user,
                   **_about(event))
    if event.limit_override and decision == "approve":
        log(event, user, _("Approved as an exception to the daily limit."))


@transaction.atomic
def reviewer_update(event, user, old_values, override=False):
    """A reviewer changed the event directly: applies right away, no re-approval; the church is told."""
    if not user.is_reviewer:
        raise NotAllowed
    if old_values.get("date") != event.date:
        clear_day_exception(event)
    if old_values.get("date") != event.date and event.status in SLOT_STATUSES:
        if day_is_full(event.date, exclude=event):
            if not override:
                raise day_full(event.date, event)
            event.limit_override = True
            event.override_by = user
    if event.status == EventStatus.APPROVED and not old_values.get("needs_overseer", True) and not can_approve(user, event):
        # Turning an approved event into one that needs the Overseer sends it to the Overseer.
        event.status = EventStatus.SUBMITTED
        notify(overseers(), event, _("“%(title)s” (%(church)s, %(date)s) changed and now needs your approval."),
               exclude=user, **_about(event))
    event.save()
    changes = []
    if old_values.get("date") != event.date:
        changes.append(f"{fmt_date(old_values['date'])} → {fmt_date(event.date)}")
    if old_values.get("start_time") != event.start_time:
        changes.append(f"{old_values['start_time']:%H:%M} → {event.start_time:%H:%M}")
    if old_values.get("location") != event.location:
        changes.append(f"{old_values['location']} → {event.location}")
    if event.status == EventStatus.APPROVED:
        start_team_requests(event, user)
        if changes:
            tell_teams(event, user, _("“%(title)s” (%(church)s) changed: %(changes)s"), changes="; ".join(changes))
    summary = "; ".join(changes) or "—"
    log(event, user, _("Updated by %(user)s: %(changes)s"), user=user, changes=summary)
    if event.status != EventStatus.DRAFT:
        notify(church_users(event.church), event,
               _("%(user)s updated “%(title)s”: %(changes)s"), exclude=user,
               user=user, title=event.title, changes=summary)


@transaction.atomic
def church_update(event, user, old_values):
    """The church edited its own draft (or an event sent back for changes)."""
    if not can_edit(user, event) or user.is_reviewer:
        raise NotAllowed
    if old_values.get("date") != event.date:
        clear_day_exception(event)
    event.save()
    log(event, user, _("Event details edited."))


@transaction.atomic
def request_change(event, user, change):
    if not is_own_church(user, event) or event.status != EventStatus.APPROVED:
        raise NotAllowed
    if event.pending_change:
        raise NotAllowed
    change.event = event
    change.requested_by = user
    change.save()
    if change.cancel:
        text = _("%(church)s asks to CANCEL “%(title)s” (%(date)s).")
    else:
        text = _("%(church)s asks to change “%(title)s” (%(date)s).")
    log(event, user, _("Change requested: %(reason)s"), reason=change.reason)
    notify(reviewers(), event, text, exclude=user, church=event.church, title=event.title, date=fmt_date(event.date))


@transaction.atomic
def decide_change(change, user, approve, comment="", override=False):
    if not user.is_reviewer or change.status != ChangeRequest.Status.PENDING:
        raise NotAllowed
    event = change.event
    if approve:
        if change.cancel:
            event.status = EventStatus.CANCELLED
        else:
            new_date = change.new_date or event.date
            if new_date != event.date:
                clear_day_exception(event)
            if new_date != event.date and day_is_full(new_date, exclude=event):
                if not override:
                    raise day_full(new_date, event)
                event.limit_override = True
                event.override_by = user
            event.date = new_date
            event.start_time = change.new_start_time or event.start_time
            event.end_time = change.new_end_time or event.end_time
            event.location = change.new_location or event.location
        event.save()
        if change.cancel:
            tell_teams(event, user, _("“%(title)s” (%(date)s, %(church)s) was CANCELLED. You don't need to do anything more."))
        else:
            tell_teams(event, user, _("“%(title)s” (%(church)s) changed. It is now on %(date)s. Please check that you can still help."))
        change.status = ChangeRequest.Status.APPROVED
        church_text = _("Your change to “%(title)s” was approved by %(user)s.")
        log(event, user, _("Change approved."))
    else:
        change.status = ChangeRequest.Status.DECLINED
        church_text = _("Your change to “%(title)s” was not approved by %(user)s. The event stays as it was.")
        log(event, user, _("Change not approved. %(comment)s"), comment=comment)
    change.decided_by = user
    change.decided_at = timezone.now()
    change.decision_comment = comment.strip()
    change.save()
    notify(church_users(event.church), event, church_text, exclude=user, title=event.title, user=user)


# --- flyers -----------------------------------------------------------------

@transaction.atomic
def upload_flyer(event, user, uploaded_file):
    # A church uploading its own flyer, or a reviewer uploading one, isn't "the designer's version".
    designer_fix = can_design(user, event) and not is_own_church(user, event) and not user.is_reviewer
    if not designer_fix and not can_upload_flyer(user, event):
        raise NotAllowed
    last = event.latest_flyer
    flyer = Flyer.objects.create(
        event=event, file=uploaded_file, original_name=uploaded_file.name[:255],
        version=(last.version + 1) if last else 1,
        source=Flyer.Source.DESIGNER if designer_fix else Flyer.Source.CHURCH,
        uploaded_by=user,
    )
    images.attach_preview(flyer)
    settings = SiteSettings.load()
    params = dict(title=event.title, date=fmt_date(event.date), church=event.church, version=flyer.version)
    if designer_fix and settings.auto_approve_designer_flyers:
        event.flyer_status = FlyerStatus.APPROVED
        log(event, user, _("Designer uploaded the flyer (version %(version)s). Approved automatically."), **params)
        notify(list(church_users(event.church)) + list(reviewers()), event,
               _("The designer's flyer for “%(title)s” is ready and approved."), exclude=user, **params)
    elif designer_fix:
        event.flyer_status = FlyerStatus.PENDING
        log(event, user, _("Designer uploaded the flyer (version %(version)s)."), **params)
        notify(reviewers(), event, _("The designer uploaded the flyer for “%(title)s” (%(church)s). It needs your final OK."),
               exclude=user, **params)
    elif user.can_review_flyers:
        event.flyer_status = FlyerStatus.APPROVED
        event.flyer_plan = FlyerPlan.OWN if event.flyer_plan == FlyerPlan.NONE else event.flyer_plan
        log(event, user, _("Flyer uploaded and approved by %(user)s (version %(version)s)."), user=user, **params)
    else:
        event.flyer_status = FlyerStatus.PENDING
        event.flyer_plan = FlyerPlan.OWN if event.flyer_plan == FlyerPlan.NONE else event.flyer_plan
        log(event, user, _("Flyer uploaded (version %(version)s)."), **params)
        if event.status != EventStatus.DRAFT:  # a draft's flyer is reviewed together with the event, once sent
            notify(reviewers(), event, _("New flyer from %(church)s for “%(title)s” (%(date)s) to review."),
                   exclude=user, **params)
    event.save()
    return flyer


@transaction.atomic
def copy_flyer(source_flyer, event, user):
    """Reuse a flyer from an earlier event. It goes to review again, since the date on it usually changes."""
    with source_flyer.file.open("rb") as fh:
        content = ContentFile(fh.read(), name=source_flyer.original_name)
    return upload_flyer(event, user, content)


@transaction.atomic
def review_flyer(event, user, approve, notes=""):
    if not user.can_review_flyers or event.flyer_status != FlyerStatus.PENDING:
        raise NotAllowed
    flyer = event.latest_flyer
    params = dict(title=event.title, date=fmt_date(event.date), church=event.church, notes=notes.strip())
    if approve:
        event.flyer_status = FlyerStatus.APPROVED
        log(event, user, _("Flyer approved."))
        notify(church_users(event.church), event, _("The flyer for “%(title)s” was approved."), exclude=user, **params)
    else:
        if not notes.strip():
            raise NotAllowed
        event.flyer_status = FlyerStatus.DESIGNER
        flyer.review_notes = notes.strip()
        flyer.save()
        log(event, user, _("Flyer sent to the designer: %(notes)s"), **params)
        notify(or_reviewers(designers()), event, _("Flyer for “%(title)s” (%(church)s) needs adjustments: %(notes)s"),
               exclude=user, **params)
        notify(church_users(event.church), event,
               _("The flyer for “%(title)s” was sent to the graphic designer for adjustments."), exclude=user, **params)
    event.save()


# --- post-event reports -----------------------------------------------------

def can_write_report(user, event):
    return ((is_own_church(user, event) or user.is_reviewer) and event.status == EventStatus.APPROVED
            and event.date <= timezone.localdate())


@transaction.atomic
def save_report(event, user, form, submit=False):
    if not can_write_report(user, event):
        raise NotAllowed
    report = form.save(commit=False)
    if report.status == EventReport.Status.SUBMITTED:
        raise NotAllowed
    report.event = event
    report.save()
    form.save_m2m()
    for f in form.cleaned_data.get("photos") or []:
        images.attach_preview(ReportPhoto.objects.create(report=report, file=f, uploaded_by=user))
    if submit:
        report.status = EventReport.Status.SUBMITTED
        report.submitted_by = user
        report.submitted_at = timezone.now()
        report.save()
        log(event, user, _("Post-event report sent."))
        notify(reviewers(), event, _("%(church)s sent the report for “%(title)s” (%(date)s): %(n)s attended."),
               exclude=user, church=event.church, title=event.title, date=fmt_date(event.date),
               n=report.total_attendance)
    return report


@transaction.atomic
def return_report(report, user, comment):
    if not user.is_reviewer or report.status != EventReport.Status.SUBMITTED or not comment.strip():
        raise NotAllowed
    event = report.event
    report.status = EventReport.Status.DRAFT
    report.review_comment = comment.strip()
    report.save()
    log(event, user, _("Report sent back for corrections: %(comment)s"), comment=comment.strip())
    notify(church_users(event.church), event,
           _("%(user)s asked for corrections to the report for “%(title)s”: %(comment)s"),
           exclude=user, user=user, title=event.title, comment=comment.strip())


# --- teams: designer, media, funds ------------------------------------------

def _about(event):
    return dict(title=event.title, date=fmt_date(event.date), church=event.church)


def start_team_requests(event, user):
    """Once an event is approved, tell each team it asked for. Safe to call again after an edit."""
    if (event.flyer_plan == FlyerPlan.DESIGN and event.flyer_status == FlyerStatus.NONE):
        event.flyer_status = FlyerStatus.DESIGNER
        event.save(update_fields=["flyer_status"])
        notify(or_reviewers(designers()), event,
               _("Please make the flyer for “%(title)s” (%(church)s, %(date)s)."), exclude=user, **_about(event))
    wanted = {TeamRequest.Kind.MEDIA: event.needs_media, TeamRequest.Kind.FUNDS: event.needs_funds}
    for kind, needed in wanted.items():
        req = event.team_requests.filter(kind=kind).first()
        if not needed:
            if req and req.is_open:
                req.delete()
            continue
        if req:
            continue
        req = TeamRequest.objects.create(event=event, kind=kind)
        if kind == TeamRequest.Kind.MEDIA:
            notify(or_reviewers(media_team()), event,
                   _("“%(title)s” (%(church)s, %(date)s) needs the media team. Can you go?"), exclude=user, **_about(event))
            continue
        form = SiteSettings.load().funds_form
        if form:
            # The usual form goes out by itself, so the person in charge only has to answer.
            req.status = TeamRequest.Status.FORM_SENT
            req.save()
            notify(church_users(event.church), event,
                   _("Fill in the sponsorship form for “%(title)s” and send it back in the app."), **_about(event))
        notify(or_reviewers(funds_team()), event,
               _("“%(title)s” (%(church)s, %(date)s) asks for funds (patrocinio)."), exclude=user, **_about(event))


def tell_teams(event, user, text, **params):
    """Tell everybody already helping with this event that something changed."""
    people = []
    for req in event.team_requests.prefetch_related("replies__user"):
        people += req.assigned if req.kind == TeamRequest.Kind.MEDIA else ([req.handled_by] if req.handled_by else [])
    if event.flyer_status == FlyerStatus.DESIGNER:
        people += list(designers())
    if event.baptizer:
        people.append(event.baptizer)
    notify(people, event, text, exclude=user, **{**_about(event), **params})


def baptizer_choice(data, suffix=""):
    """What the Overseer picked in the form: {person}, {name} or {nobody}. None if nothing (valid) was picked."""
    value = data.get(f"baptizer{suffix}", "")
    if value == "none":
        return {"nobody": True}
    if value == "other":
        name = data.get(f"baptizer_name{suffix}", "").strip()[:100]
        return {"name": name} if name else None
    person = baptizers().filter(pk=value).first() if value.isdigit() else None
    return {"person": person} if person else None


def _tell_baptizer(event, user):
    notify([event.baptizer], event,
           _("You're the baptizer at “%(title)s” (%(church)s) on %(date)s at %(time)s. Place: %(place)s"), exclude=user,
           time=fmt_time(event.start_time), place=event.location, **_about(event))


@transaction.atomic
def set_baptizer(event, user, choice, just_approved=False):
    """The Overseer says who baptizes at an approved event, or that nobody is available."""
    if not can_assign_baptizer(user) or event.status != EventStatus.APPROVED:
        raise NotAllowed
    before = (event.baptizer, event.baptizer_name, event.no_baptizer)
    event.baptizer = choice.get("person")
    event.baptizer_name = choice.get("name", "")
    event.no_baptizer = bool(choice.get("nobody"))
    changed = before != (event.baptizer, event.baptizer_name, event.no_baptizer)
    if event.baptizer and (changed or just_approved):
        _tell_baptizer(event, user)
    if not changed:
        return
    event.save()
    if before[0] and before[0] != event.baptizer:
        notify([before[0]], event,
               _("You don't need to baptize at “%(title)s” (%(church)s, %(date)s) any more."), exclude=user, **_about(event))
    if event.no_baptizer:
        log(event, user, _("No baptizer available."))
        text = _("No baptizer is available for “%(title)s” (%(date)s).")
    else:
        log(event, user, _("Baptizer: %(name)s"), name=event.baptizer_label)
        text = _("The baptizer for “%(title)s” (%(date)s) is %(name)s.")
    # The baptizer already got their own message, even when it's somebody from this church.
    church = church_users(event.church).exclude(pk=event.baptizer_id) if event.baptizer_id else church_users(event.church)
    notify(church, event, text, exclude=user, name=event.baptizer_label, **_about(event))


def handles(user, kind):
    if user.is_reviewer:
        return True
    return user.is_media if kind == TeamRequest.Kind.MEDIA else user.is_funds


def _live(req):
    if req.event.status != EventStatus.APPROVED:
        raise NotAllowed


@transaction.atomic
def media_reply(req, user, available):
    """A media team member says "I can go" or "I can't"."""
    _live(req)
    if req.kind != TeamRequest.Kind.MEDIA or not user.is_media:
        raise NotAllowed
    reply, _created = MediaReply.objects.get_or_create(request=req, user=user)
    was_assigned = reply.assigned
    reply.available = available
    reply.assigned = reply.assigned and available
    reply.save()
    if was_assigned and not available:
        # Somebody who had been picked can't go any more: the team has to look at it again.
        if not req.replies.filter(assigned=True).exists():
            req.status = TeamRequest.Status.WAITING
            req.save()
        notify(list(media_team()) + list(reviewers()), req.event,
               _("%(user)s can no longer go to “%(title)s” (%(date)s)."), exclude=user, user=user, **_about(req.event))


@transaction.atomic
def media_assign(req, user, member_ids, note=""):
    """Pick who goes. Picking nobody means the team can't make it."""
    _live(req)
    if req.kind != TeamRequest.Kind.MEDIA or not handles(user, req.kind):
        raise NotAllowed
    picked = list(media_team().filter(pk__in=member_ids))
    if not picked and not note.strip():
        raise NotAllowed
    before = {r.user_id for r in req.replies.filter(assigned=True)}
    req.replies.update(assigned=False)
    for member in picked:
        MediaReply.objects.update_or_create(request=req, user=member, defaults={"assigned": True, "available": True})
    req.status = TeamRequest.Status.CONFIRMED if picked else TeamRequest.Status.DECLINED
    req.note, req.handled_by = note.strip(), user
    req.save()
    event, about = req.event, _about(req.event)
    if picked:
        names = ", ".join(str(m) for m in picked)
        log(event, user, _("Media team confirmed: %(names)s"), names=names)
        notify([m for m in picked if m.pk not in before], event,
               _("You're going to “%(title)s” (%(church)s, %(date)s) with the media team."), exclude=user, **about)
        notify(church_users(event.church), event,
               _("The media team is confirmed for “%(title)s”: %(names)s"), exclude=user, names=names, **about)
    else:
        log(event, user, _("The media team can't go. %(note)s"), note=note.strip())
        notify(church_users(event.church), event,
               _("The media team can't go to “%(title)s”. %(note)s"), exclude=user, note=note.strip(), **about)


@transaction.atomic
def funds_send_form(req, user, form_file=None, form_link="", note=""):
    _live(req)
    if req.kind != TeamRequest.Kind.FUNDS or not handles(user, req.kind) or not req.is_open:
        raise NotAllowed
    if form_file:
        req.form_file = form_file
    req.form_link = form_link or ("" if form_file else req.form_link)
    req.note, req.handled_by, req.status = note.strip(), user, TeamRequest.Status.FORM_SENT
    req.save()
    log(req.event, user, _("Sponsorship form sent to the church."))
    notify(church_users(req.event.church), req.event,
           _("Fill in the sponsorship form for “%(title)s” and send it back in the app."), exclude=user, **_about(req.event))


@transaction.atomic
def funds_return_form(req, user, completed_file):
    _live(req)
    if (req.kind != TeamRequest.Kind.FUNDS or not (is_own_church(user, req.event) or user.is_reviewer)
            or req.status not in (TeamRequest.Status.FORM_SENT, TeamRequest.Status.FORM_BACK)):
        raise NotAllowed
    req.completed_file, req.status = completed_file, TeamRequest.Status.FORM_BACK
    req.save()
    log(req.event, user, _("Sponsorship form filled in and sent back."))
    notify(or_reviewers(funds_team()), req.event,
           _("%(church)s sent back the sponsorship form for “%(title)s”."), exclude=user, **_about(req.event))


@transaction.atomic
def funds_decide(req, user, approve, amount=None, note=""):
    _live(req)
    if req.kind != TeamRequest.Kind.FUNDS or not handles(user, req.kind):
        raise NotAllowed
    if not approve and not note.strip():
        raise NotAllowed
    req.status = TeamRequest.Status.CONFIRMED if approve else TeamRequest.Status.DECLINED
    req.amount_approved = amount if approve else None
    req.note, req.handled_by = note.strip(), user
    req.save()
    event, about = req.event, _about(req.event)
    money = f"RD${amount:,.2f}" if approve and amount is not None else ""
    if approve:
        log(event, user, _("Funds approved. %(money)s"), money=money)
        notify(church_users(event.church), event, _("The funds for “%(title)s” were approved. %(money)s"),
               exclude=user, money=money, **about)
    else:
        log(event, user, _("Funds not approved: %(note)s"), note=note.strip())
        notify(church_users(event.church), event, _("The funds for “%(title)s” were not approved: %(note)s"),
               exclude=user, note=note.strip(), **about)


# --- creating events: repeats and templates ---------------------------------

@transaction.atomic
def create_events(event, user, extra_dates=(), flyer=None):
    """Save a new event, plus a copy on each extra date. Returns all of them as drafts."""
    event.created_by = user
    created = []
    content = flyer.read() if flyer else None
    for date in [event.date, *sorted(set(extra_dates) - {event.date})]:
        event.pk, event.date, event._state.adding = None, date, True
        event.save()
        copy = Event.objects.get(pk=event.pk)
        log(copy, user, _("Event created as a draft."))
        if content:
            upload_flyer(copy, user, ContentFile(content, name=flyer.name))
        created.append(copy)
    return created


TEMPLATE_FIELDS = ["title", "location", "description", "contact_name", "contact_phone", "expected_attendance",
                   "needs_support", "support_notes", "flyer_plan", "flyer_request", "needs_funds", "funds_notes",
                   "needs_media", "media_services", "media_notes", "answers"]


def template_data(event):
    data = {f: getattr(event, f) for f in TEMPLATE_FIELDS}
    data.update(event_type=event.event_type_id, start_time=event.start_time.strftime("%H:%M"),
                end_time=event.end_time.strftime("%H:%M") if event.end_time else "",
                funds_amount=str(event.funds_amount) if event.funds_amount is not None else "")
    return data


def templates_for(user):
    qs = EventTemplate.objects.select_related("church", "source_event")
    if user.sees_all_churches:
        return qs
    return qs.filter(Q(church=None) | Q(church=user.church))


def can_change_template(user, template):
    return user.is_reviewer or user.can_manage or (
        user.is_church_user and template.church_id is not None and template.church_id == user.church_id)


def save_template(event, user, shared=False):
    """Save an event as a template: for its own church, or (reviewers only) for every church."""
    shared = shared or (user.is_reviewer and not user.is_church_user)
    return EventTemplate.objects.create(
        church=None if shared else event.church, name=event.title, data=template_data(event),
        source_event=event, created_by=user)


# --- what the event page shows ----------------------------------------------

def steps(event):
    """The progress line on an event: only the steps this event really has. State: done, now, stop or empty."""
    stopped = event.status in (EventStatus.DECLINED, EventStatus.CANCELLED)
    approved = event.status == EventStatus.APPROVED
    out = [(_("Sent"), "now" if event.status == EventStatus.DRAFT else "done")]
    out.append((_("Approved"), "done" if approved else "stop" if stopped or event.status == EventStatus.CHANGES
                else "now" if event.status == EventStatus.SUBMITTED else ""))
    if event.flyer_plan != FlyerPlan.NONE:
        out.append((_("Flyer"), "done" if event.flyer_status == FlyerStatus.APPROVED
                    else "now" if approved or event.flyer_status == FlyerStatus.PENDING else ""))
    requests = list(event.team_requests.all())
    if event.needs_media or event.needs_funds:
        finished = approved and bool(requests) and not any(r.is_open for r in requests)
        out.append((_("Teams"), "done" if finished else "now" if approved else ""))
    out.append((_("Ready"), "done" if event.is_ready else ""))
    report = EventReport.objects.filter(event=event, status=EventReport.Status.SUBMITTED).exists()
    if approved and event.date <= timezone.localdate():
        out.append((_("Results"), "done" if report else "now"))
    return out


def media_people(req):
    """Everybody in the media team with what they answered, the available ones first."""
    replies = {r.user_id: r for r in req.replies.all()}
    people = [(user, replies.get(user.pk)) for user in media_team()]
    return sorted(people, key=lambda p: 0 if p[1] and p[1].available else 1 if not p[1] or p[1].available is None else 2)


def answers_of(answers, event_type, moment):
    """[(question, answer in words)] for the questions of this kind of event that were answered."""
    out = []
    for q in event_type.questions.filter(moment=moment):
        value = answers.get(str(q.pk))
        if value in (None, ""):
            continue
        out.append((q, (_("Yes") if value else _("No")) if q.kind == Question.Kind.YESNO else value))
    return out
