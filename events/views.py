import calendar
import datetime
from collections import Counter
from urllib.parse import quote

from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.core.exceptions import PermissionDenied
from django.db.models import Q
from django.http import FileResponse, Http404, JsonResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.utils import timezone
from django.utils.formats import date_format
from django.utils.translation import gettext as _
from django.views.decorators.http import require_POST

from . import emailing, extcal, ical, periods, push, services, tasks
from .forms import (
    ChangeRequestForm,
    ChurchForm,
    EmailSettingsForm,
    EventReportForm,
    EventForm,
    FlyerUploadForm,
    LookForm,
)
from .models import (
    SLOT_STATUSES,
    BlockedDate,
    ChangeRequest,
    Church,
    Cycle,
    Event,
    EventReport,
    EventStatus,
    EventType,
    Flyer,
    FlyerPlan,
    FlyerStatus,
    Notification,
    Quarter,
    ReportPhoto,
    SiteSettings,
    TeamRequest,
)


def reviewer_required(view):
    def wrapper(request, *args, **kwargs):
        if not request.user.is_reviewer:
            raise PermissionDenied
        return view(request, *args, **kwargs)

    return login_required(wrapper)


def manager_required(view):
    def wrapper(request, *args, **kwargs):
        if not request.user.can_manage:
            raise PermissionDenied
        return view(request, *args, **kwargs)

    return login_required(wrapper)


def get_event_for(user, pk):
    event = get_object_or_404(Event.objects.select_related("church", "event_type", "quarter"), pk=pk)
    if not services.can_view(user, event):
        raise PermissionDenied
    return event


def show_day_full(request, err):
    if err.blocked:
        messages.error(request, _("%(date)s is blocked: %(reason)s.") % {
            "date": services.fmt_date(err.date), "reason": err.blocked.reason})
        return
    names = ", ".join(f"{e.title} ({e.church})" for e in err.events)
    messages.error(
        request,
        _("%(date)s already has %(count)s events in the region: %(names)s.")
        % {"date": services.fmt_date(err.date), "count": len(err.events), "names": names},
    )


# --- home -------------------------------------------------------------------

@login_required
def home(request):
    user = request.user
    ctx = {"groups": tasks.groups_for(user), "to_approve": tasks.to_approve(user).count() if user.is_reviewer else 0,
           "phone_off": not (user.ntfy_topic or user.push_devices.exists()),
           "next_events": tasks.coming_up(user), "helping": tasks.helping_out(user)}
    if user.can_create_events:
        ctx["plan"] = tasks.next_period_card(user)
    return render(request, "events/home.html", ctx)


# --- events -----------------------------------------------------------------

@login_required
def event_list(request):
    """The Events tab: what each church has planned for a month, quarter or year."""
    user = request.user
    today = timezone.localdate()
    period = periods.from_request(request, today)
    events = Event.objects.filter(date__gte=period.start, date__lte=period.end).select_related(
        "church", "event_type").prefetch_related("team_requests")
    region = user.sees_all_churches
    if not region:
        # Somebody without a church (a baptizer) sees the events they were assigned to.
        events = events.filter(church=user.church) if user.church_id else events.filter(
            baptizer=user, status=EventStatus.APPROVED)
    else:
        # Churches' drafts are theirs until they send them; people only see the drafts they made themselves.
        events = events.exclude(~Q(created_by=user), status=EventStatus.DRAFT)
    events = list(events)

    churches = []
    if region:
        for church in Church.objects.filter(is_active=True):
            own = [e for e in events if e.church_id == church.pk
                   and e.status not in (EventStatus.CANCELLED, EventStatus.DECLINED, EventStatus.DRAFT)]
            churches.append({
                "church": church, "total": len(own), "late": sum(e.is_late for e in own),
                "waiting": sum(e.status == EventStatus.SUBMITTED for e in own),
                "approved": sum(e.status == EventStatus.APPROVED for e in own),
            })
    church_id = request.GET.get("church", "")
    if region and church_id.isdigit():
        events = [e for e in events if e.church_id == int(church_id)]
    status = request.GET.get("status", "")
    counts = {value: sum(e.status == value for e in events) for value in EventStatus.values}
    chips = [(value, label, counts[value]) for value, label in EventStatus.choices if counts[value]]
    if status in EventStatus.values:
        events = [e for e in events if e.status == status]
    return render(request, "events/event_list.html", {
        "period": period, "spans": Cycle.choices, "events": events, "churches": churches, "chips": chips,
        "status": status, "church_id": church_id, "region": region,
        "drafts": [e for e in events if services.can_submit(user, e) and e.status == EventStatus.DRAFT],
        "deadline": period.deadline if period.span == SiteSettings.load().submission_cycle else None,
        "today": today,
    })


