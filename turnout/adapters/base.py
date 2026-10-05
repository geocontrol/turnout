"""Channel adapters and the capability model.

Every platform gets described honestly before it gets called. The UI reads
this matrix to decide which controls to render, so a control that can't work
is never shown — the organiser is told the limit instead of discovering it
when a button fails.

Values: 'yes' | 'partial' | 'no' | 'manual'
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Any, Protocol

YES, PARTIAL, NO, MANUAL = "yes", "partial", "no", "manual"

CAPABILITIES: dict[str, dict[str, str]] = {
    # Step 1: a URL somebody typed in. Knows nothing, promises nothing.
    "manual": {
        "create": MANUAL, "update": MANUAL, "cancel": MANUAL,
        "capacity": NO, "waitlist": NO, "close": MANUAL,
        "read_signups": NO, "emails": NO, "live": NO,
    },
    # `waitlist` is NO, not partial: Eventbrite has a waiting-list feature but
    # this adapter sets nothing up for it and `_status` can never return one,
    # so claiming it put "waiting list" on the public page for a room with no
    # waiting list behind it.
    "eventbrite": {
        "create": YES, "update": YES, "cancel": YES,
        "capacity": YES, "waitlist": NO, "close": PARTIAL,
        "read_signups": YES, "emails": YES, "live": YES,
    },
    # Everything Turnout asks about is a real endpoint here: a cap, a waiting
    # list that opens when the cap is reached, a close that leaves the page
    # readable, and an attendee list with email addresses on it.
    "tickettailor": {
        "create": YES, "update": YES, "cancel": YES,
        "capacity": YES, "waitlist": YES, "close": YES,
        "read_signups": YES, "emails": YES, "live": YES,
    },
    # The odd one out, and on purpose. Action Network is the group's own list
    # rather than another shop window: events posted through its API get no
    # page anybody can sign, so the organiser makes the event there and
    # Turnout reads the RSVPs back. Capacity and visibility are
    # system-generated, and a status change by the owning group is silently
    # ignored — hence `manual` for the three it cannot honour.
    "actionnetwork": {
        "create": MANUAL, "update": YES, "cancel": MANUAL,
        "capacity": NO, "waitlist": NO, "close": MANUAL,
        "read_signups": YES, "emails": YES, "live": NO,
    },
    # Cancel is MANUAL on purpose: the v1 API has no delete and no cancel
    # endpoint, so calling an event off is a job for a human on Luma.
    "luma": {
        "create": YES, "update": YES, "cancel": MANUAL,
        "capacity": YES, "waitlist": YES, "close": YES,
        "read_signups": YES, "emails": YES, "live": YES,
    },
    "atproto": {
        "create": YES, "update": YES, "cancel": YES,
        "capacity": NO, "waitlist": NO, "close": NO,
        "read_signups": PARTIAL, "emails": NO, "live": YES,
    },
    "facebook": {
        "create": MANUAL, "update": MANUAL, "cancel": MANUAL,
        "capacity": NO, "waitlist": NO, "close": MANUAL,
        "read_signups": NO, "emails": NO, "live": NO,
    },
    "meetup": {
        "create": YES, "update": YES, "cancel": YES,
        "capacity": YES, "waitlist": YES, "close": YES,
        "read_signups": PARTIAL, "emails": NO, "live": NO,
    },
}

CODES = {"manual": "··", "eventbrite": "EB", "luma": "LU",
         "atproto": "AT", "facebook": "FB", "meetup": "MU",
         "actionnetwork": "AN", "tickettailor": "TT"}

NAMES = {"manual": "Typed-in link", "eventbrite": "Eventbrite", "luma": "Luma",
         "atproto": "atmo.rsvp / atproto", "facebook": "Facebook Events",
         "meetup": "Meetup", "actionnetwork": "Action Network",
         "tickettailor": "Ticket Tailor"}

# What the organiser is told, in the interface, about each channel's limits.
NOTES = {
    "manual": "Turnout only stores the address. Everything else you do on the "
              "platform itself.",
    "eventbrite": "Free. Creates a draft, adds a free ticket type, then "
                  "publishes. Closing moves ticket sales to end now, because "
                  "Eventbrite refuses to unpublish once anyone has registered.",
    "luma": "Needs a Luma Plus subscription. One call puts the event up — no "
            "draft step. The key belongs to one calendar, so the key is the "
            "destination. Closing sign-ups closes registration and leaves the "
            "page readable; cancelling outright is not in the API, so do that "
            "on Luma.",
    "atproto": "The event is a record in your group's own repository. Nobody "
               "can enforce a cap — an RSVP is someone writing to their own "
               "account. Public and permanent.",
    "facebook": "Cannot be automated. Turnout prepares the text and hands you "
                "the composer; paste the resulting address back in.",
    "meetup": "Needs a Meetup Pro subscription. Gives you names but never "
              "email addresses.",
    "tickettailor": "Free tickets cost nothing up to a yearly allowance — "
                    "check their current pricing. A key belongs to one box "
                    "office, so the key is the destination. Times are read in "
                    "the box office's timezone, so set that to the event's. "
                    "Closing sign-ups closes sales and leaves the page "
                    "readable; the waiting list opens when the tickets run "
                    "out.",
    "actionnetwork": "You make the event in Action Network — events posted "
                     "through its API get no page people can sign — and paste "
                     "the address in. Turnout then reads the RSVPs back with "
                     "email addresses and pushes edits. It cannot set a "
                     "capacity, close sign-ups or delete anything there.",
}


class TimeError(ValueError):
    """A wall-clock time that could not be placed in its timezone.

    Raised rather than returning the string unconverted. An unconverted wall
    clock sent as UTC is an event an hour out in British Summer Time, reported
    as published — and the one reliable way to produce that is to run from a
    build with no timezone database, which is exactly what a packaged Windows
    app is. Failing the publish is recoverable; a poster printed off a listing
    that says the wrong hour is not.
    """


class HttpError(RuntimeError):
    """A platform refused a call, with the status code kept for the caller.

    `remote_state` has to tell "this listing is gone" from "this platform is
    having a bad afternoon", and it used to do that by looking for "404" in
    the message text. A 500 whose body happened to mention 404 then read as a
    deleted listing, which clears the address and lets the next Publish create
    a second event — the one mistake with no undo.
    """

    def __init__(self, status_code: int, message: str) -> None:
        super().__init__(f"{status_code}: {message}")
        self.status_code = status_code


def redact(message: str, *secrets: str | None) -> str:
    """Keep saved access out of a message.

    Every adapter message is written to the event log and rendered in the
    interface, and platforms do echo the key back: Action Network answers a
    bad one with `API Key invalid or not present <the key>`. A token sitting
    in a log the group later pastes into a support email is a real incident.
    """
    for secret in secrets:
        if secret and len(secret) > 6:
            message = message.replace(secret, "…")
    return message


def event_timezone(event: dict) -> str:
    """The event's timezone, however the row reached us.

    One spelling, because `event.get("timezone", "Europe/London")` and
    `event.get("timezone") or "Europe/London"` differ on the empty string that
    a `NOT NULL DEFAULT` column will happily hold, and only one of them is
    right.
    """
    return (event.get("timezone") or "").strip() or "Europe/London"


def wants_no_cap(event: dict, quantity: int | None) -> bool:
    """True when the organiser has deliberately taken the limit off.

    `quantity is None` on its own is ambiguous — it is also what a channel that
    cannot enforce a cap is told. Reading the event as well separates "there is
    no number to send" from "this platform was never going to hold one", and
    only the first is a change a platform needs to hear about. Without it,
    clearing a capacity reached nothing and was reported as done: the room was
    bigger and every platform still turned people away.
    """
    return quantity is None and event.get("capacity") in (None, "")


def _placed(local_iso: str, tz: str) -> datetime:
    """A typed wall-clock time, placed in the event's timezone."""
    try:
        from zoneinfo import ZoneInfo
    except ImportError as exc:                       # pragma: no cover
        raise TimeError("this build has no timezone support") from exc
    try:
        dt = datetime.fromisoformat(local_iso)
    except (TypeError, ValueError) as exc:
        raise TimeError(f"{local_iso!r} is not a date and time") from exc
    if dt.tzinfo is not None:
        return dt
    try:
        return dt.replace(tzinfo=ZoneInfo(tz))
    except Exception as exc:
        # Almost always a build with no timezone database rather than a typo:
        # `zoneinfo` falls back to the system tzdb, and a packaged app on
        # Windows has none unless `tzdata` was bundled with it.
        raise TimeError(
            f"this build can't place a time in {tz!r} — it has no timezone "
            "database. Install the `tzdata` package.") from exc


