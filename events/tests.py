import datetime
import shutil
import tempfile

from django.core.files.uploadedfile import SimpleUploadedFile
from django.utils import translation
from django.test import TestCase, override_settings
from django.urls import reverse
from django.utils import timezone

from accounts.models import Role, User

from . import services
from .models import (
    RESULT_FIELDS, BlockedDate, ChangeRequest, Church, Event, EventReport, EventStatus, EventTemplate, EventType, ExternalCalendar, FlyerStatus,
    Notification, PushDevice, Question, SiteSettings,
)

MEDIA = tempfile.mkdtemp()


def _png():
    import io

    from PIL import Image

    out = io.BytesIO()
    Image.new("RGB", (40, 60), (30, 58, 138)).save(out, "PNG")
    return out.getvalue()


PNG = _png()


@override_settings(MEDIA_ROOT=MEDIA, SECURE_PROXY_SSL_HEADER=None, SESSION_COOKIE_SECURE=False,
                   CSRF_COOKIE_SECURE=False, PASSWORD_HASHERS=["django.contrib.auth.hashers.MD5PasswordHasher"])
class Base(TestCase):
    @classmethod
    def tearDownClass(cls):
        super().tearDownClass()
        shutil.rmtree(MEDIA, ignore_errors=True)

    def setUp(self):
        SiteSettings.clear_cache()
        from django.core.cache import cache

        cache.clear()
        cache.set("calendar-sync", 1)  # no background downloads while testing; tests call sync themselves
        self.santiago = Church.objects.create(name="Santiago")
        self.vega = Church.objects.create(name="La Vega")
        self.moca = Church.objects.create(name="Moca")
        self.type = EventType.objects.create(name_es="Seminario", name_en="Seminar")
        self.rep = self.make("rep", Role.CHURCH_REP, self.santiago)
        self.leader_vega = self.make("leader", Role.CHURCH_LEADER, self.vega)
        self.rep_moca = self.make("moca", Role.CHURCH_REP, self.moca)
        self.regional = self.make("regional", Role.REGIONAL_REP, admin=True)
        self.overseer = self.make("overseer", Role.OVERSEER)
        self.designer = self.make("designer", Role.DESIGNER)
        self.day = timezone.localdate() + datetime.timedelta(days=40)

    def make(self, username, role, church=None, admin=False):
        return User.objects.create_user(username=username, password="pass12345!", role=role, church=church,
                                        is_app_admin=admin, first_name=username)

    def event(self, church, user, date=None, submit=False):
        e = Event.objects.create(
            church=church, title=f"Event {church}", event_type=self.type, date=date or self.day,
            start_time=datetime.time(18), location="Here", description="x", contact_name="c",
            contact_phone="1", created_by=user,
        )
        if submit:
            services.submit_event(e, user)
        return e


class DailyLimitTests(Base):
    def test_third_event_on_same_day_is_blocked(self):
        self.event(self.santiago, self.rep, submit=True)
        self.event(self.vega, self.leader_vega, submit=True)
        third = self.event(self.moca, self.rep_moca)
        with self.assertRaises(services.DayFull):
            services.submit_event(third, self.rep_moca)
        third.refresh_from_db()
        self.assertEqual(third.status, EventStatus.DRAFT)

    def test_exception_request_then_reviewer_override(self):
        self.event(self.santiago, self.rep, submit=True)
        self.event(self.vega, self.leader_vega, submit=True)
        third = self.event(self.moca, self.rep_moca)
        services.submit_event(third, self.rep_moca, exception_reason="Visiting preacher")
        self.assertTrue(third.exception_requested)
        with self.assertRaises(services.DayFull):
            services.review_event(third, self.regional, "approve")
        services.review_event(third, self.regional, "approve", override=True)
        third.refresh_from_db()
        self.assertEqual(third.status, EventStatus.APPROVED)
        self.assertTrue(third.limit_override)
        self.assertEqual(third.override_by, self.regional)

    def test_drafts_and_declined_do_not_take_a_spot(self):
        self.event(self.santiago, self.rep)  # draft
        declined = self.event(self.vega, self.leader_vega, submit=True)
        services.review_event(declined, self.overseer, "decline", "no")
        self.event(self.moca, self.rep_moca, submit=True)
        self.assertFalse(services.day_is_full(self.day))

    def test_limit_is_a_setting(self):
        s = SiteSettings.load()
        s.max_events_per_day = 1
        s.save()
        self.event(self.santiago, self.rep, submit=True)
        with self.assertRaises(services.DayFull):
            services.submit_event(self.event(self.vega, self.leader_vega), self.leader_vega)


class WorkflowTests(Base):
    def test_church_leader_or_rep_can_submit_and_reviewers_are_notified(self):
        e = self.event(self.vega, self.leader_vega, submit=True)
        self.assertEqual(e.status, EventStatus.SUBMITTED)
        notified = set(Notification.objects.filter(event=e).values_list("user__username", flat=True))
        self.assertEqual(notified, {"regional", "overseer"})

    def test_either_reviewer_can_approve(self):
        a = self.event(self.santiago, self.rep, submit=True)
        b = self.event(self.vega, self.leader_vega, date=self.day + datetime.timedelta(days=1), submit=True)
        services.review_event(a, self.regional, "approve")
        services.review_event(b, self.overseer, "approve")
        self.assertEqual(Event.objects.filter(status=EventStatus.APPROVED).count(), 2)

    def test_church_cannot_approve(self):
        e = self.event(self.santiago, self.rep, submit=True)
        with self.assertRaises(services.NotAllowed):
            services.review_event(e, self.rep, "approve")

    def test_late_submission_is_flagged(self):
        e = self.event(self.santiago, self.rep)
        q = e.quarter
        q.submission_deadline = timezone.localdate() - datetime.timedelta(days=1)
        q.save()
        services.submit_event(e, self.rep)
        self.assertTrue(e.is_late)

    def test_reviewer_moving_date_needs_no_reapproval(self):
        e = self.event(self.santiago, self.rep, submit=True)
        services.review_event(e, self.regional, "approve")
        old = {"date": e.date, "start_time": e.start_time, "location": e.location}
        e.date = e.date + datetime.timedelta(days=3)
        services.reviewer_update(e, self.overseer, old)
        e.refresh_from_db()
        self.assertEqual(e.status, EventStatus.APPROVED)
        self.assertTrue(Notification.objects.filter(user=self.rep, event=e, text_en__contains="updated").exists())

    def test_church_change_request_flow(self):
        e = self.event(self.santiago, self.rep, submit=True)
        services.review_event(e, self.regional, "approve")
        new_date = self.day + datetime.timedelta(days=5)
        services.request_change(e, self.rep, ChangeRequest(new_date=new_date, reason="Rain"))
        e.refresh_from_db()
        self.assertEqual(e.date, self.day)  # unchanged until approved
        self.assertTrue(Notification.objects.filter(user=self.overseer, text_en__contains="asks to change").exists())
        services.decide_change(e.pending_change, self.overseer, approve=True)
        e.refresh_from_db()
        self.assertEqual(e.date, new_date)
        self.assertEqual(e.status, EventStatus.APPROVED)


class FlyerTests(Base):
    def upload(self, event, user):
        return services.upload_flyer(event, user, SimpleUploadedFile("flyer.png", PNG, content_type="image/png"))

    def test_overseer_sends_to_designer_then_gives_final_ok(self):
        e = self.event(self.santiago, self.rep, submit=True)
        self.upload(e, self.rep)
        self.assertEqual(e.flyer_status, FlyerStatus.PENDING)
        services.review_flyer(e, self.overseer, approve=False, notes="Fix the date")
        self.assertEqual(e.flyer_status, FlyerStatus.DESIGNER)
        self.assertTrue(Notification.objects.filter(user=self.designer, event=e).exists())
        self.upload(e, self.designer)
        self.assertEqual(e.flyer_status, FlyerStatus.PENDING)
        self.assertEqual(e.latest_flyer.version, 2)
        services.review_flyer(e, self.overseer, approve=True)
        self.assertEqual(e.flyer_status, FlyerStatus.APPROVED)

    def test_designer_fix_auto_approved_when_setting_on(self):
        s = SiteSettings.load()
        s.auto_approve_designer_flyers = True
        s.save()
        e = self.event(self.santiago, self.rep, submit=True)
        self.upload(e, self.rep)
        services.review_flyer(e, self.overseer, approve=False, notes="Fix")
        self.upload(e, self.designer)
        self.assertEqual(e.flyer_status, FlyerStatus.APPROVED)

    def test_regional_rep_or_overseer_review_flyers(self):
        e = self.event(self.santiago, self.rep, submit=True)
        self.upload(e, self.rep)
        self.assertTrue(Notification.objects.filter(user=self.regional, text_en__contains="New flyer").exists())
        for user in (self.rep, self.designer):
            with self.assertRaises(services.NotAllowed):
                services.review_flyer(e, user, approve=True)
        services.review_flyer(e, self.regional, approve=True)
        self.assertEqual(e.flyer_status, FlyerStatus.APPROVED)

    def test_flyer_alerts(self):
        e = self.event(self.santiago, self.rep, date=timezone.localdate() + datetime.timedelta(days=10),
                       submit=True)
        self.assertEqual(e.flyer_alert, "due")
        e.date = timezone.localdate() + datetime.timedelta(days=5)
        self.assertEqual(e.flyer_alert, "overdue")

    def test_private_flyer_is_not_public(self):
        e = self.event(self.santiago, self.rep, submit=True)
        f = self.upload(e, self.rep)
        self.assertEqual(self.client.get(reverse("events:flyer_file", args=[f.pk])).status_code, 404)
        self.client.force_login(self.rep_moca)
        self.assertEqual(self.client.get(reverse("events:flyer_file", args=[f.pk])).status_code, 404)
        self.client.force_login(self.rep)
        self.assertEqual(self.client.get(reverse("events:flyer_file", args=[f.pk])).status_code, 200)