COPY_FIELDS = services.TEMPLATE_FIELDS + ["event_type", "start_time", "end_time", "funds_amount"]


@login_required
def event_create(request):
    user = request.user
    if not user.can_create_events:
        raise PermissionDenied
    initial = {"contact_name": user.get_full_name(), "contact_phone": user.phone, "church": user.church_id,
               "date": request.GET.get("date", "")}
    # Start from a template, or from an earlier event. The date is always left empty.
    source = template = None
    copy_id = request.POST.get("copy") or request.GET.get("copy") or ""
    template_id = request.POST.get("template") or request.GET.get("template") or ""
    if template_id.isdigit():
        template = services.templates_for(user).filter(pk=template_id).first()
        if template:
            initial.update({k: v for k, v in template.data.items() if v not in ("", None)})
            source = template.source_event
    elif copy_id.isdigit():
        source = Event.objects.filter(pk=copy_id).first()
        if source and not (user.is_reviewer or services.is_own_church(user, source)):
            source = None
        if source:
            initial.update({f: getattr(source, f) for f in COPY_FIELDS}, church=source.church_id)
    source_flyer = source.latest_flyer if source else None
    form = EventForm(request.POST or None, request.FILES or None, user=user, initial=initial)
    if request.method == "POST" and form.is_valid():
        event = form.save(commit=False)
        if not user.is_reviewer:
            event.church = user.church
        flyer = form.cleaned_data.get("flyer_file") if event.flyer_plan == FlyerPlan.OWN else None
        created = services.create_events(event, user, form.cleaned_data["extra_dates"], flyer)
        if source_flyer and not flyer and request.POST.get("reuse_flyer") and event.flyer_plan == FlyerPlan.OWN:
            for copy in created:
                services.copy_flyer(source_flyer, copy, user)
        if request.POST.get("save_template"):
            services.save_template(created[0], user)
            messages.success(request, _("Saved as a template too. You'll see it next time you add an event."))
        if "send" in request.POST:
            _send_many(request, created, form.cleaned_data["exception_reason"])
        else:
            messages.success(request, _("Saved as a draft. Remember to press “Send for approval”."))
        if len(created) == 1:
            return redirect("events:detail", pk=created[0].pk)
        return redirect(f"{reverse('events:list')}?{periods.submission_period(created[0].date).query}")
    return render(request, "events/event_form.html", {
        "form": form, "creating": True, "source": source, "template": template, "source_flyer": source_flyer,
        "templates": services.templates_for(user), "types": _sorted_types(form.fields["event_type"].queryset),
        "extra_dates": form.data.getlist("extra_dates") if form.is_bound else [],
        # Picking a type fills in what it usually needs, unless we started from a template.
        "recipes": {} if source or template else {
            str(t.pk): {"minutes": t.usual_minutes, "flyer": t.usual_flyer, "media": t.usual_media,
                        "funds": t.usually_funds, "flyerRequired": t.flyer_required}
            for t in form.fields["event_type"].queryset},
    })


def _sorted_types(types):
    """By name in the reader's language, with "Other" at the end."""
    return sorted(types, key=lambda t: (t.name_en.lower() == "other", str(t).lower()))


def _send_many(request, events, exception_reason=""):
    """Send several events for approval, and say clearly which ones could not be sent."""
    sent, approved, blocked = 0, 0, []
    with push.grouped():
        for event in events:
            try:
                services.submit_event(event, request.user, exception_reason)
                sent += 1
                approved += event.status == EventStatus.APPROVED
            except services.DayFull:
                blocked.append(event)
    if sent and approved == sent and not request.user.is_reviewer:
        messages.success(request, _("Done! It's approved already, because it's a routine event on a free day."))
    elif sent and approved == sent:
        messages.success(request, _("Added to the calendar. It's approved, because you're the one who approves."))
    elif sent == 1 and not blocked:
        messages.success(request, _("Sent! The Regional Events Rep and the Overseer have been notified."))
    elif sent:
        messages.success(request, _("%(n)s event(s) sent for approval.") % {"n": sent})
    for event in blocked:
        messages.error(request, _("“%(title)s” was NOT sent: %(date)s has no room. Open it to pick another "
                                  "date or ask for an exception.") % {"title": event.title,
                                                                     "date": services.fmt_date(event.date)})


