"""The background container: calendars every 15 minutes, backup and email reminders once a day."""

import time
import traceback

from django.core.management import call_command
from django.core.management.base import BaseCommand
from django.db import close_old_connections
from django.utils import timezone

from events.extcal import SYNC_EVERY_MINUTES
from events.models import SiteSettings


class Command(BaseCommand):
    help = "Runs forever: syncs calendars, makes the daily backup and sends the email reminders."

    def handle(self, *args, **options):
        last_day = None
        while True:
            SiteSettings.clear_cache()
            close_old_connections()
            self.run("sync_calendars")
            today = timezone.localdate()
            if today != last_day:
                self.run("backup", "--keep", "14")
                self.run("send_reminders")
                last_day = today
            time.sleep(SYNC_EVERY_MINUTES * 60)

    def run(self, *command):
        try:
            call_command(*command, stdout=self.stdout)
        except Exception:  # one failing job must not stop the others
            traceback.print_exc()
