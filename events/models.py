import datetime
import os
import threading
import uuid

from django.conf import settings
from django.db import models
from django.utils import timezone
from django.utils.translation import get_language
from django.utils.translation import gettext_lazy as _


_settings_cache = threading.local()


class Church(models.Model):
    name = models.CharField(_("name"), max_length=100, unique=True)
    color = models.CharField(_("calendar color"), max_length=7, default="#2563eb")
    is_active = models.BooleanField(_("active"), default=True)

    class Meta:
        ordering = ["name"]
        verbose_name = _("church")
        verbose_name_plural = _("churches")

    def __str__(self):
        return self.name


# Numbers a church can be asked for after an event. "Members who attended" is always asked.
RESULT_FIELDS = [
    ("supporters_attended", _("Supporters from other churches")),
    ("members_supporting", _("Members who supported (teaching, back office…)")),
    ("fruits", _("Fruits")),
    ("bible_studies", _("Bible studies")),
    ("invites", _("Invites")),
    ("cost", _("Cost")),
]


def basic_results():
    return ["supporters_attended", "invites", "cost"]


class FlyerPlan(models.TextChoices):
    OWN = "own", _("We have it, or will upload it")
    DESIGN = "design", _("Please make it for us")
    NONE = "none", _("Not needed")


class EventType(models.Model):
    """A kind of event, and its recipe: what it usually needs, asks and reports, and who approves it."""

    name_es = models.CharField(_("name (Spanish)"), max_length=80)
    name_en = models.CharField(_("name (English)"), max_length=80)
    icon = models.CharField(_("icon"), max_length=20, default="calendar")
    is_active = models.BooleanField(_("active"), default=True)

    # Approval
    auto_approve = models.BooleanField(
        _("approve it automatically"), default=False,
        help_text=_("Only when the day is free and it doesn't ask for funds. Otherwise a person approves it."))
    needs_overseer = models.BooleanField(
        _("big event: the Overseer must approve it"), default=False,
        help_text=_("Events that ask for funds always go to the Overseer."))

    # What the form starts with (the church can still change it)
    usual_minutes = models.PositiveSmallIntegerField(_("how long it usually lasts (minutes)"), null=True, blank=True)
    usual_flyer = models.CharField(_("flyer or invitation"), max_length=8, choices=FlyerPlan.choices,
                                   default=FlyerPlan.OWN)
    flyer_required = models.BooleanField(_("it must have a flyer"), default=False)
    usual_media = models.JSONField(_("usually needs from the media team"), default=list, blank=True)
    usually_funds = models.BooleanField(_("usually needs funds (patrocinio)"), default=False)

    result_fields = models.JSONField(_("results to ask for afterwards"), default=basic_results, blank=True)

    class Meta:
        ordering = ["name_es"]
        verbose_name = _("event type")

    def __str__(self):
        return self.name_en if get_language() == "en" else self.name_es

    def asks(self, field):
        return field == "members_attended" or field in self.result_fields


class Question(models.Model):
    """An extra question an admin added to one kind of event."""

    class Kind(models.TextChoices):
        NUMBER = "number", _("A number")
        TEXT = "text", _("Text")
        YESNO = "yesno", _("Yes or no")

    class Moment(models.TextChoices):
        BEFORE = "before", _("When adding the event")
        AFTER = "after", _("After the event, with the results")

    event_type = models.ForeignKey(EventType, on_delete=models.CASCADE, related_name="questions")
    text_es = models.CharField(_("question (Spanish)"), max_length=150)
    text_en = models.CharField(_("question (English)"), max_length=150)
    kind = models.CharField(_("answer"), max_length=6, choices=Kind.choices, default=Kind.NUMBER)
    moment = models.CharField(_("when to ask"), max_length=6, choices=Moment.choices, default=Moment.AFTER)
    required = models.BooleanField(_("must be answered"), default=False)
    is_active = models.BooleanField(_("active"), default=True)

    class Meta:
        ordering = ["pk"]

    def __str__(self):
        return self.text_en if get_language() == "en" else self.text_es

    @property
    def field_name(self):
        return f"q_{self.pk}"


class MediaOption(models.Model):
    """Something the media team can do, e.g. photos. Events remember it by its key."""

    key = models.CharField(max_length=20, unique=True, editable=False)
    name_es = models.CharField(_("name (Spanish)"), max_length=60)
    name_en = models.CharField(_("name (English)"), max_length=60)
    is_active = models.BooleanField(_("active"), default=True)

    class Meta:
        ordering = ["pk"]

    def __str__(self):
        return self.name_en if get_language() == "en" else self.name_es

    def save(self, *args, **kwargs):
        self.key = self.key or uuid.uuid4().hex[:12]
        super().save(*args, **kwargs)