@login_required
def event_edit(request, pk):
    user = request.user
    event = get_event_for(user, pk)
    if not services.can_edit(user, event):
        raise PermissionDenied
    old = {"date": event.date, "start_time": event.start_time, "location": event.location,
           "needs_overseer": event.needs_overseer}
    form = EventForm(request.POST or None, instance=event, user=user)
    ctx = {"form": form, "event": event, "types": _sorted_types(form.fields["event_type"].queryset)}
    if request.method == "POST" and form.is_valid():
        event = form.save(commit=False)
        if user.is_reviewer:
            try:
                services.reviewer_update(event, user, old, override=bool(request.POST.get("override")))
            except services.DayFull as err:
                show_day_full(request, err)
                return render(request, "events/event_form.html", {**ctx, "need_override": True})
        else:
            services.church_update(event, user, old)
        if "send" in request.POST and services.can_submit(user, event):
            _send_many(request, [event])
        else:
            messages.success(request, _("Changes saved."))
        return redirect("events:detail", pk=event.pk)
    return render(request, "events/event_form.html", ctx)


@login_required
def event_detail(request, pk):
    user = request.user
    event = get_event_for(user, pk)
    own = services.is_own_church(user, event)
    team = {req.kind: req for req in event.team_requests.prefetch_related("replies__user").select_related("handled_by")}
    media, funds = team.get(TeamRequest.Kind.MEDIA), team.get(TeamRequest.Kind.FUNDS)
    live = event.status == EventStatus.APPROVED
    ctx = {
        "event": event,
        "own": own,
        "steps": services.steps(event),
        "can_edit": services.can_edit(user, event),
        "can_submit": services.can_submit(user, event),
        "can_approve": services.can_approve(user, event),
        "can_assign_baptizer": services.can_assign_baptizer(user),
        "baptizers": services.baptizers(),
        "answers": services.answers_of(event.answers, event.event_type, "before"),
        "blocked": services.blocked_on(event.date),
        "can_copy": user.can_create_events and (own or user.is_reviewer),
        "can_withdraw": own and event.status == EventStatus.SUBMITTED,
        "can_request_change": own and live and not event.is_past and not event.pending_change,
        "can_upload_flyer": services.can_upload_flyer(user, event) or services.can_design(user, event),
        "can_review_flyer": user.can_review_flyers and event.flyer_status == FlyerStatus.PENDING
                            and event.status != EventStatus.DRAFT,
        "day_full": services.day_is_full(event.date, exclude=event),
        "same_day": services.events_on_day(event.date, exclude=event),
        "flyers": event.flyers.select_related("uploaded_by"),
        "activity": event.activity.select_related("user")[:30],
        "change": event.pending_change if live else None,
        "change_form": ChangeRequestForm(),
        "max_per_day": SiteSettings.load().max_events_per_day,
        "report": EventReport.objects.filter(event=event).prefetch_related("photos", "supporting_churches").first(),
        "can_write_report": services.can_write_report(user, event),
        "media": media,
        "funds": funds,
        "media_reply": next((r for r in media.replies.all() if r.user_id == user.pk), None) if media else None,
        "can_answer_media": bool(media and live and user.is_media),
        "can_pick_media": bool(media and live and services.handles(user, media.kind)),
        "media_people": services.media_people(media) if media else [],
        "can_handle_funds": bool(funds and live and services.handles(user, funds.kind)),
        "can_return_funds": bool(funds and live and own and funds.status in (
            TeamRequest.Status.FORM_SENT, TeamRequest.Status.FORM_BACK)),
        "funds_form": SiteSettings.load().funds_form,
    }
    if ctx["report"]:
        ctx["report_answers"] = services.answers_of(ctx["report"].answers, event.event_type, "after")
    return render(request, "events/event_detail.html", ctx)


