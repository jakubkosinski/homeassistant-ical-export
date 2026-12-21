"""Minimal RFC 5545 serializer. Has no Home Assistant dependencies."""

from __future__ import annotations

import hashlib
import html
import re
from collections.abc import Iterable
from dataclasses import dataclass
from datetime import UTC, date, datetime
from html.parser import HTMLParser

PRODID = "-//ical_export//Home Assistant//EN"


@dataclass(frozen=True)
class IcsEvent:
    """Plain event representation decoupled from HA's CalendarEvent."""

    start: date | datetime
    end: date | datetime
    summary: str
    uid: str | None = None
    recurrence_id: str | None = None
    description: str | None = None
    location: str | None = None
    source: str = ""


def escape_text(value: str) -> str:
    """Escape a TEXT value."""
    return (
        value.replace("\\", "\\\\")
        .replace(";", "\\;")
        .replace(",", "\\,")
        .replace("\r\n", "\\n")
        .replace("\n", "\\n")
        .replace("\r", "\\n")
    )


# Only these tags mark a value as HTML, so plain text such as "a < b" is left alone.
_HTML_TAG = re.compile(
    r"</?(?:a|b|i|u|s|p|br|hr|div|span|font|strong|em|small|sub|sup|code|pre|blockquote"
    r"|h[1-6]|ul|ol|li|table|thead|tbody|tr|td|th|img)\b[^>]*>",
    re.IGNORECASE,
)
_ENTITY = re.compile(r"&(?:#\d+|#x[0-9a-f]+|[a-z][a-z0-9]*);", re.IGNORECASE)
_BLOCK_TAGS = frozenset(
    {"p", "div", "h1", "h2", "h3", "h4", "h5", "h6", "li", "blockquote", "pre", "table", "tr", "hr"}
)
_LIST_TAGS = frozenset({"ul", "ol"})


class _TextExtractor(HTMLParser):
    """Collect the text of an HTML fragment, with line breaks where blocks end."""

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.text = ""
        self.lists = 0
        self.link: tuple[str, int] | None = None  # (href, where its text starts)

    def _at_line_start(self) -> bool:
        return self.text.rstrip(" ").endswith("\n") or not self.text.strip(" ")

    def _newline(self) -> None:
        if not self._at_line_start():
            self.text += "\n"

    def _end_link(self) -> None:
        if self.link is None:
            return
        href, start = self.link
        self.link = None
        label = self.text[start:].strip()
        if not label:
            if self.text and not self.text[-1].isspace():
                self.text += " "
            self.text += href
        elif label not in (href, href.removeprefix("mailto:")):
            self.text = f"{self.text.rstrip()}: {href}"

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        if tag == "br":
            self.text += "\n"
        elif tag == "a":
            self._end_link()
            href = (dict(attrs).get("href") or "").strip()
            if href:
                self.link = (href, len(self.text))
        elif tag in _LIST_TAGS:
            self._newline()
            self.lists += 1
        elif tag in _BLOCK_TAGS:
            self._newline()
            if tag == "li":
                self.text += "  " * max(self.lists - 1, 0) + "\u2022 "

    def handle_startendtag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        self.handle_starttag(tag, attrs)  # <br/> is one line break, not two

    def handle_endtag(self, tag: str) -> None:
        if tag == "br":
            self.text += "\n"
        elif tag == "a":
            self._end_link()
        elif tag in _LIST_TAGS:
            self.lists = max(self.lists - 1, 0)
            self._newline()
        elif tag in _BLOCK_TAGS:
            self._newline()

    def handle_data(self, data: str) -> None:
        data = data.replace("\xa0", " ").replace("\r\n", "\n").replace("\r", "\n")
        if not data.strip():
            if not self._at_line_start() and not self.text.endswith(" "):
                self.text += " "
            return
        data = re.sub(r"[ \t\f\v]+", " ", data).replace("\n ", "\n")
        if self._at_line_start():
            data = data.lstrip()
        elif self.text.endswith(" "):
            data = data.lstrip(" ")
        self.text += data

    def close(self) -> None:
        super().close()
        self._end_link()


