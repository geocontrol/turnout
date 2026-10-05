#!/usr/bin/env python3
"""Ask a live Eventbrite account what its API actually returns.

The Eventbrite adapter is written against the documented v3 endpoints and
tested against a recorded transport. That proves the logic and says nothing
about whether the field names are right — and the README has carried "verify
the attendee status strings and the ticket-class field names on first real
use" since the adapter was written. This is that verification, done by asking.

**By default it is read-only.** Every call is a GET; nothing is created,
published, edited or deleted, so it is safe to point at an account with real
events in it.

`--write-probe` verifies the other half — create, ticket class, close, reopen —
by making a throwaway draft and deleting it again. It asks before it starts,
and a draft is not publicly visible. `--publish` additionally publishes that
throwaway event and unpublishes it, which is the one step anybody could see, so
it asks a second time. Neither ever touches an event it did not create.

It deliberately **never prints a name or an email address.** Attendee records
are the personal data this whole application is careful with, and a probe
output pasted into a chat window is exactly how that leaks. Keys and types are
reported; values are reported only for the handful of fields that cannot
identify anybody — statuses, counts, flags, ids of the organiser's own objects.

Usage:

    export TURNOUT_EB_TOKEN=...          # Eventbrite → Developer links → API keys
    python tools/probe_eventbrite.py

    python tools/probe_eventbrite.py --event 1234567890    # a specific one

It picks the event with the most attendees by itself, because an event nobody
registered for tells you nothing about attendee statuses. If the account has no
events at all it says so: make a free draft event in Eventbrite's own interface,
add a free ticket type, and run it again.

What it checks, each against what `turnout/adapters/eventbrite.py` assumes:

  * how many organisations the token opens — `whoami` takes the first one
  * the event object: `status`, `capacity`, `capacity_is_custom`, `start.utc`
  * the ticket class object: `quantity_total`, `free`, `sales_end`, and the
    quantity fields `publish` sends
  * the attendee object: the **status strings**, which is the one that matters
    most, because `_status()` maps anything it does not recognise to `going` —
    so a wrong guess over-counts the room and you find out at the door
  * the attendees pagination shape: `has_more_items` and `continuation`
"""

from __future__ import annotations

import argparse
import os
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from turnout.adapters.base import HttpError                 # noqa: E402
from turnout.adapters.eventbrite import EventbriteAdapter, _status  # noqa: E402

OK, BAD, HUH = "  ok ", " !!  ", "  ?  "


class Report:
    """Findings, and whether anything needs changing in the adapter."""

    def __init__(self) -> None:
        self.lines: list[tuple[str, str]] = []
        self.todo: list[str] = []

    def ok(self, text: str) -> None:
        self.lines.append((OK, text))

    def bad(self, text: str, fix: str) -> None:
        self.lines.append((BAD, text))
        # Symptom and fix together, because the summary at the end is printed
        # after the per-section output has scrolled past and has to stand alone.
        self.todo.append(f"{text}\n     → {fix}")

    def huh(self, text: str) -> None:
        self.lines.append((HUH, text))

    def show(self, heading: str) -> None:
        print(f"\n{heading}")
        print("-" * len(heading))
        for mark, text in self.lines:
            print(f"[{mark}] {text}")
        self.lines.clear()


def shape(obj: dict, keys: tuple[str, ...]) -> str:
    """Which of `keys` are present, and what type each holds."""
    out = []
    for k in keys:
        if k not in obj:
            out.append(f"{k}=MISSING")
        else:
            v = obj[k]
            out.append(f"{k}:{type(v).__name__}" + ("=null" if v is None else ""))
    return "  ".join(out)


