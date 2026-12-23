"""What the teams do (media, funds), saved templates, and the other calendars."""

from decimal import Decimal

from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.core.exceptions import PermissionDenied
from django.http import FileResponse, Http404
from django.shortcuts import get_object_or_404, redirect, render
from django.utils.translation import gettext as _
from django.views.decorators.http import require_POST

from . import extcal, ical, services
from .forms import ExternalCalendarForm, FundsDecideForm, FundsReturnForm, FundsSendForm, TemplateForm
from .models import EventTemplate, ExternalCalendar, SiteSettings, TeamRequest
from .views import get_event_for, manager_required


def _request_for(request, pk, kind):
    event = get_event_for(request.user, pk)
    return get_object_or_404(TeamRequest.objects.select_related("event__church"), event=event, kind=kind)


def _show_errors(request, form):
    for errors in form.errors.values():
        for error in errors:
            messages.error(request, error)


# --- media team -------------------------------------------------------------

@login_required
@require_POST
def media_reply(request, pk):
    req = _request_for(request, pk, TeamRequest.Kind.MEDIA)
    available = request.POST.get("answer") == "yes"
    try:
        services.media_reply(req, request.user, available)
    except services.NotAllowed:
        raise PermissionDenied
    messages.success(request, _("Thank you! Your answer was saved."))
    return redirect("events:home")


@login_required
@require_POST
def media_assign(request, pk):
    req = _request_for(request, pk, TeamRequest.Kind.MEDIA)
    ids = [i for i in request.POST.getlist("member") if i.isdigit()]
    note = request.POST.get("note", "")
    if "none" in request.POST:
        ids = []
        if not note.strip():
            messages.error(request, _("Write a short note so the church knows why."))
            return redirect(f"/events/{pk}/#media")
    elif not ids:
        messages.error(request, _("Pick at least one person."))
        return redirect(f"/events/{pk}/#media")
    try:
        services.media_assign(req, request.user, ids, note)
    except services.NotAllowed:
        raise PermissionDenied
    messages.success(request, _("Done. The church has been notified."))
    return redirect("events:home")


# --- funds (patrocinio) -----------------------------------------------------

@login_required
@require_POST
def funds_send(request, pk):
    req = _request_for(request, pk, TeamRequest.Kind.FUNDS)
    form = FundsSendForm(request.POST, request.FILES)
    if not form.is_valid():
        _show_errors(request, form)
        return redirect(f"/events/{pk}/#funds")
    try:
        services.funds_send_form(req, request.user, **form.cleaned_data)
    except services.NotAllowed:
        raise PermissionDenied
    messages.success(request, _("The church has the form now. You'll be told when it comes back."))
    return redirect("events:home")


@login_required
@require_POST
def funds_return(request, pk):
    req = _request_for(request, pk, TeamRequest.Kind.FUNDS)
    form = FundsReturnForm(request.POST, request.FILES)
    if not form.is_valid():
        _show_errors(request, form)
        return redirect(f"/events/{pk}/#funds")
    try:
        services.funds_return_form(req, request.user, form.cleaned_data["completed_file"])
    except services.NotAllowed:
        raise PermissionDenied
    messages.success(request, _("Sent! You'll be told when there's an answer."))
    return redirect("events:detail", pk=pk)


@login_required
@require_POST
def funds_decide(request, pk):
    req = _request_for(request, pk, TeamRequest.Kind.FUNDS)
    form = FundsDecideForm(request.POST)
    approve = request.POST.get("decision") == "approve"
    if not form.is_valid():
        _show_errors(request, form)
        return redirect(f"/events/{pk}/#funds")
    if not approve and not form.cleaned_data["note"].strip():
        messages.error(request, _("Write a short note so the church knows why."))
        return redirect(f"/events/{pk}/#funds")
    amount = form.cleaned_data["amount"]
    try:
        services.funds_decide(req, request.user, approve, Decimal(amount) if amount is not None else None,
                              form.cleaned_data["note"])
    except services.NotAllowed:
        raise PermissionDenied
    messages.success(request, _("Done. The church has been notified."))
    return redirect("events:home")


