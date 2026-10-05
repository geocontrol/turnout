"""The probe, tested against a recorded transport.

A probe whose own logic is wrong is worse than no probe: it would report that
a live account agrees with the adapter when nobody checked. These tests fix the
two things it must get right — that it notices a status string `_status()` does
not handle, and that it never prints a name or an email address.
"""

import sys
from pathlib import Path

import httpx
import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "tools"))

from turnout.adapters.eventbrite import EventbriteAdapter  # noqa: E402

probe = pytest.importorskip("probe_eventbrite")


def _adapter(handler):
    return EventbriteAdapter({"secret": "tok"}, client=httpx.Client(
        transport=httpx.MockTransport(handler),
        base_url="https://www.eventbriteapi.com/v3"))


def _attendee(aid, status, name="Priya Raman", email="p.raman@example.org", **kw):
    return {"id": aid, "status": status, "created": "2026-09-01T10:00:00Z",
            "profile": {"name": name, "email": email}, **kw}


def _attendees(items, **pagination):
    pg = {"has_more_items": False, "continuation": None, **pagination}
    return lambda r: httpx.Response(200, json={"attendees": items, "pagination": pg})


# ------------------------------------------------- the status strings

def test_a_status_string_the_adapter_does_not_handle_is_reported(capsys):
    """`_status()` maps anything unrecognised to `going`, which over-counts.

    The room is fuller on paper than in the hall, and you find out at the door.
    """
    r = probe.Report()
    probe.probe_attendees(
        _adapter(_attendees([_attendee("1", "Attending"),
                             _attendee("2", "Waitlisted"),
                             _attendee("3", "Abandoned")])),
        "ev1", r)

    assert r.todo, "an unrecognised status must produce something to change"
    joined = " ".join(r.todo)
    assert "Waitlisted" in joined and "Abandoned" in joined
    assert "_status()" in joined

    out = capsys.readouterr().out
    assert "'Waitlisted'" in out and "returns 'going'" in out


def test_statuses_the_adapter_does_handle_raise_nothing(capsys):
    r = probe.Report()
    probe.probe_attendees(
        _adapter(_attendees([_attendee("1", "Attending"),
                             _attendee("2", "Not Attending"),
                             _attendee("3", "Deleted")])),
        "ev1", r)
    assert not r.todo
    assert "every status string seen is one _status() handles" in \
        " ".join(t for _m, t in r.lines)


# ------------------------------------- what must never reach the terminal

@pytest.mark.parametrize("secret", ["Priya Raman", "p.raman@example.org"])
def test_the_probe_never_prints_a_name_or_an_email_address(capsys, secret):
    """Attendee records are the personal data this application is careful with.

    A probe output pasted into a chat window is how that leaks.
    """
    r = probe.Report()
    probe.probe_attendees(
        _adapter(_attendees([_attendee("1", "Attending"),
                             _attendee("2", "Not Attending")])),
        "ev1", r)
    r.show("The attendee object")

    printed = capsys.readouterr().out
    assert secret not in printed
    # ...while still confirming the keys the adapter reads are there
    assert "name: True" in printed and "email: True" in printed


def test_a_missing_profile_field_is_reported_without_quoting_the_record(capsys):
    r = probe.Report()
    probe.probe_attendees(
        _adapter(lambda rq: httpx.Response(200, json={
            "attendees": [{"id": "1", "status": "Attending",
                           "profile": {"name": "Priya Raman"}}],
            "pagination": {"has_more_items": False}})),
        "ev1", r)
    assert any("profile lacks" in t for t in r.todo)
    assert "Priya Raman" not in capsys.readouterr().out


# ------------------------------------------------------------ pagination

def test_a_full_page_with_no_continuation_token_is_flagged(capsys):
    """fetch_signups() pages on `continuation` and would stop silently."""
    r = probe.Report()
    probe.probe_attendees(
        _adapter(_attendees([_attendee(str(i), "Attending") for i in range(100)],
                            has_more_items=True, continuation=None)),
        "ev1", r)
    assert any("continuation" in t for t in r.todo)


def test_a_missing_has_more_items_is_flagged(capsys):
    r = probe.Report()
    probe.probe_attendees(
        _adapter(lambda rq: httpx.Response(200, json={
            "attendees": [], "pagination": {"page_count": 1}})),
        "ev1", r)
    assert any("has_more_items" in t for t in r.todo)


def test_an_event_nobody_registered_for_says_so_rather_than_passing(capsys):
    """Silence here would read as "verified" when nothing was."""
    r = probe.Report()
    probe.probe_attendees(_adapter(_attendees([])), "ev1", r)
    r.show("x")
    assert "unverified" in capsys.readouterr().out
    assert not r.todo          # not a fault in the adapter, just nothing learnt