class BlockedDate(models.Model):
    """Days when churches can't plan events: feasts, regional meetings…"""

    first = models.DateField(_("from"))
    last = models.DateField(_("until (empty for one day)"), blank=True)
    reason = models.CharField(_("why?"), max_length=120)

    class Meta:
        ordering = ["first"]

    def __str__(self):
        return self.reason

    def save(self, *args, **kwargs):
        self.last = self.last or self.first
        super().save(*args, **kwargs)


class Cycle(models.TextChoices):
    MONTH = "month", _("Every month")
    QUARTER = "quarter", _("Every quarter (3 months)")
    YEAR = "year", _("Every year")


class SiteSettings(models.Model):
    """One row of settings the admins can change without touching code."""

    submission_cycle = models.CharField(
        _("churches send their events"), max_length=8, choices=Cycle.choices, default=Cycle.QUARTER,
    )
    max_events_per_day = models.PositiveSmallIntegerField(_("maximum events per day (whole region)"), default=2)
    flyer_target_days = models.PositiveSmallIntegerField(_("flyer due (days before event)"), default=14)
    flyer_final_days = models.PositiveSmallIntegerField(_("flyer final deadline (days before event)"), default=7)
    submission_days_before_quarter = models.PositiveSmallIntegerField(
        _("events are due (days before the period starts)"), default=14
    )
    nudge_days = models.PositiveSmallIntegerField(
        _("remind people when something waits this many days"), default=3, help_text=_("0 turns the reminder off."))
    auto_approve_designer_flyers = models.BooleanField(
        _("approve the designer's fixed flyer automatically"), default=False,
        help_text=_("If off, the Overseer or Regional Events Rep gives the final OK after the designer uploads the fix."),
    )

    # Email stays off until an admin enters an account to send from and turns it on.
    email_enabled = models.BooleanField(_("send emails"), default=False)
    email_from = models.EmailField(_("send from this email"), blank=True,
                                   help_text=_("For example the Regional Events Rep's email."))
    smtp_host = models.CharField(_("email server"), max_length=100, default="smtp.gmail.com")
    smtp_port = models.PositiveIntegerField(_("email server port"), default=587)
    smtp_username = models.CharField(_("email username"), max_length=150, blank=True,
                                     help_text=_("Usually the same email address."))
    smtp_password = models.CharField(_("email password"), max_length=200, blank=True,
                                     help_text=_("For Gmail, use an “app password”, not the normal password."))
    email_reminders = models.BooleanField(_("send deadline reminders"), default=True,
                                          help_text=_("Quarter deadline and flyer deadline reminders."))
    email_notifications = models.BooleanField(_("also email every notification"), default=False,
                                              help_text=_("Approvals, changes, flyers… (only to people with an email)."))
    # Sent to a church automatically when its approved event asks for funds.
    funds_form = models.FileField(_("sponsorship form (patrocinio)"), upload_to="forms/", blank=True)
    # Which list of starting event types this install already has (see setup_initial).
    catalog_version = models.PositiveSmallIntegerField(default=0, editable=False)

    # Identifies this app to the phone notification services. Made by itself the first time (see push.py).
    push_key = models.CharField(max_length=100, blank=True, editable=False)

    # Look: name, logo and main color shown in the app, on the public calendar and on phones' home screens.
    app_name = models.CharField(_("app name"), max_length=60, blank=True,
                                help_text=_("For example: Eventos Región Norte. Leave empty for “Church Events”."))
    logo = models.FileField(_("logo"), upload_to="branding/", blank=True,
                            help_text=_("A square picture works best (PNG or JPG)."))
    brand_color = models.CharField(_("main color"), max_length=7, default="#1e3a8a")

    site_url = models.URLField(_("app address"), blank=True,
                               help_text=_("Used for links in emails, e.g. https://zima.your-tailnet.ts.net"))

    class Meta:
        verbose_name = _("settings")
        verbose_name_plural = _("settings")

    @property
    def email_ready(self):
        return self.email_enabled and bool(self.email_from and self.smtp_host)

    @classmethod
    def load(cls):
        # Read once per request (the cache is cleared by SettingsCacheMiddleware) instead of on every use.
        obj = getattr(_settings_cache, "obj", None)
        if obj is None:
            obj, _created = cls.objects.get_or_create(pk=1)
            _settings_cache.obj = obj
        return obj

    @staticmethod
    def clear_cache():
        _settings_cache.obj = None

    def save(self, *args, **kwargs):
        super().save(*args, **kwargs)
        _settings_cache.obj = None