class PageTests(Base):
    """Every page opens for every role, in both languages, and church users only see their church."""

    def test_pages_render_for_each_role(self):
        e = self.event(self.santiago, self.rep, submit=True)
        services.upload_flyer(e, self.rep, SimpleUploadedFile("f.png", PNG))
        pages = ["events:home", "events:list", "events:calendar", "events:notifications", "profile"]
        for user in (self.rep, self.leader_vega, self.regional, self.overseer, self.designer):
            self.client.force_login(user)
            for lang in ("es", "en"):
                user.language = lang
                user.save()
                for name in pages:
                    self.assertEqual(self.client.get(reverse(name)).status_code, 200, (user, name))
        self.client.force_login(self.regional)
        for name in ("events:create", "events:results", "events:settings", "users", "events:templates",
                     "events:calendars", "events:external_new", "events:type_new", "user_new",
                     "events:report_excel", "events:report_pdf"):
            self.assertEqual(self.client.get(reverse(name)).status_code, 200, name)
        self.assertEqual(self.client.get(reverse("events:detail", args=[e.pk])).status_code, 200)
        for old in ("/review/", "/region/", "/reports/", "/post-reports/", "/designer/"):
            self.assertEqual(self.client.get(old, follow=True).status_code, 200, old)

    def test_church_user_cannot_open_other_church_event(self):
        e = self.event(self.santiago, self.rep, submit=True)
        self.client.force_login(self.leader_vega)
        self.assertEqual(self.client.get(reverse("events:detail", args=[e.pk])).status_code, 403)
        for name in ("events:list", "events:results"):
            self.assertNotContains(self.client.get(reverse(name), {"on": self.day.isoformat()}), e.title)
        self.assertEqual(self.client.get(reverse("events:settings")).status_code, 403)
        self.assertEqual(self.client.get(reverse("users")).status_code, 403)

    def test_public_event_hides_contact_phone(self):
        e = self.event(self.santiago, self.rep, submit=True)
        e.contact_phone = "809-555-7777"
        e.save()
        services.review_event(e, self.regional, "approve")
        resp = self.client.get(reverse("events:public_event", args=[e.pk]))
        self.assertContains(resp, e.title)
        self.assertNotContains(resp, "809-555-7777")

    def test_public_calendar_shows_only_approved(self):
        a = self.event(self.santiago, self.rep, submit=True)
        services.review_event(a, self.regional, "approve")
        b = self.event(self.vega, self.leader_vega, submit=True)
        b.title = "Secret pending"
        b.save()
        resp = self.client.get(reverse("events:public_calendar"), {"y": self.day.year, "m": self.day.month})
        self.assertContains(resp, a.title)
        self.assertNotContains(resp, "Secret pending")

    def test_create_and_submit_through_the_form(self):
        self.client.force_login(self.rep)
        resp = self.client.post(reverse("events:create"), {
            "title": "Culto", "event_type": self.type.pk, "date": self.day.isoformat(), "start_time": "18:00",
            "location": "Templo", "description": "x", "contact_name": "Ana", "contact_phone": "809",
        })
        e = Event.objects.get(title="Culto")
        self.assertEqual(e.church, self.santiago)
        self.assertRedirects(resp, reverse("events:detail", args=[e.pk]))
        self.client.post(reverse("events:submit", args=[e.pk]))
        e.refresh_from_db()
        self.assertEqual(e.status, EventStatus.SUBMITTED)

    def test_admin_creates_user(self):
        self.client.force_login(self.regional)
        resp = self.client.post(reverse("user_new"), {
            "first_name": "Maria", "username": "maria", "role": Role.CHURCH_REP, "church": self.moca.pk,
            "language": "es", "is_active": "on", "password": "una-clave-segura",
        })
        self.assertRedirects(resp, reverse("users"))
        self.assertTrue(User.objects.get(username="maria").check_password("una-clave-segura"))

    def test_church_role_requires_church(self):
        self.client.force_login(self.regional)
        resp = self.client.post(reverse("user_new"), {
            "first_name": "X", "username": "x", "role": Role.CHURCH_REP, "language": "es",
            "is_active": "on", "password": "una-clave-segura",
        })
        self.assertEqual(resp.status_code, 200)
        self.assertFalse(User.objects.filter(username="x").exists())


class EmailTests(Base):
    def turn_on(self, **extra):
        s = SiteSettings.load()
        s.email_enabled = True
        s.email_from = "regional@example.com"
        for k, v in extra.items():
            setattr(s, k, v)
        s.save()

    def test_email_is_off_by_default(self):
        from django.core import mail
        from django.core.management import call_command

        self.rep.email = "rep@example.com"
        self.rep.save()
        self.event(self.santiago, self.rep, submit=True)
        call_command("send_reminders", stdout=open("/dev/null", "w"))
        self.assertEqual(len(mail.outbox), 0)

    def test_notifications_are_emailed_in_each_persons_language(self):
        from django.core import mail

        self.turn_on(email_notifications=True)
        self.regional.email, self.regional.language = "r@example.com", "en"
        self.regional.save()
        self.overseer.email, self.overseer.language = "o@example.com", "es"
        self.overseer.save()
        with self.captureOnCommitCallbacks(execute=True):
            self.event(self.santiago, self.rep, submit=True)
        bodies = {m.to[0]: m.body for m in mail.outbox}
        self.assertIn("sent", bodies["r@example.com"])
        self.assertIn("envió", bodies["o@example.com"])

    def test_quarter_deadline_reminder_sent_once(self):
        from django.core import mail
        from django.core.management import call_command

        from .models import Quarter

        self.turn_on()
        self.rep.email = "rep@example.com"
        self.rep.save()
        q = Quarter.current().next()
        q.submission_deadline = timezone.localdate() + datetime.timedelta(days=7)
        q.save()
        call_command("send_reminders", stdout=open("/dev/null", "w"))
        call_command("send_reminders", stdout=open("/dev/null", "w"))
        self.assertEqual([m.to for m in mail.outbox], [["rep@example.com"]])
        self.assertIn("Santiago", mail.outbox[0].body)

    def test_flyer_due_reminder(self):
        from django.core import mail
        from django.core.management import call_command

        self.turn_on()
        self.rep.email = "rep@example.com"
        self.rep.save()
        self.event(self.santiago, self.rep, date=timezone.localdate() + datetime.timedelta(days=14), submit=True)
        call_command("send_reminders", stdout=open("/dev/null", "w"))
        self.assertEqual(len(mail.outbox), 1)
        self.assertIn("flyer", mail.outbox[0].body.lower())

    def test_email_settings_page_keeps_saved_password(self):
        self.turn_on(smtp_password="secret-app-pass")
        self.client.force_login(self.regional)
        resp = self.client.post(reverse("events:email_settings"), {
            "email_enabled": "on", "email_from": "regional@example.com", "smtp_host": "smtp.gmail.com",
            "smtp_port": 587, "email_reminders": "on",
        })
        self.assertEqual(resp.status_code, 302)
        self.assertEqual(SiteSettings.load().smtp_password, "secret-app-pass")
        self.assertNotContains(self.client.get(reverse("events:email_settings")), "secret-app-pass")


class PostEventReportTests(Base):
    def past_event(self):
        e = self.event(self.santiago, self.rep, submit=True)
        services.review_event(e, self.regional, "approve")
        Event.objects.filter(pk=e.pk).update(date=timezone.localdate() - datetime.timedelta(days=1))
        e.refresh_from_db()
        return e

    def post(self, e, **extra):
        data = {"members_attended": 40, "supporters_attended": 12, "supporting_churches": [self.vega.pk],
                "members_supporting": 8, "fruits": 3, "bible_studies": 5, "invites": 25, "cost": "3500.00",
                "fragrance": "A family accepted a Bible study", **extra}
        return self.client.post(reverse("events:report_edit", args=[e.pk]), data)

    def test_church_submits_report_with_photos_and_reviewers_are_notified(self):
        self.type.result_fields = [name for name, _label in RESULT_FIELDS]
        self.type.save()
        e = self.past_event()
        self.client.force_login(self.rep)
        photos = [SimpleUploadedFile(f"p{i}.jpg", PNG, content_type="image/jpeg") for i in range(2)]
        resp = self.post(e, submit="1", photos=photos)
        self.assertRedirects(resp, reverse("events:detail", args=[e.pk]))
        r = e.report
        self.assertEqual(r.status, "submitted")
        self.assertEqual(r.total_attendance, 52)
        self.assertEqual(r.photos.count(), 2)
        self.assertEqual(list(r.supporting_churches.all()), [self.vega])
        self.assertEqual((r.members_supporting, r.fruits, r.bible_studies), (8, 3, 5))
        self.assertEqual(r.fragrance, "A family accepted a Bible study")
        for user in (self.regional, self.overseer):
            self.assertTrue(Notification.objects.filter(user=user, text_en__contains="sent the report").exists())
        # Locked after sending.
        self.assertRedirects(self.client.get(reverse("events:report_edit", args=[e.pk])),
                             reverse("events:detail", args=[e.pk]))

    def test_save_draft_then_reviewer_returns_for_corrections(self):
        e = self.past_event()
        self.client.force_login(self.rep)
        self.post(e, save="1")
        self.assertEqual(e.report.status, "draft")
        self.post(e, submit="1")
        e.report.refresh_from_db()
        self.client.force_login(self.overseer)
        self.client.post(reverse("events:report_return", args=[e.pk]), {"comment": "Fix the count"})
        e.report.refresh_from_db()
        self.assertEqual(e.report.status, "draft")
        self.assertTrue(Notification.objects.filter(user=self.rep, text_en__contains="corrections").exists())

    def test_no_report_before_event_or_for_other_church(self):
        future = self.event(self.santiago, self.rep, submit=True)
        services.review_event(future, self.regional, "approve")
        self.client.force_login(self.rep)
        self.assertEqual(self.client.get(reverse("events:report_edit", args=[future.pk])).status_code, 403)
        past = self.past_event()
        self.client.force_login(self.leader_vega)
        self.assertEqual(self.client.get(reverse("events:report_edit", args=[past.pk])).status_code, 403)

    def test_pages_and_excel_include_reports(self):
        e = self.past_event()
        self.client.force_login(self.rep)
        self.post(e, submit="1", photos=[SimpleUploadedFile("p.jpg", PNG)])
        photo = e.report.photos.get()
        self.assertEqual(self.client.get(reverse("events:results")).status_code, 200)
        self.assertEqual(self.client.get(reverse("events:report_photo", args=[photo.pk])).status_code, 200)
        self.client.force_login(self.rep_moca)
        self.assertEqual(self.client.get(reverse("events:report_photo", args=[photo.pk])).status_code, 404)
        self.client.force_login(self.regional)
        resp = self.client.get(reverse("events:results"), {"span": "quarter", "on": e.date.isoformat()})
        self.assertContains(resp, e.title)
        self.assertEqual(self.client.get(reverse("events:detail", args=[e.pk])).status_code, 200)
        from io import BytesIO

        from openpyxl import load_workbook

        resp = self.client.get(reverse("events:report_excel"), {"span": "quarter", "on": e.date.isoformat()})
        wb = load_workbook(BytesIO(resp.content))
        sheet = wb.worksheets[1]
        self.assertEqual(sheet.cell(row=2, column=6).value, 40)

    def test_basic_report_for_non_bible_social_events(self):
        cleanup = EventType.objects.create(name_es="Jornada de limpieza", name_en="Cleanup")
        e = self.past_event()
        Event.objects.filter(pk=e.pk).update(event_type=cleanup)
        self.client.force_login(self.rep)
        resp = self.client.get(reverse("events:report_edit", args=[e.pk]))
        self.assertNotContains(resp, 'name="fruits"')
        self.assertNotContains(resp, 'name="members_supporting"')
        self.assertContains(resp, 'name="invites"')
        self.assertContains(resp, 'name="fragrance"')
        self.post(e, submit="1")
        r = EventReport.objects.get(event=e)
        self.assertEqual((r.members_attended, r.invites, r.fruits), (40, 25, 0))

    def test_report_reminder_email(self):
        from django.core import mail
        from django.core.management import call_command

        s = SiteSettings.load()
        s.email_enabled, s.email_from = True, "r@example.com"
        s.save()
        self.rep.email = "rep@example.com"
        self.rep.save()
        self.past_event()
        call_command("send_reminders", stdout=open("/dev/null", "w"))
        self.assertTrue(any("report" in m.subject.lower() or "informe" in m.subject.lower() for m in mail.outbox))