def probe_organisations(eb: EventbriteAdapter, r: Report) -> str:
    data = eb._call("GET", "/users/me/organizations/")
    orgs = data.get("organizations")
    if orgs is None:
        r.bad("no `organizations` key in /users/me/organizations/",
              "whoami() reads data['organizations'] — find the real key")
        raise SystemExit(1)
    r.ok(f"`organizations` is a list of {len(orgs)}")
    if not orgs:
        r.bad("this token opens no organisations", "nothing to probe")
        raise SystemExit(1)
    if len(orgs) > 1:
        r.huh(f"{len(orgs)} organisations — whoami() takes the first, "
              f"id {orgs[0].get('id')}. Set organization_id on the credential "
              "to choose deliberately.")
    else:
        r.ok(f"one organisation, id {orgs[0].get('id')} — no ambiguity")
    if "id" not in orgs[0]:
        r.bad("organisation has no `id`", "whoami() reads orgs[0]['id']")
    return str(orgs[0]["id"])


def probe_events(eb: EventbriteAdapter, org: str, r: Report) -> list[dict]:
    data = eb._call("GET", f"/organizations/{org}/events/",
                    params={"page_size": 50})
    events = data.get("events")
    if events is None:
        r.bad("no `events` key when listing an organisation's events",
              "check the list response envelope")
        return []
    r.ok(f"{len(events)} event(s) on this organisation")

    statuses = sorted({(e.get("status") or "?") for e in events})
    r.ok(f"event `status` values in this account: {', '.join(statuses) or 'none'}")
    # remote_state() treats these as "the listing is gone", and `draft` as a
    # listing that exists but nobody can open.
    known = {"live", "draft", "started", "ended", "completed",
             "canceled", "cancelled", "deleted"}
    for s in statuses:
        if s not in known and s != "?":
            r.huh(f"status {s!r} is not one remote_state() knows — it will be "
                  "treated as live")
    return events


def probe_one_event(eb: EventbriteAdapter, event_id: str, r: Report) -> None:
    ev = eb._call("GET", f"/events/{event_id}/")
    r.ok("event: " + shape(ev, ("id", "status", "url", "capacity",
                                "capacity_is_custom", "listed", "shareable")))
    if "capacity" not in ev:
        r.bad("the event has no `capacity` field",
              "_event_payload() sends event.capacity — confirm it is accepted")
    if ev.get("capacity_is_custom") is False and ev.get("capacity") is not None:
        r.huh("`capacity_is_custom` is false — Eventbrite may be deriving the "
              "event capacity from the ticket classes and ignoring what "
              "_event_payload() sends. Worth setting it explicitly.")

    start = ev.get("start") or {}
    r.ok("event.start: " + shape(start, ("utc", "timezone", "local")))
    if "utc" not in start or "timezone" not in start:
        r.bad("event.start lacks `utc` or `timezone`",
              "_event_payload() sends start={timezone,utc}")
    elif not str(start.get("utc", "")).endswith("Z"):
        r.huh(f"start.utc is {start['utc']!r} — utc_iso() produces a trailing Z")


def probe_ticket_classes(eb: EventbriteAdapter, event_id: str, r: Report) -> None:
    data = eb._call("GET", f"/events/{event_id}/ticket_classes/")
    classes = data.get("ticket_classes")
    if classes is None:
        r.bad("no `ticket_classes` key", "publish() reads ticket['id']")
        return
    if not classes:
        r.huh("this event has no ticket classes, so the field names publish() "
              "and set_open() use are still unverified. Add a free ticket type "
              "to it in Eventbrite and run this again.")
        return

    tc = classes[0]
    # The fields publish() sends, and the one set_open() moves to close sales.
    r.ok("ticket class: " + shape(tc, ("id", "free", "quantity_total",
                                       "quantity_sold", "minimum_quantity",
                                       "maximum_quantity", "sales_end",
                                       "sales_start")))
    for field, why in (("quantity_total", "publish() and update() set it as the cap"),
                       ("free", "publish() sends free=True"),
                       ("sales_end", "set_open() moves it to now to close sales")):
        if field not in tc:
            r.bad(f"ticket class has no `{field}`", f"{field}: {why}")


