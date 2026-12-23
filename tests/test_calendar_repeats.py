import datetime as dt

import pytest

from ghost_server.tools.web import events_on


def ics(*events):
    return "BEGIN:VCALENDAR\r\n" + "".join("BEGIN:VEVENT\r\n" + "\r\n".join(e) + "\r\nEND:VEVENT\r\n" for e in events) + "END:VCALENDAR"


def dates(text, start, count):
    d0 = dt.date.fromisoformat(start)
    return [(d0 + dt.timedelta(days=n)).isoformat() for n in range(count) if events_on(text, d0 + dt.timedelta(days=n))]


def test_birthdays_every_year():
    t = ics(["DTSTART;VALUE=DATE:20190512", "DTEND;VALUE=DATE:20190513", "RRULE:FREQ=YEARLY", "SUMMARY:Birthday"])
    assert events_on(t, dt.date(2027, 5, 12)) == [("all day", "Birthday")]
    assert dates(t, "2027-05-01", 31) == ["2027-05-12"] and not events_on(t, dt.date(2018, 5, 12))


@pytest.mark.parametrize("rule, want", [
    ("FREQ=MONTHLY", ["2027-01-12", "2027-02-12"]),
    ("FREQ=MONTHLY;BYDAY=2TU", ["2027-01-12", "2027-02-09"]),
    ("FREQ=MONTHLY;BYMONTHDAY=-1", ["2027-01-31", "2027-02-28"]),
    ("FREQ=WEEKLY;INTERVAL=2;BYDAY=TU", ["2027-01-12", "2027-01-26", "2027-02-09", "2027-02-23"]),
    ("FREQ=DAILY;COUNT=3", ["2027-01-12", "2027-01-13", "2027-01-14"]),
    ("FREQ=WEEKLY;UNTIL=20270119T235959Z", ["2027-01-12", "2027-01-19"]),
    ("FREQ=WEEKLY;UNTIL=20270126", ["2027-01-12", "2027-01-19", "2027-01-26"]),
    ("FREQ=NONSENSE", ["2027-01-12"]),
])
def test_repeats(rule, want):
    assert dates(ics(["DTSTART;TZID=Australia/Melbourne:20270112T093000", "RRULE:" + rule, "SUMMARY:x"]), "2027-01-01", 59) == want


def test_skipped_and_moved_repeats():
    t = ics(["UID:a", "DTSTART:20270104T170000", "RRULE:FREQ=WEEKLY", "EXDATE:20270111T170000", "SUMMARY:Soccer"],
            ["UID:a", "RECURRENCE-ID:20270118T170000", "DTSTART:20270119T180000", "SUMMARY:Soccer (moved)"],
            ["UID:a", "RECURRENCE-ID:20270125T170000", "DTSTART:20270125T170000", "STATUS:CANCELLED", "SUMMARY:Soccer"])
    assert dates(t, "2027-01-01", 34) == ["2027-01-04", "2027-01-19", "2027-02-01"]
    assert events_on(t, dt.date(2027, 1, 19)) == [("18:00", "Soccer (moved)")]


def test_a_holiday_shows_on_every_day_of_it():
    t = ics(["DTSTART;VALUE=DATE:20270110", "DTEND;VALUE=DATE:20270113", "SUMMARY:Beach"])
    assert dates(t, "2027-01-05", 15) == ["2027-01-10", "2027-01-11", "2027-01-12"]


def test_the_time_stays_put_across_daylight_saving():
    t = ics(["DTSTART;TZID=Australia/Melbourne:20270330T093000", "RRULE:FREQ=WEEKLY", "SUMMARY:x"])
    assert events_on(t, dt.date(2027, 4, 6)) == [("09:30", "x")]


def test_a_reminder_inside_an_event_is_not_its_title():
    t = ics(["DTSTART:20270112T093000", "BEGIN:VALARM", "SUMMARY:Alarm", "END:VALARM", "SUMMARY:Lunch\\, Mum\\; Dad"])
    assert events_on(t, dt.date(2027, 1, 12)) == [("09:30", "Lunch, Mum; Dad")]
