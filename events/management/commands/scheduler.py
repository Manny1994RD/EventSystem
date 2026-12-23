"""The background container: calendars every 15 minutes, a backup every night and reminders every morning."""

import time
import traceback

from django.core.management import call_command
from django.core.management.base import BaseCommand
from django.db import close_old_connections
from django.utils import timezone

from events.extcal import SYNC_EVERY_MINUTES
from events.models import SiteSettings

REMINDERS_FROM_HOUR = 8  # phones shouldn't ring in the middle of the night


class Command(BaseCommand):
    help = "Runs forever: syncs calendars, makes the daily backup and sends the reminders."

    def handle(self, *args, **options):
        last_backup = last_reminders = None
        while True:
            SiteSettings.clear_cache()
            close_old_connections()
            self.run("sync_calendars")
            now = timezone.localtime()
            if now.date() != last_backup:
                self.run("backup", "--keep", "14")
                last_backup = now.date()
            if now.date() != last_reminders and now.hour >= REMINDERS_FROM_HOUR:
                self.run("send_reminders")
                last_reminders = now.date()
            time.sleep(SYNC_EVERY_MINUTES * 60)

    def run(self, *command):
        try:
            call_command(*command, stdout=self.stdout)
        except Exception:  # one failing job must not stop the others
            traceback.print_exc()