class CalendarSlideshowTests(Base):
    def approved(self, church, user, days):
        e = self.event(church, user, date=timezone.localdate() + datetime.timedelta(days=days), submit=True)
        services.review_event(e, self.regional, "approve")
        return e

    def test_public_calendar_shows_upcoming_slides_with_whatsapp_invite(self):
        soon = self.approved(self.santiago, self.rep, 1)
        soon.title = "Culto de jóvenes"
        soon.save()
        later = self.approved(self.vega, self.leader_vega, 30)
        later.title = "Far away event"
        later.save()
        pending = self.event(self.moca, self.rep_moca, date=timezone.localdate() + datetime.timedelta(days=2),
                             submit=True)
        pending.title = "Not approved yet"
        pending.save()
        resp = self.client.get(reverse("events:public_calendar"))
        slides = resp.context["slides"]
        self.assertEqual([s["event"] for s in slides], [soon])
        self.assertContains(resp, "https://wa.me/?text=")
        self.assertIn("Culto", slides[0]["whatsapp"])
        self.assertIn(f"/public/event/{soon.pk}/", slides[0]["link"])

    def test_approved_flyer_shows_on_slide(self):
        e = self.approved(self.santiago, self.rep, 1)
        f = services.upload_flyer(e, self.rep, SimpleUploadedFile("f.png", PNG))
        services.review_flyer(e, self.overseer, approve=True)
        resp = self.client.get(reverse("events:public_calendar"))
        self.assertContains(resp, reverse("events:flyer_file", args=[f.pk]))
        self.client.force_login(self.rep_moca)
        self.assertEqual(self.client.get(reverse("events:calendar")).status_code, 200)


class HardeningTests(Base):
    def test_login_locks_after_too_many_wrong_passwords(self):
        url = reverse("login")
        for _ in range(5):
            self.client.post(url, {"username": "rep", "password": "wrong"})
        resp = self.client.post(url, {"username": "rep", "password": "pass12345!"})
        self.assertContains(resp, "15")  # "wait 15 minutes"
        self.assertNotIn("_auth_user_id", self.client.session)

    def test_correct_password_resets_the_count(self):
        url = reverse("login")
        for _ in range(4):
            self.client.post(url, {"username": "rep", "password": "wrong"})
        self.client.post(url, {"username": "rep", "password": "pass12345!"})
        self.assertIn("_auth_user_id", self.client.session)

    def test_exception_does_not_follow_event_to_a_new_full_day(self):
        self.event(self.santiago, self.rep, submit=True)
        self.event(self.vega, self.leader_vega, submit=True)
        third = self.event(self.moca, self.rep_moca)
        services.submit_event(third, self.rep_moca, exception_reason="Guest preacher")
        services.review_event(third, self.regional, "approve", override=True)
        services.review_event(third, self.regional, "changes", "move it")
        # The church moves it to another day that is also full.
        other_day = self.day + datetime.timedelta(days=1)
        self.event(self.santiago, self.rep, date=other_day, submit=True)
        self.event(self.vega, self.leader_vega, date=other_day, submit=True)
        old = {"date": third.date, "start_time": third.start_time, "location": third.location}
        third.date = other_day
        services.church_update(third, self.rep_moca, old)
        self.assertFalse(third.limit_override)
        with self.assertRaises(services.DayFull):
            services.submit_event(third, self.rep_moca)

    def test_day_check_hides_other_churches_pending_titles(self):
        e = self.event(self.santiago, self.rep, submit=True)
        e.title = "Secret retreat"
        e.save()
        self.client.force_login(self.rep_moca)
        data = self.client.get(reverse("events:day_check"), {"date": self.day.isoformat()}).json()
        self.assertEqual(data["count"], 1)
        self.assertNotIn("Secret retreat", str(data))
        self.client.force_login(self.rep)
        self.assertIn("Secret retreat", str(self.client.get(reverse("events:day_check"),
                                                            {"date": self.day.isoformat()}).json()))

    def test_flyer_gets_a_small_preview_and_fake_images_are_rejected(self):
        from PIL import Image
        import io

        big = io.BytesIO()
        Image.new("RGB", (3000, 4000), "white").save(big, "JPEG")
        e = self.event(self.santiago, self.rep, submit=True)
        self.client.force_login(self.rep)
        self.client.post(reverse("events:flyer_upload", args=[e.pk]),
                         {"file": SimpleUploadedFile("flyer.jpg", big.getvalue())})
        flyer = e.flyers.get()
        with Image.open(flyer.preview.open("rb")) as img:
            self.assertLessEqual(max(img.size), 1400)
        resp = self.client.get(reverse("events:flyer_file", args=[flyer.pk]), {"v": "preview"})
        self.assertEqual(resp.status_code, 200)
        self.client.post(reverse("events:flyer_upload", args=[e.pk]),
                         {"file": SimpleUploadedFile("evil.png", b"<html>not a picture</html>")})
        self.assertEqual(e.flyers.count(), 1)

    def test_secret_key_placeholder_is_refused(self):
        import os
        from unittest import mock

        from django.core.exceptions import ImproperlyConfigured

        from config import settings as conf

        with mock.patch.dict(os.environ, {"SECRET_KEY": "change-me"}):
            with self.assertRaises(ImproperlyConfigured):
                conf._load_secret_key()

    def test_tech_admin_is_off_by_default(self):
        self.assertEqual(self.client.get("/tech-admin/").status_code, 404)


@override_settings(SECURE_PROXY_SSL_HEADER=None, SESSION_COOKIE_SECURE=False, CSRF_COOKIE_SECURE=False)
class FirstRunSetupTests(TestCase):
    def setUp(self):
        from accounts import setup as first_run

        first_run._users_exist = False
        (first_run.settings.DATA_DIR / first_run.CODE_FILE).unlink(missing_ok=True)

    def test_setup_needs_the_code_then_creates_the_admin(self):
        from accounts import setup as first_run

        self.assertRedirects(self.client.get("/"), reverse("setup"))
        code = first_run.setup_code()
        data = {"first_name": "Tech", "username": "admin", "password1": "una-clave-muy-larga",
                "password2": "una-clave-muy-larga"}
        self.client.post(reverse("setup"), {**data, "code": "WRONG"})
        self.assertFalse(User.objects.exists())
        resp = self.client.post(reverse("setup"), {**data, "code": code.lower()})
        self.assertRedirects(resp, reverse("users"))
        admin = User.objects.get(username="admin")
        self.assertTrue(admin.is_superuser and admin.can_manage)
        self.assertFalse((first_run.settings.DATA_DIR / first_run.CODE_FILE).exists())
        self.assertRedirects(self.client.get(reverse("setup")), reverse("login"), fetch_redirect_response=False)

    def test_health_check_works_before_setup(self):
        self.assertEqual(self.client.get("/healthz").status_code, 200)