@login_required
@require_POST
def event_delete(request, pk):
    event = get_event_for(request.user, pk)
    if not services.can_submit(request.user, event) or event.status != EventStatus.DRAFT:
        raise PermissionDenied
    event.delete()
    messages.success(request, _("Draft deleted."))
    return redirect("events:list")


@login_required
@require_POST
def event_submit(request, pk):
    event = get_event_for(request.user, pk)
    try:
        services.submit_event(event, request.user, request.POST.get("exception_reason", ""))
    except services.DayFull as err:
        show_day_full(request, err)
        messages.info(request, _("Pick another date, or write below why you need this day and ask for an exception."))
        return redirect("events:detail", pk=event.pk)
    except services.NotAllowed:
        raise PermissionDenied
    if event.status == EventStatus.APPROVED and not request.user.is_reviewer:
        messages.success(request, _("Done! It's approved already, because it's a routine event on a free day."))
    elif event.status == EventStatus.APPROVED:
        messages.success(request, _("Added to the calendar. It's approved, because you're the one who approves."))
    else:
        messages.success(request, _("Sent! The Regional Events Rep and the Overseer have been notified."))
    return redirect("events:detail", pk=event.pk)


@login_required
@require_POST
def submit_all(request):
    """Send every draft of the period at once."""
    ids = [i for i in request.POST.getlist("event") if i.isdigit()]
    events = [e for e in Event.objects.filter(pk__in=ids) if services.can_submit(request.user, e)]
    _send_many(request, events)
    return redirect(f"{reverse('events:list')}?span={request.POST.get('span', '')}&on={request.POST.get('on', '')}")


@login_required
@require_POST
def event_withdraw(request, pk):
    event = get_event_for(request.user, pk)
    try:
        services.withdraw_event(event, request.user)
    except services.NotAllowed:
        raise PermissionDenied
    messages.success(request, _("The event is a draft again. Make your changes and send it again."))
    return redirect("events:detail", pk=event.pk)


@reviewer_required
@require_POST
def event_review(request, pk):
    event = get_event_for(request.user, pk)
    decision = request.POST.get("decision")
    comment = request.POST.get("comment", "")
    if decision in ("changes", "decline") and not comment.strip():
        messages.error(request, _("Please write a comment so the church knows why."))
        return redirect("events:detail", pk=event.pk)
    baptizer = None
    if decision == "approve" and services.can_assign_baptizer(request.user):
        baptizer = services.baptizer_choice(request.POST)
        if not baptizer:
            messages.error(request, _("Choose who baptizes, or “No baptizer available”."))
            return redirect("events:detail", pk=event.pk)
    try:
        with push.grouped():
            services.review_event(event, request.user, decision, comment, override=bool(request.POST.get("override")),
                                  baptizer=baptizer)
            if (decision == "approve" and request.POST.get("approve_flyer")
                    and event.flyer_status == FlyerStatus.PENDING):
                services.review_flyer(event, request.user, approve=True)
    except services.DayFull as err:
        show_day_full(request, err)
        messages.info(request, _("To approve it anyway, tick “Approve as an exception” and press Approve again."))
        return redirect("events:detail", pk=event.pk)
    except services.OverseerOnly:
        messages.error(request, _("Only the Overseer can approve this one, because it's a big event or it asks for funds."))
        return redirect("events:detail", pk=event.pk)
    except services.NotAllowed:
        raise PermissionDenied
    messages.success(request, _("Done. The church has been notified."))
    # Back to the to-do list, so the next thing to approve is right there.
    return redirect("events:home")


@reviewer_required
@require_POST
def baptizer_set(request, pk):
    event = get_event_for(request.user, pk)
    choice = services.baptizer_choice(request.POST)
    if not choice:
        messages.error(request, _("Choose who baptizes, or “No baptizer available”."))
        return redirect("events:detail", pk=event.pk)
    try:
        services.set_baptizer(event, request.user, choice)
    except services.NotAllowed:
        raise PermissionDenied
    messages.success(request, _("Saved. The church and the baptizer have been told.") if event.baptizer_id
                     else _("Saved. The church has been told."))
    return redirect("events:detail", pk=event.pk)


