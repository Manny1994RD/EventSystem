import os

from django.core.management.base import BaseCommand

from accounts.models import Role, User
from events.models import RESULT_FIELDS, Church, EventType, Question, SiteSettings

CHURCHES = [
    ("Santiago", "#2563eb"),
    ("La Vega", "#16a34a"),
    ("Moca", "#d97706"),
    ("Jarabacoa", "#9333ea"),
    ("Puerto Plata", "#dc2626"),
]

# (Spanish, English, icon, full report)
EVENT_TYPES = [
    ("Confraternidad bíblica", "Bible social", "book", True),
    ("Seminario", "Seminar", "file", True),
    ("Jornada de limpieza", "Cleanup", "trash", False),
    ("Donación de sangre", "Blood donation", "drop", False),
    ("Actividad juvenil", "Youth activity", "star", False),
    ("Evangelismo / alcance", "Outreach", "message", False),
    ("Otro", "Other", "calendar", False),
]
# Added in version 2 of the list.
MORE_EVENT_TYPES = [
    ("Culto especial", "Special service", "church", False),
    ("Noche cultural o de comida", "Cultural or food night", "food", True),
    ("Concierto o alabanza", "Concert or praise", "music", False),
    ("Actividad de niños", "Children's activity", "smile", False),
    ("Actividad de mujeres", "Women's activity", "users", False),
    ("Actividad de hombres", "Men's activity", "users", False),
    ("Día familiar", "Family day", "home", False),
    ("Deportes", "Sports", "trophy", False),
    ("Taller o entrenamiento", "Workshop or training", "edit", False),
    ("Jornada médica", "Health fair", "heart", False),
    ("Entrega de alimentos o ayuda", "Food or aid drive", "gift", False),
    ("Visita a hospital o asilo", "Hospital or care home visit", "handshake", False),
    ("Siembra de árboles", "Tree planting", "sprout", False),
    ("Recaudación de fondos", "Fundraiser", "money", False),
]
CATALOG_VERSION = 3


class Command(BaseCommand):
    help = "Create the starting churches, event types and settings. Safe to run more than once."

    def handle(self, *args, **options):
        site = SiteSettings.load()
        if not Church.objects.exists():
            for name, color in CHURCHES:
                Church.objects.create(name=name, color=color)
            self.stdout.write("Created churches.")
        if site.catalog_version < CATALOG_VERSION:
            # Runs once per version, so types an admin renames or turns off later stay that way.
            fresh = not EventType.objects.exists()
            for es, en, icon, full in EVENT_TYPES + MORE_EVENT_TYPES:
                existing = EventType.objects.filter(name_en__iexact=en).first()
                if existing:
                    if existing.icon == "calendar" and icon != "calendar":
                        existing.icon = icon
                        existing.save(update_fields=["icon"])
                elif fresh or (site.catalog_version < 2 and (es, en, icon, full) in MORE_EVENT_TYPES):
                    kind = EventType(name_es=es, name_en=en, icon=icon)
                    if full:
                        kind.result_fields = [name for name, _label in RESULT_FIELDS]
                    kind.save()
            # Version 3: Bible socials don't wait for anybody, and blood drives say how many people donated.
            EventType.objects.filter(name_en__iexact="Bible social").update(auto_approve=True)
            blood = EventType.objects.filter(name_en__iexact="Blood donation").first()
            if blood and not blood.questions.exists():
                Question.objects.create(event_type=blood, text_es="¿Cuántas personas donaron sangre?",
                                        text_en="How many people donated blood?")
            site.catalog_version = CATALOG_VERSION
            site.save(update_fields=["catalog_version"])
            self.stdout.write("Event types are up to date.")

        from accounts import setup as first_run

        if not User.objects.exists() and not os.environ.get("ADMIN_USERNAME"):
            code = first_run.setup_code()
            self.stdout.write(self.style.WARNING(
                "\n================================================================\n"
                f"  FIRST-TIME SETUP CODE:  {code}\n"
                "  Open the app in your browser and enter this code to create\n"
                "  the first admin account. (Also saved in setup-code.txt.)\n"
                "================================================================\n"))

        username = os.environ.get("ADMIN_USERNAME")
        password = os.environ.get("ADMIN_PASSWORD")
        if username and password and not User.objects.filter(username=username).exists():
            User.objects.create_superuser(
                username=username, password=password, first_name="Tech", last_name="Admin",
                role=Role.TECH_ADMIN, is_app_admin=True,
            )
            self.stdout.write(f"Created admin user '{username}'.")
