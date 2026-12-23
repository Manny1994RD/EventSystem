from django.core.management.base import BaseCommand

from events.extcal import sync
from events.models import ExternalCalendar


class Command(BaseCommand):
    help = "Read the other calendars (Google, Apple…) again now."

    def handle(self, *args, **options):
        for cal in ExternalCalendar.objects.filter(is_active=True):
            ok = sync(cal)
            self.stdout.write(f"{cal.name}: {cal.events.count()} days" if ok else f"{cal.name}: {cal.last_error}")