@login_required
def funds_file(request, pk, which):
    """The form to fill in, or the filled-in one. Always downloaded, never opened inside the app."""
    req = _request_for(request, pk, TeamRequest.Kind.FUNDS)
    user = request.user
    if not (services.handles(user, req.kind) or services.is_own_church(user, req.event)):
        raise Http404
    f = req.completed_file if which == "completed" else (req.form_file or SiteSettings.load().funds_form)
    if not f:
        raise Http404
    try:
        ext = f.name.rsplit(".", 1)[-1]
        name = ("formulario-lleno" if which == "completed" else "formulario-patrocinio") + f"-{pk}.{ext}"
        return FileResponse(f.open("rb"), as_attachment=True, filename=name)
    except FileNotFoundError:
        raise Http404


# --- templates --------------------------------------------------------------

@login_required
@require_POST
def template_save(request, pk):
    event = get_event_for(request.user, pk)
    if not (services.is_own_church(request.user, event) or request.user.is_reviewer):
        raise PermissionDenied
    services.save_template(event, request.user)
    messages.success(request, _("Saved as a template. You'll see it next time you add an event."))
    return redirect("events:detail", pk=pk)


@login_required
@require_POST
def template_delete(request, pk):
    template = get_object_or_404(EventTemplate, pk=pk)
    if not services.can_change_template(request.user, template):
        raise PermissionDenied
    template.delete()
    messages.success(request, _("Template deleted. Events made from it stay as they are."))
    return redirect("events:templates")


@login_required
def templates(request):
    if not (request.user.can_create_events or request.user.can_manage):
        raise PermissionDenied
    rows = [(t, services.can_change_template(request.user, t)) for t in services.templates_for(request.user)]
    return render(request, "events/templates.html", {"rows": rows})


@login_required
def template_edit(request, pk=None):
    """Make a template from scratch, or change one."""
    user = request.user
    template = get_object_or_404(EventTemplate, pk=pk) if pk else None
    allowed = services.can_change_template(user, template) if template else user.can_create_events
    if not allowed or not (user.is_reviewer or user.is_church_user):
        raise PermissionDenied
    form = TemplateForm(request.POST or None, user=user, template=template)
    if request.method == "POST" and form.is_valid():
        form.save()
        messages.success(request, _("Template saved."))
        return redirect("events:templates")
    return render(request, "events/template_form.html", {
        "form": form, "template": template, "types": sorted(form.fields["event_type"].queryset, key=str)})


# --- other calendars --------------------------------------------------------

@manager_required
def calendars(request):
    return render(request, "events/calendars.html", {
        "calendars": ExternalCalendar.objects.all(), "subscribe": ical.subscribe_links(request)})


@manager_required
def calendar_edit(request, pk=None):
    cal = get_object_or_404(ExternalCalendar, pk=pk) if pk else None
    form = ExternalCalendarForm(request.POST or None, instance=cal)
    if request.method == "POST" and form.is_valid():
        cal = form.save()
        if not cal.is_active:
            messages.success(request, _("Saved. This calendar is turned off."))
        elif extcal.sync(cal):
            messages.success(request, _("Connected! %(n)s days with events were found.") % {
                "n": cal.events.values("date").distinct().count()})
        else:
            messages.error(request, cal.last_error)
            return redirect("events:external_edit", pk=cal.pk)
        return redirect("events:calendars")
    return render(request, "events/simple_form.html", {
        "form": form, "back": "events:calendars",
        "title": _("Edit calendar") if cal else _("Show another calendar here")})


@manager_required
@require_POST
def calendar_delete(request, pk):
    get_object_or_404(ExternalCalendar, pk=pk).delete()
    messages.success(request, _("Calendar removed."))
    return redirect("events:calendars")


@manager_required
@require_POST
def calendar_sync(request):
    extcal.sync_all()
    messages.success(request, _("Calendars were read again."))
    return redirect("events:calendars")
