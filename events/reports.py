"""The Results tab: how the events of a month, quarter or year went, on screen and as Excel or PDF.

Each church sees its own results; the regional team sees every church.
"""

import io

from django.contrib.auth.decorators import login_required
from django.http import HttpResponse
from django.shortcuts import render
from django.utils import timezone
from django.utils.translation import gettext as _

from . import periods, services
from .models import Church, Cycle, Event, EventReport, EventStatus, EventType, Question, TeamRequest

NUMBERS = ["members_attended", "supporters_attended", "members_supporting", "fruits", "bible_studies", "invites", "cost"]


def _filtered(request):
    """(period, events, filters) for this person, from ?span=…&on=…&church=…&type=…"""
    user = request.user
    period = periods.from_request(request, timezone.localdate())
    events = Event.objects.filter(date__gte=period.start, date__lte=period.end).exclude(
        status=EventStatus.DRAFT).select_related("church", "event_type", "reviewed_by").prefetch_related(
        "team_requests__replies__user").order_by("date", "start_time")
    if not user.sees_all_churches:
        events = events.filter(church=user.church) if user.church_id else events.none()
    filters = {"church": "", "type": ""}
    for name, field in (("church", "church_id"), ("type", "event_type_id")):
        value = request.GET.get(name, "")
        if value.isdigit() and (name != "church" or user.sees_all_churches):
            events = events.filter(**{field: int(value)})
            filters[name] = value
    return period, list(events), filters


def _reports_for(events):
    return {r.event_id: r for r in EventReport.objects.filter(
        event__in=events, status=EventReport.Status.SUBMITTED).prefetch_related("supporting_churches", "photos")}


def _totals(reports):
    return {n: sum((getattr(r, n) for r in reports), 0) for n in NUMBERS}


@login_required
def results(request):
    user = request.user
    period, events, filters = _filtered(request)
    today = timezone.localdate()
    reports = _reports_for(events)
    done = [e for e in events if e.status == EventStatus.APPROVED and e.date <= today]
    rows = [(e, reports.get(e.pk)) for e in reversed(done)]
    sent = [r for _e, r in rows if r]
    by_church = []
    if user.sees_all_churches and not filters["church"]:
        for church in Church.objects.filter(is_active=True):
            own = [(e, r) for e, r in rows if e.church_id == church.pk]
            found = [r for _e, r in own if r]
            by_church.append({"church": church, "events": len(own), "missing": len(own) - len(found),
                              "attended": sum(r.total_attendance for r in found), **_totals(found)})
    params = request.GET.copy()
    params["span"], params["on"] = period.span.value, period.start.isoformat()
    return render(request, "events/results.html", {
        "period": period, "spans": Cycle.choices, "rows": rows, "totals": _totals(sent), "sent_count": len(sent),
        "attended": sum(r.total_attendance for r in sent), "missing_count": len(rows) - len(sent),
        "ahead": sum(e.status == EventStatus.APPROVED and e.date > today for e in events),
        "by_church": by_church, "own_totals": _question_totals(rows), "filters": filters, "query": params.urlencode(),
        "churches": Church.objects.filter(is_active=True) if user.sees_all_churches else None,
        "types": EventType.objects.filter(is_active=True), "region": user.sees_all_churches,
    })


def _columns():
    return [_("Date"), _("Time"), _("Church"), _("Event"), _("Type"), _("Place"), _("Contact"), _("Phone"),
            _("Status"), _("Flyer"), _("Late"), _("Exception"), _("Approved / reviewed by"), _("Help needed"),
            _("Media team"), _("Funds (patrocinio)"), _("More answers")]


def _team_text(event, kind, needed):
    if not needed:
        return ""
    req = next((r for r in event.team_requests.all() if r.kind == kind), None)
    if req is None:
        return _("Requested")
    text = req.get_status_display()
    if kind == TeamRequest.Kind.MEDIA and req.assigned:
        text += ": " + ", ".join(str(u) for u in req.assigned)
    if kind == TeamRequest.Kind.FUNDS and req.amount_approved is not None:
        text += f": RD${req.amount_approved:,.2f}"
    return text


