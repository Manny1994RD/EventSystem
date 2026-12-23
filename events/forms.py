import datetime
import os
from decimal import Decimal

from django import forms
from django.conf import settings
from django.db.models import Q
from django.utils import timezone
from django.utils.translation import gettext_lazy as _

from . import images
from .models import (
    RESULT_FIELDS, BlockedDate, ChangeRequest, Church, Event, EventReport, EventTemplate, EventType, ExternalCalendar,
    FlyerPlan, MediaOption, Question, Quarter, SiteSettings,
)

ALLOWED_FLYER_EXT = {".png", ".jpg", ".jpeg", ".webp", ".gif", ".pdf"}


class DateInput(forms.DateInput):
    input_type = "date"

    def __init__(self, **kwargs):
        super().__init__(format="%Y-%m-%d", **kwargs)


class TimeInput(forms.TimeInput):
    input_type = "time"

    def __init__(self, **kwargs):
        super().__init__(format="%H:%M", **kwargs)


class DatesField(forms.Field):
    """Several <input name="extra_dates"> boxes: the same event on more days."""

    class widget(forms.Widget):
        def value_from_datadict(self, data, files, name):
            return data.getlist(name) if hasattr(data, "getlist") else data.get(name)

    def clean(self, value):
        dates = []
        for text in value or []:
            if not text.strip():
                continue
            try:
                dates.append(datetime.date.fromisoformat(text.strip()))
            except ValueError:
                raise forms.ValidationError(_("One of the extra dates is not right."))
        if any(d < timezone.localdate() for d in dates):
            raise forms.ValidationError(_("One of the extra dates has already passed."))
        if len(dates) > 20:
            raise forms.ValidationError(_("Add up to 20 extra dates at a time."))
        return dates


def question_field(question, value=None):
    """The form box for one of the admin's own questions."""
    common = {"label": str(question), "required": False, "initial": value}
    if question.kind == Question.Kind.NUMBER:
        return forms.IntegerField(min_value=0, max_value=10_000_000,
                                  widget=forms.NumberInput(attrs={"inputmode": "numeric"}), **common)
    if question.kind == Question.Kind.YESNO:
        return forms.TypedChoiceField(choices=[("", "—"), ("yes", _("Yes")), ("no", _("No"))], empty_value=None,
                                      coerce=lambda v: v == "yes",
                                      **{**common, "initial": {True: "yes", False: "no"}.get(value, "")})
    return forms.CharField(max_length=500, **common)


def read_answers(form, questions):
    """Collect the answers from a form, and complain about the ones that can't be left empty."""
    answers = {}
    for q in questions:
        value = form.cleaned_data.get(q.field_name)
        if value in (None, ""):
            if q.required and q.field_name not in form.errors:
                form.add_error(q.field_name, _("Please answer this one."))
            continue
        answers[str(q.pk)] = value
    return answers


def media_choices(keep=()):
    options = MediaOption.objects.filter(Q(is_active=True) | Q(key__in=list(keep)))
    return [(o.key, str(o)) for o in options]


