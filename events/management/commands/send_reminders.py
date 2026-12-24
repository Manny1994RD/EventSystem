"""Daily reminders, on phones and (when it's on) by email. Runs from the scheduler container."""

import datetime

from django.core.management.base import BaseCommand
from django.db.models import Q
from django.utils import timezone, translation
from django.utils.translation import gettext as _
from django.utils.translation import gettext_lazy

from events import emailing, push, services
from events.periods import submission_period
from events.models import (
    SLOT_STATUSES, ChangeRequest, Church, Event, EventReport, EventStatus, FlyerPlan, FlyerStatus, ReminderLog, SiteSettings,
    TeamRequest,
)

DEADLINE_DAYS = (14, 7, 2, 0)


def both(fn):
    out = []
    for lang in ("es", "en"):
        with translation.override(lang):
            out.append(fn())
    return out


class Command(BaseCommand):
    help = "Reminders about deadlines, and about things that have been waiting for too long."

    def handle(self, *args, **options):
        site = SiteSettings.load()
        with push.grouped():
            sent = self.quarter_reminders(site) + self.flyer_reminders(site) + self.report_reminders(site)
            sent += self.baptizer_reminders(site)
            nudges = self.nudges(site)
        self.stdout.write(f"Reminder emails sent: {sent}. Nudges: {nudges}")

    def tell(self, users, subject, es, en, site, event=None):
        users = list(users)
        push.send(users, es, en, event)
        if site.email_ready and site.email_reminders:
            return emailing.send_to_users(users, subject, es, en, event=event, site=site)
        return 0

    def nudges(self, site):
        """Something has waited for somebody for several days: remind them, again every few days."""
        every = site.nudge_days
        if not every:
            return 0
        now = timezone.now()
        old = now - datetime.timedelta(days=every)
        today = timezone.localdate()
        count = 0

        def nudge(kind, pk, since, users, event, text):
            nonlocal count
            times = (now - since).days // every
            if self.once(f"nudge:{kind}:{pk}:{since:%Y%m%d}:{times}"):
                services.notify(users, event, text, title=event.title, church=event.church, days=(now - since).days)
                count += 1

        for e in Event.objects.filter(status=EventStatus.SUBMITTED, submitted_at__lte=old, date__gte=today):
            nudge("event", e.pk, e.submitted_at, services.approvers(e), e,
                  gettext_lazy("“%(title)s” (%(church)s) has been waiting for your approval for %(days)s days."))
        for c in ChangeRequest.objects.filter(status=ChangeRequest.Status.PENDING, requested_at__lte=old,
                                              event__date__gte=today).select_related("event__church"):
            nudge("change", c.pk, c.requested_at, services.reviewers(), c.event,
                  gettext_lazy("The change to “%(title)s” (%(church)s) has been waiting for your answer for %(days)s days."))
        for e in Event.objects.filter(status__in=SLOT_STATUSES, flyer_status=FlyerStatus.PENDING, date__gte=today):
            flyer = e.latest_flyer
            if flyer and flyer.uploaded_at <= old:
                nudge("flyer", flyer.pk, flyer.uploaded_at, services.reviewers(), e,
                      gettext_lazy("The flyer for “%(title)s” (%(church)s) has been waiting for your OK for %(days)s days."))
        S = TeamRequest.Status
        for r in TeamRequest.objects.filter(status__in=[S.WAITING, S.FORM_SENT, S.FORM_BACK], updated_at__lte=old,
                                            event__status=EventStatus.APPROVED,
                                            event__date__gte=today).select_related("event__church"):
            if r.status == S.FORM_SENT:
                users = services.church_users(r.event.church)
                text = gettext_lazy("The sponsorship form for “%(title)s” has been waiting for you for %(days)s days.")
            elif r.kind == TeamRequest.Kind.MEDIA:
                answered = r.replies.exclude(available=None).values_list("user_id", flat=True)
                users = services.or_reviewers(services.media_team()).exclude(pk__in=answered)
                text = gettext_lazy("“%(title)s” (%(church)s) is still waiting for the media team. Can you go?")
            else:
                users = services.or_reviewers(services.funds_team())
                text = gettext_lazy("“%(title)s” (%(church)s) has been waiting for an answer about its funds for %(days)s days.")
            nudge("team", r.pk, r.updated_at, users, r.event, text)
        return count

    def once(self, key):
        _obj, created = ReminderLog.objects.get_or_create(key=key)
        return created

    def quarter_reminders(self, site):
        today = timezone.localdate()
        period = submission_period(today).next()
        days = (period.deadline - today).days
        if days not in DEADLINE_DAYS:
            return 0
        sent = 0
        for church in Church.objects.filter(is_active=True):
            events = Event.objects.filter(church=church, date__gte=period.start, date__lte=period.end)
            nothing_sent = not events.filter(status__in=SLOT_STATUSES).exists()
            drafts = events.filter(status__in=[EventStatus.DRAFT, EventStatus.CHANGES]).count()
            if not (nothing_sent or drafts):
                continue
            if not self.once(f"period:{period.query}:{church.pk}:{days}"):
                continue
            deadline = services.fmt_date(period.deadline)

            def text():
                lines = [_("Reminder for %(church)s: events for %(q)s must be sent by %(d)s.")
                         % {"church": church, "q": period.label, "d": deadline}]
                if nothing_sent:
                    lines.append(_("Your church has not sent any events yet."))
                if drafts:
                    lines.append(_("You have %(n)s event(s) still in draft — remember to press “Send for approval”.")
                                 % {"n": drafts})
                return "\n".join(lines)

            es, en = both(text)
            subject = both(lambda: _("Reminder: events due %(d)s") % {"d": deadline})
            sent += self.tell(services.church_users(church), subject, es, en, site)
        return sent

    def flyer_reminders(self, site):
        today = timezone.localdate()
        sent = 0
        events = Event.objects.filter(status__in=SLOT_STATUSES, date__gt=today).filter(
            Q(flyer_status=FlyerStatus.NONE, flyer_plan=FlyerPlan.OWN) | Q(flyer_status=FlyerStatus.DESIGNER)).select_related("church")
        for event in events:
            if today == event.flyer_due_date:
                kind = "due"
            elif today == event.flyer_final_date:
                kind = "final"
            else:
                continue
            if not self.once(f"flyer:{event.pk}:{kind}:{event.date}"):
                continue
            params = {"title": event.title, "date": services.fmt_date(event.date)}

            def text():
                if kind == "due":
                    return _("The flyer for “%(title)s” (%(date)s) is due today. Please upload it in the app.") % params
                return _("LAST DAY: the flyer for “%(title)s” (%(date)s) must be uploaded today.") % params

            es, en = both(text)
            subject = both(lambda: _("Flyer reminder: %(title)s") % params)
            users = (services.or_reviewers(services.designers()) if event.flyer_status == FlyerStatus.DESIGNER
                     else services.church_users(event.church))
            sent += self.tell(users, subject, es, en, site, event)
        return sent

    def baptizer_reminders(self, site):
        """Two days before, remind the person who baptizes."""
        today = timezone.localdate()
        sent = 0
        for event in Event.objects.filter(status=EventStatus.APPROVED, baptizer__isnull=False, date__gt=today,
                                          date__lte=today + datetime.timedelta(days=2)).select_related("church", "baptizer"):
            if not event.baptizer.is_active or not self.once(f"baptizer:{event.pk}:{event.baptizer_id}:{event.date}"):
                continue
            params = {"title": event.title, "date": services.fmt_date(event.date), "church": event.church,
                      "time": services.fmt_time(event.start_time), "place": event.location}
            es, en = both(lambda: _("Reminder: you're the baptizer at “%(title)s” (%(church)s) on %(date)s at %(time)s. "
                                    "Place: %(place)s") % params)
            subject = both(lambda: _("You baptize at: %(title)s") % params)
            sent += self.tell([event.baptizer], subject, es, en, site, event)
        return sent

    def report_reminders(self, site):
        """The day after an event, and again a week later, if the post-event report hasn't been sent."""
        today = timezone.localdate()
        sent = 0
        for days in (1, 7):
            day = today - datetime.timedelta(days=days)
            events = Event.objects.filter(status=EventStatus.APPROVED, date=day).exclude(
                report__status=EventReport.Status.SUBMITTED).select_related("church")
            for event in events:
                if not self.once(f"report:{event.pk}:{days}"):
                    continue
                params = {"title": event.title, "date": services.fmt_date(event.date)}
                es, en = both(lambda: _("Please send the post-event report for “%(title)s” (%(date)s): attendance, "
                                        "invites, cost, the fragrance and photos.") % params)
                subject = both(lambda: _("Post-event report: %(title)s") % params)
                sent += self.tell(services.church_users(event.church), subject, es, en, site, event)
        return sent