def _row(e):
    time = e.start_time.strftime("%H:%M") + (f"–{e.end_time:%H:%M}" if e.end_time else "")
    return [
        e.date.strftime("%d/%m/%Y"), time, e.church.name, e.title, str(e.event_type), e.location,
        e.contact_name, e.contact_phone, e.get_status_display(),
        e.get_flyer_plan_display() if e.flyer_plan == "none" else e.get_flyer_status_display(),
        _("Yes") if e.is_late else "", _("Yes") if e.limit_override else "",
        str(e.reviewed_by or ""), e.support_notes if e.needs_support else "",
        _team_text(e, TeamRequest.Kind.MEDIA, e.needs_media), _team_text(e, TeamRequest.Kind.FUNDS, e.needs_funds),
        _answers_text(e.answers, e, Question.Moment.BEFORE),
    ]


def _answers_text(answers, event, moment):
    return "\n".join(f"{q}: {a}" for q, a in services.answers_of(answers, event.event_type, moment))


def _question_totals(pairs):
    """[(question, total)] adding up every number an admin's own questions brought in."""
    totals = {}
    for _event, report in pairs:
        for key, value in (report.answers if report else {}).items():
            if isinstance(value, int) and not isinstance(value, bool):
                totals[key] = totals.get(key, 0) + value
    questions = Question.objects.filter(pk__in=totals, kind=Question.Kind.NUMBER)
    return [(q, totals[str(q.pk)]) for q in questions]


def _safe(values):
    """Text typed by people must never run as a formula when the file is opened in Excel."""
    return ["'" + v if isinstance(v, str) and v[:1] in "=+-@" and v[:1] else v for v in values]