class EventForm(forms.ModelForm):
    church = forms.ModelChoiceField(queryset=Church.objects.filter(is_active=True), label=_("church"))
    media_services = forms.MultipleChoiceField(
        required=False, widget=forms.CheckboxSelectMultiple,
        label=_("what do you need from them?"))
    extra_dates = DatesField(required=False, label=_("same event on more days"))
    flyer_file = forms.FileField(required=False, label=_("flyer (picture or PDF)"))
    exception_reason = forms.CharField(required=False, max_length=255, label=_("why do you need this day?"))

    class Meta:
        model = Event
        fields = [
            "church", "title", "event_type", "date", "start_time", "end_time", "location", "description",
            "contact_name", "contact_phone", "expected_attendance", "needs_support", "support_notes",
            "flyer_plan", "flyer_request", "needs_funds", "funds_amount", "funds_notes",
            "needs_media", "media_services", "media_notes",
        ]
        widgets = {
            "date": DateInput(attrs={"data-day-check": "1"}),
            "start_time": TimeInput(),
            "end_time": TimeInput(),
            "description": forms.Textarea(attrs={"rows": 3}),
            "flyer_request": forms.Textarea(attrs={"rows": 3}),
            "funds_amount": forms.NumberInput(attrs={"inputmode": "decimal", "min": 0}),
        }

    def __init__(self, *args, user=None, **kwargs):
        super().__init__(*args, **kwargs)
        self.user = user
        amount = self.initial.get("funds_amount")
        if amount not in (None, "") and Decimal(amount) == int(Decimal(amount)):
            self.initial["funds_amount"] = int(Decimal(amount))  # 8000, not 8000.00
        types = EventType.objects.filter(is_active=True)
        if self.instance.pk:
            types = EventType.objects.filter(Q(is_active=True) | Q(pk=self.instance.event_type_id))
            del self.fields["extra_dates"], self.fields["flyer_file"], self.fields["exception_reason"]
        self.fields["event_type"].queryset = types
        self.fields["flyer_plan"].required = False  # empty means "we have it"
        self.fields["media_services"].choices = media_choices(
            self.instance.media_services or self.initial.get("media_services") or ())
        # Every type's own questions are in the form; the page shows only those of the type picked.
        self.questions = list(Question.objects.filter(event_type__in=types, is_active=True,
                                                      moment=Question.Moment.BEFORE))
        saved = self.instance.answers or self.initial.get("answers") or {}
        for q in self.questions:
            self.fields[q.field_name] = question_field(q, saved.get(str(q.pk)))
        if user is not None and not user.is_reviewer:
            # Church users always create events for their own church.
            del self.fields["church"]

    def clean_date(self):
        date = self.cleaned_data["date"]
        if date < timezone.localdate() and (self.instance.pk is None or self.instance.date != date):
            raise forms.ValidationError(_("This date has already passed."))
        return date

    def clean_flyer_plan(self):
        return self.cleaned_data.get("flyer_plan") or FlyerPlan.OWN

    def clean_flyer_file(self):
        f = self.cleaned_data.get("flyer_file")
        return check_flyer(f) if f else None

    def clean(self):
        data = super().clean()
        start, end = data.get("start_time"), data.get("end_time")
        if start and end and end <= start:
            self.add_error("end_time", _("The end time must be after the start time."))
        if data.get("needs_support") and not data.get("support_notes"):
            self.add_error("support_notes", _("Tell the other churches what help you need."))
        if data.get("needs_funds") and not data.get("funds_notes"):
            self.add_error("funds_notes", _("Say what the money is for."))
        if data.get("needs_media") and not data.get("media_services"):
            self.add_error("media_services", _("Pick at least one."))
        kind = data.get("event_type")
        if kind and kind.flyer_required and data.get("flyer_plan") == FlyerPlan.NONE:
            self.add_error("flyer_plan", _("This kind of event needs a flyer."))
        if kind:
            self.instance.answers = read_answers(self, [q for q in self.questions if q.event_type_id == kind.pk])
        return data

    def question_boxes(self):
        """[(event type id, field)] for the page."""
        return [(q.event_type_id, self[q.field_name], q.required) for q in self.questions]


class TemplateForm(EventForm):
    """The event form without a date, saved as a template instead of an event."""

    name = forms.CharField(label=_("template name"), max_length=150)
    shared = forms.BooleanField(label=_("every church can use it"), required=False)

    def __init__(self, *args, user=None, template=None, **kwargs):
        initial = {}
        if template:
            initial = {**{k: v for k, v in template.data.items() if v not in ("", None)},
                       "name": template.name, "shared": template.church_id is None, "church": template.church_id}
        super().__init__(*args, user=user, initial=initial, **kwargs)
        self.template = template
        for name in ("date", "extra_dates", "flyer_file", "exception_reason"):
            del self.fields[name]
        # Only the name and type are needed: whatever is empty is simply asked each time.
        for name in ("title", "start_time", "location", "contact_name", "contact_phone"):
            self.fields[name].required = False
        if "church" in self.fields:
            self.fields["church"].required = False
        else:
            del self.fields["shared"]
        self.order_fields(["name", "shared", "church"])

    def clean(self):
        data = super().clean()
        if "church" in self.fields and not data.get("shared") and not data.get("church"):
            self.add_error("church", _("Pick a church, or let every church use it."))
        for name in self.fields:  # required questions are asked when the event is added
            if name.startswith("q_") and name in self.errors:
                del self._errors[name]
        return data

    def _post_clean(self):
        """There is no event to check yet."""

    def save(self):
        d = self.cleaned_data
        template = self.template or EventTemplate(created_by=self.user)
        template.name = d["name"]
        template.church = (None if d.get("shared") else d["church"]) if "church" in self.fields else self.user.church
        data = {}
        for key in ("title", "location", "description", "contact_name", "contact_phone", "expected_attendance",
                    "needs_support", "support_notes", "flyer_plan", "flyer_request", "needs_funds", "funds_notes",
                    "needs_media", "media_services", "media_notes"):
            data[key] = d.get(key)
        for key in ("start_time", "end_time"):
            data[key] = d[key].strftime("%H:%M") if d.get(key) else ""
        data["funds_amount"] = str(d["funds_amount"]) if d.get("funds_amount") is not None else ""
        data["event_type"] = d["event_type"].pk
        data["answers"] = self.instance.answers
        template.data = data
        template.save()
        return template