class CalendarFeedTests(Base):
    def test_feed_has_only_approved_events_with_links(self):
        a = self.event(self.santiago, self.rep, submit=True)
        a.title = "Noche mexicana, con tacos; y música"
        a.save()
        services.review_event(a, self.regional, "approve")
        b = self.event(self.vega, self.leader_vega, submit=True)
        b.title = "Pending one"
        b.save()
        resp = self.client.get(reverse("calendar_feed"))
        self.assertEqual(resp["Content-Type"], "text/calendar; charset=utf-8")
        body = resp.content.decode()
        self.assertIn("BEGIN:VCALENDAR", body)
        self.assertIn(r"SUMMARY:Noche mexicana\, con tacos\; y música", body)
        self.assertIn(f"UID:event-{a.pk}@", body)
        self.assertNotIn("Pending one", body)
        self.assertTrue(all(len(line.encode()) <= 75 for line in body.split("\r\n")))
        # One church only.
        self.assertNotIn("Noche", self.client.get(reverse("calendar_feed"), {"church": self.vega.pk}).content.decode())

    @override_settings(APP_URL="https://zima.example.ts.net")
    def test_subscribe_buttons_use_the_app_address(self):
        resp = self.client.get(reverse("events:public_calendar"))
        self.assertContains(resp, "webcal://zima.example.ts.net/calendar.ics")
        self.assertContains(resp, "calendar.google.com/calendar/render?cid=webcal%3A%2F%2Fzima.example.ts.net")


class CopyEventTests(Base):
    def test_copy_event_with_same_flyer(self):
        src = self.event(self.santiago, self.rep, submit=True)
        src.title = "Noche mexicana"
        src.save()
        services.upload_flyer(src, self.rep, SimpleUploadedFile("mex.png", PNG))
        services.review_flyer(src, self.overseer, approve=True)
        self.client.force_login(self.rep)
        page = self.client.get(reverse("events:create"), {"copy": src.pk})
        self.assertContains(page, 'value="Noche mexicana"')
        self.assertContains(page, 'name="reuse_flyer"')
        new_date = self.day + datetime.timedelta(days=30)
        resp = self.client.post(reverse("events:create"), {
            "copy": src.pk, "reuse_flyer": "1", "title": "Noche mexicana", "event_type": self.type.pk,
            "date": new_date.isoformat(), "start_time": "18:00", "location": "Here", "description": "x",
            "contact_name": "c", "contact_phone": "1",
        })
        new = Event.objects.exclude(pk=src.pk).get(title="Noche mexicana")
        self.assertRedirects(resp, reverse("events:detail", args=[new.pk]))
        self.assertEqual(new.status, EventStatus.DRAFT)
        self.assertEqual(new.flyers.count(), 1)
        self.assertEqual(new.flyer_status, FlyerStatus.PENDING)  # reviewed again
        self.assertEqual(src.flyers.count(), 1)

    def test_cannot_copy_another_churchs_event(self):
        src = self.event(self.vega, self.leader_vega, submit=True)
        src.title = "Vega only"
        src.save()
        self.client.force_login(self.rep)
        self.assertNotContains(self.client.get(reverse("events:create"), {"copy": src.pk}), "Vega only")


class LookAndAppTests(Base):
    def test_tv_manifest_service_worker_and_icons(self):
        self.assertEqual(self.client.get(reverse("events:tv")).status_code, 200)
        m = self.client.get(reverse("manifest")).json()
        self.assertEqual(m["display"], "standalone")
        sw = self.client.get(reverse("service_worker"))
        self.assertEqual(sw["Content-Type"], "application/javascript")
        icon = self.client.get(reverse("app_icon", args=[192]))
        self.assertEqual(icon["Content-Type"], "image/png")
        self.assertEqual(self.client.get(reverse("offline")).status_code, 200)

    def test_admin_sets_name_logo_and_color(self):
        self.client.force_login(self.regional)
        resp = self.client.post(reverse("events:look_settings"), {
            "app_name": "Eventos Región Norte", "brand_color": "#7c3aed",
            "logo": SimpleUploadedFile("logo.png", PNG),
        })
        self.assertEqual(resp.status_code, 302)
        page = self.client.get(reverse("events:home"))
        self.assertContains(page, "Eventos Región Norte")
        self.assertContains(page, "--brand: #7c3aed")
        self.assertEqual(self.client.get(reverse("brand_logo")).status_code, 200)
        self.assertEqual(self.client.get(reverse("app_icon", args=[512]))["Content-Type"], "image/png")
        self.assertEqual(self.client.get(reverse("manifest")).json()["name"], "Eventos Región Norte")


class TeamRequestTests(Base):
    """What happens after approval when an event asks for the designer, the media team or funds."""

    def setUp(self):
        super().setUp()
        self.media1 = self.make("media1", Role.MEDIA)
        self.media2 = self.make("media2", Role.MEDIA)
        self.funds = self.make("funds", Role.FUNDS)

    def needy(self, **extra):
        e = self.event(self.santiago, self.rep)
        for k, v in extra.items():
            setattr(e, k, v)
        e.save()
        services.submit_event(e, self.rep)
        return e

    def got(self, user, text):
        return Notification.objects.filter(user=user, text_en__contains=text).exists()

    def test_designer_is_asked_to_make_the_flyer_only_after_approval(self):
        e = self.needy(flyer_plan="design", flyer_request="Blue, with the choir")
        self.assertEqual(e.flyer_status, FlyerStatus.NONE)
        self.assertFalse(self.got(self.designer, "make the flyer"))
        services.review_event(e, self.overseer, "approve")
        self.assertEqual(e.flyer_status, FlyerStatus.DESIGNER)
        self.assertTrue(self.got(self.designer, "make the flyer"))
        self.client.force_login(self.designer)
        self.assertContains(self.client.get(reverse("events:home")), "Make the flyer" if self.designer.language == "en"
                            else e.title)
        services.upload_flyer(e, self.designer, SimpleUploadedFile("f.png", PNG))
        self.assertEqual(e.flyer_status, FlyerStatus.PENDING)
        services.review_flyer(e, self.overseer, approve=True)
        self.assertTrue(e.is_ready)

    def test_no_flyer_needed_is_ready_on_approval(self):
        e = self.needy(flyer_plan="none")
        services.review_event(e, self.overseer, "approve")
        self.assertTrue(e.is_ready)
        self.assertIsNone(e.flyer_alert)

    def test_media_team_answers_and_is_picked(self):
        e = self.needy(needs_media=True, media_services=["photo", "live"], flyer_plan="none")
        services.review_event(e, self.overseer, "approve")
        self.assertTrue(self.got(self.media1, "needs the media team"))
        self.assertFalse(Event.objects.get(pk=e.pk).is_ready)
        self.client.force_login(self.media1)
        self.client.post(reverse("events:media_reply", args=[e.pk]), {"answer": "yes"})
        self.client.force_login(self.media2)
        self.client.post(reverse("events:media_reply", args=[e.pk]), {"answer": "no"})
        self.client.post(reverse("events:media_assign", args=[e.pk]), {"member": [self.media1.pk]})
        req = e.team_requests.get(kind="media")
        self.assertEqual(req.status, "confirmed")
        self.assertEqual(req.assigned, [self.media1])
        self.assertTrue(self.got(self.rep, "media team is confirmed"))
        self.assertTrue(self.got(self.media1, "You're going"))
        self.assertTrue(Event.objects.get(pk=e.pk).is_ready)
        # The one who was picked can't go after all: the request opens again and people are told.
        self.client.force_login(self.media1)
        self.client.post(reverse("events:media_reply", args=[e.pk]), {"answer": "no"})
        req.refresh_from_db()
        self.assertEqual(req.status, "waiting")
        self.assertTrue(self.got(self.regional, "can no longer go"))

    def test_funds_form_goes_back_and_forth(self):
        e = self.needy(needs_funds=True, funds_notes="Food", funds_amount=5000, flyer_plan="none")
        services.review_event(e, self.overseer, "approve")
        self.client.force_login(self.funds)
        self.client.post(reverse("events:funds_send", args=[e.pk]),
                         {"form_file": SimpleUploadedFile("patrocinio.pdf", b"%PDF-1.4 x")})
        req = e.team_requests.get(kind="funds")
        self.assertEqual(req.status, "form_sent")
        self.client.force_login(self.rep)
        resp = self.client.get(reverse("events:funds_file", args=[e.pk, "form"]))
        self.assertIn("attachment", resp["Content-Disposition"])
        self.client.post(reverse("events:funds_return", args=[e.pk]),
                         {"completed_file": SimpleUploadedFile("lleno.pdf", b"%PDF-1.4 y")})
        req.refresh_from_db()
        self.assertEqual(req.status, "form_back")
        self.assertTrue(self.got(self.funds, "sent back the sponsorship form"))
        self.client.force_login(self.funds)
        self.client.post(reverse("events:funds_decide", args=[e.pk]), {"decision": "approve", "amount": "4500"})
        req.refresh_from_db()
        self.assertEqual((req.status, req.amount_approved), ("confirmed", 4500))
        self.assertTrue(self.got(self.rep, "RD$4,500.00"))

    def test_default_form_is_sent_automatically(self):
        site = SiteSettings.load()
        site.funds_form.save("base.pdf", SimpleUploadedFile("base.pdf", b"%PDF-1.4"))
        e = self.needy(needs_funds=True, funds_notes="Food")
        services.review_event(e, self.overseer, "approve")
        self.assertEqual(e.team_requests.get(kind="funds").status, "form_sent")
        self.assertTrue(self.got(self.rep, "Fill in the sponsorship form"))

    def test_other_people_cannot_use_team_actions_or_files(self):
        e = self.needy(needs_funds=True, funds_notes="Food", needs_media=True, media_services=["photo"])
        services.review_event(e, self.overseer, "approve")
        self.client.force_login(self.rep)
        for name, data in (("funds_decide", {"decision": "approve"}), ("media_reply", {"answer": "yes"}),
                           ("media_assign", {"member": [self.media1.pk]})):
            self.assertEqual(self.client.post(reverse(f"events:{name}", args=[e.pk]), data).status_code, 403, name)
        self.client.force_login(self.media1)
        self.assertEqual(self.client.get(reverse("events:funds_file", args=[e.pk, "form"])).status_code, 404)
        self.client.force_login(self.rep_moca)
        self.assertEqual(self.client.get(reverse("events:funds_file", args=[e.pk, "form"])).status_code, 403)

    def test_dangerous_documents_are_refused(self):
        e = self.needy(needs_funds=True, funds_notes="Food")
        services.review_event(e, self.overseer, "approve")
        self.client.force_login(self.funds)
        self.client.post(reverse("events:funds_send", args=[e.pk]), {"form_file": SimpleUploadedFile("x.html", b"<script>")})
        self.assertEqual(e.team_requests.get(kind="funds").status, "waiting")

    def test_teams_hear_about_a_new_date_and_a_cancellation(self):
        e = self.needy(needs_media=True, media_services=["photo"])
        services.review_event(e, self.overseer, "approve")
        services.media_assign(e.team_requests.get(), self.media2, [self.media1.pk])
        old = {"date": e.date, "start_time": e.start_time, "location": e.location}
        e.date += datetime.timedelta(days=2)
        services.reviewer_update(e, self.regional, old)
        self.assertTrue(self.got(self.media1, "changed"))
        services.review_event(e, self.regional, "cancel")
        self.assertTrue(self.got(self.media1, "CANCELLED"))

    def test_with_nobody_in_a_team_its_tasks_go_to_the_reviewers(self):
        User.objects.filter(role__in=[Role.MEDIA, Role.FUNDS]).delete()
        e = self.needy(needs_funds=True, funds_notes="Food")
        services.review_event(e, self.overseer, "approve")
        self.assertTrue(self.got(self.regional, "asks for funds"))
        self.client.force_login(self.overseer)
        self.assertContains(self.client.get(reverse("events:home")), f"/events/{e.pk}/#funds")

    def test_other_churches_hear_that_help_is_needed(self):
        e = self.needy(needs_support=True, support_notes="Five drivers")
        self.client.force_login(self.rep_moca)
        self.assertNotContains(self.client.get(reverse("events:home")), "Five drivers")
        services.review_event(e, self.overseer, "approve")
        self.assertContains(self.client.get(reverse("events:home")), "Five drivers")
        note = Notification.objects.get(user=self.rep_moca)
        self.assertContains(self.client.get(reverse("events:notification_open", args=[note.pk]), follow=True), "Five drivers")
        self.client.logout()
        self.assertNotContains(self.client.get(reverse("events:public_event", args=[e.pk])), "Five drivers")

    def test_one_person_with_two_jobs(self):
        self.rep_moca.also_media = True
        self.rep_moca.save()
        e = self.needy(needs_media=True, media_services=["photo"])
        self.client.force_login(self.rep_moca)
        self.assertEqual(self.client.get(reverse("events:detail", args=[e.pk])).status_code, 403)  # not approved yet
        services.review_event(e, self.overseer, "approve")
        self.assertContains(self.client.get(reverse("events:home")), f"/events/{e.pk}/#media")
        self.assertEqual(self.client.get(reverse("events:detail", args=[e.pk])).status_code, 200)


