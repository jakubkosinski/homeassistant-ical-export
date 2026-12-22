"""Tests for the RFC 5545 serializer."""

import uuid
from datetime import UTC, date, datetime, timedelta, timezone

from icalendar import Calendar

from custom_components.ical_export.ics import (
    IcsEvent,
    build_calendar,
    escape_text,
    fold,
    html_to_text,
    make_uid,
)

NOW = datetime(2026, 1, 1, tzinfo=UTC)


def test_escape():
    assert escape_text("a,b;c\\d\ne") == "a\\,b\\;c\\\\d\\ne"


def test_fold_respects_utf8_and_length():
    line = "SUMMARY:" + "zażółć gęślą jaźń " * 10
    folded = fold(line)
    for part in folded.split("\r\n"):
        assert len(part.encode()) <= 75
    assert folded.replace("\r\n ", "") == line


def test_all_day_and_timed_events_parse():
    tz = timezone(timedelta(hours=2))
    events = [
        IcsEvent(date(2026, 3, 1), date(2026, 3, 2), "Holiday, fun", uid="a"),
        IcsEvent(
            datetime(2026, 3, 1, 12, 0, tzinfo=tz),
            datetime(2026, 3, 1, 13, 0, tzinfo=tz),
            "Meeting",
            description="Line1\nLine2",
            location="Room; 1",
            source="calendar.x",
        ),
    ]
    text = build_calendar("Test", events, 15, now=NOW)
    assert "DTSTART;VALUE=DATE:20260301" in text
    assert "DTSTART:20260301T100000Z" in text
    parsed = Calendar.from_ical(text)
    items = list(parsed.walk("VEVENT"))
    assert len(items) == 2
    assert str(items[0]["SUMMARY"]) == "Holiday, fun"
    assert str(items[1]["DESCRIPTION"]) == "Line1\nLine2"
    assert str(parsed["X-WR-CALNAME"]) == "Test"


def test_uid_stable_and_recurrence_distinct():
    a = IcsEvent(NOW, NOW, "x", source="calendar.x")
    assert make_uid(a) == make_uid(a)
    r1 = IcsEvent(NOW, NOW, "x", uid="u", recurrence_id="1")
    r2 = IcsEvent(NOW, NOW, "x", uid="u", recurrence_id="2")
    assert make_uid(r1) != make_uid(r2)


def test_uid_with_control_chars_cannot_inject_lines():
    evil = IcsEvent(
        start=NOW,
        end=NOW,
        summary="x",
        uid="abc\r\nBEGIN:VALARM\r\nACTION:DISPLAY\r\nEND:VALARM",
        recurrence_id="20260101\nX-EVIL:1",
    )
    uid = make_uid(evil)
    assert "\r" not in uid and "\n" not in uid

    body = build_calendar("t", [evil], now=NOW)
    event = next(c for c in Calendar.from_ical(body).walk("VEVENT"))
    assert not list(event.walk("VALARM"))
    assert "X-EVIL" not in event
    assert "X-EVIL" not in body.replace("\r\n", "")


def test_uid_given_as_uuid_object_is_serialized():
    value = uuid.UUID("12345678-1234-5678-1234-567812345678")
    event = IcsEvent(NOW, NOW, "x", uid=value)  # type: ignore[arg-type]
    assert make_uid(event) == f"{value}@ical_export"
    assert f"UID:{value}@ical_export" in build_calendar("c", [event], now=NOW)


NEWSLETTER = (
    '<h4 dir="ltr"><b>Bake Sale</b></h4><br><br><p>Join us &amp; bring a treat!</p>'
    "<ul><li><strong>March 6, 2026</strong></li><li><strong>3:00 PM, Main Hall</strong></li></ul>"
    '<p>Questions? <a href="https://example.com/signup" target="_blank">'
    "<u>Sign up here</u></a>.</p>"
)


def test_html_description_becomes_plain_text():
    assert html_to_text(NEWSLETTER) == (
        "Bake Sale\n"
        "\n"
        "Join us & bring a treat!\n"
        "\u2022 March 6, 2026\n"
        "\u2022 3:00 PM, Main Hall\n"
        "Questions? Sign up here: https://example.com/signup."
    )


def test_html_lists_line_breaks_and_links():
    nested = "<ul><li>Bring<ul><li>water</li><li>a snack</li></ul></li><li>Shoes</li></ul>"
    assert html_to_text(nested) == "\u2022 Bring\n  \u2022 water\n  \u2022 a snack\n\u2022 Shoes"
    for br in ("<br>", "<br/>", "<br />", "<BR>", "</br>"):
        assert html_to_text(f"One{br}Two") == "One\nTwo"
    assert html_to_text("A<br><br><br><br>B<p></p><div></div>C") == "A\n\nB\nC"
    assert html_to_text('<a href="https://example.com">https://example.com</a>') == (
        "https://example.com"
    )
    assert html_to_text('<a href="mailto:a@example.com">a@example.com</a>') == "a@example.com"
    assert html_to_text("<p>caf&eacute;&nbsp;&lt;3 &#8211; 3 < 5</p>") == (
        "caf\u00e9 <3 \u2013 3 < 5"
    )


def test_malformed_html_keeps_its_text():
    assert html_to_text("<p>Bring <b>forms<p>and <i>fees</ul></div>") == "Bring forms\nand fees"
    assert html_to_text('<p>Sign up <a href="https://example.com">here') == (
        "Sign up here: https://example.com"
    )


def test_plain_description_is_unchanged():
    for text in ("Line1\n\n\n  Line2  ", "a < b", "Tom & Jerry, 5 > 4", "R&D; meeting"):
        assert html_to_text(text) == text
    assert html_to_text(None) == ""
    assert html_to_text("") == ""


def test_html_description_is_exported_as_text():
    events = [
        IcsEvent(NOW, NOW, "Sale", uid="a", description=NEWSLETTER),
        IcsEvent(NOW, NOW, "Empty", uid="b", description="<p><br></p>"),
    ]
    items = list(Calendar.from_ical(build_calendar("c", events, now=NOW)).walk("VEVENT"))
    assert str(items[0]["DESCRIPTION"]) == html_to_text(NEWSLETTER)
    assert "DESCRIPTION" not in items[1]
