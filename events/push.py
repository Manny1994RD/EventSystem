"""Notifications on people's phones, even with the app closed.

Two ways, and a person can use either:
- the phone's own notifications (Web Push): Android and computers, and iPhones that added the app to the home screen;
- the free ntfy app, for phones where that doesn't work. Each person gets a secret channel name.
"""

import base64
import contextlib
import json
import logging
import threading
from contextvars import ContextVar
from urllib.parse import urlparse

from django.conf import settings
from django.db import connections, transaction
from django.urls import reverse

from .models import PushDevice, SiteSettings

log = logging.getLogger(__name__)

NTFY_SERVER = "https://ntfy.sh"
# Phones only ever get their address from these services; anything else is somebody trying something.
PUSH_HOSTS = ("fcm.googleapis.com", "android.googleapis.com", "updates.push.services.mozilla.com")
PUSH_DOMAINS = (".push.apple.com", ".notify.windows.com", ".push.services.mozilla.com")

_group = ContextVar("push_group", default=None)


def is_push_address(url):
    parts = urlparse(url)
    host = parts.hostname or ""
    return parts.scheme == "https" and parts.port in (None, 443) and (host in PUSH_HOSTS or host.endswith(PUSH_DOMAINS))


def _b64(data):
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode()


def private_key():
    """This app's own key, made the first time and kept in the database (so backups include it)."""
    site = SiteSettings.load()
    if not site.push_key:
        from cryptography.hazmat.primitives.asymmetric import ec

        with transaction.atomic():
            site = SiteSettings.objects.get(pk=site.pk)
            if not site.push_key:
                number = ec.generate_private_key(ec.SECP256R1()).private_numbers().private_value
                site.push_key = _b64(number.to_bytes(32, "big"))
                site.save(update_fields=["push_key"])
    return site.push_key


def public_key():
    from cryptography.hazmat.primitives.asymmetric import ec
    from cryptography.hazmat.primitives.serialization import Encoding, PublicFormat

    raw = base64.urlsafe_b64decode(private_key() + "=")
    key = ec.derive_private_key(int.from_bytes(raw, "big"), ec.SECP256R1())
    return _b64(key.public_key().public_bytes(Encoding.X962, PublicFormat.UncompressedPoint))


def _base_url():
    return (settings.APP_URL or SiteSettings.load().site_url).rstrip("/")


def _contact():
    """The phone services want to know who is sending; the app's own address is enough."""
    url = _base_url()
    return url if url.startswith("https://") else "mailto:admin@example.com"


def _to_device(device, title, body, url):
    from pywebpush import WebPushException, webpush

    try:
        webpush(
            subscription_info={"endpoint": device.endpoint, "keys": {"p256dh": device.p256dh, "auth": device.auth}},
            data=json.dumps({"title": title, "body": body, "url": url}),
            vapid_private_key=private_key(), vapid_claims={"sub": _contact()},
            ttl=3 * 24 * 3600, timeout=10,
        )
        return True
    except WebPushException as exc:
        if exc.response is not None and exc.response.status_code in (404, 410):
            device.delete()  # notifications were turned off on that phone
        else:
            log.warning("Push failed: %s", exc)
    return False


def _to_ntfy(topic, title, body, url):
    import requests

    message = {"topic": topic, "title": title, "message": body}
    if _base_url():
        message["click"] = _base_url() + url
    response = requests.post(NTFY_SERVER, json=message, timeout=10)
    response.raise_for_status()
    return True


def deliver(user, text, url):
    """Send one message to every phone this person set up. Returns how many got it."""
    site = SiteSettings.load()
    title = site.app_name or ("Church Events" if user.language == "en" else "Eventos de la Iglesia")
    sent = 0
    jobs = [lambda d=d: _to_device(d, title, text, url) for d in PushDevice.objects.filter(user=user)]
    if user.ntfy_topic:
        jobs.append(lambda: _to_ntfy(user.ntfy_topic, title, text, url))
    for job in jobs:
        try:
            sent += bool(job())
        except Exception:
            log.exception("Could not notify a phone")
    return sent


def _in_background(messages):
    messages = [m for m in messages if m[0].ntfy_topic or m[0].push_devices.exists()]
    if not messages:
        return

    def work():
        try:
            for message in messages:
                deliver(*message)
        finally:
            connections.close_all()

    if settings.PUSH_IN_BACKGROUND:
        threading.Thread(target=work).start()  # not a daemon, so commands wait for it
    else:
        for message in messages:
            deliver(*message)


def send(users, text_es, text_en, event=None):
    """Tell these people, each in their language, without making anybody wait."""
    url = reverse("events:open", args=[event.pk]) if event else "/"
    messages = [(u, text_en if u.language == "en" else text_es, url) for u in users]
    waiting = _group.get()
    if waiting is not None:
        waiting.extend(messages)
    else:
        _in_background(messages)


@contextlib.contextmanager
def grouped():
    """Sending 12 events at once should ring a phone once, not 12 times."""
    waiting = []
    token = _group.set(waiting)
    try:
        yield
    finally:
        _group.reset(token)
        by_user = {}
        for user, text, url in waiting:
            by_user.setdefault(user.pk, (user, []))[1].append((text, url))
        out = []
        for user, items in by_user.values():
            if len(items) == 1:
                out.append((user, *items[0]))
            else:
                more = len(items) - 1
                tail = f" (+{more} more)" if user.language == "en" else f" (+{more} más)"
                out.append((user, items[0][0] + tail, "/"))
        _in_background(out)