class GuidedFormTests(Base):
    def data(self, **extra):
        return {"title": "Culto", "event_type": self.type.pk, "date": self.day.isoformat(), "start_time": "18:00",
                "location": "Templo", "contact_name": "Ana", "contact_phone": "809", "flyer_plan": "own", **extra}

    def test_send_straight_from_the_form_with_a_flyer(self):
        self.client.force_login(self.rep)
        self.client.post(reverse("events:create"), self.data(send="1", flyer_file=SimpleUploadedFile("f.png", PNG)))
        e = Event.objects.get()
        self.assertEqual((e.status, e.flyer_status), ("submitted", "pending"))
        self.assertEqual(Notification.objects.filter(user=self.regional).count(), 1)  # one message, not two
        # The reviewer approves both with one press.
        self.client.force_login(self.regional)
        self.client.post(reverse("events:review", args=[e.pk]), {"decision": "approve", "approve_flyer": "1", "baptizer": "none"})
        e.refresh_from_db()
        self.assertTrue(e.is_ready)

    def test_repeating_event_makes_one_per_date(self):
        self.client.force_login(self.rep)
        dates = [(self.day + datetime.timedelta(days=7 * n)).isoformat() for n in (1, 2)]
        self.client.post(reverse("events:create"), self.data(send="1", extra_dates=[*dates, "", dates[0]]))
        self.assertEqual(Event.objects.filter(status="submitted").count(), 3)

    def test_full_day_keeps_a_draft_or_asks_for_an_exception(self):
        self.event(self.vega, self.leader_vega, submit=True)
        self.event(self.moca, self.rep_moca, submit=True)
        self.client.force_login(self.rep)
        self.client.post(reverse("events:create"), self.data(send="1"))
        self.assertEqual(Event.objects.get(church=self.santiago).status, "draft")
        self.client.post(reverse("events:create"), self.data(title="B", send="1", exception_reason="Guest"))
        self.assertTrue(Event.objects.get(title="B").exception_requested)

    def test_template_saved_used_and_kept_private_to_the_church(self):
        self.client.force_login(self.rep)
        self.client.post(reverse("events:create"), self.data(
            title="Noche mexicana", save_template="1", needs_media="on", media_services=["photo"],
            needs_funds="on", funds_notes="Tacos", flyer_file=SimpleUploadedFile("f.png", PNG)))
        t = EventTemplate.objects.get()
        page = self.client.get(reverse("events:create"), {"template": t.pk})
        self.assertContains(page, 'value="Noche mexicana"')
        self.assertContains(page, 'name="reuse_flyer"')
        self.assertContains(page, 'value="Tacos"')
        self.client.post(reverse("events:create"), self.data(
            title="Noche mexicana 2", template=t.pk, reuse_flyer="1",
            date=(self.day + datetime.timedelta(days=60)).isoformat()))
        self.assertEqual(Event.objects.get(title="Noche mexicana 2").flyers.count(), 1)
        self.client.force_login(self.rep_moca)
        self.assertNotContains(self.client.get(reverse("events:create")), "Noche mexicana")
        self.assertEqual(self.client.post(reverse("events:template_delete", args=[t.pk])).status_code, 403)

    def test_reviewer_adds_an_event_for_a_church_already_approved(self):
        self.client.force_login(self.regional)
        self.client.post(reverse("events:create"), self.data(church=self.santiago.pk, send="1"))
        e = Event.objects.get()
        self.assertEqual((e.church, e.status), (self.santiago, "approved"))
        self.assertTrue(Notification.objects.filter(user=self.rep, event=e).exists())

    def test_needs_ask_for_their_details(self):
        self.client.force_login(self.rep)
        resp = self.client.post(reverse("events:create"), self.data(needs_media="on", needs_funds="on"))
        self.assertEqual(set(resp.context["form"].errors), {"media_services", "funds_notes"})


class PeriodTests(Base):
    def test_month_quarter_and_year(self):
        from . import periods

        day = datetime.date(2027, 5, 20)
        self.assertEqual(periods.Period("month", day).start, datetime.date(2027, 5, 1))
        self.assertEqual(periods.Period("quarter", day).end, datetime.date(2027, 6, 30))
        self.assertEqual(periods.Period("year", day).next().start, datetime.date(2028, 1, 1))
        self.assertEqual(periods.Period("month", datetime.date(2027, 1, 5)).previous().end, datetime.date(2026, 12, 31))
        self.assertEqual(periods.Period("quarter", day).deadline, datetime.date(2027, 3, 18))

    def test_monthly_cycle_changes_what_counts_as_late(self):
        site = SiteSettings.load()
        site.submission_cycle = "month"
        site.submission_days_before_quarter = 5
        site.save()
        today = timezone.localdate()
        first = (today.replace(day=1) + datetime.timedelta(days=95)).replace(day=1)
        self.assertFalse(self.event(self.santiago, self.rep, date=first, submit=True).is_late)
        self.assertTrue(self.event(self.vega, self.leader_vega, date=today, submit=True).is_late)

    def test_events_page_shows_every_church_and_hides_their_drafts(self):
        sent = self.event(self.santiago, self.rep, submit=True)
        draft = self.event(self.vega, self.leader_vega)
        self.client.force_login(self.regional)
        for span in ("month", "quarter", "year"):
            resp = self.client.get(reverse("events:list"), {"span": span, "on": self.day.isoformat()})
            self.assertContains(resp, f"/events/{sent.pk}/")
            self.assertNotContains(resp, f"/events/{draft.pk}/")
        self.assertEqual(self.client.get(reverse("events:list"), {"span": "x", "on": "9999-99-99"}).status_code, 200)

    def test_excel_never_runs_what_people_type(self):
        e = self.event(self.santiago, self.rep, submit=True)
        Event.objects.filter(pk=e.pk).update(title='=HYPERLINK("http://bad","x")')
        self.client.force_login(self.regional)
        resp = self.client.get(reverse("events:report_excel"), {"span": "quarter", "on": self.day.isoformat()})
        from io import BytesIO

        from openpyxl import load_workbook

        cell = load_workbook(BytesIO(resp.content)).worksheets[0]["D5"]
        self.assertEqual(cell.data_type, "s")
        self.assertTrue(cell.value.startswith("'="))


ICS = """BEGIN:VCALENDAR
VERSION:2.0
PRODID:-//Test//EN
BEGIN:VEVENT
UID:weekly@google.com
DTSTART;TZID=America/Santo_Domingo:%(start)sT100000
DTEND;TZID=America/Santo_Domingo:%(start)sT120000
RRULE:FREQ=WEEKLY;COUNT=3
SUMMARY:Sabbath service
END:VEVENT
BEGIN:VEVENT
UID:camp@google.com
DTSTART;VALUE=DATE:%(start)s
DTEND;VALUE=DATE:%(third)s
SUMMARY:Camp
END:VEVENT
BEGIN:VEVENT
UID:late@google.com
DTSTART:%(next)sT020000Z
DTEND:%(next)sT030000Z
SUMMARY:Night prayer
END:VEVENT
BEGIN:VEVENT
UID:secret@google.com
DTSTART;VALUE=DATE:%(start)s
CLASS:PRIVATE
SUMMARY:Counseling
END:VEVENT
BEGIN:VEVENT
UID:event-5@zima
DTSTART;VALUE=DATE:%(start)s
SUMMARY:Ours coming back
END:VEVENT
END:VCALENDAR
"""