@login_required
def report_excel(request):
    from openpyxl import Workbook
    from openpyxl.styles import Font, PatternFill
    from openpyxl.utils import get_column_letter

    period, events, _filters = _filtered(request)
    wb = Workbook()
    ws = wb.active
    ws.title = period.code
    ws.append([_("Events report") + f" — {period.label}"])
    ws["A1"].font = Font(bold=True, size=14)
    ws.append([_("Downloaded") + f": {timezone.localtime():%d/%m/%Y %H:%M}"])
    ws.append([])
    ws.append(_columns())
    for cell in ws[4]:
        cell.font = Font(bold=True, color="FFFFFF")
        cell.fill = PatternFill("solid", fgColor="1E3A8A")
    for e in events:
        ws.append(_safe(_row(e)))
    widths = [12, 12, 16, 32, 18, 30, 20, 15, 22, 22, 8, 10, 22, 30, 30, 30, 50]
    for i, w in enumerate(widths, start=1):
        ws.column_dimensions[get_column_letter(i)].width = w
    ws.freeze_panes = "A5"
    _post_event_sheet(wb, events, Font, PatternFill, get_column_letter)
    buf = io.BytesIO()
    wb.save(buf)
    resp = HttpResponse(buf.getvalue(),
                        content_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet")
    resp["Content-Disposition"] = f'attachment; filename="eventos-{period.code}.xlsx"'
    return resp


@login_required
def report_pdf(request):
    from reportlab.lib import colors
    from reportlab.lib.pagesizes import landscape, letter
    from reportlab.lib.styles import getSampleStyleSheet
    from reportlab.lib.units import inch
    from reportlab.platypus import Paragraph, SimpleDocTemplate, Spacer, Table, TableStyle

    from html import escape

    period, events, _filters = _filtered(request)
    reports = _reports_for(events)
    buf = io.BytesIO()
    doc = SimpleDocTemplate(buf, pagesize=landscape(letter), leftMargin=0.4 * inch, rightMargin=0.4 * inch,
                            topMargin=0.5 * inch, bottomMargin=0.5 * inch, title=period.label)
    styles = getSampleStyleSheet()
    small = styles["BodyText"].clone("small", fontSize=7.5, leading=9)
    head = small.clone("head", textColor=colors.white, fontName="Helvetica-Bold")

    def table(cols, rows, widths):
        data = [[Paragraph(escape(c), head) for c in cols]]
        data += [[Paragraph("<br/>".join(escape(part) for part in str(v).split("\n")), small) for v in row]
                 for row in rows]
        t = Table(data, repeatRows=1, colWidths=[w * inch for w in widths])
        t.setStyle(TableStyle([
            ("BACKGROUND", (0, 0), (-1, 0), colors.HexColor("#1E3A8A")),
            ("ROWBACKGROUNDS", (0, 1), (-1, -1), [colors.white, colors.HexColor("#F1F5F9")]),
            ("GRID", (0, 0), (-1, -1), 0.25, colors.HexColor("#CBD5E1")),
            ("VALIGN", (0, 0), (-1, -1), "TOP"),
        ]))
        return t

    def day(e):
        return e.date.strftime("%d/%m/%Y")

    story = [
        Paragraph(escape(_("Events report") + f" — {period.label}"), styles["Title"]),
        Paragraph(_("Downloaded") + f": {timezone.localtime():%d/%m/%Y %H:%M} · "
                  + _("%(n)s events") % {"n": len(events)}, styles["Normal"]),
        Spacer(1, 10),
    ]
    if events:
        rows = []
        for e in events:
            r = _row(e)
            rows.append([r[0], r[1], r[2], r[3], r[4], r[5], f"{r[6]}\n{r[7]}", r[8], r[9]])
        story.append(table([_("Date"), _("Time"), _("Church"), _("Event"), _("Type"), _("Place"), _("Contact"),
                            _("Status"), _("Flyer")], rows, [0.75, 0.75, 1.0, 1.9, 1.0, 1.7, 1.2, 1.0, 1.0]))
    else:
        story.append(Paragraph(_("No events match these filters."), styles["Normal"]))
    if reports:
        rows = []
        for e in events:
            if e.pk not in reports:
                continue
            x = reports[e.pk]
            ask = e.event_type.asks
            rows.append([day(e), e.church.name, e.title, x.members_attended,
                         *[getattr(x, n) if ask(n) else "" for n in NUMBERS[1:-1]],
                         f"{x.cost:,.2f}" if ask("cost") else "",
                         "\n".join(filter(None, [_answers_text(x.answers, e, Question.Moment.AFTER), x.fragrance]))])
        t = _totals(reports.values())
        rows.append(["", "", _("Total"), t["members_attended"], t["supporters_attended"], t["members_supporting"],
                     t["fruits"], t["bible_studies"], t["invites"], f"{t['cost']:,.2f}", ""])
        story += [Spacer(1, 16), Paragraph(_("Results"), styles["Heading2"]),
                  table([_("Date"), _("Church"), _("Event"), _("Members"), _("Supporters"), _("Members who supported"),
                         _("Fruits"), _("Bible studies"), _("Invites"), _("Cost (RD$)"), _("More answers and fragrance")], rows,
                        [0.75, 0.9, 1.6, 0.7, 0.8, 0.8, 0.55, 0.65, 0.6, 0.85, 2.0])]
    doc.build(story)
    resp = HttpResponse(buf.getvalue(), content_type="application/pdf")
    resp["Content-Disposition"] = f'attachment; filename="eventos-{period.code}.pdf"'
    return resp


def _post_event_sheet(wb, events, Font, PatternFill, get_column_letter):
    ws = wb.create_sheet(_("After the event"))
    ws.append([_("Date"), _("Church"), _("Event"), _("Type"), _("Report"), _("Members"), _("Supporters"),
               _("Supporting churches"), _("Members who supported"), _("Fruits"), _("Bible studies"), _("Invites"),
               _("Cost (RD$)"), _("Photos"), _("Fragrance"), _("More answers")])
    for cell in ws[1]:
        cell.font = Font(bold=True, color="FFFFFF")
        cell.fill = PatternFill("solid", fgColor="1E3A8A")
    reports = _reports_for(events)
    totals = _totals(reports.values())
    for e in events:
        if e.status != EventStatus.APPROVED:
            continue
        start = [e.date.strftime("%d/%m/%Y"), e.church.name, e.title, str(e.event_type)]
        r = reports.get(e.pk)
        if r is None:
            ws.append(_safe(start + [_("Not sent")]))
            continue
        ask = e.event_type.asks
        shown = {n: (float(r.cost) if n == "cost" else getattr(r, n)) if ask(n) else "" for n in NUMBERS}
        ws.append(_safe(start + [
            _("Sent"), shown["members_attended"], shown["supporters_attended"],
            ", ".join(c.name for c in r.supporting_churches.all()), shown["members_supporting"], shown["fruits"],
            shown["bible_studies"], shown["invites"], shown["cost"], len(r.photos.all()), r.fragrance,
            _answers_text(r.answers, e, Question.Moment.AFTER),
        ]))
    ws.append([])
    ws.append([_("Total"), "", "", "", "", totals["members_attended"], totals["supporters_attended"], "",
               totals["members_supporting"], totals["fruits"], totals["bible_studies"], totals["invites"],
               float(totals["cost"])])
    for cell in ws[ws.max_row]:
        cell.font = Font(bold=True)
    for i, w in enumerate([12, 16, 32, 20, 12, 10, 11, 26, 12, 9, 13, 9, 12, 8, 50, 50], start=1):
        ws.column_dimensions[get_column_letter(i)].width = w
    ws.freeze_panes = "A2"