def check_flyer(f):
    if os.path.splitext(f.name)[1].lower() not in ALLOWED_FLYER_EXT:
        raise forms.ValidationError(_("Please upload a picture (JPG, PNG) or a PDF."))
    if f.size > settings.MAX_FLYER_MB * 1024 * 1024:
        raise forms.ValidationError(_("The file is too big (max %(mb)s MB).") % {"mb": settings.MAX_FLYER_MB})
    if images.is_image_name(f.name) and not images.check_image(f):
        raise forms.ValidationError(_("This picture could not be opened. Please try another file."))
    return f


class FlyerUploadForm(forms.Form):
    file = forms.FileField(label=_("Flyer (picture or PDF)"))

    def clean_file(self):
        return check_flyer(self.cleaned_data["file"])


DOCUMENT_EXT = {".pdf", ".doc", ".docx", ".xls", ".xlsx", ".odt", ".png", ".jpg", ".jpeg"}


def check_document(f):
    if f and os.path.splitext(f.name)[1].lower() not in DOCUMENT_EXT:
        raise forms.ValidationError(_("Please upload a PDF, Word, Excel or picture file."))
    if f and f.size > settings.MAX_FLYER_MB * 1024 * 1024:
        raise forms.ValidationError(_("The file is too big (max %(mb)s MB).") % {"mb": settings.MAX_FLYER_MB})
    return f


class FundsSendForm(forms.Form):
    form_file = forms.FileField(label=_("the form (PDF, Word…)"), required=False)
    form_link = forms.URLField(label=_("or a link to an online form"), required=False, assume_scheme="https")
    note = forms.CharField(label=_("note for the church"), required=False, max_length=500)

    def clean_form_file(self):
        return check_document(self.cleaned_data.get("form_file"))

    def clean(self):
        data = super().clean()
        if not self.errors and not data.get("form_file") and not data.get("form_link"):
            raise forms.ValidationError(_("Upload the form or paste its link."))
        return data


class FundsReturnForm(forms.Form):
    completed_file = forms.FileField(label=_("the filled-in form"))

    def clean_completed_file(self):
        return check_document(self.cleaned_data["completed_file"])


class FundsDecideForm(forms.Form):
    amount = forms.DecimalField(label=_("amount approved (RD$)"), required=False, min_value=0, max_digits=10,
                                decimal_places=2)
    note = forms.CharField(label=_("note for the church"), required=False, max_length=500)


class ExternalCalendarForm(forms.ModelForm):
    class Meta:
        model = ExternalCalendar
        fields = ["name", "url", "color", "show_public", "is_active"]
        widgets = {"color": forms.TextInput(attrs={"type": "color"}),
                   "url": forms.TextInput(attrs={"placeholder": "https://calendar.google.com/calendar/ical/…/basic.ics"})}

    def clean_url(self):
        url = self.cleaned_data["url"].strip()
        if not url.lower().startswith(("https://", "http://", "webcal://")):
            raise forms.ValidationError(_("The link must start with https:// or webcal://."))
        return url


class ChangeRequestForm(forms.ModelForm):
    class Meta:
        model = ChangeRequest
        fields = ["cancel", "new_date", "new_start_time", "new_end_time", "new_location", "reason"]
        widgets = {
            "new_date": DateInput(),
            "new_start_time": TimeInput(),
            "new_end_time": TimeInput(),
            "reason": forms.Textarea(attrs={"rows": 3}),
        }

    def clean(self):
        data = super().clean()
        if not data.get("cancel") and not any(
            data.get(f) for f in ("new_date", "new_start_time", "new_end_time", "new_location")
        ):
            raise forms.ValidationError(_("Choose what you want to change, or tick “cancel this event”."))
        if data.get("new_date") and data["new_date"] < timezone.localdate():
            self.add_error("new_date", _("This date has already passed."))
        return data


