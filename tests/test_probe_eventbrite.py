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