@reviewer_required
def approve_many(request):
    """Everything waiting, one list per church: tick and approve in one go."""
    user = request.user
    if request.method == "POST":
        ids = [i for i in request.POST.getlist("event") if i.isdigit()]
        done, skipped, no_choice = 0, [], []
        assigns = services.can_assign_baptizer(user)
        with push.grouped():
            for event in Event.objects.filter(pk__in=ids, status=EventStatus.SUBMITTED).select_related("event_type"):
                baptizer = services.baptizer_choice(request.POST, f"_{event.pk}") if assigns else None
                if assigns and not baptizer and not event.baptizer_decided:
                    no_choice.append(event.title)
                    continue
                try:
                    services.review_event(event, user, "approve", baptizer=baptizer)
                    done += 1
                    if request.POST.get("flyers") and event.flyer_status == FlyerStatus.PENDING:
                        services.review_flyer(event, user, approve=True)
                except (services.DayFull, services.NotAllowed):
                    skipped.append(event.title)
        if done:
            messages.success(request, _("%(n)s event(s) approved. The churches have been notified.") % {"n": done})
        if skipped:
            messages.error(request, _("Not approved, open them to see why: %(names)s") % {"names": ", ".join(skipped)})
        if no_choice:
            messages.error(request, _("Not approved, choose who baptizes first: %(names)s") % {"names": ", ".join(no_choice)})
        if not done and not skipped and not no_choice:
            messages.error(request, _("Tick at least one event."))
        return redirect("events:approve_many" if tasks.to_approve(user).exists() else "events:home")
    churches = {}
    for event in tasks.to_approve(user).select_related("church", "event_type", "quarter"):
        full = services.day_is_full(event.date, exclude=event)
        row = {
            "event": event, "blocked": full, "flyer": event.latest_flyer,
            # Only events with nothing to think about start ticked.
            "ticked": not (full or event.is_late or event.needs_funds or event.event_type.needs_overseer),
        }
        churches.setdefault(event.church, []).append(row)
    rows = [r for group in churches.values() for r in group]
    return render(request, "events/approve_many.html", {
        "churches": sorted(churches.items(), key=lambda c: c[0].name), "total": len(rows),
        "can_assign_baptizer": services.can_assign_baptizer(user), "baptizers": services.baptizers(),
        "has_flyers": any(r["event"].flyer_status == FlyerStatus.PENDING for r in rows)})


# --- change requests ---------------------------------------------------------

@login_required
@require_POST
def change_request(request, pk):
    event = get_event_for(request.user, pk)
    form = ChangeRequestForm(request.POST)
    if not form.is_valid():
        for errors in form.errors.values():
            for e in errors:
                messages.error(request, e)
        return redirect("events:detail", pk=event.pk)
    try:
        services.request_change(event, request.user, form.save(commit=False))
    except services.NotAllowed:
        raise PermissionDenied
    messages.success(request, _("Your request was sent. The event stays as it is until it is approved."))
    return redirect("events:detail", pk=event.pk)


@reviewer_required
@require_POST
def change_decide(request, pk):
    change = get_object_or_404(ChangeRequest, pk=pk)
    try:
        services.decide_change(change, request.user, request.POST.get("decision") == "approve",
                               request.POST.get("comment", ""), override=bool(request.POST.get("override")))
    except services.DayFull as err:
        show_day_full(request, err)
        messages.info(request, _("To approve it anyway, tick “Approve as an exception”."))
        return redirect("events:detail", pk=change.event_id)
    except services.NotAllowed:
        raise PermissionDenied
    messages.success(request, _("Done. The church has been notified."))
    return redirect("events:detail", pk=change.event_id)


# --- flyers -----------------------------------------------------------------

@login_required
@require_POST
def flyer_upload(request, pk):
    event = get_event_for(request.user, pk)
    form = FlyerUploadForm(request.POST, request.FILES)
    if not form.is_valid():
        for e in form.errors.get("file", []):
            messages.error(request, e)
        return redirect("events:detail", pk=event.pk)
    try:
        services.upload_flyer(event, request.user, form.cleaned_data["file"])
    except services.NotAllowed:
        raise PermissionDenied
    messages.success(request, _("Flyer uploaded."))
    return redirect("events:detail", pk=event.pk)