class ChurchForm(forms.ModelForm):
    class Meta:
        model = Church
        fields = ["name", "color", "is_active"]
        widgets = {"color": forms.TextInput(attrs={"type": "color"})}


class EventTypeForm(forms.ModelForm):
    usual_media = forms.MultipleChoiceField(required=False, widget=forms.CheckboxSelectMultiple,
                                            label=_("usually needs from the media team"))
    result_fields = forms.MultipleChoiceField(required=False, widget=forms.CheckboxSelectMultiple,
                                              choices=RESULT_FIELDS, label=_("results to ask for afterwards"))

    class Meta:
        model = EventType
        fields = ["name_es", "name_en", "icon", "is_active", "auto_approve", "needs_overseer", "usual_minutes",
                  "usual_flyer", "flyer_required", "usual_media", "usually_funds", "result_fields"]
        widgets = {"icon": forms.HiddenInput}

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["usual_media"].choices = media_choices(self.instance.usual_media)

    def clean(self):
        data = super().clean()
        if data.get("auto_approve") and data.get("needs_overseer"):
            self.add_error("auto_approve", _("Choose one: approved automatically, or by the Overseer."))
        if data.get("flyer_required") and data.get("usual_flyer") == FlyerPlan.NONE:
            self.add_error("usual_flyer", _("It must have a flyer, so “not needed” can't be the usual choice."))
        return data


class QuestionForm(forms.ModelForm):
    class Meta:
        model = Question
        fields = ["text_es", "text_en", "kind", "moment", "required", "is_active"]


class MediaOptionForm(forms.ModelForm):
    class Meta:
        model = MediaOption
        fields = ["name_es", "name_en", "is_active"]


class BlockedDateForm(forms.ModelForm):
    class Meta:
        model = BlockedDate
        fields = ["first", "last", "reason"]
        widgets = {"first": DateInput(), "last": DateInput()}

    def clean(self):
        data = super().clean()
        if data.get("first") and data.get("last") and data["last"] < data["first"]:
            self.add_error("last", _("The end can't be before the start."))
        return data


class SiteSettingsForm(forms.ModelForm):
    class Meta:
        model = SiteSettings
        fields = [
            "submission_cycle", "submission_days_before_quarter", "max_events_per_day", "flyer_target_days",
            "flyer_final_days", "nudge_days", "auto_approve_designer_flyers", "funds_form",
        ]
        widgets = {"funds_form": forms.ClearableFileInput}

    def clean_funds_form(self):
        f = self.cleaned_data.get("funds_form")
        return check_document(f) if f and hasattr(f, "content_type") else f

    def clean(self):
        data = super().clean()
        if data.get("max_events_per_day") is not None and data["max_events_per_day"] < 1:
            self.add_error("max_events_per_day", _("Must be at least 1."))
        if (data.get("flyer_target_days") or 0) < (data.get("flyer_final_days") or 0):
            self.add_error("flyer_final_days", _("The final deadline must be the same as or closer to the event than the due date."))
        return data


class QuarterDeadlineForm(forms.ModelForm):
    class Meta:
        model = Quarter
        fields = ["submission_deadline"]
        widgets = {"submission_deadline": DateInput()}


class EmailSettingsForm(forms.ModelForm):
    smtp_password = forms.CharField(
        label=_("email password"), required=False, widget=forms.PasswordInput(render_value=False),
        help_text=_("For Gmail, use an “app password”, not the normal password. Leave empty to keep the saved one."),
    )

    class Meta:
        model = SiteSettings
        fields = ["email_enabled", "email_from", "smtp_username", "smtp_password", "smtp_host", "smtp_port",
                  "site_url", "email_reminders", "email_notifications"]

    def clean(self):
        data = super().clean()
        if data.get("email_enabled") and not data.get("email_from"):
            self.add_error("email_from", _("Enter the email to send from before turning email on."))
        return data

    def save(self, commit=True):
        site = super().save(commit=False)
        if not self.cleaned_data.get("smtp_password"):
            site.smtp_password = SiteSettings.objects.get(pk=site.pk).smtp_password
        if commit:
            site.save()
        return site