class OtherCalendarTests(Base):
    def setUp(self):
        super().setUp()
        import http.server
        import threading

        self.start = timezone.localdate() + datetime.timedelta(days=10)
        day = lambda n: (self.start + datetime.timedelta(days=n)).strftime("%Y%m%d")  # noqa: E731
        self.body = (ICS % {"start": day(0), "next": day(1), "third": day(2)}).encode()
        test = self

        class Handler(http.server.BaseHTTPRequestHandler):
            def do_GET(self):
                self.send_response(200)
                self.end_headers()
                self.wfile.write(test.body)

            def log_message(self, *args):
                pass

        server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        self.url = f"http://127.0.0.1:{server.server_port}/basic.ics"

    def connect(self, **extra):
        self.client.force_login(self.regional)
        self.client.post(reverse("events:external_new"), {
            "name": "Google", "url": self.url, "color": "#112233", "is_active": "on", **extra})
        return ExternalCalendar.objects.get()

    def test_reads_repeats_all_day_time_zones_and_skips_private_and_our_own(self):
        cal = self.connect()
        self.assertEqual(cal.last_error, "")
        rows = {(x.title, (x.date - self.start).days, str(x.start_time)) for x in cal.events.all()}
        self.assertEqual(rows, {
            ("Sabbath service", 0, "10:00:00"), ("Sabbath service", 7, "10:00:00"), ("Sabbath service", 14, "10:00:00"),
            ("Camp", 0, "None"), ("Camp", 1, "None"), ("Night prayer", 0, "22:00:00")})

    def test_shown_to_leaders_but_public_only_when_allowed(self):
        cal = self.connect()
        when = {"y": self.start.year, "m": self.start.month}
        self.assertContains(self.client.get(reverse("events:calendar"), when), "Sabbath service")
        day = self.client.get(reverse("events:day_check"), {"date": self.start.isoformat()}).json()
        self.assertFalse(day["full"])  # other calendars don't use up the two spots
        self.assertIn("Camp", str(day["others"]))
        self.client.logout()
        self.assertNotContains(self.client.get(reverse("events:public_calendar"), when), "Sabbath service")
        ExternalCalendar.objects.filter(pk=cal.pk).update(show_public=True)
        self.assertContains(self.client.get(reverse("events:public_calendar"), when), "Sabbath service")

    def test_a_broken_calendar_keeps_the_last_good_events(self):
        from .extcal import sync

        cal = self.connect()
        self.body = b"<html>Not found</html>"
        self.assertFalse(sync(cal))
        cal.refresh_from_db()
        self.assertTrue(cal.last_error)
        self.assertEqual(cal.events.count(), 6)

    def test_only_admins_connect_calendars(self):
        self.client.force_login(self.rep)
        self.assertEqual(self.client.get(reverse("events:calendars")).status_code, 403)

    def test_feed_answers_on_the_local_network_but_not_to_strange_names(self):
        self.assertEqual(self.client.get("/calendar.ics", HTTP_HOST="192.168.1.20:8000").status_code, 200)
        self.assertEqual(self.client.get("/calendar.ics", HTTP_HOST="evil.example.com").status_code, 400)
        self.assertEqual(self.client.get("/calendar.ics", HTTP_HOST="8.8.8.8").status_code, 400)


class UpgradeTests(TestCase):
    def test_new_event_types_are_added_once_and_admin_changes_stay(self):
        from django.core.management import call_command

        SiteSettings.clear_cache()
        EventType.objects.create(name_es="Seminario", name_en="Seminar", result_fields=["cost"])
        for name in ("Bible social", "Blood donation"):  # the old version had these
            EventType.objects.create(name_es=name, name_en=name)
        quiet = {"stdout": open("/dev/null", "w")}
        call_command("setup_initial", **quiet)
        self.assertEqual(EventType.objects.filter(name_en="Seminar").count(), 1)
        self.assertEqual(EventType.objects.get(name_en="Seminar").result_fields, ["cost"])
        self.assertTrue(EventType.objects.get(name_en="Bible social").auto_approve)
        self.assertEqual(EventType.objects.get(name_en="Blood donation").questions.count(), 1)
        n = EventType.objects.count()
        self.assertGreater(n, 12)
        EventType.objects.filter(name_en="Sports").update(name_en="Games")
        SiteSettings.clear_cache()
        call_command("setup_initial", **quiet)
        self.assertEqual(EventType.objects.count(), n)


class ApprovalRuleTests(Base):
    """Routine events approve themselves; big ones and the ones asking for money are for the Overseer."""

    def test_routine_event_on_a_free_day_is_approved_right_away(self):
        self.type.auto_approve = True
        self.type.save()
        e = self.event(self.santiago, self.rep, submit=True)
        self.assertEqual(e.status, EventStatus.APPROVED)
        self.assertTrue(Notification.objects.filter(user=self.overseer, text_en__contains="automatically").exists())

    def test_routine_event_still_waits_when_the_day_is_full_or_it_needs_funds(self):
        self.type.auto_approve = True
        self.type.save()
        e = self.event(self.santiago, self.rep)
        e.needs_funds, e.funds_notes = True, "Food"
        services.submit_event(e, self.rep)
        self.assertEqual(e.status, EventStatus.SUBMITTED)
        self.event(self.vega, self.leader_vega, submit=True)
        late = self.event(self.moca, self.rep_moca)
        with self.assertRaises(services.DayFull):
            services.submit_event(late, self.rep_moca)
        services.submit_event(late, self.rep_moca, "Only day")
        self.assertEqual(late.status, EventStatus.SUBMITTED)

    def test_event_sent_back_is_not_approved_by_itself_the_second_time(self):
        self.type.auto_approve = True
        self.type.save()
        e = self.event(self.santiago, self.rep, submit=True)
        services.review_event(e, self.regional, "changes", "Wrong place")
        services.submit_event(e, self.rep)
        self.assertEqual(e.status, EventStatus.SUBMITTED)

    def test_only_the_overseer_approves_big_events_and_funds(self):
        self.type.needs_overseer = True
        self.type.save()
        e = self.event(self.santiago, self.rep, submit=True)
        self.assertFalse(Notification.objects.filter(user=self.regional).exists())
        self.client.force_login(self.regional)
        self.client.post(reverse("events:review", args=[e.pk]), {"decision": "approve"})
        self.client.post(reverse("events:approve_many"), {"event": [e.pk]})
        e.refresh_from_db()
        self.assertEqual(e.status, EventStatus.SUBMITTED)
        self.assertNotContains(self.client.get(reverse("events:detail", args=[e.pk])), 'value="approve"')
        own = self.event(self.moca, self.regional, submit=True)  # not even their own
        self.assertEqual(own.status, EventStatus.SUBMITTED)
        self.client.force_login(self.overseer)
        self.client.post(reverse("events:review", args=[e.pk]), {"decision": "approve", "baptizer": "none"})
        e.refresh_from_db()
        self.assertEqual(e.status, EventStatus.APPROVED)

    def test_without_an_overseer_the_regional_rep_can_approve(self):
        self.overseer.is_active = False
        self.overseer.save()
        self.type.needs_overseer = True
        self.type.save()
        e = self.event(self.santiago, self.rep, submit=True)
        services.review_event(e, self.regional, "approve")
        self.assertEqual(e.status, EventStatus.APPROVED)

    def test_adding_funds_to_an_approved_event_sends_it_to_the_overseer(self):
        e = self.event(self.santiago, self.rep, submit=True)
        services.review_event(e, self.regional, "approve")
        old = {"date": e.date, "start_time": e.start_time, "location": e.location, "needs_overseer": False}
        e.needs_funds = True
        services.reviewer_update(e, self.regional, old)
        self.assertEqual(e.status, EventStatus.SUBMITTED)

    def test_overseer_and_admins_choose_who_approves_each_type(self):
        url, field = reverse("events:approvals"), f"type_{self.type.pk}"
        self.regional.is_app_admin = False
        self.regional.save()
        for user in (self.rep, self.regional):
            self.client.force_login(user)
            self.assertEqual(self.client.post(url, {field: "auto"}).status_code, 403)
        self.client.force_login(self.overseer)
        self.assertContains(self.client.get(url), field)
        for choice, expected in (("auto", (True, False)), ("overseer", (False, True)), ("junk", (False, True)),
                                 ("anyone", (False, False))):
            self.client.post(url, {field: choice})
            self.type.refresh_from_db()
            self.assertEqual((self.type.auto_approve, self.type.needs_overseer), expected)

    def test_approve_many_at_once(self):
        a = self.event(self.santiago, self.rep, submit=True)
        b = self.event(self.vega, self.leader_vega, submit=True)
        other = self.event(self.moca, self.rep_moca, self.day + datetime.timedelta(days=1), submit=True)
        self.client.force_login(self.regional)
        page = self.client.get(reverse("events:approve_many"))
        self.assertContains(page, a.title)
        self.client.post(reverse("events:approve_many"), {"event": [a.pk, b.pk]})
        self.assertEqual(set(Event.objects.filter(status=EventStatus.APPROVED)), {a, b})
        other.refresh_from_db()
        self.assertEqual(other.status, EventStatus.SUBMITTED)
        self.client.force_login(self.rep)
        self.assertEqual(self.client.post(reverse("events:approve_many"), {"event": [other.pk]}).status_code, 403)

    def test_blocked_days(self):
        BlockedDate.objects.create(first=self.day - datetime.timedelta(days=1), last=self.day, reason="Regional meeting")
        e = self.event(self.santiago, self.rep)
        with self.assertRaises(services.DayFull):
            services.submit_event(e, self.rep)
        self.client.force_login(self.rep)
        data = self.client.get(reverse("events:day_check"), {"date": self.day.isoformat()}).json()
        self.assertTrue(data["full"])
        self.assertEqual(data["blocked"], "Regional meeting")
        page = self.client.get(reverse("events:calendar"), {"y": self.day.year, "m": self.day.month})
        self.assertContains(page, "Regional meeting")
        public = self.client.get(reverse("events:public_calendar"), {"y": self.day.year, "m": self.day.month})
        self.assertNotContains(public, "Regional meeting")