def html_to_text(value: str | None) -> str:
    """Return a description as plain text, since calendar apps show HTML markup as-is.

    Values without HTML markup are returned unchanged.
    """
    if not value:
        return ""
    if not _HTML_TAG.search(value) and all(
        html.unescape(entity) == entity for entity in _ENTITY.findall(value)
    ):
        return value
    parser = _TextExtractor()
    try:
        parser.feed(value)
        parser.close()
    except Exception:  # noqa: BLE001 - one odd description must not break the feed
        return value
    lines = [line.rstrip() for line in parser.text.split("\n")]
    return re.sub(r"\n{3,}", "\n\n", "\n".join(lines)).strip()


def fold(line: str) -> str:
    """Fold a content line to at most 75 octets, never splitting UTF-8 chars."""
    if len(line.encode()) <= 75:
        return line
    parts: list[str] = []
    current = ""
    limit = 75
    for char in line:
        if len((current + char).encode()) > limit:
            parts.append(current)
            current = char
            limit = 74  # continuation lines start with a space
        else:
            current += char
    parts.append(current)
    return "\r\n ".join(parts)


def _format_dt(value: date | datetime) -> tuple[str, str]:
    """Return (parameter suffix, formatted value)."""
    if isinstance(value, datetime):
        if value.tzinfo is None:
            value = value.replace(tzinfo=UTC)
        return "", value.astimezone(UTC).strftime("%Y%m%dT%H%M%SZ")
    return ";VALUE=DATE", value.strftime("%Y%m%d")


def _has_control_chars(value: str) -> bool:
    return any(ord(char) < 0x20 or ord(char) == 0x7F for char in value)


def make_uid(event: IcsEvent) -> str:
    """Stable UID; instances of recurring events get a distinct suffix.

    UIDs come from third-party calendars and are written unescaped, so one holding
    control characters (e.g. CRLF) is replaced by a hash to prevent injecting lines.
    """
    if event.uid:
        base = str(event.uid)
        if event.recurrence_id:
            base = f"{base}_{event.recurrence_id}"
        if _has_control_chars(base):
            base = hashlib.sha256(base.encode()).hexdigest()[:32]
        return f"{base}@ical_export"
    start = _format_dt(event.start)[1]
    digest = hashlib.sha256(f"{event.source}|{event.summary}|{start}".encode()).hexdigest()[:32]
    return f"{digest}@ical_export"


def build_calendar(
    name: str,
    events: Iterable[IcsEvent],
    refresh_minutes: int = 15,
    now: datetime | None = None,
) -> str:
    """Build a VCALENDAR document."""
    stamp = (now or datetime.now(UTC)).astimezone(UTC).strftime("%Y%m%dT%H%M%SZ")
    lines = [
        "BEGIN:VCALENDAR",
        "VERSION:2.0",
        f"PRODID:{PRODID}",
        "CALSCALE:GREGORIAN",
        "METHOD:PUBLISH",
        f"X-WR-CALNAME:{escape_text(name)}",
        f"REFRESH-INTERVAL;VALUE=DURATION:PT{refresh_minutes}M",
        f"X-PUBLISHED-TTL:PT{refresh_minutes}M",
    ]
    for event in events:
        start_param, start_val = _format_dt(event.start)
        end_param, end_val = _format_dt(event.end)
        lines += [
            "BEGIN:VEVENT",
            f"UID:{make_uid(event)}",
            f"DTSTAMP:{stamp}",
            f"DTSTART{start_param}:{start_val}",
            f"DTEND{end_param}:{end_val}",
            f"SUMMARY:{escape_text(event.summary or '')}",
        ]
        description = html_to_text(event.description)
        if description:
            lines.append(f"DESCRIPTION:{escape_text(description)}")
        if event.location:
            lines.append(f"LOCATION:{escape_text(event.location)}")
        lines.append("END:VEVENT")
    lines.append("END:VCALENDAR")
    return "\r\n".join(fold(line) for line in lines) + "\r\n"