MAX_REPORT_PHOTOS = 12
PHOTO_EXT = {".png", ".jpg", ".jpeg", ".webp", ".gif"}


class MultiplePhotoInput(forms.ClearableFileInput):
    allow_multiple_selected = True


class MultiplePhotoField(forms.FileField):
    def clean(self, data, initial=None):
        single = super().clean
        if isinstance(data, (list, tuple)):
            return [single(d, initial) for d in data]
        return [single(data, initial)] if data else []


class EventReportForm(forms.ModelForm):
    photos = MultiplePhotoField(
        label=_("Photos"), required=False,
        widget=MultiplePhotoInput(attrs={"multiple": True, "accept": "image/*"}),
    )

    class Meta:
        model = EventReport
        fields = ["members_attended", "supporters_attended", "supporting_churches", "members_supporting", "fruits",
                  "bible_studies", "invites", "cost", "fragrance"]
        widgets = {
            "supporting_churches": forms.CheckboxSelectMultiple,
            "fragrance": forms.Textarea(attrs={"rows": 4}),
        }

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        event = self.instance.event
        self.fields["photos"].help_text = (_("You can pick several photos at once (up to %(n)s in total).")
                                           % {"n": MAX_REPORT_PHOTOS})
        self.fields["supporting_churches"].queryset = Church.objects.filter(is_active=True).exclude(pk=event.church_id)
        for name, _label in RESULT_FIELDS:
            if not event.event_type.asks(name):
                del self.fields[name]
                if name == "supporters_attended":
                    del self.fields["supporting_churches"]
            else:
                self.fields[name].widget.attrs.update({"inputmode": "decimal" if name == "cost" else "numeric", "min": 0})
        self.fields["members_attended"].widget.attrs.update({"inputmode": "numeric", "min": 0})
        self.questions = list(event.event_type.questions.filter(is_active=True, moment=Question.Moment.AFTER))
        for q in self.questions:
            self.fields[q.field_name] = question_field(q, (self.instance.answers or {}).get(str(q.pk)))

    def question_fields(self):
        return [(self[q.field_name], q.required) for q in self.questions]

    def clean(self):
        data = super().clean()
        # A report saved for later may still have gaps.
        answers = read_answers(self, self.questions) if "submit" in self.data else {
            str(q.pk): data[q.field_name] for q in self.questions if data.get(q.field_name) not in (None, "")}
        self.instance.answers = answers
        return data

    def clean_photos(self):
        files = self.cleaned_data.get("photos") or []
        existing = self.instance.photos.count() if self.instance.pk else 0
        if existing + len(files) > MAX_REPORT_PHOTOS:
            raise forms.ValidationError(_("Too many photos (max %(n)s).") % {"n": MAX_REPORT_PHOTOS})
        for f in files:
            if os.path.splitext(f.name)[1].lower() not in PHOTO_EXT:
                raise forms.ValidationError(_("“%(name)s” is not a photo.") % {"name": f.name})
            if f.size > settings.MAX_FLYER_MB * 1024 * 1024:
                raise forms.ValidationError(_("“%(name)s” is too big (max %(mb)s MB).")
                                            % {"name": f.name, "mb": settings.MAX_FLYER_MB})
            if not images.check_image(f):
                raise forms.ValidationError(_("“%(name)s” is not a photo.") % {"name": f.name})
        return files


class LookForm(forms.ModelForm):
    remove_logo = forms.BooleanField(label=_("remove the logo"), required=False)

    class Meta:
        model = SiteSettings
        fields = ["app_name", "logo", "brand_color"]
        widgets = {"brand_color": forms.TextInput(attrs={"type": "color"}),
                   "logo": forms.FileInput(attrs={"accept": "image/*"})}

    def clean_logo(self):
        f = self.cleaned_data.get("logo")
        if f and hasattr(f, "content_type"):
            if not images.is_image_name(f.name) or not images.check_image(f):
                raise forms.ValidationError(_("Please upload a picture (JPG, PNG) or a PDF."))
            if f.size > 5 * 1024 * 1024:
                raise forms.ValidationError(_("The file is too big (max %(mb)s MB).") % {"mb": 5})
        return f

    def save(self, commit=True):
        site = super().save(commit=False)
        if self.cleaned_data.get("remove_logo"):
            site.logo = ""
        if commit:
            site.save()
        return site
