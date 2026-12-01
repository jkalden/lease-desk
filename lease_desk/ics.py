"""Calendar file (RFC 5545) for the rent adjustment calendar. All-day events, no alarms.

Written by hand: the format is small, and every line can be explained. Text is escaped,
lines longer than 75 octets are folded, line endings are CRLF as the RFC requires.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

from lease_desk.rent_schedule import DISCLAIMER, Event


def _escape(text: str) -> str:
    return (text.replace("\\", "\\\\").replace(";", "\\;").replace(",", "\\,")
            .replace("\r\n", "\\n").replace("\n", "\\n"))


def _fold(line: str) -> list[str]:
    """Split a content line into pieces of at most 75 octets (UTF-8 safe)."""
    out, current = [], ""
    for char in line:
        limit = 75 if not out else 74  # continuation lines start with a space
        if len((current + char).encode("utf-8")) > limit:
            out.append(current)
            current = char
        else:
            current += char
    out.append(current)
    return [out[0], *(" " + piece for piece in out[1:])]


def to_ics(events: list[Event], stamp: datetime | None = None) -> str:
    stamp = (stamp or datetime.now(UTC)).strftime("%Y%m%dT%H%M%SZ")
    lines = ["BEGIN:VCALENDAR", "VERSION:2.0", "PRODID:-//lease-desk//rent calendar//DE",
             "CALSCALE:GREGORIAN", "METHOD:PUBLISH"]
    for event in events:
        mark = "" if event.verified else " [ungeprüft]"
        description = "\n".join([*event.details,
                                 f"Quelle: {', '.join(event.sources) or event.doc_id}",
                                 "Status: geprüft" if event.verified else
                                 "Status: Werte aus der Prüfliste, bitte kontrollieren",
                                 DISCLAIMER])
        lines += [
            "BEGIN:VEVENT",
            f"UID:{event.uid}@lease-desk",
            f"DTSTAMP:{stamp}",
            f"DTSTART;VALUE=DATE:{event.when:%Y%m%d}",
            f"DTEND;VALUE=DATE:{event.when + timedelta(days=1):%Y%m%d}",
            f"SUMMARY:{_escape(f'{event.doc_id}: {event.title}{mark}')}",
            f"DESCRIPTION:{_escape(description)}",
            "TRANSP:TRANSPARENT",
            "END:VEVENT",
        ]
    lines.append("END:VCALENDAR")
    return "".join(piece + "\r\n" for line in lines for piece in _fold(line))