class BaptizerTests(Base):
    """The Overseer says who baptizes when approving, and that person is told."""

    def setUp(self):
        super().setUp()
        self.marcos = self.make("marcos", Role.BAPTIZER)

    def approve(self, e, user="overseer", **data):
        self.client.login(username=user, password="pass12345!")
        r = self.client.post(reverse("events:review", args=[e.pk]), {"decision": "approve", **data})
        e.refresh_from_db()
        return r

    def told(self, user, text):
        return Notification.objects.filter(user=user, text_en__contains=text).count()

    def test_overseer_must_choose_and_the_baptizer_is_told(self):
        e = self.event(self.santiago, self.rep, submit=True)
        self.approve(e)
        self.approve(e, baptizer="other")  # no name written
        self.approve(e, baptizer=self.rep.pk)  # not a baptizer
        self.assertEqual(e.status, EventStatus.SUBMITTED)
        self.approve(e, baptizer=self.marcos.pk)
        self.assertEqual((e.status, e.baptizer), (EventStatus.APPROVED, self.marcos))
        self.assertEqual(self.told(self.marcos, "at 6:00 PM"), 1)
        self.assertEqual(self.told(self.rep, "The baptizer for"), 1)

    def test_other_name_or_nobody(self):
        a, b = self.event(self.santiago, self.rep, submit=True), self.event(self.vega, self.leader_vega, submit=True)
        self.approve(a, baptizer="other", baptizer_name="Pedro")
        self.approve(b, baptizer="none")
        self.assertEqual((a.baptizer_label, b.no_baptizer), ("Pedro", True))
        self.assertEqual(self.told(self.leader_vega, "No baptizer is available"), 1)
        self.assertContains(self.client.get(reverse("events:detail", args=[a.pk])), "Pedro")

    def test_asking_for_changes_does_not_need_a_baptizer(self):
        e = self.event(self.santiago, self.rep, submit=True)
        self.client.login(username="overseer", password="pass12345!")
        self.client.post(reverse("events:review", args=[e.pk]), {"decision": "changes", "comment": "Fix"})
        e.refresh_from_db()
        self.assertEqual(e.status, EventStatus.CHANGES)

    def test_when_the_rep_approves_the_overseer_is_asked_to_choose(self):
        from . import tasks

        e = self.event(self.santiago, self.rep, submit=True)
        self.approve(e, "regional")
        self.assertEqual(e.status, EventStatus.APPROVED)
        self.assertEqual(self.told(self.overseer, "choose who baptizes"), 1)

        def waiting():
            return [t for g in tasks.groups_for(self.overseer) for t in g.tasks if t.url.endswith("#baptizer")]
        self.assertEqual(len(waiting()), 1)
        url = reverse("events:baptizer", args=[e.pk])
        self.assertEqual(self.client.post(url, {"baptizer": self.marcos.pk}).status_code, 403)  # the rep can't
        self.client.login(username="overseer", password="pass12345!")
        self.client.post(url, {"baptizer": self.marcos.pk})
        self.assertEqual(self.told(self.marcos, "You're the baptizer"), 1)
        self.assertEqual(waiting(), [])

    def test_without_an_overseer_the_rep_chooses(self):
        self.overseer.is_active = False
        self.overseer.save()
        e = self.event(self.santiago, self.rep, submit=True)
        self.approve(e, "regional")
        self.assertEqual(e.status, EventStatus.SUBMITTED)
        self.approve(e, "regional", baptizer=self.marcos.pk)
        self.assertEqual(e.baptizer, self.marcos)

    def test_replaced_changed_or_cancelled(self):
        self.rep_moca.also_baptizer = True
        self.rep_moca.save()
        e = self.event(self.santiago, self.rep, submit=True)
        self.approve(e, baptizer=self.marcos.pk)
        services.set_baptizer(e, self.overseer, {"person": self.rep_moca})
        self.assertEqual(self.told(self.marcos, "any more"), 1)
        self.assertEqual(self.told(self.rep_moca, "You're the baptizer"), 1)
        services.review_event(e, self.regional, "cancel")
        self.assertEqual((self.told(self.rep_moca, "CANCELLED"), self.told(self.marcos, "CANCELLED")), (1, 0))

    def test_approved_again_tells_the_same_baptizer(self):
        e = self.event(self.santiago, self.rep, submit=True)
        self.approve(e, baptizer=self.marcos.pk)
        services.review_event(e, self.regional, "changes", "Fix")
        services.submit_event(e, self.rep)
        self.approve(e, "regional")
        self.assertEqual(e.baptizer, self.marcos)
        self.assertEqual(self.told(self.marcos, "You're the baptizer"), 2)

    def test_baptizer_only_opens_their_own_events(self):
        mine, other = self.event(self.santiago, self.rep, submit=True), self.event(self.vega, self.leader_vega, submit=True)
        self.approve(mine, baptizer=self.marcos.pk)
        self.approve(other, baptizer="none")
        self.client.login(username="marcos", password="pass12345!")
        self.assertContains(self.client.get(reverse("events:home")), mine.title)
        page = self.client.get(reverse("events:list"), {"span": "year", "on": f"{self.day}"})
        self.assertContains(page, mine.title)
        self.assertNotContains(page, other.title)
        self.assertEqual(self.client.get(reverse("events:detail", args=[mine.pk])).status_code, 200)
        self.assertEqual(self.client.get(reverse("events:detail", args=[other.pk])).status_code, 403)

    def test_approve_many_asks_for_each_baptizer(self):
        a, b = self.event(self.santiago, self.rep, submit=True), self.event(self.vega, self.leader_vega, submit=True)
        self.client.login(username="overseer", password="pass12345!")
        url = reverse("events:approve_many")
        self.assertContains(self.client.get(url), f"baptizer_{a.pk}")
        self.client.post(url, {"event": [a.pk, b.pk], f"baptizer_{a.pk}": self.marcos.pk})
        a.refresh_from_db()
        b.refresh_from_db()
        self.assertEqual((a.status, b.status), (EventStatus.APPROVED, EventStatus.SUBMITTED))
        self.assertEqual(a.baptizer, self.marcos)

    def test_reminder_two_days_before_only_once(self):
        from unittest import mock

        from django.core.management import call_command

        e = self.event(self.santiago, self.rep, date=timezone.localdate() + datetime.timedelta(days=2), submit=True)
        self.approve(e, baptizer=self.marcos.pk)
        with mock.patch("events.push.send") as send:
            call_command("send_reminders", stdout=mock.Mock())
            call_command("send_reminders", stdout=mock.Mock())
        self.assertEqual(sum("you're the baptizer" in c.args[2] for c in send.call_args_list), 1)


class CustomizationTests(Base):
    def form(self, **extra):
        return {"title": "Drive", "event_type": self.type.pk, "date": self.day.isoformat(), "start_time": "09:00",
                "location": "Here", "contact_name": "c", "contact_phone": "1", "save": "1", **extra}

    def test_every_settings_page_opens_for_admins_only(self):
        q = Question.objects.create(event_type=self.type, text_es="a", text_en="b")
        pages = [reverse(f"events:{n}") for n in ("settings", "rules", "churches", "dates", "types", "type_new",
                                                  "blocked_new", "media_new", "calendars", "church_new")]
        pages += [reverse("events:type_edit", args=[self.type.pk]), reverse("events:question_new", args=[self.type.pk]),
                  reverse("events:question_edit", args=[self.type.pk, q.pk])]
        for user, code in ((self.regional, 200), (self.rep, 403)):
            self.client.force_login(user)
            for page in pages:
                self.assertEqual(self.client.get(page).status_code, code, page)

    def test_admin_edits_the_recipe_and_adds_a_question(self):
        self.client.force_login(self.regional)
        resp = self.client.post(reverse("events:type_edit", args=[self.type.pk]), {
            "name_es": "Donación", "name_en": "Blood drive", "icon": "drop", "is_active": "on", "usual_minutes": 240,
            "usual_flyer": "design", "flyer_required": "on", "usual_media": ["photo"], "result_fields": ["cost"]})
        self.assertRedirects(resp, reverse("events:types"))
        self.type.refresh_from_db()
        self.assertEqual((self.type.usual_minutes, self.type.usual_media, self.type.result_fields), (240, ["photo"], ["cost"]))
        self.client.post(reverse("events:question_new", args=[self.type.pk]), {
            "text_es": "¿Cuántos?", "text_en": "How many?", "kind": "number", "moment": "after", "is_active": "on"})
        self.assertEqual(self.type.questions.get().text_en, "How many?")

    def test_questions_when_adding_an_event(self):
        q = Question.objects.create(event_type=self.type, text_es="¿Banda?", text_en="Which band?", kind="text",
                                    moment="before", required=True)
        other = EventType.objects.create(name_es="Otro", name_en="Other")
        Question.objects.create(event_type=other, text_es="x", text_en="x", moment="before", required=True)
        self.client.force_login(self.rep)
        self.assertEqual(self.client.post(reverse("events:create"), self.form()).status_code, 200)
        self.assertFalse(Event.objects.exists())
        self.client.post(reverse("events:create"), self.form(**{q.field_name: "Los Hermanos"}))
        e = Event.objects.get()
        self.assertEqual(e.answers, {str(q.pk): "Los Hermanos"})
        self.assertContains(self.client.get(reverse("events:detail", args=[e.pk])), "Los Hermanos")

    def test_questions_after_the_event_add_up_in_results_and_downloads(self):
        q = Question.objects.create(event_type=self.type, text_es="Donantes", text_en="Donors")
        self.type.result_fields = ["cost"]
        self.type.save()
        e = self.event(self.santiago, self.rep, submit=True)
        services.review_event(e, self.regional, "approve")
        Event.objects.filter(pk=e.pk).update(date=timezone.localdate() - datetime.timedelta(days=1))
        self.client.force_login(self.rep)
        url = reverse("events:report_edit", args=[e.pk])
        self.assertNotContains(self.client.get(url), 'name="fruits"')
        self.client.post(url, {"members_attended": 5, "cost": "10", "fragrance": "", q.field_name: "37", "submit": "1"})
        self.assertEqual(e.report.answers, {str(q.pk): 37})
        self.client.force_login(self.regional)
        on = {"on": (timezone.localdate() - datetime.timedelta(days=1)).isoformat()}
        self.assertContains(self.client.get(reverse("events:results"), on), "37")
        for name in ("report_excel", "report_pdf"):
            self.assertEqual(self.client.get(reverse(f"events:{name}"), on).status_code, 200)

    def test_flyer_can_be_required(self):
        self.type.flyer_required = True
        self.type.save()
        self.client.force_login(self.rep)
        self.client.post(reverse("events:create"), self.form(flyer_plan="none"))
        self.assertFalse(Event.objects.exists())

    def test_template_from_scratch_and_editing_it(self):
        self.client.force_login(self.rep)
        data = {"name": "Mexican night", "event_type": self.type.pk, "title": "Mexican night", "start_time": "18:00",
                "flyer_plan": "design", "flyer_request": "Green", "needs_media": "on", "media_services": ["photo"]}
        self.assertRedirects(self.client.post(reverse("events:template_new"), data), reverse("events:templates"))
        t = EventTemplate.objects.get()
        self.assertEqual(t.church, self.santiago)
        page = self.client.get(reverse("events:create"), {"template": t.pk})
        self.assertContains(page, "Green")
        self.assertContains(page, "18:00")
        edit = reverse("events:template_edit", args=[t.pk])
        self.assertContains(self.client.get(edit), "Mexican night")
        self.client.post(edit, {**data, "name": "Taco night"})
        t.refresh_from_db()
        self.assertEqual(t.name, "Taco night")
        self.client.force_login(self.rep_moca)
        self.assertEqual(self.client.post(edit, data).status_code, 403)
        self.client.force_login(self.regional)
        self.client.post(reverse("events:template_new"), {**data, "shared": "on"})
        self.assertTrue(EventTemplate.objects.filter(church=None).exists())