@login_required
@require_POST
def flyer_review(request, pk):
    event = get_event_for(request.user, pk)
    approve = request.POST.get("decision") == "approve"
    notes = request.POST.get("notes", "")
    if not approve and not notes.strip():
        messages.error(request, _("Write what the designer needs to adjust."))
        return redirect("events:detail", pk=event.pk)
    try:
        services.review_flyer(event, request.user, approve, notes)
    except services.NotAllowed:
        raise PermissionDenied
    messages.success(request, _("Flyer approved.") if approve else _("Sent to the graphic designer."))
    return redirect("events:home")


def _serve(request, obj, filename, public):
    """Send a flyer or photo. ?v=preview sends the small copy when there is one; downloads get the original."""
    download = request.GET.get("download") == "1"
    f = obj.preview if (request.GET.get("v") == "preview" and obj.preview and not download) else obj.file
    try:
        resp = FileResponse(f.open("rb"), filename=filename if f == obj.file else None, as_attachment=download)
    except FileNotFoundError:
        raise Http404
    # Files never change once uploaded (a new version gets a new address), so phones can keep them.
    resp["Cache-Control"] = ("public" if public else "private") + ", max-age=604800"
    return resp


def flyer_file(request, pk):
    flyer = get_object_or_404(Flyer.objects.select_related("event"), pk=pk)
    event = flyer.event
    public = (event.status == EventStatus.APPROVED and event.flyer_status == FlyerStatus.APPROVED
              and event.latest_flyer.pk == flyer.pk)
    if not public:
        if not request.user.is_authenticated or not services.can_view(request.user, event):
            raise Http404
    return _serve(request, flyer, flyer.original_name, public)


# --- calendar ---------------------------------------------------------------

def _month_from_request(request):
    today = timezone.localdate()
    try:
        year = int(request.GET.get("y", today.year))
        month = int(request.GET.get("m", today.month))
        datetime.date(year, month, 1)
    except ValueError:
        year, month = today.year, today.month
    return year, month


def _calendar_context(year, month, events, public=False):
    by_day = {}
    for e in events:
        by_day.setdefault(e.date, []).append(e)
    weeks = []
    days = calendar.Calendar(firstweekday=6).monthdatescalendar(year, month)
    blocks = [] if public else list(BlockedDate.objects.filter(first__lte=days[-1][-1], last__gte=days[0][0]))
    extcal.sync_if_old()
    others = {}
    for x in extcal.events_between(days[0][0], days[-1][-1], public=public):
        others.setdefault(x.date, []).append(x)
    for week in days:
        weeks.append([{"date": d, "in_month": d.month == month, "events": by_day.get(d, []),
                       "others": others.get(d, []),
                       "blocked": next((b for b in blocks if b.first <= d <= b.last), None)} for d in week])
    first = datetime.date(year, month, 1)
    prev_m = (first - datetime.timedelta(days=1)).replace(day=1)
    next_m = (first + datetime.timedelta(days=32)).replace(day=1)
    today = timezone.localdate()
    return {"weeks": weeks, "month": first, "prev_m": prev_m, "next_m": next_m, "today": today,
            "months": _months_ahead(today, first), "public": public,
            "other_calendars": sorted({x.calendar for rows in others.values() for x in rows}, key=lambda c: c.name),
            "churches": Church.objects.filter(is_active=True),
            "max_per_day": SiteSettings.load().max_events_per_day}


def _months_ahead(today, shown):
    """This month and the next five, with how many approved events each has."""
    months, first = [], today.replace(day=1)
    for _i in range(6):
        months.append(first)
        first = (first + datetime.timedelta(days=32)).replace(day=1)
    dates = Event.objects.filter(status=EventStatus.APPROVED, date__gte=months[0], date__lt=first).values_list(
        "date", flat=True)
    counts = Counter(d.replace(day=1) for d in dates)
    return [{"date": m, "count": counts[m], "on": m == shown} for m in months]


@login_required
def calendar_view(request):
    year, month = _month_from_request(request)
    qs = Event.objects.filter(date__year=year, date__month=month).select_related("church", "event_type")
    user = request.user
    own_drafts = Q(status=EventStatus.DRAFT, church=user.church) if user.church_id else Q(pk__in=[])
    events = qs.filter(Q(status__in=SLOT_STATUSES) | own_drafts)
    ctx = _calendar_context(year, month, events)
    ctx["slides"] = upcoming_slides(request)
    ctx["subscribe"] = ical.subscribe_links(request)
    return render(request, "events/calendar.html", ctx)