class Quarter(models.Model):
    year = models.PositiveSmallIntegerField()
    number = models.PositiveSmallIntegerField(choices=[(1, "Q1"), (2, "Q2"), (3, "Q3"), (4, "Q4")])
    submission_deadline = models.DateField(_("submission deadline"))

    class Meta:
        ordering = ["year", "number"]
        unique_together = [("year", "number")]

    def __str__(self):
        return f"Q{self.number} {self.year}"

    @property
    def start(self):
        return datetime.date(self.year, 3 * (self.number - 1) + 1, 1)

    @property
    def end(self):
        if self.number == 4:
            return datetime.date(self.year, 12, 31)
        return datetime.date(self.year, 3 * self.number + 1, 1) - datetime.timedelta(days=1)

    @property
    def label(self):
        months = {
            "es": ["Ene–Mar", "Abr–Jun", "Jul–Sep", "Oct–Dic"],
            "en": ["Jan–Mar", "Apr–Jun", "Jul–Sep", "Oct–Dec"],
        }
        lang = "en" if get_language() == "en" else "es"
        return f"Q{self.number} {self.year} ({months[lang][self.number - 1]})"

    @property
    def is_past_deadline(self):
        return timezone.localdate() > self.submission_deadline

    @property
    def days_to_deadline(self):
        return (self.submission_deadline - timezone.localdate()).days

    @classmethod
    def for_date(cls, date):
        number = (date.month - 1) // 3 + 1
        quarter = cls.objects.filter(year=date.year, number=number).first()
        if quarter is None:
            start = datetime.date(date.year, 3 * (number - 1) + 1, 1)
            days = SiteSettings.load().submission_days_before_quarter
            quarter = cls.objects.create(
                year=date.year, number=number, submission_deadline=start - datetime.timedelta(days=days)
            )
        return quarter

    @classmethod
    def current(cls):
        return cls.for_date(timezone.localdate())

    def next(self):
        return Quarter.for_date(self.end + datetime.timedelta(days=1))

    def previous(self):
        return Quarter.for_date(self.start - datetime.timedelta(days=1))


class EventStatus(models.TextChoices):
    DRAFT = "draft", _("Draft (not sent yet)")
    SUBMITTED = "submitted", _("Waiting for approval")
    CHANGES = "changes", _("Changes requested")
    APPROVED = "approved", _("Approved")
    DECLINED = "declined", _("Declined")
    CANCELLED = "cancelled", _("Cancelled")


# Events in these statuses take up one of the day's spots on the regional calendar.
SLOT_STATUSES = [EventStatus.SUBMITTED, EventStatus.CHANGES, EventStatus.APPROVED]


class FlyerStatus(models.TextChoices):
    NONE = "none", _("No flyer yet")
    PENDING = "pending", _("Waiting for flyer review")
    DESIGNER = "designer", _("With the designer")
    APPROVED = "approved", _("Flyer approved")


