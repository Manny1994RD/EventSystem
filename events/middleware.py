import ipaddress

from django.conf import settings

from .models import SiteSettings


class SettingsCacheMiddleware:
    """Start every request with fresh settings, so a change made by an admin shows up right away."""

    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        SiteSettings.clear_cache()
        try:
            return self.get_response(request)
        finally:
            SiteSettings.clear_cache()


class LanAddressMiddleware:
    """Also answer at the server's own address on the local network, e.g. http://192.168.1.20:8000.

    Other apps on the same server (like Church Board) read the calendar that way. Only private network
    addresses are accepted, never names, so a stranger can't make the app answer to another site's name.
    """

    MAX = 20

    def __init__(self, get_response):
        self.get_response = get_response
        self.added = 0

    def __call__(self, request):
        host = request.META.get("HTTP_HOST", "").rsplit(":", 1)[0]
        if host not in settings.ALLOWED_HOSTS and self.added < self.MAX:
            try:
                private = ipaddress.IPv4Address(host).is_private
            except ValueError:
                private = False
            if private:
                settings.ALLOWED_HOSTS.append(host)
                self.added += 1
        return self.get_response(request)
