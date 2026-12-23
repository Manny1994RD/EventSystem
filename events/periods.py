"""Months, quarters and years: the stretches of time people plan and report by."""

import datetime

from django.utils.formats import date_format

from .models import Cycle, Quarter, SiteSettings

MONTHS = {Cycle.MONTH: 1, Cycle.QUARTER: 3, Cycle.YEAR: 12}


def _add_months(date, n):
    index = date.year * 12 + (date.month - 1) + n
    return datetime.date(index // 12, index % 12 + 1, 1)


class Period:
    def __init__(self, span, day):
        self.span = Cycle(span)
        size = MONTHS[self.span]
        self.start = datetime.date(day.year, (day.month - 1) // size * size + 1, 1)
        self.end = _add_months(self.start, size) - datetime.timedelta(days=1)

    def __eq__(self, other):
        return (self.span, self.start) == (other.span, other.start)

    def next(self):
        return Period(self.span, self.end + datetime.timedelta(days=1))

    def previous(self):
        return Period(self.span, self.start - datetime.timedelta(days=1))

    @property
    def query(self):
        return f"span={self.span.value}&on={self.start.isoformat()}"

    @property
    def label(self):
        if self.span == Cycle.MONTH:
            text = date_format(self.start, "F Y")
            return text[:1].upper() + text[1:]
        if self.span == Cycle.YEAR:
            return str(self.start.year)
        return Quarter(year=self.start.year, number=(self.start.month + 2) // 3).label

    @property
    def code(self):
        """Short name for file names, e.g. 2027-Q1."""
        if self.span == Cycle.MONTH:
            return f"{self.start:%Y-%m}"
        if self.span == Cycle.YEAR:
            return str(self.start.year)
        return f"{self.start.year}-Q{(self.start.month + 2) // 3}"

    @property
    def deadline(self):
        """The last day churches can send events for this period."""
        if self.span == Cycle.QUARTER:
            return Quarter.for_date(self.start).submission_deadline  # admins can change one quarter's date
        return self.start - datetime.timedelta(days=SiteSettings.load().submission_days_before_quarter)


def submission_period(day):
    """The period an event on this day is submitted with (monthly, quarterly or yearly, from Settings)."""
    return Period(SiteSettings.load().submission_cycle, day)


def from_request(request, default_day):
    """Read ?span=quarter&on=2027-01-01; anything missing or wrong falls back to the submission cycle."""
    span = request.GET.get("span")
    if span not in Cycle.values:
        span = SiteSettings.load().submission_cycle
    try:
        day = datetime.date.fromisoformat(request.GET.get("on", ""))
        if not 2000 <= day.year <= 2100:
            raise ValueError
    except ValueError:
        day = default_day
    return Period(span, day)