def probe_attendees(eb: EventbriteAdapter, event_id: str, r: Report) -> None:
    """The important one. Nothing identifying is printed."""
    data = eb._call("GET", f"/events/{event_id}/attendees/",
                    params={"page_size": 100})
    attendees = data.get("attendees")
    if attendees is None:
        r.bad("no `attendees` key", "fetch_signups() reads data['attendees']")
        return
    r.ok(f"{len(attendees)} attendee(s) on this page")

    pagination = data.get("pagination") or {}
    r.ok("pagination: " + shape(pagination, ("has_more_items", "continuation",
                                             "page_count", "object_count")))
    if "has_more_items" not in pagination:
        r.bad("pagination has no `has_more_items`",
              "fetch_signups() stops paging on it — without it, one page only")
    if len(attendees) >= 100 and not pagination.get("continuation"):
        r.bad("a full page with no `continuation` token",
              "fetch_signups() pages on `continuation` and would stop here, "
              "silently losing everybody after the first hundred")

    if not attendees:
        r.huh("nobody has registered, so the attendee status strings are still "
              "unverified — and that is the one this script exists for. Point "
              "it at an event with registrations.")
        return

    a = attendees[0]
    # `cancelled` and `refunded` are read with .get(), so MISSING below is not a
    # fault — it means this attendee simply is not either of those things.
    r.ok("attendee keys: " + shape(a, ("id", "status", "created", "profile")))
    r.ok("attendee flags (absent is fine, they are read with .get): "
         + shape(a, ("cancelled", "refunded")))
    profile = a.get("profile") or {}
    # Names and emails are never printed — only whether the keys are there.
    r.ok("attendee.profile has name: " + str("name" in profile)
         + ", email: " + str("email" in profile))
    if "name" not in profile or "email" not in profile:
        r.bad("profile lacks `name` or `email`",
              "fetch_signups() reads profile.name and profile.email")

    seen: dict[str, int] = {}
    flags = {"cancelled": 0, "refunded": 0}
    mapped: dict[str, set[str]] = {}
    for one in attendees:
        s = str(one.get("status"))
        seen[s] = seen.get(s, 0) + 1
        for f in flags:
            if one.get(f):
                flags[f] += 1
        mapped.setdefault(_status(one), set()).add(s)

    print()
    print("  The attendee status strings, which is what this is for:")
    for s, n in sorted(seen.items(), key=lambda kv: -kv[1]):
        verdict = _status({"status": s})
        print(f"    {s!r:28} x{n:<5} _status() returns {verdict!r}")
    print(f"    flags seen: cancelled={flags['cancelled']}, "
          f"refunded={flags['refunded']}")
    print()
    print("  So the adapter would record:")
    for result, froms in sorted(mapped.items()):
        print(f"    {result:10} <- {', '.join(sorted(repr(f) for f in froms))}")

    # _status() maps anything unrecognised to `going`, which over-counts.
    recognised = {"attending", "checked in", "not attending", "deleted",
                  "cancelled", "refunded"}
    unknown = {s for s in seen if s.lower() not in recognised
               and "not attending" not in s.lower()
               and "deleted" not in s.lower()}
    if unknown:
        r.bad(f"status strings _status() does not recognise: "
              f"{', '.join(sorted(repr(u) for u in unknown))} — each is being "
              "counted as `going`",
              "turnout/adapters/eventbrite.py `_status()`: decide what each of "
              f"{sorted(unknown)} means. Anything meaning 'not coming' must "
              "return 'cancelled', or the room is over-counted and you find "
              "out at the door.")
    else:
        r.ok("every status string seen is one _status() handles")


# --------------------------------------------------------------- write probe
#
# Everything below this line creates things in the organiser's real Eventbrite
# account. It is opt-in, it asks before it starts, and it cleans up after
# itself. Read the two rules it is built on:
#
#   1. **Nothing it did not make gets touched.** Every id it deletes is one it
#      created in this run and recorded in `made`.
#   2. **A draft is not public; publishing is.** So the draft stage runs on its
#      own, and publishing needs a second flag and a second confirmation. The
#      write path is most of what is unverified and almost all of it can be
#      checked without anybody being able to see the event.

PROBE_TITLE = "Turnout write probe — safe to delete"