def utc_iso(local_iso: str, tz: str) -> str:
    """A wall-clock time as UTC 'YYYY-MM-DDTHH:MM:SSZ'.

    Every platform so far wants the instant in UTC alongside the timezone
    name. We keep the group's wall-clock time exactly as typed and convert
    only on the way out, so a change of daylight saving never silently moves
    an event. Shared, because two adapters getting this subtly different is
    the kind of bug nobody finds until the clocks go back.
    """
    return _placed(local_iso, tz).astimezone(timezone.utc).strftime(
        "%Y-%m-%dT%H:%M:%SZ")


def zoned_iso(local_iso: str, tz: str) -> str:
    """A wall-clock time with its own UTC offset attached.

    For platforms that read a timestamp as local to the event rather than as
    an instant — Action Network says the time "is assumed to be in the
    timezone local to the event's location". Sending 19:00 with +01:00 on it
    reads correctly whether the far end honours the offset or throws it away
    and keeps the wall clock; sending plain UTC would land an hour out in
    British Summer Time, every time.
    """
    return _placed(local_iso, tz).isoformat(timespec="seconds")


def capability(kind: str, name: str) -> str:
    return CAPABILITIES.get(kind, CAPABILITIES["manual"]).get(name, NO)


def can(kind: str, name: str) -> bool:
    """True when the platform can do this by itself, without a human."""
    return capability(kind, name) in (YES, PARTIAL)