class Event(models.Model):
    church = models.ForeignKey(Church, verbose_name=_("church"), on_delete=models.PROTECT, related_name="events")
    quarter = models.ForeignKey(Quarter, on_delete=models.PROTECT, related_name="events")
    title = models.CharField(_("event name"), max_length=150)
    event_type = models.ForeignKey(EventType, verbose_name=_("type of event"), on_delete=models.PROTECT)
    date = models.DateField(_("date"))
    start_time = models.TimeField(_("starts at"))
    end_time = models.TimeField(_("ends at"), null=True, blank=True)
    location = models.CharField(_("place / address"), max_length=255)
    description = models.TextField(_("description"), blank=True)
    contact_name = models.CharField(_("contact person"), max_length=100)
    contact_phone = models.CharField(_("contact phone"), max_length=30)
    needs_support = models.BooleanField(_("we need help from other churches"), default=False)
    support_notes = models.CharField(_("what help do you need?"), max_length=255, blank=True)
    expected_attendance = models.PositiveIntegerField(_("expected attendance"), null=True, blank=True)

    # What the event needs. The teams are told automatically once the event is approved.
    flyer_plan = models.CharField(_("flyer or invitation"), max_length=8, choices=FlyerPlan.choices,
                                  default=FlyerPlan.OWN)
    flyer_request = models.TextField(_("what should it say or look like?"), blank=True)
    needs_funds = models.BooleanField(_("we need funds (patrocinio)"), default=False)
    funds_amount = models.DecimalField(_("about how much? (RD$)"), max_digits=10, decimal_places=2,
                                       null=True, blank=True)
    funds_notes = models.CharField(_("what is it for?"), max_length=255, blank=True)
    needs_media = models.BooleanField(_("we need the media team"), default=False)
    media_services = models.JSONField(_("what do you need from them?"), default=list, blank=True)
    answers = models.JSONField(default=dict, blank=True)  # {question id: answer}
    media_notes = models.CharField(_("anything they should know?"), max_length=255, blank=True)

    status = models.CharField(max_length=12, choices=EventStatus.choices, default=EventStatus.DRAFT)
    flyer_status = models.CharField(max_length=12, choices=FlyerStatus.choices, default=FlyerStatus.NONE)
    review_comment = models.TextField(blank=True)
    reviewed_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.SET_NULL, related_name="+"
    )
    reviewed_at = models.DateTimeField(null=True, blank=True)
    submitted_at = models.DateTimeField(null=True, blank=True)
    is_late = models.BooleanField(default=False)

    # A church can ask for an exception when the day is full; a reviewer grants it.
    exception_requested = models.BooleanField(default=False)
    exception_reason = models.CharField(max_length=255, blank=True)
    limit_override = models.BooleanField(default=False)
    override_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.SET_NULL, related_name="+"
    )

    # Who baptizes, chosen by the Overseer: a person with an account, somebody else's name, or nobody available.
    baptizer = models.ForeignKey(
        settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.SET_NULL, related_name="baptizes_at"
    )
    baptizer_name = models.CharField(max_length=100, blank=True)
    no_baptizer = models.BooleanField(default=False)

    created_by = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="events_created")
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["date", "start_time"]

    def __str__(self):
        return f"{self.title} ({self.church}, {self.date})"

    def save(self, *args, **kwargs):
        self.quarter = Quarter.for_date(self.date)
        super().save(*args, **kwargs)

    @property
    def flyer_ok(self):
        return self.flyer_plan == FlyerPlan.NONE or self.flyer_status == FlyerStatus.APPROVED

    @property
    def is_ready(self):
        return (self.status == EventStatus.APPROVED and self.flyer_ok
                and not any(r.is_open for r in self.team_requests.all()))

    @property
    def baptizer_label(self):
        return str(self.baptizer) if self.baptizer_id else self.baptizer_name

    @property
    def baptizer_decided(self):
        return bool(self.baptizer_label or self.no_baptizer)

    @property
    def is_past(self):
        return self.date < timezone.localdate()

    @property
    def media_labels(self):
        return [str(o) for o in MediaOption.objects.filter(key__in=self.media_services)]

    @property
    def needs_overseer(self):
        return self.needs_funds or self.event_type.needs_overseer

    @property
    def flyer_due_date(self):
        return self.date - datetime.timedelta(days=SiteSettings.load().flyer_target_days)

    @property
    def flyer_final_date(self):
        return self.date - datetime.timedelta(days=SiteSettings.load().flyer_final_days)

    @property
    def flyer_alert(self):
        """None, 'due' (past the target date) or 'overdue' (past the final deadline), while no flyer is approved."""
        if (self.flyer_plan != FlyerPlan.OWN or self.flyer_status == FlyerStatus.APPROVED
                or self.status in (EventStatus.CANCELLED, EventStatus.DECLINED) or self.is_past):
            return None
        today = timezone.localdate()
        if today > self.flyer_final_date:
            return "overdue"
        if today > self.flyer_due_date:
            return "due"
        return None

    @property
    def latest_flyer(self):
        return self.flyers.order_by("-version").first()

    @property
    def pending_change(self):
        return self.change_requests.filter(status=ChangeRequest.Status.PENDING).first()


def flyer_path(instance, filename):
    ext = os.path.splitext(filename)[1].lower()
    return f"flyers/{instance.event_id}/{uuid.uuid4().hex}{ext}"