def upcoming_slides(request):
    """Approved events for the rest of this week and next week, for the slideshow under the calendar."""
    today = timezone.localdate()
    end_this_week = today + datetime.timedelta(days=(5 - today.weekday()) % 7)  # weeks run Sunday–Saturday
    end_next_week = end_this_week + datetime.timedelta(days=7)
    events = Event.objects.filter(status=EventStatus.APPROVED, date__gte=today, date__lte=end_next_week).select_related(
        "church", "event_type").order_by("date", "start_time")
    slides = []
    for e in events:
        flyer = e.latest_flyer if e.flyer_status == FlyerStatus.APPROVED else None
        link = ical.absolute_url(request, reverse("events:public_event", args=[e.pk]))
        when = date_format(e.date, "l j F") + " · " + date_format(e.start_time, "TIME_FORMAT")
        invite = f"{e.title} — {e.church}\n📅 {when}\n📍 {e.location}\n{link}"
        slides.append({
            "event": e,
            "flyer": flyer,
            "week": _("This week") if e.date <= end_this_week else _("Next week"),
            "is_today": e.date == today,
            "whatsapp": "https://wa.me/?text=" + quote(invite),
            "link": link,
        })
    return slides


def public_calendar(request):
    year, month = _month_from_request(request)
    events = Event.objects.filter(date__year=year, date__month=month, status=EventStatus.APPROVED).select_related(
        "church", "event_type")
    ctx = _calendar_context(year, month, events, public=True)
    ctx["slides"] = upcoming_slides(request)
    ctx["subscribe"] = ical.subscribe_links(request)
    return render(request, "events/public_calendar.html", ctx)


def tv(request):
    """Full-screen slideshow for a TV or projector in the church lobby."""
    return render(request, "events/tv.html", {"slides": upcoming_slides(request)})


def public_event(request, pk):
    event = get_object_or_404(Event.objects.select_related("church", "event_type"), pk=pk,
                              status=EventStatus.APPROVED)
    flyer = event.latest_flyer if event.flyer_status == FlyerStatus.APPROVED else None
    return render(request, "events/public_event.html", {"event": event, "flyer": flyer, "public": True})


@login_required
def day_check(request):
    """Used by the event form to show what's already booked on the chosen day."""
    try:
        date = datetime.date.fromisoformat(request.GET.get("date", ""))
    except ValueError:
        return JsonResponse({"ok": False})
    exclude = Event.objects.filter(pk=request.GET.get("exclude")).first() if request.GET.get("exclude") else None
    taken = services.events_on_day(date, exclude=exclude)
    limit = SiteSettings.load().max_events_per_day
    return JsonResponse({
        "ok": True,
        "count": len(taken),
        "limit": limit,
        "full": services.day_is_full(date, exclude=exclude),
        "blocked": getattr(services.blocked_on(date), "reason", ""),
        # Other churches' events that aren't approved yet stay private: only the church name shows.
        "events": [{
            "title": e.title if (e.status == EventStatus.APPROVED or services.can_view(request.user, e))
            else _("(pending)"),
            "church": e.church.name, "time": e.start_time.strftime("%H:%M"),
        } for e in taken],
        # Other calendars (services, holidays…) don't use up the day's spots, but it helps to know about them.
        "others": [{"title": x.title, "time": x.start_time.strftime("%H:%M") if x.start_time else ""}
                   for x in extcal.events_between(date, date)[:5]],
    })


# --- notifications ----------------------------------------------------------

@login_required
def notifications(request):
    items = list(request.user.notifications.select_related("event")[:100])
    request.user.notifications.filter(is_read=False).update(is_read=True)
    return render(request, "events/notifications.html", {"items": items})


@login_required
def notification_open(request, pk):
    note = get_object_or_404(Notification, pk=pk, user=request.user)
    note.is_read = True
    note.save(update_fields=["is_read"])
    return open_event(request, note.event_id) if note.event_id else redirect("events:notifications")


@login_required
def open_event(request, pk):
    """Where a notification leads: the event's page, or its public one for people from other churches."""
    event = Event.objects.filter(pk=pk).first()
    if event and services.can_view(request.user, event):
        return redirect("events:detail", pk=pk)
    if event and event.status == EventStatus.APPROVED:
        return redirect("events:public_event", pk=pk)
    return redirect("events:home")