def _probe_event(capacity: int = 42) -> dict:
    """A throwaway event, shaped like one of Turnout's own rows."""
    from datetime import datetime, timedelta

    start = (datetime.now() + timedelta(days=400)).replace(microsecond=0)
    return {
        "title": f"{PROBE_TITLE} ({start:%Y-%m-%d %H:%M})",
        "strap": "Created by tools/probe_eventbrite.py to verify the API.",
        "body": "This is not a real event. It should have been deleted "
                "automatically.\n\nIf you are reading it, delete it.",
        "accessibility": "",
        "starts_at": start.strftime("%Y-%m-%dT%H:%M"),
        "ends_at": (start + timedelta(hours=2)).strftime("%Y-%m-%dT%H:%M"),
        "timezone": "Europe/London",
        "venue": "Nowhere",
        "address": "",
        "capacity": capacity,
    }


def confirm(word: str, what: str) -> bool:
    """Make the operator type the word. No default, no y/n."""
    if not sys.stdin.isatty():
        print(f"Refusing: {what} needs a typed confirmation and this is not a "
              "terminal.", file=sys.stderr)
        return False
    print(f"\n{what}")
    try:
        return input(f"Type {word} to continue, anything else to stop: ").strip() == word
    except (EOFError, KeyboardInterrupt):
        return False


def write_probe(eb: EventbriteAdapter, org: str, do_publish: bool,
                r: Report) -> None:
    """Create a draft, ticket it, close its sales, optionally publish, remove it."""
    event = _probe_event()
    made: dict[str, str] = {}

    print(f"\nCreating a draft titled {event['title']!r} on organisation {org}.")
    try:
        created = eb._call("POST", f"/organizations/{org}/events/",
                           json=eb._event_payload(event))
    except HttpError as exc:
        r.bad(f"create was refused: {exc}",
              "_event_payload() is sending something Eventbrite will not take. "
              "The body of that error names the field.")
        return

    eid = str(created.get("id") or "")
    if not eid:
        r.bad("create returned no `id`", "publish() reads created['id']")
        return
    made["event"] = eid
    print(f"  Draft event id {eid} — delete it by hand if anything below hangs.")
    r.ok(f"create accepted the payload, status {created.get('status')!r}")

    try:
        # --- what Eventbrite did with the capacity we sent. The open question.
        back = eb._call("GET", f"/events/{eid}/")
        sent, got = event["capacity"], back.get("capacity")
        custom = back.get("capacity_is_custom")
        if got == sent:
            r.ok(f"capacity {sent} was stored as sent "
                 f"(capacity_is_custom={custom!r})")
            if custom is False:
                r.huh("stored, but capacity_is_custom is false — Eventbrite may "
                      "recompute it from the ticket classes later. The ticket "
                      "class quantity is what actually stops registrations, and "
                      "publish() sets that too.")
        else:
            r.bad(f"capacity was sent as {sent} and came back as {got!r} "
                  f"(capacity_is_custom={custom!r})",
                  "Eventbrite is deriving the event capacity rather than taking "
                  "it. Either send capacity_is_custom: true in "
                  "_event_payload(), or stop sending capacity and rely on the "
                  "ticket class quantity, which is the thing that actually "
                  "stops registrations.")

        # --- does the time survive the round trip
        start = (back.get("start") or {}).get("utc")
        expect = eb._event_payload(event)["event"]["start"]["utc"]
        if start == expect:
            r.ok(f"start time round-tripped exactly: {expect}")
        else:
            r.bad(f"sent start.utc {expect} and got back {start!r}",
                  "utc_iso() and Eventbrite disagree about the instant")

        # --- the ticket class, with the payload publish() sends
        try:
            ticket = eb._call("POST", f"/events/{eid}/ticket_classes/",
                              json=eb._ticket_payload(event, event["capacity"]))
        except HttpError as exc:
            r.bad(f"the ticket class was refused: {exc}",
                  "_ticket_payload() is sending something Eventbrite will not "
                  "take, and without a ticket class nothing can be published")
            return
        tid = str(ticket.get("id") or "")
        made["ticket"] = tid
        if not tid:
            r.bad("the ticket class came back with no `id`",
                  "publish() reads ticket['id']")
            return
        r.ok(f"ticket class created, id {tid}, "
             f"quantity_total={ticket.get('quantity_total')!r}, "
             f"free={ticket.get('free')!r}")
        if ticket.get("quantity_total") != event["capacity"]:
            r.bad(f"sent quantity_total {event['capacity']}, got "
                  f"{ticket.get('quantity_total')!r}",
                  "the cap Turnout pushes is not the cap Eventbrite holds")

        # --- the close path: set_open() moves sales_end to now
        channel = {"external_id": eid, "url": "",
                   "config": f'{{"ticket_class_id": "{tid}"}}',
                   "policy": "close"}
        closed = eb.set_open(event, channel, False, "close")
        if closed.ok:
            after = eb._call("GET", f"/events/{eid}/ticket_classes/{tid}/")
            r.ok(f"set_open(close) accepted; sales_end is now "
                 f"{after.get('sales_end')!r}")
        else:
            r.bad(f"set_open(close) failed: {closed.message}",
                  "closing sign-ups is the action a full room depends on")

        reopened = eb.set_open(event, channel, True, "close")
        r.ok("set_open(reopen) accepted" if reopened.ok
             else f"set_open(reopen) failed: {reopened.message}")
        if not reopened.ok:
            r.todo.append("set_open(reopen) failed — reopening a closed event "
                          "is how a group corrects a mistake")

        # --- publishing, which is the only outward-facing step
        if do_publish:
            answer = eb._call("POST", f"/events/{eid}/publish/")
            if answer.get("published") is False:
                r.bad("publish answered 200 with published: false",
                      "publish() already treats this as a failure — good, and "
                      "now confirmed to be a real answer Eventbrite gives")
            else:
                r.ok(f"publish accepted: {answer!r}")
                state = eb.remote_state({"external_id": eid})
                if (state or {}).get("state") == "live":
                    r.ok("remote_state() reads the published event as `live`")
                else:
                    r.bad(f"a published event reads as {state!r}, not `live`",
                          "remote_state() would have recheck_listings() clear "
                          "the address of a listing that is actually up")
                eb._call("POST", f"/events/{eid}/unpublish/")
                r.ok("unpublish accepted, so the event is not public any more")
        else:
            r.huh("publishing was not attempted — rerun with --publish to "
                  "verify it. It is the one step that makes an event visible.")

    finally:
        _clean_up(eb, made, r)