class Flyer(models.Model):
    class Source(models.TextChoices):
        CHURCH = "church", _("Church")
        DESIGNER = "designer", _("Graphic Designer")

    event = models.ForeignKey(Event, on_delete=models.CASCADE, related_name="flyers")
    file = models.FileField(upload_to=flyer_path)
    preview = models.FileField(upload_to=flyer_path, blank=True)
    original_name = models.CharField(max_length=255)
    version = models.PositiveSmallIntegerField(default=1)
    source = models.CharField(max_length=10, choices=Source.choices, default=Source.CHURCH)
    uploaded_by = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT)
    uploaded_at = models.DateTimeField(auto_now_add=True)
    review_notes = models.TextField(blank=True)

    class Meta:
        ordering = ["-version"]

    @property
    def is_image(self):
        return os.path.splitext(self.file.name)[1].lower() in (".png", ".jpg", ".jpeg", ".webp", ".gif")


class ChangeRequest(models.Model):
    class Status(models.TextChoices):
        PENDING = "pending", _("Waiting")
        APPROVED = "approved", _("Approved")
        DECLINED = "declined", _("Declined")

    event = models.ForeignKey(Event, on_delete=models.CASCADE, related_name="change_requests")
    cancel = models.BooleanField(_("cancel this event"), default=False)
    new_date = models.DateField(_("new date"), null=True, blank=True)
    new_start_time = models.TimeField(_("new start time"), null=True, blank=True)
    new_end_time = models.TimeField(_("new end time"), null=True, blank=True)
    new_location = models.CharField(_("new place / address"), max_length=255, blank=True)
    reason = models.TextField(_("why is this change needed?"))
    status = models.CharField(max_length=10, choices=Status.choices, default=Status.PENDING)
    requested_by = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="+")
    requested_at = models.DateTimeField(auto_now_add=True)
    decided_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.SET_NULL, related_name="+"
    )
    decided_at = models.DateTimeField(null=True, blank=True)
    decision_comment = models.TextField(blank=True)

    class Meta:
        ordering = ["-requested_at"]


class Activity(models.Model):
    """History line on an event. Stored in both languages so everyone reads it in theirs."""

    event = models.ForeignKey(Event, on_delete=models.CASCADE, related_name="activity")
    user = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, on_delete=models.SET_NULL)
    text_es = models.TextField()
    text_en = models.TextField()
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["-created_at"]

    @property
    def text(self):
        return self.text_en if get_language() == "en" else self.text_es


class Notification(models.Model):
    user = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name="notifications")
    event = models.ForeignKey(Event, null=True, blank=True, on_delete=models.CASCADE)
    text_es = models.TextField()
    text_en = models.TextField()
    is_read = models.BooleanField(default=False)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["-created_at"]

    @property
    def text(self):
        return self.text_en if get_language() == "en" else self.text_es


class ReminderLog(models.Model):
    """Remembers which reminders were already emailed so nobody gets the same one twice."""

    key = models.CharField(max_length=200, unique=True)
    sent_at = models.DateTimeField(auto_now_add=True)


class EventReport(models.Model):
    """What happened at an event, filled in by the church afterwards."""

    class Status(models.TextChoices):
        DRAFT = "draft", _("Report not sent yet")
        SUBMITTED = "submitted", _("Report sent")

    event = models.OneToOneField(Event, on_delete=models.CASCADE, related_name="report")
    members_attended = models.PositiveIntegerField(_("Church of God members who attended"), default=0)
    supporters_attended = models.PositiveIntegerField(_("supporters from other churches"), default=0)
    supporting_churches = models.ManyToManyField(Church, verbose_name=_("which churches came to support?"),
                                                 blank=True, related_name="+")
    members_supporting = models.PositiveIntegerField(
        _("members who supported"), default=0,
        help_text=_("People who helped run the event: teaching, back office…"))
    fruits = models.PositiveIntegerField(_("fruits"), default=0)
    bible_studies = models.PositiveIntegerField(_("Bible studies"), default=0)
    invites = models.PositiveIntegerField(_("invites"), default=0, help_text=_("People who were invited."))
    cost = models.DecimalField(_("cost of the event (RD$)"), max_digits=10, decimal_places=2, default=0)
    answers = models.JSONField(default=dict, blank=True)  # {question id: answer}
    fragrance = models.TextField(_("fragrance"), blank=True,
                                 help_text=_("Testimonies, or something nice that happened."))

    status = models.CharField(max_length=10, choices=Status.choices, default=Status.DRAFT)
    review_comment = models.TextField(blank=True)
    submitted_by = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.SET_NULL,
                                     related_name="+")
    submitted_at = models.DateTimeField(null=True, blank=True)
    updated_at = models.DateTimeField(auto_now=True)

    @property
    def total_attendance(self):
        return self.members_attended + self.supporters_attended


def report_photo_path(instance, filename):
    ext = os.path.splitext(filename)[1].lower()
    return f"reports/{instance.report.event_id}/{uuid.uuid4().hex}{ext}"