# --- settings (admins) ------------------------------------------------------

@manager_required
def church_edit(request, pk=None):
    church = get_object_or_404(Church, pk=pk) if pk else None
    form = ChurchForm(request.POST or None, instance=church)
    if request.method == "POST" and form.is_valid():
        form.save()
        messages.success(request, _("Church saved."))
        return redirect("events:churches")
    return render(request, "events/simple_form.html", {
        "back": "events:churches", "form": form, "title": _("Edit church") if church else _("Add a church")})


@manager_required
def email_settings(request):
    site = SiteSettings.load()
    form = EmailSettingsForm(request.POST or None, instance=site)
    if request.method == "POST" and form.is_valid():
        site = form.save()
        if "test" in request.POST:
            if not site.email_ready:
                messages.error(request, _("Turn on “send emails” and enter the email to send from first."))
            elif not request.user.email:
                messages.error(request, _("Add your own email in “My account” to receive the test."))
            else:
                try:
                    emailing.send_to_users([request.user], ("Prueba de correo", "Test email"),
                                           "Si recibe esto, los correos funcionan. ✅",
                                           "If you got this, email is working. ✅", site=site, raise_errors=True)
                    messages.success(request, _("Test email sent to %(email)s.") % {"email": request.user.email})
                except Exception as exc:
                    messages.error(request, _("The email could not be sent: %(error)s") % {"error": exc})
        else:
            messages.success(request, _("Settings saved."))
        return redirect("events:email_settings")
    return render(request, "events/email_settings.html", {"form": form, "site": site})


# --- post-event reports -----------------------------------------------------

@login_required
def report_edit(request, pk):
    user = request.user
    event = get_event_for(user, pk)
    if not services.can_write_report(user, event):
        raise PermissionDenied
    report = EventReport.objects.filter(event=event).first() or EventReport(event=event)
    if report.status == EventReport.Status.SUBMITTED:
        messages.info(request, _("This report was already sent."))
        return redirect("events:detail", pk=event.pk)
    form = EventReportForm(request.POST or None, request.FILES or None, instance=report)
    if request.method == "POST" and form.is_valid():
        submit = "submit" in request.POST
        try:
            services.save_report(event, user, form, submit=submit)
        except services.NotAllowed:
            raise PermissionDenied
        if submit:
            messages.success(request, _("Report sent! The Regional Events Rep and the Overseer have been notified."))
            return redirect("events:detail", pk=event.pk)
        messages.success(request, _("Saved. You can come back and finish it later."))
        return redirect("events:report_edit", pk=event.pk)
    return render(request, "events/report_form.html", {"form": form, "event": event, "report": report})


@reviewer_required
@require_POST
def report_return(request, pk):
    report = get_object_or_404(EventReport, event_id=pk)
    comment = request.POST.get("comment", "")
    if not comment.strip():
        messages.error(request, _("Write what needs to be corrected."))
        return redirect("events:detail", pk=pk)
    try:
        services.return_report(report, request.user, comment)
    except services.NotAllowed:
        raise PermissionDenied
    messages.success(request, _("Sent back to the church for corrections."))
    return redirect("events:detail", pk=pk)


def _photo_for(user, pk):
    photo = get_object_or_404(ReportPhoto.objects.select_related("report__event"), pk=pk)
    if not services.can_view(user, photo.report.event):
        raise Http404
    return photo


@login_required
def report_photo(request, pk):
    photo = _photo_for(request.user, pk)
    return _serve(request, photo, None, public=False)


@login_required
@require_POST
def report_photo_delete(request, pk):
    photo = _photo_for(request.user, pk)
    event = photo.report.event
    if not services.can_write_report(request.user, event) or photo.report.status == EventReport.Status.SUBMITTED:
        raise PermissionDenied
    photo.file.delete(save=False)
    photo.delete()
    messages.success(request, _("Photo removed."))
    return redirect("events:report_edit", pk=event.pk)


@manager_required
def look_settings(request):
    site = SiteSettings.load()
    form = LookForm(request.POST or None, request.FILES or None, instance=site)
    if request.method == "POST" and form.is_valid():
        form.save()
        messages.success(request, _("Settings saved."))
        return redirect("events:look_settings")
    return render(request, "events/look_settings.html", {"form": form, "site": site})
