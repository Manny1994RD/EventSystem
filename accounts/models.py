from django.contrib.auth.models import AbstractUser
from django.db import models
from django.utils.translation import gettext_lazy as _


class Role(models.TextChoices):
    CHURCH_LEADER = "church_leader", _("Church Leader")
    CHURCH_REP = "church_rep", _("Church Events Rep")
    REGIONAL_REP = "regional_rep", _("Regional Events Rep")
    OVERSEER = "overseer", _("Overseer")
    DESIGNER = "designer", _("Graphic Designer")
    MEDIA = "media", _("Media Team")
    FUNDS = "funds", _("Funds / Sponsorship")
    BAPTIZER = "baptizer", _("Baptizer")
    TECH_ADMIN = "tech_admin", _("Tech Admin")


CHURCH_ROLES = {Role.CHURCH_LEADER, Role.CHURCH_REP}
REVIEWER_ROLES = {Role.REGIONAL_REP, Role.OVERSEER}


class User(AbstractUser):
    role = models.CharField(_("role"), max_length=20, choices=Role.choices, default=Role.CHURCH_REP)
    church = models.ForeignKey(
        "events.Church", verbose_name=_("church"), null=True, blank=True,
        on_delete=models.PROTECT, related_name="users",
    )
    phone = models.CharField(_("phone"), max_length=30, blank=True)
    language = models.CharField(_("language"), max_length=5, choices=[("es", "Español"), ("en", "English")], default="es")
    # Small churches: one person often does more than one job.
    also_designer = models.BooleanField(_("also makes flyers and invitations"), default=False)
    also_media = models.BooleanField(_("also in the media team"), default=False)
    also_funds = models.BooleanField(_("also in charge of funds (patrocinio)"), default=False)
    also_baptizer = models.BooleanField(_("also baptizes"), default=False)
    # Secret channel name in the ntfy app; empty while the person doesn't use it.
    ntfy_topic = models.CharField(max_length=60, blank=True, editable=False)
    is_app_admin = models.BooleanField(
        _("can manage users and settings"), default=False,
        help_text=_("Lets this person add users and churches and change settings."),
    )

    class Meta:
        ordering = ["first_name", "last_name", "username"]

    def __str__(self):
        return self.get_full_name() or self.username

    @property
    def is_church_user(self):
        return self.role in CHURCH_ROLES

    @property
    def is_reviewer(self):
        """Regional Events Rep or Overseer: approve events, move dates, override the daily limit."""
        return self.role in REVIEWER_ROLES

    @property
    def can_review_flyers(self):
        """Either the Overseer or the Regional Events Rep can review flyers."""
        return self.role in REVIEWER_ROLES

    @property
    def is_designer(self):
        return self.role == Role.DESIGNER or self.also_designer

    @property
    def is_media(self):
        return self.role == Role.MEDIA or self.also_media

    @property
    def is_funds(self):
        return self.role == Role.FUNDS or self.also_funds

    @property
    def is_baptizer(self):
        return self.role == Role.BAPTIZER or self.also_baptizer

    @property
    def can_create_events(self):
        return self.is_reviewer or bool(self.is_church_user and self.church_id)

    @property
    def can_manage(self):
        return self.is_superuser or self.is_app_admin or self.role == Role.TECH_ADMIN

    @property
    def sees_all_churches(self):
        return (self.is_reviewer or self.can_manage
                or self.role in (Role.DESIGNER, Role.MEDIA, Role.FUNDS))
