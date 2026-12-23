"""Settings: one small page per subject, so nobody faces everything at once."""

from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.core.exceptions import PermissionDenied
from django.db.models import Count
from django.shortcuts import get_object_or_404, redirect, render
from django.utils import timezone
from django.utils.translation import gettext as _
from django.views.decorators.http import require_POST

from accounts.models import Role, User

from .forms import (
    BlockedDateForm, EventTypeForm, MediaOptionForm, QuarterDeadlineForm, QuestionForm, SiteSettingsForm,
)
from .models import (
    BlockedDate, Church, EventTemplate, EventType, ExternalCalendar, MediaOption, Question, Quarter, SiteSettings,
)
from .views import manager_required

# Icons an admin can pick for an event type (from templates/_icons.html).
EVENT_ICONS = ["calendar", "church", "book", "users", "star", "food", "music", "smile", "home", "trophy", "file", "edit",
               "drop", "heart", "gift", "handshake", "message", "sprout", "trash", "money", "camera", "sparkles"]


@manager_required
def home(request):
    return render(request, "events/settings.html", {
        "site": SiteSettings.load(),
        "counts": {
            "users": User.objects.filter(is_active=True).count(),
            "churches": Church.objects.filter(is_active=True).count(),
            "types": EventType.objects.filter(is_active=True).count(),
            "templates": EventTemplate.objects.count(),
            "calendars": ExternalCalendar.objects.filter(is_active=True).count(),
            "blocked": BlockedDate.objects.filter(last__gte=timezone.localdate()).count(),
        }})


@manager_required
def rules(request):
    form = SiteSettingsForm(request.POST or None, request.FILES or None, instance=SiteSettings.load())
    if request.method == "POST" and form.is_valid():
        form.save()
        messages.success(request, _("Settings saved."))
        return redirect("events:rules")
    return render(request, "events/rules.html", {"form": form})


@manager_required
def churches(request):
    return render(request, "events/churches.html", {"churches": Church.objects.annotate(n_users=Count("users"))})


@manager_required
def dates(request):
    """Deadlines and blocked days."""
    current = Quarter.current()
    return render(request, "events/dates.html", {
        "quarters": [current, current.next(), current.next().next()], "site": SiteSettings.load(),
        "blocked": BlockedDate.objects.filter(last__gte=timezone.localdate())})


@manager_required
def quarter_edit(request, pk):
    quarter = get_object_or_404(Quarter, pk=pk)
    return _simple(request, QuarterDeadlineForm, quarter, _("Submission deadline for %(q)s") % {"q": quarter.label},
                   "events:dates")


def _simple(request, form_class, obj, title, back):
    form = form_class(request.POST or None, instance=obj)
    if request.method == "POST" and form.is_valid():
        form.save()
        messages.success(request, _("Settings saved."))
        return redirect(back)
    return render(request, "events/simple_form.html", {"form": form, "title": title, "back": back})


@manager_required
def blocked_edit(request, pk=None):
    obj = get_object_or_404(BlockedDate, pk=pk) if pk else None
    return _simple(request, BlockedDateForm, obj, _("Block days"), "events:dates")


@manager_required
@require_POST
def blocked_delete(request, pk):
    get_object_or_404(BlockedDate, pk=pk).delete()
    messages.success(request, _("Those days are open again."))
    return redirect("events:dates")


# --- event types and their recipe -------------------------------------------

@manager_required
def types(request):
    return render(request, "events/types.html", {
        "types": sorted(EventType.objects.annotate(n_questions=Count("questions")),
                        key=lambda t: (not t.is_active, str(t))),
        "media": MediaOption.objects.all()})


APPROVAL_CHOICES = {  # choice: (auto_approve, needs_overseer)
    "auto": (True, False),
    "anyone": (False, False),
    "overseer": (False, True),
}


@login_required
def approvals(request):
    """Who approves each kind of event, all on one page. The Overseer can use it without being an admin."""
    if not (request.user.can_manage or request.user.role == Role.OVERSEER):
        raise PermissionDenied
    kinds = sorted(EventType.objects.filter(is_active=True), key=str)
    if request.method == "POST":
        for kind in kinds:
            choice = APPROVAL_CHOICES.get(request.POST.get(f"type_{kind.pk}"))
            if choice and choice != (kind.auto_approve, kind.needs_overseer):
                kind.auto_approve, kind.needs_overseer = choice
                kind.save(update_fields=["auto_approve", "needs_overseer"])
        messages.success(request, _("Settings saved."))
        return redirect("events:approvals")
    return render(request, "events/approvals.html", {"rows": [
        (k, "auto" if k.auto_approve else "overseer" if k.needs_overseer else "anyone") for k in kinds]})


@manager_required
def type_edit(request, pk=None):
    obj = get_object_or_404(EventType, pk=pk) if pk else None
    form = EventTypeForm(request.POST or None, instance=obj)
    if request.method == "POST" and form.is_valid():
        saved = form.save()
        messages.success(request, _("Event type saved."))
        return redirect("events:types") if obj else redirect("events:type_edit", pk=saved.pk)
    return render(request, "events/type_form.html", {
        "form": form, "icons": EVENT_ICONS, "type": obj, "questions": obj.questions.all() if obj else [],
        "title": str(obj) if obj else _("Add an event type")})


@manager_required
def question_edit(request, type_pk, pk=None):
    kind = get_object_or_404(EventType, pk=type_pk)
    obj = get_object_or_404(Question, pk=pk, event_type=kind) if pk else Question(event_type=kind)
    form = QuestionForm(request.POST or None, instance=obj)
    if request.method == "POST" and form.is_valid():
        form.save()
        messages.success(request, _("Question saved."))
        return redirect("events:type_edit", pk=kind.pk)
    return render(request, "events/simple_form.html", {
        "form": form, "title": _("Question for “%(type)s”") % {"type": kind}, "back_url": f"/settings/types/{kind.pk}/"})


@manager_required
def media_option_edit(request, pk=None):
    obj = get_object_or_404(MediaOption, pk=pk) if pk else None
    return _simple(request, MediaOptionForm, obj, _("What the media team can do"), "events:types")