# ---------------------------------------------------- the rest of the shape

def test_two_organisations_are_called_out_because_whoami_takes_the_first():
    r = probe.Report()
    org = probe.probe_organisations(_adapter(lambda rq: httpx.Response(200, json={
        "organizations": [{"id": "111", "name": "A"}, {"id": "222", "name": "B"}]})), r)
    assert org == "111"
    assert any("2 organisations" in t for _m, t in r.lines)


def test_a_token_with_no_organisations_stops():
    r = probe.Report()
    with pytest.raises(SystemExit):
        probe.probe_organisations(
            _adapter(lambda rq: httpx.Response(200, json={"organizations": []})), r)


def test_a_derived_event_capacity_is_called_out():
    """Eventbrite may ignore the event capacity _event_payload() sends."""
    r = probe.Report()
    probe.probe_one_event(_adapter(lambda rq: httpx.Response(200, json={
        "id": "ev1", "status": "live", "url": "u", "capacity": 100,
        "capacity_is_custom": False,
        "start": {"utc": "2026-09-17T18:00:00Z", "timezone": "Europe/London"}})),
        "ev1", r)
    assert any("capacity_is_custom" in t for _m, t in r.lines)


def test_a_start_time_without_a_trailing_z_is_called_out():
    r = probe.Report()
    probe.probe_one_event(_adapter(lambda rq: httpx.Response(200, json={
        "id": "ev1", "status": "live", "url": "u", "capacity": None,
        "start": {"utc": "2026-09-17T18:00:00", "timezone": "Europe/London"}})),
        "ev1", r)
    assert any("trailing Z" in t for _m, t in r.lines)


def test_a_ticket_class_missing_a_field_the_adapter_writes_is_reported():
    r = probe.Report()
    probe.probe_ticket_classes(_adapter(lambda rq: httpx.Response(200, json={
        "ticket_classes": [{"id": "tc1", "free": True, "quantity_total": 50}]})),
        "ev1", r)
    assert any("sales_end" in t for t in r.todo)


def test_an_event_with_no_ticket_classes_says_the_fields_are_unverified():
    r = probe.Report()
    probe.probe_ticket_classes(
        _adapter(lambda rq: httpx.Response(200, json={"ticket_classes": []})),
        "ev1", r)
    assert any("unverified" in t for _m, t in r.lines)
    assert not r.todo


def test_an_unknown_event_status_is_noted_rather_than_assumed_live():
    r = probe.Report()
    probe.probe_events(_adapter(lambda rq: httpx.Response(200, json={
        "events": [{"id": "1", "status": "live"},
                   {"id": "2", "status": "unlisted_somehow"}]})), "org", r)
    assert any("unlisted_somehow" in t for _m, t in r.lines)


def test_it_prefers_a_finished_event_because_that_is_where_registrations_are():
    chosen = probe.pick_event([{"id": "1", "status": "draft"},
                               {"id": "2", "status": "completed"},
                               {"id": "3", "status": "live"}])
    assert chosen["id"] == "2"
    assert probe.pick_event([]) is None


# ------------------------------------------------------------- the write probe

class _Account:
    """A fake Eventbrite that records what was done to it.

    Enough of one to prove the probe cleans up after itself, uses the adapter's
    own payloads, and never reaches for anything it did not create.
    """

    def __init__(self, *, capacity_back=None, fail=None, publishes=True):
        self.calls: list[tuple[str, str]] = []
        self.events: dict[str, dict] = {"pre-existing": {"id": "pre-existing"}}
        self.capacity_back = capacity_back
        self.fail = fail or {}
        self.publishes = publishes
        self.next_id = 100

    def __call__(self, request):
        # The adapter's base_url carries a /v3 prefix; drop it so the markers
        # the tests pass in read like the paths the adapter writes.
        method = request.method
        path = request.url.path.removeprefix("/v3")
        self.calls.append((method, path))
        for marker, status in self.fail.items():
            if marker in f"{method} {path}":
                return httpx.Response(status, json={"error": "refused"})

        if method == "POST" and path.endswith("/events/"):
            eid = str(self.next_id); self.next_id += 1
            body = json.loads(request.content)["event"]
            cap = self.capacity_back if self.capacity_back is not None \
                else body.get("capacity")
            self.events[eid] = {"id": eid, "status": "draft", "url": f"u/{eid}",
                                "capacity": cap, "capacity_is_custom": True,
                                "start": body["start"]}
            return httpx.Response(200, json=self.events[eid])
        if method == "POST" and path.endswith("/ticket_classes/"):
            tc = json.loads(request.content)["ticket_class"]
            return httpx.Response(200, json={"id": "tc9", **tc})
        if method == "POST" and "/ticket_classes/" in path:
            return httpx.Response(200, json={"id": "tc9",
                                             "sales_end": "2026-01-01T00:00:00Z"})
        if method == "GET" and "/ticket_classes/" in path:
            return httpx.Response(200, json={"id": "tc9",
                                             "sales_end": "2026-01-01T00:00:00Z"})
        if method == "POST" and path.endswith("/publish/"):
            return httpx.Response(200, json={"published": self.publishes})
        if method == "POST" and path.endswith("/unpublish/"):
            return httpx.Response(200, json={"unpublished": True})
        if method == "DELETE":
            eid = path.strip("/").split("/")[-1]
            self.events.pop(eid, None)
            return httpx.Response(200, json={"deleted": True})
        if method == "GET":
            eid = path.strip("/").split("/")[-1]
            if eid in self.events:
                return httpx.Response(200, json=self.events[eid])
            return httpx.Response(404, json={"error": "not found"})
        return httpx.Response(404, json={"error": "unhandled"})

    def deleted(self):
        return [p for m, p in self.calls if m == "DELETE"]