class PhoneTests(Base):
    GOOD = "https://fcm.googleapis.com/fcm/send/abc"

    def keys(self):
        from cryptography.hazmat.primitives.asymmetric import ec
        from cryptography.hazmat.primitives.serialization import Encoding, PublicFormat

        from .push import _b64

        self.private, self.secret = ec.generate_private_key(ec.SECP256R1()), b"0123456789abcdef"
        public = self.private.public_key().public_bytes(Encoding.X962, PublicFormat.UncompressedPoint)
        return {"p256dh": _b64(public), "auth": _b64(self.secret)}

    def subscribe(self, endpoint):
        return self.client.post(reverse("events:phone_subscribe"), {"endpoint": endpoint, "keys": self.keys()},
                                content_type="application/json")

    def test_only_real_phone_services_are_accepted(self):
        self.client.force_login(self.rep)
        for bad in ("http://fcm.googleapis.com/x", "https://localhost/x", "https://10.0.0.1/x", "https://evil.com/x",
                    "https://fcm.googleapis.com.evil.com/x", "https://fcm.googleapis.com:8000/x", 5):
            self.assertEqual(self.subscribe(bad).status_code, 400, bad)
        self.assertEqual(self.subscribe(self.GOOD).status_code, 200)
        self.assertEqual(self.subscribe("https://web.push.apple.com/x").status_code, 200)

    def test_phone_gets_an_encrypted_message_it_can_read(self):
        import json
        from unittest import mock

        import http_ece

        self.client.force_login(self.overseer)
        self.subscribe(self.GOOD)
        e = self.event(self.santiago, self.rep)
        with mock.patch("pywebpush.requests.post") as post:
            post.return_value.status_code = 201
            with self.captureOnCommitCallbacks(execute=True):
                services.submit_event(e, self.rep)
        self.assertEqual(post.call_count, 1)
        self.assertNotIn(e.title.encode(), post.call_args.kwargs["data"])
        plain = http_ece.decrypt(post.call_args.kwargs["data"], private_key=self.private, auth_secret=self.secret)
        message = json.loads(plain)
        self.assertIn(e.title, message["body"])
        self.assertEqual(message["url"], reverse("events:open", args=[e.pk]))

    def test_sending_several_events_rings_once(self):
        from unittest import mock

        self.overseer.ntfy_topic = "secret"
        self.overseer.save()
        self.client.force_login(self.rep)
        form = {"title": "Drive", "event_type": self.type.pk, "date": self.day.isoformat(), "start_time": "09:00",
                "location": "Here", "contact_name": "c", "contact_phone": "1", "send": "1",
                "extra_dates": [(self.day + datetime.timedelta(days=7)).isoformat()]}
        with mock.patch("requests.post") as post, self.captureOnCommitCallbacks(execute=True):
            self.client.post(reverse("events:create"), form)
        self.assertEqual(Event.objects.filter(status=EventStatus.SUBMITTED).count(), 2)
        self.assertLessEqual(post.call_count, 2)

    def test_a_dead_phone_is_forgotten_and_errors_never_break_the_app(self):
        from unittest import mock

        from . import push

        self.client.force_login(self.rep)
        self.subscribe(self.GOOD)
        with mock.patch("pywebpush.requests.post", side_effect=OSError("no internet")):
            self.assertEqual(push.deliver(self.rep, "x", "/"), 0)
        self.assertTrue(PushDevice.objects.exists())
        with mock.patch("pywebpush.requests.post") as post:
            post.return_value.status_code = 410
            self.assertEqual(push.deliver(self.rep, "x", "/"), 0)
        self.assertFalse(PushDevice.objects.exists())

    def test_logging_out_stops_notifications_on_that_phone(self):
        self.client.force_login(self.rep)
        self.subscribe(self.GOOD)
        self.client.post(reverse("logout"))
        self.assertFalse(PushDevice.objects.exists())

    def test_ntfy_channel_is_secret_and_can_be_turned_off(self):
        self.client.force_login(self.rep)
        self.client.post(reverse("events:phone_ntfy"))
        self.rep.refresh_from_db()
        self.assertGreater(len(self.rep.ntfy_topic), 30)
        self.assertContains(self.client.get(reverse("events:phone")), self.rep.ntfy_topic)
        self.client.post(reverse("events:phone_ntfy"), {"off": "1"})
        self.rep.refresh_from_db()
        self.assertEqual(self.rep.ntfy_topic, "")

    def test_nudges_once_every_few_days(self):
        from django.core.management import call_command

        quiet = {"stdout": open("/dev/null", "w")}
        e = self.event(self.santiago, self.rep, submit=True)
        nudged = lambda: Notification.objects.filter(user=self.overseer, text_en__contains="has been waiting").count()
        call_command("send_reminders", **quiet)
        self.assertEqual(nudged(), 0)
        Event.objects.filter(pk=e.pk).update(submitted_at=timezone.now() - datetime.timedelta(days=4))
        call_command("send_reminders", **quiet)
        call_command("send_reminders", **quiet)
        self.assertEqual(nudged(), 1)


class InviteTests(Base):
    def link(self, user):
        self.client.force_login(self.regional)
        page = self.client.get(reverse("user_invite", args=[user.pk]))
        self.client.logout()
        return page.context["link"].split("://", 1)[1].split("/", 1)[1]

    def test_new_person_picks_a_password_and_is_in(self):
        self.client.force_login(self.regional)
        resp = self.client.post(reverse("user_new"), {
            "first_name": "Ana", "username": "ana", "role": Role.CHURCH_REP, "church": self.moca.pk, "language": "en",
            "is_active": "on"})
        ana = User.objects.get(username="ana")
        self.assertRedirects(resp, reverse("user_invite", args=[ana.pk]))
        self.assertFalse(ana.has_usable_password())
        path = "/" + self.link(ana)
        page = self.client.get(path, follow=True)
        self.assertContains(page, "Welcome, Ana")
        new = {"new_password1": "blue-river-42", "new_password2": "blue-river-42"}
        self.assertRedirects(self.client.post(page.redirect_chain[-1][0], new), reverse("events:phone"))
        self.client.logout()
        self.assertFalse(self.client.get(path).status_code == 302)  # works only once
        self.assertTrue(self.client.login(username="ana", password="blue-river-42"))

    def test_turned_off_people_and_church_users_cannot_use_links(self):
        path = "/" + self.link(self.rep_moca)
        self.rep_moca.is_active = False
        self.rep_moca.save()
        self.assertNotEqual(self.client.get(path).status_code, 302)
        self.client.force_login(self.rep)
        self.assertEqual(self.client.get(reverse("user_invite", args=[self.overseer.pk])).status_code, 403)


class DesignTests(TestCase):
    def test_white_text_stays_readable_on_any_brand_color(self):
        from .branding import readable_brand
        self.assertEqual(readable_brand("#1e3a8a"), "#1e3a8a")
        self.assertEqual(readable_brand("#7c3aed"), "#7c3aed")
        for color in ("#ffff00", "#ffffff", "#8ee4af"):
            r, g, b = (int(readable_brand(color)[i:i + 2], 16) for i in (1, 3, 5))
            self.assertLess(0.2126 * r + 0.7152 * g + 0.0722 * b, 130)

    def test_styles_are_complete_and_change_address_when_they_change(self):
        from pathlib import Path

        from django.conf import settings
        css = Path(settings.BASE_DIR, "static/css/app.css").read_text()
        self.assertEqual(css.count("{"), css.count("}"))
        page = self.client.get("/public/")
        self.assertRegex(page.content.decode(), r"css/app\.css\?v=[0-9a-f]{10}")
        self.assertNotContains(page, "fonts.googleapis.com")

    def test_money_is_written_the_dominican_way_in_spanish(self):
        from django.template import Context, Template
        with translation.override("es"):
            text = Template("{{ n|floatformat:'2g' }}").render(Context({"n": 5000}))
        self.assertEqual(text, "5,000.00")
