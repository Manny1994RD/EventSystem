import datetime

from django.core.management import call_command
from django.core.management.base import BaseCommand
from django.utils import timezone

from accounts.models import Role, User
from events import services
from events.models import Church, Event, EventReport, EventType

PASSWORD = "demo12345"


class Command(BaseCommand):
    help = "Add demo users and events to try the app. Do NOT run on the real server."

    def handle(self, *args, **options):
        call_command("setup_initial")
        churches = {c.name: c for c in Church.objects.all()}

        def user(username, first, role, church=None, admin=False):
            u, created = User.objects.get_or_create(username=username, defaults=dict(
                first_name=first, role=role, church=church, is_app_admin=admin, phone="809-555-0100"))
            if created:
                u.set_password(PASSWORD)
                u.save()
            return u

        user("regional", "Rosa (Regional)", Role.REGIONAL_REP, admin=True)
        user("overseer", "Pastor Juan (Overseer)", Role.OVERSEER)
        user("designer", "Luis (Designer)", Role.DESIGNER)
        reps = {}
        for name in churches:
            slug = name.lower().replace(" ", "")
            reps[name] = user(f"rep.{slug}", f"Rep {name}", Role.CHURCH_REP, churches[name])
            user(f"leader.{slug}", f"Leader {name}", Role.CHURCH_LEADER, churches[name])

        user("media", "Ana (Media)", Role.MEDIA)
        user("media2", "Carlos (Media)", Role.MEDIA)
        user("funds", "Elena (Funds)", Role.FUNDS)
        baptizer = user("baptizer", "Marcos (Baptizer)", Role.BAPTIZER)

        if Event.objects.exists():
            self.stdout.write("Demo events already exist.")
            return
        types = {t.name_en: t for t in EventType.objects.all()}
        today = timezone.localdate()
        reviewer = User.objects.get(username="overseer")

        def event(church, title, kind, days, action="approve", hour=18, **extra):
            e = Event.objects.create(
                church=churches[church], title=title, event_type=types[kind], date=today + datetime.timedelta(days=days),
                start_time=datetime.time(hour), end_time=datetime.time(hour + 2), location=f"Iglesia de {church}",
                description="Evento de ejemplo.", contact_name=reps[church].first_name, contact_phone="809-555-0100",
                created_by=reps[church], **extra)
            if action != "draft":
                services.submit_event(e, reps[church])
            if action == "approve" and e.status == "submitted":
                services.review_event(e, reviewer, "approve")
            return e

        youth = event("Santiago", "Noche de jóvenes", "Youth activity", 5, needs_media=True, media_services=["photo", "sound"])
        services.set_baptizer(youth, reviewer, {"person": baptizer})
        event("La Vega", "Seminario de familia", "Seminar", 9, flyer_plan="design",
              flyer_request="Azul, con una familia. Que diga: Hogares sobre la Roca.")
        event("Puerto Plata", "Donación de sangre", "Blood donation", 16, hour=9, flyer_plan="none",
              needs_support=True, support_notes="5 voluntarios para la mesa de registro")
        event("Santiago", "Noche mexicana", "Cultural or food night", 24, needs_funds=True, funds_amount=8000,
              funds_notes="Comida y decoración")
        event("Jarabacoa", "Siembra de árboles", "Tree planting", 30, "submit", hour=8, flyer_plan="none")
        event("Moca", "Concierto de alabanza", "Concert or praise", 38, "submit", needs_media=True,
              media_services=["live", "sound", "video"], needs_funds=True, funds_amount=15000, funds_notes="Alquiler de sonido")
        event("Santiago", "Día familiar", "Family day", 45, "draft")
        for church, title, kind, days, members, fruits in (
                ("Santiago", "Confraternidad bíblica", "Bible social", -6, 45, 3),
                ("La Vega", "Jornada de limpieza", "Cleanup", -12, 28, 0),
                ("Moca", "Seminario de liderazgo", "Seminar", -20, 36, 2),
                ("Santiago", "Culto de oración", "Special service", -2, None, 0)):
            e = event(church, title, kind, days, flyer_plan="none")
            if members:
                EventReport.objects.create(
                    event=e, members_attended=members, supporters_attended=8, fruits=fruits, bible_studies=fruits * 2,
                    invites=20, cost=2500, fragrance="Una familia visitante pidió un estudio bíblico.",
                    status="submitted", submitted_by=reps[church], submitted_at=timezone.now())
        services.save_template(Event.objects.get(title="Noche mexicana"), reps["Santiago"])
        self.stdout.write(self.style.SUCCESS(f"Demo data loaded. Every demo user's password is: {PASSWORD}"))