@dataclass
class Result:
    """The outcome of asking a platform to do something.

    `manual` means the platform can't, and the organiser now has a job. It is
    not an error and must never be presented as one.
    """
    ok: bool
    message: str
    external_id: str | None = None
    url: str | None = None
    manual: bool = False
    data: dict[str, Any] = field(default_factory=dict)

    @classmethod
    def done(cls, message: str, **kw) -> "Result":
        return cls(ok=True, message=message, **kw)

    @classmethod
    def needs_you(cls, message: str, **kw) -> "Result":
        return cls(ok=True, message=message, manual=True, **kw)

    @classmethod
    def failed(cls, message: str, **kw) -> "Result":
        return cls(ok=False, message=message, **kw)


@dataclass
class RemoteSignup:
    external_id: str
    name: str
    email: str | None = None
    handle: str | None = None
    status: str = "going"           # going | waitlist | cancelled
    created_at: str | None = None


class Adapter(Protocol):
    kind: str

    def publish(self, event: dict, channel: dict, quantity: int | None) -> Result: ...
    def update(self, event: dict, channel: dict, quantity: int | None,
               changed: list[str]) -> Result: ...
    def set_open(self, event: dict, channel: dict, open_: bool,
                 policy: str) -> Result: ...
    def fetch_signups(self, event: dict, channel: dict) -> list[RemoteSignup]: ...
    def delete_signups(self, event: dict, channel: dict) -> Result: ...


_REGISTRY: dict[str, Any] = {}


def register(adapter_cls) -> Any:
    _REGISTRY[adapter_cls.kind] = adapter_cls
    return adapter_cls


def get(kind: str, credential: dict | None = None) -> Adapter:
    """The adapter for a kind, or the manual one for a kind with none.

    Whether an adapter takes a credential is read off its signature rather
    than discovered by catching TypeError: a TypeError raised *inside* an
    `__init__` used to be caught here too, handing back an adapter with no
    credential at all, which then made unauthenticated calls and reported a
    confusing 401 instead of the real fault.
    """
    cls = _REGISTRY.get(kind)
    if cls is None:
        from .manual import ManualAdapter
        return ManualAdapter()
    import inspect
    takes_credential = len(inspect.signature(cls).parameters) > 0
    return cls(credential) if takes_credential else cls()