def _clean_up(eb: EventbriteAdapter, made: dict[str, str], r: Report) -> None:
    """Remove what this run created, and say plainly if it could not.

    Only ids recorded in `made` during this run, so nothing of the
    organiser's can be reached from here however badly the rest went.
    """
    eid = made.get("event")
    if not eid:
        return
    print()
    try:
        eb._call("DELETE", f"/events/{eid}/")
        r.ok(f"deleted the probe event {eid}")
    except HttpError as exc:
        print(f"Could not delete the probe event: {exc}", file=sys.stderr)
        print(f"DELETE IT BY HAND: event {eid} on your Eventbrite account.",
              file=sys.stderr)
        r.bad(f"could not delete the probe event {eid}: {exc}",
              f"delete event {eid} in Eventbrite yourself")
        return

    # And confirm the deleted-listing detection that the public page depends on.
    try:
        state = eb.remote_state({"external_id": eid})
    except HttpError as exc:
        r.bad(f"remote_state() raised on a deleted event: {exc}",
              "recheck_listings() swallows the exception, so a deleted listing "
              "would keep its address on the public page forever")
        return
    if (state or {}).get("state") == "gone":
        r.ok("remote_state() reads a deleted event as `gone`, so "
             "recheck_listings() would clear its address — verified, not inferred")
    else:
        r.bad(f"a deleted event reads as {state!r}, not `gone`",
              "recheck_listings() would keep pointing the public page at a "
              "listing that no longer exists")


def pick_event(events: list[dict]) -> dict | None:
    """The most informative event: the one with the most registrations."""
    live = [e for e in events if (e.get("status") or "") not in ("deleted",)]
    if not live:
        return None
    # No attendee count on the list response, so prefer a finished event: it is
    # the one most likely to have registrations, and poking it changes nothing.
    order = {"completed": 0, "ended": 1, "started": 2, "live": 3, "draft": 4}
    return sorted(live, key=lambda e: (order.get(e.get("status") or "", 5),))[0]


