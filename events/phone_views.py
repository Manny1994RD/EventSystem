"""Turning phone notifications on and off."""

import json
import secrets

from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.contrib.auth.signals import user_logged_out
from django.dispatch import receiver
from django.http import JsonResponse
from django.shortcuts import redirect, render
from django.utils.translation import gettext as _
from django.views.decorators.http import require_POST

from . import push
from .models import PushDevice

SESSION_KEY = "push_endpoint"


@login_required
def page(request):
    return render(request, "events/phone.html", {
        "public_key": push.public_key(), "devices": request.user.push_devices.count(),
        "topic": request.user.ntfy_topic, "ntfy_server": push.NTFY_SERVER})


@login_required
@require_POST
def subscribe(request):
    try:
        data = json.loads(request.body)
        endpoint, keys = data["endpoint"], data["keys"]
        p256dh, auth = str(keys["p256dh"]), str(keys["auth"])
    except (ValueError, KeyError, TypeError):
        return JsonResponse({"ok": False}, status=400)
    if (not isinstance(endpoint, str) or len(endpoint) > 700 or len(p256dh) > 200 or len(auth) > 100
            or not push.is_push_address(endpoint)):
        return JsonResponse({"ok": False}, status=400)
    # The same phone may have been used by somebody else before: it now belongs to this person.
    PushDevice.objects.update_or_create(endpoint=endpoint, defaults={
        "user": request.user, "p256dh": p256dh, "auth": auth})
    request.session[SESSION_KEY] = endpoint
    return JsonResponse({"ok": True})


@login_required
@require_POST
def unsubscribe(request):
    endpoint = request.POST.get("endpoint", "")
    request.user.push_devices.filter(endpoint=endpoint).delete()
    return JsonResponse({"ok": True})


@login_required
@require_POST
def ntfy(request):
    user = request.user
    user.ntfy_topic = "" if "off" in request.POST else f"church-events-{secrets.token_urlsafe(16)}"
    user.save(update_fields=["ntfy_topic"])
    return redirect("/phone/#ntfy")


@login_required
@require_POST
def test(request):
    text = _("It works! You'll be told here when something needs you.")
    sent = push.deliver(request.user, text, "/")
    if sent:
        messages.success(request, _("Sent. It should arrive in a few seconds."))
    else:
        messages.error(request, _("It could not be sent. Turn notifications on first, or check that the server has internet."))
    return redirect("events:phone")


@receiver(user_logged_out)
def forget_this_phone(request, **kwargs):
    """Whoever picks up the phone after somebody logs out shouldn't get their messages."""
    endpoint = request.session.get(SESSION_KEY) if hasattr(request, "session") else None
    if endpoint:
        PushDevice.objects.filter(endpoint=endpoint).delete()