import json  # noqa: E402  (used by _Account above)


def test_the_write_probe_cleans_up_what_it_created(capsys):
    acct = _Account()
    r = probe.Report()
    probe.write_probe(_adapter(acct), "org1", False, r)

    assert len(acct.deleted()) == 1, "exactly one delete, for its own event"
    assert acct.deleted() == ["/events/100/"]
    assert "pre-existing" in acct.events, "nothing of the organiser's was touched"
    assert not r.todo, r.todo


def test_it_deletes_the_draft_even_when_a_later_step_fails():
    """A probe that leaves rubbish in a real account is worse than none."""
    acct = _Account(fail={"POST /events/100/ticket_classes/": 400})
    r = probe.Report()
    probe.write_probe(_adapter(acct), "org1", False, r)

    assert acct.deleted(), "the draft must still be removed"
    assert any("ticket class was refused" in t for t in r.todo)


def test_it_reports_a_capacity_eventbrite_did_not_keep():
    """The open question from the read-only probe, answered by writing one."""
    acct = _Account(capacity_back=0)
    r = probe.Report()
    probe.write_probe(_adapter(acct), "org1", False, r)

    assert any("came back as 0" in t for t in r.todo)
    assert any("capacity_is_custom: true" in t for t in r.todo)


def test_it_confirms_a_deleted_event_reads_as_gone():
    """What recheck_listings() depends on to stop advertising a dead listing."""
    acct = _Account()
    r = probe.Report()
    probe.write_probe(_adapter(acct), "org1", False, r)
    assert any("reads a deleted event as `gone`" in t for _m, t in r.lines)


def test_publishing_is_only_attempted_when_asked():
    acct = _Account()
    r = probe.Report()
    probe.write_probe(_adapter(acct), "org1", False, r)
    assert not any(p.endswith("/publish/") for _m, p in acct.calls)
    assert any("publishing was not attempted" in t for _m, t in r.lines)

    acct2 = _Account()
    probe.write_probe(_adapter(acct2), "org1", True, probe.Report())
    assert any(p.endswith("/publish/") for _m, p in acct2.calls)
    assert any(p.endswith("/unpublish/") for _m, p in acct2.calls), \
        "it must not leave the throwaway event published"


def test_a_200_saying_published_false_is_treated_as_a_failure():
    """publish() already assumes this; the probe confirms Eventbrite says it."""
    acct = _Account(publishes=False)
    r = probe.Report()
    probe.write_probe(_adapter(acct), "org1", True, r)
    assert any("published: false" in t for t in r.todo)


def test_a_refused_create_stops_without_deleting_anything():
    acct = _Account(fail={"POST /organizations/org1/events/": 422})
    r = probe.Report()
    probe.write_probe(_adapter(acct), "org1", False, r)

    assert not acct.deleted(), "nothing was created, so nothing to delete"
    assert any("create was refused" in t for t in r.todo)


def test_the_throwaway_event_says_what_it_is():
    """If cleanup ever fails, the title has to explain itself in a real account."""
    ev = probe._probe_event()
    assert "safe to delete" in ev["title"].lower()
    assert "not a real event" in ev["body"].lower()


def test_a_confirmation_is_refused_when_there_is_no_terminal(capsys, monkeypatch):
    """No typed confirmation possible means no writing, not writing anyway."""
    monkeypatch.setattr(sys.stdin, "isatty", lambda: False)
    assert probe.confirm("WRITE", "doing something") is False
    assert "not a terminal" in capsys.readouterr().err