class ReportPhoto(models.Model):
    report = models.ForeignKey(EventReport, on_delete=models.CASCADE, related_name="photos")
    file = models.FileField(upload_to=report_photo_path)
    preview = models.FileField(upload_to=report_photo_path, blank=True)
    uploaded_by = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT)
    uploaded_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["uploaded_at"]


def team_file_path(instance, filename):
    ext = os.path.splitext(filename)[1].lower()
    return f"funds/{instance.event_id}/{uuid.uuid4().hex}{ext}"


class TeamRequest(models.Model):
    """Something an approved event asked of a team: the media team, or the person in charge of funds."""

    class Kind(models.TextChoices):
        MEDIA = "media", _("Media team")
        FUNDS = "funds", _("Funds (patrocinio)")

    class Status(models.TextChoices):
        WAITING = "waiting", _("Waiting for the team")
        FORM_SENT = "form_sent", _("Form ready to fill in")
        FORM_BACK = "form_back", _("Form sent back, waiting for an answer")
        CONFIRMED = "confirmed", _("Confirmed")
        DECLINED = "declined", _("Not possible")

    event = models.ForeignKey(Event, on_delete=models.CASCADE, related_name="team_requests")
    kind = models.CharField(max_length=8, choices=Kind.choices)
    status = models.CharField(max_length=10, choices=Status.choices, default=Status.WAITING)
    note = models.TextField(blank=True)
    handled_by = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.SET_NULL,
                                   related_name="+")
    form_file = models.FileField(upload_to=team_file_path, blank=True)
    form_link = models.URLField(blank=True)
    completed_file = models.FileField(upload_to=team_file_path, blank=True)
    amount_approved = models.DecimalField(max_digits=10, decimal_places=2, null=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["kind"]
        unique_together = [("event", "kind")]

    @property
    def is_open(self):
        return self.status not in (self.Status.CONFIRMED, self.Status.DECLINED)

    @property
    def assigned(self):
        return [r.user for r in self.replies.all() if r.assigned]


class MediaReply(models.Model):
    """One media team member saying whether they can go, and whether they were picked."""

    request = models.ForeignKey(TeamRequest, on_delete=models.CASCADE, related_name="replies")
    user = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name="media_replies")
    available = models.BooleanField(null=True)
    assigned = models.BooleanField(default=False)

    class Meta:
        ordering = ["user__first_name"]
        unique_together = [("request", "user")]


class EventTemplate(models.Model):
    """A saved event to start from. church=None means every church can use it."""

    church = models.ForeignKey(Church, null=True, blank=True, on_delete=models.CASCADE, related_name="templates")
    name = models.CharField(_("template name"), max_length=150)
    data = models.JSONField(default=dict)
    source_event = models.ForeignKey(Event, null=True, blank=True, on_delete=models.SET_NULL, related_name="+")
    created_by = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, on_delete=models.SET_NULL, related_name="+")
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["name"]

    def __str__(self):
        return self.name


class ExternalCalendar(models.Model):
    """Another calendar (Google, Apple, Outlook…) whose events are shown next to ours."""

    name = models.CharField(_("name"), max_length=80)
    url = models.CharField(_("calendar link (iCal)"), max_length=500)
    color = models.CharField(_("calendar color"), max_length=7, default="#64748b")
    show_public = models.BooleanField(_("also show on the public calendar"), default=False)
    is_active = models.BooleanField(_("active"), default=True)
    synced_at = models.DateTimeField(null=True, blank=True)
    last_error = models.CharField(max_length=300, blank=True)

    class Meta:
        ordering = ["name"]

    def __str__(self):
        return self.name


class ExternalEvent(models.Model):
    """One day of one event read from an ExternalCalendar. Replaced on every sync."""

    calendar = models.ForeignKey(ExternalCalendar, on_delete=models.CASCADE, related_name="events")
    title = models.CharField(max_length=255)
    location = models.CharField(max_length=255, blank=True)
    date = models.DateField(db_index=True)
    start_time = models.TimeField(null=True, blank=True)

    class Meta:
        ordering = ["date", "start_time"]


class PushDevice(models.Model):
    """A phone or computer where somebody turned on notifications."""

    user = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name="push_devices")
    endpoint = models.URLField(max_length=700, unique=True)
    p256dh = models.CharField(max_length=200)
    auth = models.CharField(max_length=100)
    created_at = models.DateTimeField(auto_now_add=True)
