import functools
import hashlib

from django.contrib.staticfiles import finders
from django.urls import reverse
from django.utils.translation import gettext as _

from .branding import readable_brand
from .models import SiteSettings


@functools.lru_cache(maxsize=1)
def design_version():
    """Changes when the styles or scripts change, so an update never shows with the old look."""
    digest = hashlib.sha1()
    for name in ("css/app.css", "js/app.js"):
        path = finders.find(name)
        if path:
            with open(path, "rb") as fh:
                digest.update(fh.read())
    return digest.hexdigest()[:10]


def brand(request):
    site = SiteSettings.load()
    return {
        "design_version": design_version(),
        "brand_name": site.app_name or _("Church Events"),
        "brand_color": readable_brand(site.brand_color),
        "brand_logo": reverse("brand_logo") + f"?v={site.logo.name.split('/')[-1]}" if site.logo else "",
    }


from django.utils.translation import gettext as _


def nav(request):
    user = getattr(request, "user", None)
    if user is None or not user.is_authenticated:
        return {}
    return {
        "unread_count": user.notifications.filter(is_read=False).count(),
        "day_check_text": {
            "blocked": _("This day is blocked:"),
            "free": _("This day is free in the region. 👍"),
            "some": _("{n} of {limit} spots taken that day:"),
            "full": _("This day is FULL in the region. Please pick another date (or ask for an exception)."),
        },
    }