def main() -> int:
    ap = argparse.ArgumentParser(
        description="Ask a live Eventbrite account what its API returns. "
                    "Read-only unless --write-probe is given. Never prints a "
                    "name or an email address.")
    ap.add_argument("--event", help="an event id to probe, instead of guessing")
    ap.add_argument("--write-probe", action="store_true",
                    help="ALSO verify the write path: create a throwaway draft, "
                         "ticket it, close and reopen its sales, then delete it. "
                         "Asks first. A draft is not publicly visible.")
    ap.add_argument("--publish", action="store_true",
                    help="with --write-probe, also publish the throwaway event "
                         "and unpublish it again. This is the only step that "
                         "makes anything visible, so it asks separately.")
    ap.add_argument("--token", default=os.environ.get("TURNOUT_EB_TOKEN", ""),
                    help="defaults to $TURNOUT_EB_TOKEN; prefer the variable "
                         "so it stays out of your shell history")
    args = ap.parse_args()

    if not args.token:
        print("No token. Set TURNOUT_EB_TOKEN, or pass --token.\n\n"
              "  Eventbrite → Account settings → Developer links → API keys\n"
              "  Use the private token. This script only ever reads.",
              file=sys.stderr)
        return 2

    if args.publish and not args.write_probe:
        print("--publish only means something with --write-probe.", file=sys.stderr)
        return 2

    eb = EventbriteAdapter({"secret": args.token})
    r = Report()
    if args.write_probe:
        print("Probing Eventbrite, including the write path.")
    else:
        print("Probing Eventbrite. Read-only: every call is a GET.")
    print("No attendee name or email address is printed by this script.")

    try:
        org = probe_organisations(eb, r)
        r.show("The token, and what it opens")

        if args.event:
            event_id, events = args.event, []
        else:
            events = probe_events(eb, org, r)
            r.show("The organisation's events")
            chosen = pick_event(events)
            if chosen is None:
                print("\nNo events on this account, so there is nothing to "
                      "learn from it yet.\nMake a free draft event in "
                      "Eventbrite, add a free ticket type, and run this again.")
                return 1
            event_id = str(chosen["id"])
            print(f"\nProbing event {event_id} "
                  f"(status {chosen.get('status')!r}).")

        probe_one_event(eb, event_id, r)
        r.show("The event object")
        probe_ticket_classes(eb, event_id, r)
        r.show("The ticket class object")
        probe_attendees(eb, event_id, r)
        r.show("The attendee object")

        if args.write_probe:
            what = ("This creates a real draft event on organisation "
                    f"{org}, adds a free ticket type, closes and reopens its "
                    "sales, then deletes it.\n"
                    "A draft is not publicly visible. Nothing that already "
                    "exists on the account is touched.")
            if args.publish:
                what += ("\n\nWith --publish it will ALSO publish that event, "
                         "which makes it briefly visible to anyone, then "
                         "unpublish and delete it.")
            if not confirm("WRITE", what):
                print("Stopped. Nothing was created.")
                return 1
            if args.publish and not confirm(
                    "PUBLISH",
                    "Last check: publishing puts a real event page up on your "
                    "Eventbrite account for a few seconds."):
                print("Stopped. Nothing was created.")
                return 1
            write_probe(eb, org, args.publish, r)
            r.show("The write path")

    except HttpError as exc:
        # The adapter redacts the token out of its own messages already.
        print(f"\nEventbrite refused a call: {exc}", file=sys.stderr)
        if exc.status_code in (401, 403):
            print("That is an authentication failure — check the token is the "
                  "private one and has not been rotated.", file=sys.stderr)
        return 1
    except KeyboardInterrupt:
        return 130
    finally:
        eb.close()

    print()
    if r.todo:
        n = len(r.todo)
        print(f"{n} thing{'' if n == 1 else 's'} to change:")
        for i, item in enumerate(r.todo, 1):
            print(f"  {i}. {item}")
        return 1
    print("Nothing contradicted what the adapter assumes.")
    print("Worth updating the README's verification note to say so, with the "
          "date and what was probed.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
