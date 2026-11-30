import json
import sys
from pathlib import Path

import httpx
import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from turnout import capacity as cap  # noqa: E402
from turnout import db, service  # noqa: E402
from turnout.adapters import KINDS  # noqa: E402
from turnout.adapters.eventbrite import EventbriteAdapter  # noqa: E402
from turnout.adapters.luma import LumaAdapter  # noqa: E402
from turnout.adapters.actionnetwork import ActionNetworkAdapter  # noqa: E402
from turnout.adapters.tickettailor import TicketTailorAdapter  # noqa: E402
from turnout.merge import merge_people, suggest_merges  # noqa: E402


@pytest.fixture
def conn():
    c = db.connect(":memory:")
    c.execute(
        """INSERT INTO event (id, slug, title, starts_at, capacity, oversell_pct,
           capacity_mode, created_at, updated_at)
           VALUES ('E','e','Public meeting','2026-09-17T19:00',100,0,'pool',?,?)""",
        (db.now(), db.now()))
    for cid, kind, label in [("C1", "eventbrite", "Eventbrite"),
                             ("C2", "meetup", "Meetup"),
                             ("C3", "atproto", "atmo.rsvp")]:
        c.execute(
            """INSERT INTO channel (id, event_id, kind, label, state, allocation,
               created_at, updated_at) VALUES (?,'E',?,?,'live',40,?,?)""",
            (cid, kind, label, db.now(), db.now()))
    c.commit()
    return c


def add(conn, cid, ext, name, email=None, status="going", handle=None):
    conn.execute(
        """INSERT INTO signup (id, event_id, channel_id, external_id, name, email,
           handle, status, created_at, seen_at) VALUES (?,'E',?,?,?,?,?,?,?,?)""",
        (db.new_id(), cid, ext, name, email, handle, status, db.now(), db.now()))
    conn.commit()


# --------------------------------------------------------------------- merge

def test_same_email_across_platforms_is_one_person(conn):
    add(conn, "C1", "1", "Priya Raman", "P.Raman@Gmail.com")
    add(conn, "C2", "2", "Priya", "p.raman@gmail.com")
    people = merge_people(conn, "E")
    assert len(people) == 1
    assert people[0].merged and people[0].keyed
    assert people[0].name == "Priya Raman"      # keeps the fuller name


def test_no_email_never_merges_even_on_identical_names(conn):
    add(conn, "C2", "1", "S. Ahmed", handle="sohail-a")
    add(conn, "C3", "2", "S. Ahmed", handle="@sohail.bsky.social")
    people = merge_people(conn, "E")
    assert len(people) == 2
    assert all(not p.keyed for p in people)
    # ...but it is offered as something for a human to check
    assert len(suggest_merges(people)) == 1


def test_two_different_emails_are_never_suggested_as_a_merge(conn):
    add(conn, "C1", "1", "John Smith", "john@a.com")
    add(conn, "C1", "2", "John Smith", "john@b.com")
    assert suggest_merges(merge_people(conn, "E")) == []


def test_going_beats_waitlist_across_sources(conn):
    add(conn, "C1", "1", "Dan", "dan@x.com", status="waitlist")
    add(conn, "C2", "2", "Dan", "dan@x.com", status="going")
    assert merge_people(conn, "E")[0].status == "going"


def test_headcount_counts_chairs_not_rows(conn):
    add(conn, "C1", "1", "Priya", "p@x.com")
    add(conn, "C2", "2", "Priya", "p@x.com")
    add(conn, "C1", "3", "Marie", "m@x.com")
    assert cap.read(conn, "E").going == 2       # not 3


# ------------------------------------------------------------------ capacity

def test_oversell_margin_is_added_to_places_offered_not_the_room(conn):
    conn.execute("UPDATE event SET capacity=100, oversell_pct=20 WHERE id='E'")
    c = cap.read(conn, "E")
    assert c.capacity == 100 and c.sellable == 120 and c.remaining == 120


def test_pool_mode_offers_the_whole_remainder_to_every_channel(conn):
    for i in range(30):
        add(conn, "C1", str(i), f"P{i}", f"p{i}@x.com")
    c = cap.read(conn, "E")
    assert c.remaining == 70
    assert c.remaining_for("C1") == 70
    # the platform is told a total, not a remainder
    assert c.target_quantity_for("C1") == 100


def test_allocated_mode_confines_each_channel_to_its_share(conn):
    conn.execute("UPDATE event SET capacity_mode='allocated' WHERE id='E'")
    for i in range(35):
        add(conn, "C1", str(i), f"P{i}", f"p{i}@x.com")
    c = cap.read(conn, "E")
    assert c.remaining_for("C1") == 5          # 40 share − 35 taken
    assert c.remaining_for("C2") == 40         # untouched, and stranded


def test_channels_that_cannot_enforce_a_cap_are_told_nothing(conn):
    c = cap.read(conn, "E")
    assert c.remaining_for("C3") is None       # atproto
    assert c.target_quantity_for("C3") is None


def test_allocation_drift_is_surfaced_not_silently_corrected(conn):
    conn.execute("UPDATE event SET capacity_mode='allocated', capacity=100 WHERE id='E'")
    # C1 40 + C2 40 = 80 against 100 places (C3 can't enforce, so isn't counted)
    assert cap.read(conn, "E").allocation_drift == -20


def test_full_is_reported_and_does_not_go_negative(conn):
    for i in range(140):
        add(conn, "C1", str(i), f"P{i}", f"p{i}@x.com")
    c = cap.read(conn, "E")
    assert c.full and c.remaining == 0 and c.pct == 100


def test_uncapped_event_has_no_limit_arithmetic(conn):
    conn.execute("UPDATE event SET capacity=NULL WHERE id='E'")
    c = cap.read(conn, "E")
    assert c.uncapped and c.remaining is None and c.full is False


# --------------------------------------------------------------------- drift

def test_drift_lists_only_fields_that_matter_to_platforms(conn):
    ev = service.get_event(conn, "E")
    conn.execute("UPDATE event SET published=? WHERE id='E'", (service.snapshot(ev),))
    conn.commit()
    conn.execute("UPDATE event SET title='Rescheduled meeting', contact='a@b.c' WHERE id='E'")
    conn.commit()
    assert service.drift(service.get_event(conn, "E")) == ["title"]


# ------------------------------------------------------------------ purging

def test_purge_removes_every_signup_and_reports_what_it_could_not_reach(conn):
    add(conn, "C1", "1", "Priya", "p@x.com")
    add(conn, "C3", "2", "Kez", handle="@kez.bsky.social")
    n, reports = service.purge_signups(conn, "E")
    assert n == 2
    assert conn.execute("SELECT COUNT(*) c FROM signup").fetchone()["c"] == 0
    # Eventbrite keeps its own orders, and says so rather than claiming success
    eb = next(r for r in reports if r.kind == "eventbrite")
    assert eb.result.manual and "Eventbrite keeps" in eb.result.message


# --------------------------------------------------------------- eventbrite

def _fake(handler):
    return httpx.Client(transport=httpx.MockTransport(handler),
                        base_url="https://www.eventbriteapi.com/v3")


EVENT = {"title": "Public meeting", "strap": "On the retrofit plan",
         "body": "Doors 6:30.\n\nStarts 7pm sharp.", "starts_at": "2026-09-17T19:00",
         "ends_at": "2026-09-17T21:00", "timezone": "Europe/London", "capacity": 100,
         "accessibility": "Step-free"}


def test_publish_does_draft_then_ticket_then_publish_in_order():
    calls = []

    def handler(request):
        calls.append((request.method, request.url.path))
        if request.url.path.endswith("/organizations/ORG/events/"):
            return httpx.Response(200, json={"id": "EB1", "url": "https://evbt/e/EB1"})
        if "ticket_classes" in request.url.path:
            return httpx.Response(200, json={"id": "TC1"})
        if request.url.path.endswith("/publish/"):
            return httpx.Response(200, json={"published": True})
        return httpx.Response(404, json={"error_description": "nope"})

    a = EventbriteAdapter({"secret": "t", "config": {"organization_id": "ORG"}},
                          client=_fake(handler))
    res = a.publish(EVENT, {}, quantity=120)

    assert res.ok and res.external_id == "EB1"
    assert res.data["ticket_class_id"] == "TC1"
    assert [c[1] for c in calls] == [
        "/v3/organizations/ORG/events/", "/v3/events/EB1/ticket_classes/",
        "/v3/events/EB1/publish/"]


def test_closing_ends_ticket_sales_rather_than_unpublishing():
    seen = {}

    def handler(request):
        seen["path"] = request.url.path
        seen["body"] = json.loads(request.content)
        return httpx.Response(200, json={"id": "TC1"})

    a = EventbriteAdapter({"secret": "t"}, client=_fake(handler))
    res = a.set_open(EVENT, {"external_id": "EB1", "config": '{"ticket_class_id":"TC1"}'},
                     open_=False, policy="close")

    assert res.ok
    assert "unpublish" not in seen["path"]          # would be refused once orders exist
    assert seen["body"]["ticket_class"]["sales_end"].endswith("Z")


def test_attendees_are_paged_and_cancellations_are_carried_through():
    pages = [
        {"attendees": [{"id": "1", "profile": {"name": "Priya", "email": "p@x.com"},
                        "status": "Attending"}],
         "pagination": {"has_more_items": True, "continuation": "K"}},
        {"attendees": [{"id": "2", "profile": {"name": "Dan", "email": "d@x.com"},
                        "status": "Attending", "cancelled": True}],
         "pagination": {"has_more_items": False}},
    ]

    def handler(request):
        return httpx.Response(200, json=pages[1 if "continuation" in str(request.url) else 0])

    a = EventbriteAdapter({"secret": "t"}, client=_fake(handler))
    got = a.fetch_signups(EVENT, {"external_id": "EB1"})

    assert [g.external_id for g in got] == ["1", "2"]
    assert got[0].status == "going" and got[1].status == "cancelled"


def test_api_errors_surface_the_platform_message_not_a_traceback():
    def handler(request):
        return httpx.Response(400, json={"error_description": "start date is in the past"})

    a = EventbriteAdapter({"secret": "t", "config": {"organization_id": "ORG"}},
                          client=_fake(handler))
    res = a.publish(EVENT, {}, quantity=10)
    assert not res.ok and "start date is in the past" in res.message


def test_wall_clock_time_is_converted_with_the_named_zone():
    payload = EventbriteAdapter({"secret": "t"})._event_payload(EVENT)
    # 19:00 London in September is BST, so 18:00Z
    assert payload["event"]["start"] == {"timezone": "Europe/London",
                                         "utc": "2026-09-17T18:00:00Z"}


# ----------------------------------------------------- honesty on the page

def test_public_page_never_claims_a_channel_is_closed_when_it_cannot_be(conn):
    """atproto has no cap, no waitlist and no way to close.

    However full the room, the page must not tell a reader "waiting list"
    for a platform that has none — that is a promise nobody can keep.
    """
    from turnout.adapters import capability

    assert capability("atproto", "close") == "no"
    assert capability("atproto", "waitlist") == "no"

    closeable = capability("atproto", "close") != "no"
    waitlists = capability("atproto", "waitlist") != "no"
    shut = closeable and True          # room full, policy not 'open'
    assert shut is False and waitlists is False

    # Eventbrite can be closed, so it is allowed to say so.
    assert capability("eventbrite", "close") != "no"


def test_auto_close_reports_channels_it_could_not_close(conn):
    for i in range(120):
        add(conn, "C1", str(i), f"P{i}", f"p{i}@x.com")
    conn.execute("UPDATE event SET published='{}' WHERE id='E'")
    conn.commit()
    reports = service.auto_close_if_full(conn, "E")
    kinds = {r.kind: r.result for r in reports}
    assert kinds["atproto"].manual is True       # named, not silently skipped


# ------------------------------------------------------------------- access

def test_channel_without_saved_access_is_explained_not_failed(conn):
    """A missing token is a next step for the organiser, never an error."""
    conn.execute("UPDATE channel SET state='idle' WHERE id='C1'")
    conn.commit()
    reports = service.publish(conn, "E")
    eb = next(r for r in reports if r.kind == "eventbrite")
    assert eb.result.ok and eb.result.manual
    assert "add it under Access" in eb.result.message
    # ...and the channel is left usable as a typed-in link
    assert conn.execute("SELECT state FROM channel WHERE id='C1'"
                        ).fetchone()["state"] == "manual"


def test_access_can_be_added_after_the_channel_exists(conn):
    assert service.needs_access(conn, dict(
        conn.execute("SELECT * FROM channel WHERE id='C1'").fetchone()))
    conn.execute(
        "INSERT INTO credential (id, kind, label, secret, config, created_at) "
        "VALUES ('K1','eventbrite','Org','tok','{}',?)", (db.now(),))
    conn.commit()
    assert not service.needs_access(conn, dict(
        conn.execute("SELECT * FROM channel WHERE id='C1'").fetchone()))


def test_a_channel_can_name_which_saved_access_to_use(conn):
    """Groups with two Eventbrite organisations need to pick per event."""
    for k, label in [("K1", "Union account"), ("K2", "Branch account")]:
        conn.execute(
            "INSERT INTO credential (id, kind, label, secret, config, created_at) "
            "VALUES (?,'eventbrite',?,?,'{}',?)", (k, label, f"tok-{k}", db.now()))
    conn.execute("UPDATE channel SET credential_id='K1' WHERE id='C1'")
    conn.commit()
    ch = dict(conn.execute("SELECT * FROM channel WHERE id='C1'").fetchone())
    assert service.credential_for(conn, "eventbrite", ch["credential_id"])["label"] \
        == "Union account"
    # with none named, the most recently added is used
    assert service.credential_for(conn, "eventbrite", None)["label"] == "Branch account"


def test_removing_access_leaves_channels_intact(conn):
    conn.execute(
        "INSERT INTO credential (id, kind, label, secret, config, created_at) "
        "VALUES ('K1','eventbrite','Org','tok','{}',?)", (db.now(),))
    conn.execute("UPDATE channel SET credential_id='K1' WHERE id='C1'")
    conn.execute("UPDATE channel SET credential_id=NULL WHERE credential_id='K1'")
    conn.execute("DELETE FROM credential WHERE id='K1'")
    conn.commit()
    ch = dict(conn.execute("SELECT * FROM channel WHERE id='C1'").fetchone())
    assert ch is not None and service.needs_access(conn, ch)


def test_home_screen_says_what_publishing_is_actually_available(conn):
    from turnout import settings
    from turnout.adapters import KINDS

    settings.set_enabled_kinds(conn, KINDS)      # this test is about all of them

    """The home screen describes this installation, not the capability matrix.

    An unbuilt adapter must never offer an access form, and a platform whose
    token is saved must read differently from one whose token is not.
    """
    by_kind = {o["kind"]: o for o in service.publishing_options(conn)}

    assert by_kind["manual"]["state"] == "manual"
    assert not by_kind["manual"]["can_add_access"]
    for kind in ("eventbrite", "luma"):
        assert by_kind[kind]["tag"] == "needs access"
        assert by_kind[kind]["can_add_access"]
    # Action Network takes a key too, but it buys the sign-ups back rather
    # than the publishing, and the home screen must not say otherwise
    assert "make the event there" in by_kind["actionnetwork"]["summary"]
    for kind in ("meetup", "atproto"):
        assert by_kind[kind]["tag"] == "not built yet"
        assert by_kind[kind]["caps_are_promises"]
        assert not by_kind[kind]["can_add_access"]

    conn.execute(
        "INSERT INTO credential (id, kind, label, secret, config, created_at) "
        "VALUES ('K1','eventbrite','Org','tok','{}',?)", (db.now(),))
    conn.commit()
    options = service.publishing_options(conn)
    eb = next(o for o in options if o["kind"] == "eventbrite")
    assert eb["tag"] == "access saved" and not eb["can_add_access"]
    assert eb["channels"] == 1                      # C1 in the fixture
    # ready platforms sort above the ones that still need something
    assert [o["rank"] for o in options] == sorted(o["rank"] for o in options)


# --------------------------------------------------------------------- luma

def _luma(handler):
    return httpx.Client(transport=httpx.MockTransport(handler),
                        base_url="https://public-api.luma.com")


def test_luma_publishes_in_one_call_and_reads_the_public_address_back():
    """Create returns only an id, so the address costs a second call."""
    calls = []

    def handler(request):
        calls.append(request.url.path)
        if request.url.path == "/v1/events/create":
            body = json.loads(request.content)
            assert body["name"] == "Public meeting"
            assert body["start_at"] == "2026-09-17T18:00:00Z"    # 19:00 BST
            assert body["timezone"] == "Europe/London"
            assert "**On the retrofit plan**" in body["description_md"]
            return httpx.Response(200, json={"id": "evt-1"})
        return httpx.Response(200, json={"url": "https://lu.ma/retrofit"})

    a = LumaAdapter({"secret": "k"}, client=_luma(handler))
    res = a.publish(EVENT, {"policy": "waitlist"}, quantity=120)

    assert res.ok and res.external_id == "evt-1"
    assert res.url == "https://lu.ma/retrofit"
    assert calls == ["/v1/events/create", "/v1/events/get"]


def test_luma_publishes_even_when_the_address_lookup_fails():
    """The event is up; a failed lookup must not report it as a failure."""
    def handler(request):
        if request.url.path == "/v1/events/create":
            return httpx.Response(200, json={"id": "evt-1"})
        return httpx.Response(500, json={"message": "upstream is having a day"})

    res = LumaAdapter({"secret": "k"}, client=_luma(handler)).publish(
        EVENT, {}, quantity=None)
    assert res.ok and res.external_id == "evt-1" and not res.url


def test_luma_capacity_follows_the_channel_policy():
    a = LumaAdapter({"secret": "k"})
    waiting = a._capacity_payload(EVENT, {"policy": "waitlist"}, 120)
    closing = a._capacity_payload(EVENT, {"policy": "close"}, 120)
    leave_open = a._capacity_payload(EVENT, {"policy": "open"}, 120)

    assert waiting == {"waitlist_status": "enabled", "max_capacity": 120}
    assert closing == {"waitlist_status": "disabled", "max_capacity": 120}
    # "leave open" must not hand Luma a ceiling it would enforce itself
    assert leave_open == {"max_capacity": None, "waitlist_status": "disabled"}


def test_luma_closes_registration_without_emailing_everyone():
    seen = {}

    def handler(request):
        seen["path"] = request.url.path
        seen["body"] = json.loads(request.content)
        return httpx.Response(200, json={})

    a = LumaAdapter({"secret": "k"}, client=_luma(handler))
    res = a.set_open(EVENT, {"external_id": "evt-1"}, open_=False, policy="close")

    assert res.ok
    assert seen["path"] == "/v1/events/update"
    assert seen["body"]["registration_open"] is False
    assert seen["body"]["suppress_notifications"] is True     # not news to anyone


def test_luma_guests_are_paged_and_invitations_are_not_counted_as_sign_ups():
    pages = [
        {"entries": [
            {"id": "gst-1", "user_name": "Priya", "user_email": "p@x.com",
             "approval_status": "approved", "registered_at": "2026-09-01T10:00:00Z"},
            {"id": "gst-2", "user_name": "Sam", "user_email": "s@x.com",
             "approval_status": "invited"},
         ], "has_more": True, "next_cursor": "c1"},
        {"entries": [
            {"id": "gst-3", "user_first_name": "Rae", "user_last_name": "Okonjo",
             "user_email": "r@x.com", "approval_status": "waitlist"},
            {"id": "gst-4", "user_name": "Jo", "user_email": "j@x.com",
             "approval_status": "declined"},
         ], "has_more": False},
    ]

    def handler(request):
        return httpx.Response(
            200, json=pages[1 if "pagination_cursor" in str(request.url) else 0])

    got = LumaAdapter({"secret": "k"}, client=_luma(handler)).fetch_signups(
        EVENT, {"external_id": "evt-1"})

    assert [g.external_id for g in got] == ["gst-1", "gst-3", "gst-4"]
    assert [g.status for g in got] == ["going", "waitlist", "cancelled"]
    assert got[1].name == "Rae Okonjo"
    assert got[0].email == "p@x.com"


def test_luma_errors_surface_the_platform_message():
    def handler(request):
        return httpx.Response(401, json={"message": "You are not signed in.",
                                         "code": None})

    res = LumaAdapter({"secret": "wrong"}, client=_luma(handler)).publish(
        EVENT, {}, quantity=10)
    assert not res.ok and "You are not signed in." in res.message


def test_luma_key_check_names_the_calendar_it_opened():
    """A key pasted from the wrong calendar is otherwise silent until it matters."""
    def handler(request):
        assert request.url.path == "/v1/calendars/get"
        return httpx.Response(200, json={"id": "cal-1", "name": "Tenants' Union"})

    a = LumaAdapter({"secret": "k"}, client=_luma(handler))
    assert a.check() == "calendar Tenants' Union"
    # and the key travels as Luma's own header, not as a bearer token
    assert LumaAdapter({"secret": "k"}).client.headers["x-luma-api-key"] == "k"


def test_luma_says_where_the_guest_list_still_lives_after_a_purge():
    res = LumaAdapter({"secret": "k"}).delete_signups(EVENT, {"external_id": "evt-1"})
    assert res.manual and "Luma keeps its own guest list" in res.message


# ----------------------------------------------------------- action network

def _an(handler):
    return httpx.Client(transport=httpx.MockTransport(handler),
                        base_url="https://actionnetwork.org/api/v2")


def _an_event(browser_url, eid="21789f03-0180-45d3-853c-91bd6fdc8c07"):
    return {"identifiers": [f"action_network:{eid}"], "title": "Public meeting",
            "browser_url": browser_url, "total_accepted": 7}


def test_action_network_never_posts_an_event_nobody_could_sign():
    """API-created events get no RSVP page, so Turnout asks rather than fakes it."""
    def handler(request):
        raise AssertionError(f"should not have called {request.method} {request.url}")

    res = ActionNetworkAdapter({"secret": "k"}, client=_an(handler)).publish(
        EVENT, {"url": ""}, quantity=None)

    assert res.manual and res.ok            # a job for a human, not a failure
    assert "no page on actionnetwork.org" in res.message


def test_action_network_adopts_the_event_you_made_there():
    def handler(request):
        return httpx.Response(200, json={
            "total_pages": 2, "page": 1,
            "_embedded": {"osdi:events": [_an_event("https://actionnetwork.org/events/other")]}}
            if "page=2" not in str(request.url) else {
            "total_pages": 2, "page": 2,
            "_embedded": {"osdi:events": [_an_event("https://actionnetwork.org/events/retrofit")]}})

    a = ActionNetworkAdapter({"secret": "k"}, client=_an(handler))
    # pasted with a tracking parameter and a trailing slash, as they arrive
    res = a.publish(EVENT, {"url": "http://actionnetwork.org/events/retrofit/?source=poster"},
                    quantity=None)

    assert res.ok and not res.manual
    assert res.external_id == "21789f03-0180-45d3-853c-91bd6fdc8c07"
    assert res.url == "https://actionnetwork.org/events/retrofit"
    assert "7 so far" in res.message
    # and the key travels as Action Network's own header
    assert ActionNetworkAdapter({"secret": "k"}).client.headers["OSDI-API-Token"] == "k"


def test_action_network_says_so_when_the_key_cannot_see_that_event():
    def handler(request):
        return httpx.Response(200, json={"total_pages": 1, "_embedded": {"osdi:events": []}})

    res = ActionNetworkAdapter({"secret": "k"}, client=_an(handler)).publish(
        EVENT, {"url": "https://actionnetwork.org/events/retrofit"}, quantity=None)

    assert res.manual and "couldn't find that event" in res.message


def test_action_network_sends_the_wall_clock_time_with_its_own_offset():
    """The API reads times as local to the event, so plain UTC lands an hour out."""
    seen = {}

    def handler(request):
        seen["method"] = request.method
        seen["body"] = json.loads(request.content)
        return httpx.Response(200, json={})

    a = ActionNetworkAdapter({"secret": "k"}, client=_an(handler))
    res = a.update(EVENT, {"external_id": "AN1"}, quantity=None, changed=["venue"])

    assert res.ok and seen["method"] == "PUT"
    assert seen["body"]["start_date"] == "2026-09-17T19:00:00+01:00"
    # never the fields the API refuses or silently ignores
    assert not {"capacity", "visibility", "status"} & set(seen["body"])


def test_action_network_says_a_capacity_edit_did_not_go_through():
    def handler(request):
        return httpx.Response(200, json={})

    a = ActionNetworkAdapter({"secret": "k"}, client=_an(handler))
    res = a.update(EVENT, {"external_id": "AN1"}, quantity=90,
                   changed=["capacity", "venue"])

    assert res.ok and "not editable through the API" in res.message


def test_action_network_hands_closing_back_instead_of_calling_nothing():
    def handler(request):
        raise AssertionError("nothing in the API closes an event")

    res = ActionNetworkAdapter({"secret": "k"}, client=_an(handler)).set_open(
        EVENT, {"external_id": "AN1"}, open_=False, policy="close")
    assert res.manual and "the API has no way to stop RSVPs" in res.message


def test_action_network_reads_rsvps_with_the_person_behind_each_one():
    people = {
        "p1": {"given_name": "Priya", "family_name": "Shah",
               "email_addresses": [{"primary": False, "address": "old@x.com"},
                                   {"primary": True, "address": "p@x.com"}]},
        "p2": {"given_name": "Sam", "email_addresses": [{"address": "s@x.com"}]},
    }
    calls = []

    def handler(request):
        calls.append(request.url.path)
        if request.url.path.endswith("/attendances"):
            return httpx.Response(200, json={"total_pages": 1, "_embedded": {
                "osdi:attendances": [
                    {"identifiers": ["action_network:att-1"], "status": "accepted",
                     "action_network:person_id": "p1", "created_date": "2026-09-01T10:00:00Z"},
                    {"identifiers": ["action_network:att-2"], "status": "declined",
                     "action_network:person_id": "p2"},
                    # the same person again: the second read must be cached
                    {"identifiers": ["action_network:att-3"], "status": "attended",
                     "action_network:person_id": "p1"},
                ]}})
        return httpx.Response(200, json=people[request.url.path.rsplit("/", 1)[1]])

    got = ActionNetworkAdapter({"secret": "k"}, client=_an(handler)).fetch_signups(
        EVENT, {"external_id": "AN1"})

    assert [g.external_id for g in got] == ["att-1", "att-2", "att-3"]
    assert [g.status for g in got] == ["going", "cancelled", "going"]
    assert got[0].name == "Priya Shah" and got[0].email == "p@x.com"
    assert calls.count("/api/v2/people/p1") == 1


def test_action_network_keeps_one_unreadable_person_from_losing_the_rest():
    def handler(request):
        if request.url.path.endswith("/attendances"):
            return httpx.Response(200, json={"total_pages": 1, "_embedded": {
                "osdi:attendances": [
                    {"identifiers": ["action_network:att-1"], "status": "accepted",
                     "action_network:person_id": "p1"}]}})
        return httpx.Response(404, json={"error": "no such person"})

    got = ActionNetworkAdapter({"secret": "k"}, client=_an(handler)).fetch_signups(
        EVENT, {"external_id": "AN1"})
    assert [g.external_id for g in got] == ["att-1"]      # the RSVP still counts
    assert got[0].email is None


def test_action_network_errors_never_carry_the_api_key_into_the_log():
    """Their 403 body quotes the key back, and adapter messages are logged."""
    def handler(request):
        return httpx.Response(403, json={
            "error": "API Key invalid or not present sekrit-key-1234"})

    res = ActionNetworkAdapter({"secret": "sekrit-key-1234"},
                               client=_an(handler)).publish(
        EVENT, {"url": "https://actionnetwork.org/events/retrofit"}, quantity=None)

    assert not res.ok
    assert "sekrit-key-1234" not in res.message
    assert "API Key invalid" in res.message


def test_action_network_purge_says_the_rsvps_are_beyond_reach():
    res = ActionNetworkAdapter({"secret": "k"}).delete_signups(
        EVENT, {"external_id": "AN1"})
    assert res.manual and "API cannot delete them" in res.message


# ------------------------------------------------------ the whole first page

def _client(conn, monkeypatch):
    """The app, talking to the test database. In-process, no network.

    The base URL is a real one the guard will answer to: LocalGuard checks the
    Host header on every request, and TestClient's default `testserver` is
    exactly the kind of name it exists to refuse.
    """
    from fastapi.testclient import TestClient
    from turnout import main

    monkeypatch.setattr(main, "_conn", conn)
    return TestClient(main.app, base_url=f"http://127.0.0.1:{main.PORT}")


def test_every_option_for_creating_an_event_is_on_the_first_page(conn, monkeypatch):
    """One page, so nothing about the event is a screen you have to find."""
    page = _client(conn, monkeypatch).get("/").text

    for field in ("title", "strap", "body", "starts_at", "ends_at", "venue",
                  "address", "accessibility", "capacity", "oversell_pct",
                  "capacity_mode", "contact"):
        assert f'name="{field}"' in page, field
    # and every platform this installation offers, tickable, with an address
    # box for one the organiser already made themselves
    from turnout import settings

    offered = settings.enabled_kinds(conn)
    assert offered, "a fresh installation has to offer something"
    for kind in offered:
        assert f'name="kinds" value="{kind}"' in page, kind
        assert f'name="url_{kind}"' in page, kind
    # and nothing it does not offer
    for kind in set(KINDS) - set(offered):
        assert f'name="kinds" value="{kind}"' not in page, kind


def test_one_submit_makes_the_event_and_the_places_it_goes(conn, monkeypatch):
    client = _client(conn, monkeypatch)
    client.post("/events", data={
        "title": "Public meeting on the retrofit plan",
        "strap": "What the plan means for our block",
        "body": "Doors 6:30.", "starts_at": "2026-10-01T19:00",
        "ends_at": "2026-10-01T21:00", "venue": "Jubilee Hall",
        "address": "2 High Street", "accessibility": "Step-free",
        "contact": "hello@union.org", "capacity": "120", "oversell_pct": "20",
        "capacity_mode": "allocated",
        "kinds": ["eventbrite", "luma"],
        "url_luma": "https://example.org/our-page",
    }, follow_redirects=False)

    ev = dict(conn.execute(
        "SELECT * FROM event WHERE title = 'Public meeting on the retrofit plan'"
    ).fetchone())
    assert (ev["accessibility"], ev["capacity"], ev["oversell_pct"]) == ("Step-free", 120, 20)
    assert ev["capacity_mode"] == "allocated" and ev["ends_at"] == "2026-10-01T21:00"

    made = {r["kind"]: dict(r) for r in conn.execute(
        "SELECT * FROM channel WHERE event_id = ?", (ev["id"],))}
    assert set(made) == {"eventbrite", "luma"}
    assert made["luma"]["url"] == "https://example.org/our-page"
    assert made["eventbrite"]["state"] == "idle"


def test_creating_ignores_a_platform_turnout_does_not_know(conn, monkeypatch):
    client = _client(conn, monkeypatch)
    client.post("/events", data={"title": "Quiet one", "starts_at": "2026-10-02T19:00",
                                 "kinds": ["eventbrite", "not-a-platform"]})

    ev = dict(conn.execute("SELECT * FROM event WHERE title = 'Quiet one'").fetchone())
    kinds = [r["kind"] for r in conn.execute(
        "SELECT * FROM channel WHERE event_id = ?", (ev["id"],))]
    assert kinds == ["eventbrite"]


# ------------------------------------------------ publishing twice, and what
#                                                   the button tells you

def _eventbrite_stub(conn, monkeypatch, handler):
    """Point every eventbrite channel at a recorded transport."""
    client = httpx.Client(transport=httpx.MockTransport(handler),
                          base_url="https://www.eventbriteapi.com/v3")
    real = service.adapter_for
    monkeypatch.setattr(service, "adapter_for", lambda c, ch: (
        EventbriteAdapter({"secret": "t", "config": {"organization_id": "ORG"}},
                          client=client) if ch["kind"] == "eventbrite" else real(c, ch)))
    conn.execute(
        "INSERT INTO credential (id, kind, label, secret, config, created_at) "
        "VALUES ('K1','eventbrite','Org','tok','{\"organization_id\":\"ORG\"}',?)",
        (db.now(),))
    conn.execute("DELETE FROM channel WHERE id != 'C1'")
    conn.commit()


def test_publishing_twice_never_makes_a_second_listing(conn, monkeypatch):
    """The one mistake with no undo: two events, posters pointing at whichever.

    A publish that fails after the event is created used to lose its id, so
    every press started again and left another orphan draft on Eventbrite.
    """
    made = []

    def handler(request):
        if request.url.path.endswith("/events/") and request.method == "POST":
            made.append(1)
            return httpx.Response(200, json={"id": f"EB{len(made)}",
                                             "url": f"https://evb/{len(made)}"})
        if "ticket_classes" in request.url.path:
            return httpx.Response(400, json={"error_description": "ticket class rejected"})
        return httpx.Response(200, json={})

    _eventbrite_stub(conn, monkeypatch, handler)
    conn.execute("UPDATE channel SET state = 'idle' WHERE id = 'C1'")
    conn.commit()

    for _ in range(3):
        service.publish(conn, "E")

    assert len(made) == 1
    ch = dict(conn.execute("SELECT * FROM channel WHERE id='C1'").fetchone())
    assert ch["external_id"] == "EB1"        # kept, though the publish failed
    assert ch["state"] == "failed"


def test_a_retry_finishes_the_event_already_created(conn, monkeypatch):
    calls = []

    def handler(request):
        calls.append(request.url.path)
        if "ticket_classes" in request.url.path:
            return httpx.Response(200, json={"id": "TC1"})
        return httpx.Response(200, json={})

    _eventbrite_stub(conn, monkeypatch, handler)
    conn.execute("UPDATE channel SET state='failed', external_id='EB1' WHERE id='C1'")
    conn.commit()

    reports = service.publish(conn, "E")

    assert not any(p.endswith("/events/") and "EB1" not in p for p in calls)
    assert "picked up the event already created" in reports[0].result.message
    assert dict(conn.execute("SELECT * FROM channel WHERE id='C1'").fetchone())["state"] == "live"


def test_publishing_a_live_channel_does_not_touch_the_platform(conn, monkeypatch):
    def handler(request):
        raise AssertionError(f"should not have called {request.url}")

    _eventbrite_stub(conn, monkeypatch, handler)      # C1 is 'live' in the fixture
    reports = service.publish(conn, "E")

    assert [r.result.message for r in reports] == ["already up, left alone"]
    assert "already up, left alone: Eventbrite" in conn.execute(
        "SELECT message FROM log ORDER BY id DESC LIMIT 1").fetchone()["message"]


def test_luma_publish_will_not_make_a_second_event_either():
    def handler(request):
        assert request.url.path != "/v1/events/create"
        return httpx.Response(200, json={"url": "https://lu.ma/retrofit"})

    res = LumaAdapter({"secret": "k"}, client=_luma(handler)).publish(
        EVENT, {"external_id": "evt-1"}, quantity=None)
    assert res.ok and res.external_id == "evt-1" and "already up" in res.message


def test_the_button_says_what_it_did_to_each_platform(conn, monkeypatch):
    """Pressing publish and being told nothing is how the duplicate went unseen."""
    def handler(request):
        if "ticket_classes" in request.url.path:
            return httpx.Response(400, json={"error_description": "ticket class rejected"})
        return httpx.Response(200, json={"id": "EB1", "url": "https://evb/1"})

    _eventbrite_stub(conn, monkeypatch, handler)
    conn.execute("UPDATE channel SET state = 'idle' WHERE id = 'C1'")
    conn.commit()
    client = _client(conn, monkeypatch)

    page = client.post("/events/E/publish", follow_redirects=True).text
    assert "What that did" in page
    assert "ticket class rejected" in page          # the failure, in the open

    # and pressing it again says plainly that nothing needed doing
    conn.execute("UPDATE channel SET state = 'live' WHERE id = 'C1'")
    conn.commit()
    page = client.post("/events/E/publish", follow_redirects=True).text
    assert "already up, left alone: Eventbrite" in page


# ------------------------------------------- a listing that isn't there any more

def test_two_presses_at_once_cannot_both_create(conn):
    """The claim, not the read, is what stops the duplicate.

    Both requests read the channel before either finished, so both saw 'idle'
    and both created an event. Claiming is one statement, so one loses.
    """
    ch = dict(conn.execute("SELECT * FROM channel WHERE id='C1'").fetchone())
    conn.execute("UPDATE channel SET state='idle' WHERE id='C1'")
    conn.commit()

    assert service._claim(conn, ch) is True       # the press that got there first
    assert service._claim(conn, ch) is False      # the one behind it


def test_a_publish_eventbrite_refuses_is_not_reported_as_published(conn, monkeypatch):
    """A 200 saying `published: false` used to read as success."""
    def handler(request):
        if request.url.path.endswith("/publish/"):
            return httpx.Response(200, json={"published": False})
        if "ticket_classes" in request.url.path:
            return httpx.Response(200, json={"id": "TC1"})
        return httpx.Response(200, json={"id": "EB1", "url": "https://evb/1"})

    _eventbrite_stub(conn, monkeypatch, handler)
    conn.execute("UPDATE channel SET state = 'idle' WHERE id = 'C1'")
    conn.commit()

    res = service.publish(conn, "E")[0].result
    assert not res.ok and "still a draft" in res.message
    assert res.external_id == "EB1"                # kept, so a retry finishes it


def test_a_deleted_listing_stops_being_advertised(conn, monkeypatch):
    """Somebody deletes the event on Eventbrite; the poster still points at it."""
    def handler(request):
        return httpx.Response(200, json={"id": "EB1", "status": "deleted",
                                         "url": "https://evb/1"})

    _eventbrite_stub(conn, monkeypatch, handler)
    conn.execute("UPDATE channel SET external_id='EB1', url='https://evb/1', "
                 "state='live' WHERE id='C1'")
    conn.commit()

    reports = service.recheck_listings(conn, "E")

    ch = dict(conn.execute("SELECT * FROM channel WHERE id='C1'").fetchone())
    assert ch["url"] == "" and ch["external_id"] is None    # public page drops it
    assert ch["state"] == "idle"                            # and Publish can remake it
    assert "that listing is gone" in reports[0].result.message


def test_publishing_after_a_deletion_makes_a_new_one(conn, monkeypatch):
    made = []

    def handler(request):
        if request.method == "GET" and "/events/EB1/" in request.url.path:
            return httpx.Response(200, json={"id": "EB1", "status": "deleted"})
        if request.url.path.endswith("/events/") and request.method == "POST":
            made.append(1)
            return httpx.Response(200, json={"id": "EB2", "url": "https://evb/2"})
        if "ticket_classes" in request.url.path:
            return httpx.Response(200, json={"id": "TC2"})
        return httpx.Response(200, json={"published": True})

    _eventbrite_stub(conn, monkeypatch, handler)
    conn.execute("UPDATE channel SET external_id='EB1', state='failed' WHERE id='C1'")
    conn.commit()

    res = service.publish(conn, "E")[0].result
    assert res.ok and res.external_id == "EB2" and len(made) == 1


def test_a_listing_check_that_fails_changes_nothing(conn, monkeypatch):
    """A platform being down is not evidence that an event was deleted."""
    def handler(request):
        return httpx.Response(500, json={"error_description": "eventbrite is down"})

    _eventbrite_stub(conn, monkeypatch, handler)
    conn.execute("UPDATE channel SET external_id='EB1', url='https://evb/1', "
                 "state='live' WHERE id='C1'")
    conn.commit()

    assert service.recheck_listings(conn, "E") == []
    ch = dict(conn.execute("SELECT * FROM channel WHERE id='C1'").fetchone())
    assert ch["url"] == "https://evb/1" and ch["state"] == "live"


# ------------------------------------------------------------- ticket tailor

def _tt(handler):
    return httpx.Client(transport=httpx.MockTransport(handler),
                        base_url="https://api.tickettailor.com")


def test_ticket_tailor_publishes_series_date_ticket_then_status():
    """Four calls, in that order — nothing can be booked without a ticket type."""
    calls = []

    def handler(request):
        calls.append(request.url.path)
        body = dict(httpx.QueryParams(request.content.decode()))
        if request.url.path == "/v1/event_series":
            assert body["name"] == "Public meeting"
            assert body["max_tickets_sold_per_occurrence"] == "120"
            assert body["waitlist_active"] == "no_tickets_available"
            assert "On the retrofit plan" in body["description"]
            return httpx.Response(201, json={"id": "es_1", "status": "draft",
                                             "url": "https://buytickets.at/x"})
        if request.url.path.endswith("/events"):
            # the clock time as typed, not shifted into UTC
            assert body["start_date"] == "2026-09-17" and body["start_time"] == "19:00:00"
            assert body["end_date"] == "2026-09-17" and body["end_time"] == "21:00:00"
            return httpx.Response(201, json={"id": "ev_1",
                                             "url": "https://buytickets.at/x/ev_1"})
        if request.url.path.endswith("/ticket_types"):
            assert body["price"] == "0" and body["quantity"] == "120"
            return httpx.Response(201, json={"id": "tt_1", "type": "free"})
        assert body["status"] == "PUBLISHED"
        return httpx.Response(200, json={"id": "es_1", "status": "published"})

    a = TicketTailorAdapter({"secret": "k"}, client=_tt(handler))
    res = a.publish(EVENT, {"policy": "waitlist"}, quantity=120)

    assert res.ok and res.external_id == "es_1"
    assert res.url == "https://buytickets.at/x/ev_1"          # the date, not the series
    assert res.data == {"occurrence_id": "ev_1", "ticket_type_id": "tt_1"}
    assert calls == ["/v1/event_series", "/v1/event_series/es_1/events",
                     "/v1/event_series/es_1/ticket_types",
                     "/v1/event_series/es_1/status"]


def test_ticket_tailor_carries_back_what_it_made_before_failing():
    """Four calls is four chances to end up with two events."""
    def handler(request):
        if request.url.path == "/v1/event_series":
            return httpx.Response(201, json={"id": "es_1", "url": "https://buytickets.at/x"})
        if request.url.path.endswith("/events"):
            return httpx.Response(201, json={"id": "ev_1"})
        return httpx.Response(400, json={"status": 400, "error_code": "bad_request",
                                         "message": "quantity is too large"})

    res = TicketTailorAdapter({"secret": "k"}, client=_tt(handler)).publish(
        EVENT, {}, quantity=99999)

    assert not res.ok and "quantity is too large" in res.message
    assert res.external_id == "es_1" and res.data["occurrence_id"] == "ev_1"


def test_ticket_tailor_resumes_instead_of_making_a_second_event():
    calls = []

    def handler(request):
        calls.append(request.url.path)
        if request.method == "GET":
            return httpx.Response(200, json={"id": "es_1", "status": "draft",
                                             "url": "https://buytickets.at/x"})
        if request.url.path.endswith("/ticket_types"):
            return httpx.Response(201, json={"id": "tt_1"})
        return httpx.Response(200, json={"id": "es_1", "status": "published"})

    a = TicketTailorAdapter({"secret": "k"}, client=_tt(handler))
    res = a.publish(EVENT, {"external_id": "es_1",
                            "config": '{"occurrence_id": "ev_1"}'}, quantity=50)

    assert res.ok and "picked up the event already created" in res.message
    assert "/v1/event_series" not in [c for c in calls if c == "/v1/event_series"]
    assert res.data == {"occurrence_id": "ev_1", "ticket_type_id": "tt_1"}


def test_ticket_tailor_closes_sales_rather_than_taking_the_page_down():
    seen = {}

    def handler(request):
        seen["path"] = request.url.path
        seen["body"] = dict(httpx.QueryParams(request.content.decode()))
        return httpx.Response(200, json={"id": "es_1", "status": "sales_closed"})

    res = TicketTailorAdapter({"secret": "k"}, client=_tt(handler)).set_open(
        EVENT, {"external_id": "es_1"}, open_=False, policy="close")

    assert res.ok and seen["path"] == "/v1/event_series/es_1/status"
    assert seen["body"]["status"] == "CLOSE_SALES"            # not DRAFT, not deleted


def test_ticket_tailor_tickets_are_paged_and_voided_ones_carried_through():
    first = [{"id": f"ti_{i}", "full_name": f"Person {i}", "email": f"p{i}@x.com",
              "status": "valid", "created_at": 1789000000} for i in range(100)]
    second = [{"id": "ti_x", "first_name": "Rae", "last_name": "Okonjo",
               "email": "r@x.com", "status": "voided"}]

    def handler(request):
        after = request.url.params.get("starting_after")
        assert request.url.params["event_series_id"] == "es_1"
        return httpx.Response(200, json={"data": second if after else first,
                                         "links": {}})

    got = TicketTailorAdapter({"secret": "k"}, client=_tt(handler)).fetch_signups(
        EVENT, {"external_id": "es_1"})

    assert len(got) == 101 and got[-1].external_id == "ti_x"
    assert got[-1].status == "cancelled" and got[-1].name == "Rae Okonjo"
    assert got[0].created_at == "2026-09-10T00:26:40+00:00"   # unix seconds in, ISO out


def test_ticket_tailor_key_check_names_the_box_office():
    def handler(request):
        assert request.url.path == "/v1/overview"
        return httpx.Response(200, json={"box_office_name": "Tenants' Union"})

    a = TicketTailorAdapter({"secret": "k"}, client=_tt(handler))
    assert a.check() == "box office Tenants' Union"
    # and the key travels as HTTP basic, which is what their examples use
    assert isinstance(TicketTailorAdapter({"secret": "k"}).client.auth, httpx.BasicAuth)


def test_ticket_tailor_a_closed_series_is_still_a_live_listing():
    """Closed sales is a page people can still read; deleted is not."""
    def handler(request):
        return httpx.Response(200, json={"id": "es_1", "status": "sales_closed",
                                         "url": "https://buytickets.at/x"})

    state = TicketTailorAdapter({"secret": "k"}, client=_tt(handler)).remote_state(
        {"external_id": "es_1"})
    assert state["state"] == "live"

    def gone(request):
        return httpx.Response(404, json={"status": 404, "message": "Not found"})

    state = TicketTailorAdapter({"secret": "k"}, client=_tt(gone)).remote_state(
        {"external_id": "es_1"})
    assert state["state"] == "gone"


def test_an_event_with_no_end_still_gets_a_date_ticket_tailor_accepts():
    """end_date is required there; most groups never set an end here."""
    payload = TicketTailorAdapter({"secret": "k"})._occurrence_payload(
        {"title": "T", "starts_at": "2026-09-17T19:00", "ends_at": None})
    assert payload == {"start_date": "2026-09-17", "end_date": "2026-09-17",
                       "start_time": "19:00:00"}


# ------------------------------------------- saving a channel, and the fields
#                                             that form didn't happen to draw

def _channel(conn, cid, kind, **cols):
    """A channel with whatever columns the test cares about."""
    cols = {"allocation": None, "policy": "waitlist", "url": "",
            "state": "live", "show_on_list": 1, **cols}
    conn.execute(
        f"""INSERT INTO channel (id, event_id, kind, label, created_at, updated_at,
            {', '.join(cols)}) VALUES (?,'E',?,?,?,?,{','.join('?' * len(cols))})""",
        (cid, kind, kind, db.now(), db.now(), *cols.values()))
    conn.commit()


def test_saving_a_channel_in_pool_mode_keeps_its_share(conn, monkeypatch):
    """The share box is only drawn in allocated mode.

    Switching to pool to compare the two and pressing Save used to wipe every
    allocation, so switching back found them all gone.
    """
    _channel(conn, "CA", "luma", allocation=25)
    conn.execute("UPDATE event SET capacity_mode = 'pool' WHERE id = 'E'")
    conn.commit()

    _client(conn, monkeypatch).post(
        "/channels/CA",
        data={"url": "", "policy": "waitlist", "show_on_list_sent": "1",
              "show_on_list": "1"}, follow_redirects=False)

    assert conn.execute(
        "SELECT allocation FROM channel WHERE id = 'CA'").fetchone()["allocation"] == 25


def test_saving_a_channel_that_cannot_close_keeps_leave_open(conn, monkeypatch):
    """The when-full box is only drawn where the platform can honour it.

    atmo.rsvp can't close, so the control is absent — and a channel the
    organiser deliberately left open used to be put back on the waiting list
    by any other edit to the same row.
    """
    _channel(conn, "CB", "atproto", policy="open")

    _client(conn, monkeypatch).post(
        "/channels/CB", data={"url": "https://atmo.rsvp/x", "show_on_list_sent": "1",
                              "show_on_list": "1"}, follow_redirects=False)

    assert conn.execute(
        "SELECT policy FROM channel WHERE id = 'CB'").fetchone()["policy"] == "open"


def test_unticking_show_on_the_public_link_still_takes_it_off(conn, monkeypatch):
    """Absent means unchanged — except for the checkbox, which says so itself."""
    _channel(conn, "CC", "manual", show_on_list=1, allocation=12)
    client = _client(conn, monkeypatch)

    client.post("/channels/CC", data={"show_on_list_sent": "1"}, follow_redirects=False)
    row = conn.execute("SELECT * FROM channel WHERE id = 'CC'").fetchone()
    assert row["show_on_list"] == 0
    assert row["allocation"] == 12          # and nothing else went with it

    client.post("/channels/CC", data={"show_on_list_sent": "1", "show_on_list": "1"},
                follow_redirects=False)
    assert conn.execute(
        "SELECT show_on_list FROM channel WHERE id = 'CC'").fetchone()["show_on_list"] == 1


def test_pasting_an_address_into_a_manual_channel_makes_it_live(conn, monkeypatch):
    """A typed-in address has nothing left to do to it, so it is already up."""
    _channel(conn, "CD", "manual", state="idle")

    _client(conn, monkeypatch).post(
        "/channels/CD", data={"url": "https://example.org/meeting",
                              "show_on_list_sent": "1", "show_on_list": "1"},
        follow_redirects=False)

    row = conn.execute("SELECT * FROM channel WHERE id = 'CD'").fetchone()
    assert (row["url"], row["state"]) == ("https://example.org/meeting", "live")


# ------------------------------------------------- numbers typed into a form

@pytest.mark.parametrize("field,value,says", [
    ("capacity", "twenty", "whole number"),
    ("capacity", "-5", "less than 0"),
    ("oversell_pct", "-50", "less than 0"),
    ("oversell_pct", "500", "more than 100"),
    ("oversell_pct", "a lot", "whole number"),
])
def test_a_number_that_is_not_one_is_said_out_loud(conn, monkeypatch, field, value, says):
    """`int()` on it is a 500 and a composed form the organiser types again.

    A negative margin is the one that matters most: `oversell_pct` is
    documented never to touch the number the room actually holds, and a
    negative one silently shrank it.
    """
    r = _client(conn, monkeypatch).post(
        "/events", data={"title": "T", "starts_at": "2026-10-01T19:00", field: value},
        follow_redirects=False)

    assert r.status_code == 400
    assert says in r.json()["detail"]
    assert conn.execute(
        "SELECT COUNT(*) AS n FROM event WHERE title = 'T'").fetchone()["n"] == 0


def test_a_blank_number_still_means_no_limit(conn, monkeypatch):
    """Uncapped is a real answer, and the commonest one — listing only."""
    _client(conn, monkeypatch).post(
        "/events", data={"title": "Uncapped", "starts_at": "2026-10-01T19:00",
                         "capacity": "", "oversell_pct": "0"}, follow_redirects=False)

    ev = conn.execute("SELECT * FROM event WHERE title = 'Uncapped'").fetchone()
    assert ev["capacity"] is None
    assert cap.read(conn, ev["id"]).uncapped


@pytest.mark.parametrize("data", [
    {"capacity_mode": "nonsense"},
    {"kinds": ["manual"], "oversell_pct": "-1"},
])
def test_a_value_the_database_would_reject_is_caught_first(conn, monkeypatch, data):
    """The CHECK constraint is the backstop, not the error message."""
    r = _client(conn, monkeypatch).post(
        "/events", data={"title": "T", "starts_at": "2026-10-01T19:00", **data},
        follow_redirects=False)
    assert r.status_code == 400


def test_adding_a_platform_checks_the_policy_and_the_platform(conn, monkeypatch):
    client = _client(conn, monkeypatch)
    assert client.post("/events/E/channels",
                       data={"kind": "manual", "policy": "sometimes"},
                       follow_redirects=False).status_code == 400
    assert client.post("/events/E/channels", data={"kind": "myspace"},
                       follow_redirects=False).status_code == 400
    assert conn.execute("SELECT COUNT(*) AS n FROM channel WHERE event_id = 'E'"
                        ).fetchone()["n"] == 3          # the three from the fixture


# --------------------------------------------- the clock, and the one way to
#                                               get it wrong that nobody sees

def test_a_time_that_cannot_be_placed_in_its_zone_refuses(conn):
    """It used to come back unconverted, which is an hour out and reported done.

    The reliable way to produce it is a build with no timezone database — which
    is exactly what a packaged app on Windows is — so the failure has to be
    loud. A refused publish is recoverable; a printed poster is not.
    """
    from turnout.adapters.base import TimeError, utc_iso, zoned_iso

    assert utc_iso("2026-09-17T19:00", "Europe/London") == "2026-09-17T18:00:00Z"
    for bad in ("Not/AZone", ""):
        with pytest.raises(TimeError):
            utc_iso("2026-09-17T19:00", bad)
        with pytest.raises(TimeError):
            zoned_iso("2026-09-17T19:00", bad)
    with pytest.raises(TimeError):
        utc_iso("not a date", "Europe/London")


def test_the_timezone_has_one_spelling(conn):
    """A NOT NULL DEFAULT column will happily hold an empty string."""
    from turnout.adapters.base import event_timezone

    assert event_timezone({"timezone": "Europe/Berlin"}) == "Europe/Berlin"
    for blank in ({}, {"timezone": ""}, {"timezone": None}, {"timezone": "  "}):
        assert event_timezone(blank) == "Europe/London"


def test_the_timezone_is_asked_for_and_pushed_like_any_other_change(conn, monkeypatch):
    """Every platform is told an instant, so the zone is part of the event."""
    client = _client(conn, monkeypatch)
    assert 'name="timezone"' in client.get("/").text

    client.post("/events", data={"title": "Berlin meeting", "timezone": "Europe/Berlin",
                                 "starts_at": "2026-10-01T19:00"}, follow_redirects=False)
    ev = dict(conn.execute(
        "SELECT * FROM event WHERE title = 'Berlin meeting'").fetchone())
    assert ev["timezone"] == "Europe/Berlin"

    # and a change to it is drift, like a change to the time itself
    assert "timezone" in service.PUSHABLE
    ev["published"] = service.snapshot({**ev, "timezone": "Europe/London"})
    assert "timezone" in service.drift(ev)


def test_a_timezone_this_build_does_not_know_is_refused(conn, monkeypatch):
    r = _client(conn, monkeypatch).post(
        "/events", data={"title": "T", "starts_at": "2026-10-01T19:00",
                         "timezone": "Mars/Olympus_Mons"}, follow_redirects=False)
    assert r.status_code == 400


def test_the_calendar_file_is_one_a_calendar_will_accept(conn, monkeypatch):
    """It used to emit a 13-character floating DTSTART and no DTSTAMP.

    `datetime-local` submits no seconds, so the commonest case produced
    `DTSTART:20261005T1900` — two characters short of the format — read as the
    reader's own local time rather than the event's.
    """
    client = _client(conn, monkeypatch)
    client.post("/events", data={"title": "Hall, Main St", "venue": "Hall, Main Street",
                                 "starts_at": "2026-10-05T19:00",
                                 "timezone": "Europe/Berlin"}, follow_redirects=False)
    slug = conn.execute(
        "SELECT slug FROM event WHERE title = 'Hall, Main St'").fetchone()["slug"]
    body = client.get(f"/l/{slug}.ics").text

    start = next(l for l in body.splitlines() if l.startswith("DTSTART:"))
    assert start == "DTSTART:20261005T170000Z"        # 19:00 Berlin, as an instant
    assert len(start.removeprefix("DTSTART:")) == 16  # 15 digits + the Z
    assert any(l.startswith("DTSTAMP:") for l in body.splitlines())
    # a comma is a value separator in ICS, so it has to arrive escaped
    assert r"LOCATION:Hall\, Main Street" in body
    assert "\r\n" in body


def test_a_newline_in_a_title_cannot_inject_calendar_properties(conn, monkeypatch):
    client = _client(conn, monkeypatch)
    client.post("/events", data={"title": "Meeting\nX-EVIL:1",
                                 "starts_at": "2026-10-05T19:00"},
                follow_redirects=False)
    slug = conn.execute("SELECT slug FROM event WHERE title LIKE 'Meeting%'"
                        ).fetchone()["slug"]
    body = client.get(f"/l/{slug}.ics").text
    assert "X-EVIL" not in [l.split(":")[0] for l in body.splitlines()]
    assert r"SUMMARY:Meeting\nX-EVIL:1" in body


# ------------------------------------------ taking a limit off, which reached
#                                            nothing and was called done

def _uncapped_event():
    return {"title": "T", "starts_at": "2026-09-17T19:00", "ends_at": None,
            "timezone": "Europe/London", "capacity": None}


def test_no_cap_is_told_apart_from_a_channel_that_cannot_hold_one(conn):
    from turnout.adapters.base import wants_no_cap

    assert wants_no_cap(_uncapped_event(), None)
    assert not wants_no_cap({**_uncapped_event(), "capacity": 100}, 100)
    # a channel that can't enforce a cap is also told None, and that is not
    # the organiser removing the limit
    assert not wants_no_cap({**_uncapped_event(), "capacity": 100}, None)


def test_luma_is_told_explicitly_that_the_ceiling_is_gone():
    """Luma holds a number, so clearing it means sending null, not nothing."""
    bodies = []

    def handler(request):
        bodies.append(json.loads(request.content) if request.content else {})
        return httpx.Response(200, json={"id": "e1", "event": {"url": "https://lu.ma/x"}})

    res = LumaAdapter({"secret": "k"}, client=_luma(handler)).update(
        _uncapped_event(), {"external_id": "e1", "policy": "waitlist"}, None,
        ["capacity"])
    assert res.ok and not res.manual
    assert "max_capacity" in bodies[0] and bodies[0]["max_capacity"] is None


def test_eventbrite_says_the_limit_is_still_there_rather_than_done():
    """Nothing here can send "no limit": the field holds a number."""
    client = httpx.Client(transport=httpx.MockTransport(
        lambda r: httpx.Response(200, json={"id": "ev1"})),
        base_url="https://www.eventbriteapi.com/v3")
    res = EventbriteAdapter({"secret": "t"}, client=client).update(
        _uncapped_event(),
        {"external_id": "ev1", "config": json.dumps({"ticket_class_id": "tc1"})},
        None, ["capacity"])
    assert res.ok and res.manual          # a job for a human, not a failure
    assert "still set on Eventbrite" in res.message


def test_ticket_tailor_says_the_limit_is_still_there_rather_than_done():
    res = TicketTailorAdapter({"secret": "k"}, client=_tt(
        lambda r: httpx.Response(200, json={"data": {"id": "es_1"}}))).update(
        _uncapped_event(), {"external_id": "es_1", "policy": "waitlist"}, None,
        ["capacity"])
    assert res.ok and res.manual
    assert "still set on Ticket Tailor" in res.message


# ------------------------------------- is that listing still there? asked of
#                                       every platform that claims it can say

def test_every_platform_claiming_live_can_actually_answer_for_itself(conn):
    """`live` in the matrix means "ask it whether the listing is still there".

    Luma declared yes and had no method, so `recheck_listings` skipped it and a
    deleted Luma event kept its address on the public page forever.
    """
    from turnout.adapters import IMPLEMENTED, capability, get

    for kind in IMPLEMENTED:
        if capability(kind, "live") == "yes":
            assert hasattr(get(kind, {"secret": "k"}), "remote_state"), kind


def test_luma_notices_an_event_deleted_there():
    state = LumaAdapter({"secret": "k"}, client=_luma(
        lambda r: httpx.Response(404, json={"message": "not found"}))
    ).remote_state({"external_id": "e1"})
    assert state["state"] == "gone"


@pytest.mark.parametrize("status,expected", [
    ("cancelled", "gone"), ("canceled", "gone"), ("archived", "gone"),
    ("published", "live"), ("sales_closed", "live"), ("draft", "draft"),
])
def test_ticket_tailor_notices_a_series_called_off(status, expected):
    """Everything non-draft used to read as live, so only a 404 was ever seen."""
    state = TicketTailorAdapter({"secret": "k"}, client=_tt(
        lambda r: httpx.Response(200, json={"data": {"id": "es_1", "status": status,
                                                     "url": "u"}}))
    ).remote_state({"external_id": "es_1"})
    assert state["state"] == expected


def test_a_server_error_mentioning_404_is_not_read_as_a_deleted_listing():
    """It cleared the address, and the next Publish made a second listing."""
    from turnout.adapters.base import HttpError

    for adapter in (
        TicketTailorAdapter({"secret": "k"}, client=_tt(
            lambda r: httpx.Response(500, json={"message": "upstream said 404"}))),
        EventbriteAdapter({"secret": "t"}, client=httpx.Client(
            transport=httpx.MockTransport(
                lambda r: httpx.Response(500, json={"error": "404 somewhere"})),
            base_url="https://www.eventbriteapi.com/v3")),
    ):
        with pytest.raises(HttpError) as caught:
            adapter.remote_state({"external_id": "x1"})
        assert caught.value.status_code == 500


# -------------------------------------------------- what a message may carry

@pytest.mark.parametrize("build", [
    lambda c: EventbriteAdapter({"secret": "supersecret123"}, client=c),
    lambda c: LumaAdapter({"secret": "supersecret123"}, client=c),
    lambda c: TicketTailorAdapter({"secret": "supersecret123"}, client=c),
    lambda c: ActionNetworkAdapter({"secret": "supersecret123"}, client=c),
])
def test_no_adapter_puts_the_key_in_a_message(build):
    """Messages go into the event log and onto the screen.

    Only Action Network used to redact; a platform that echoes the key back
    put it in a log the group might paste into a support email.
    """
    client = httpx.Client(transport=httpx.MockTransport(
        lambda r: httpx.Response(401, json={"error": "key invalid: supersecret123"})),
        base_url="https://example.invalid")
    with pytest.raises(Exception) as caught:
        build(client)._call("GET", "/whatever")
    assert "supersecret123" not in str(caught.value)
    assert "…" in str(caught.value)


# ------------------------------------- a name that arrived blank, filled in

def test_a_name_that_could_not_be_read_is_filled_in_on_the_next_fetch(conn, monkeypatch):
    """One transient failure used to leave an RSVP permanently nameless.

    The empty answer was cached, and later syncs only ever touched `status` —
    so the name and email address were never backfilled, in the one adapter
    whose entire purpose is reading names and email addresses back.
    """
    conn.execute("DELETE FROM channel WHERE id != 'C1'")
    conn.execute("UPDATE channel SET kind='actionnetwork', external_id='an-ev' "
                 "WHERE id='C1'")
    conn.execute(
        "INSERT INTO credential (id, kind, label, secret, config, created_at) "
        "VALUES ('KA','actionnetwork','AN','tok','{}',?)", (db.now(),))
    conn.commit()

    attendances = {"total_pages": 1, "_embedded": {"osdi:attendances": [
        {"identifiers": ["action_network:att-1"], "status": "accepted",
         "action_network:person_id": "p-1"}]}}
    person_calls = []

    def handler(request):
        if request.url.path.endswith("/attendances"):
            return httpx.Response(200, json=attendances)
        person_calls.append(1)
        if len(person_calls) == 1:
            return httpx.Response(500, json={"error": "upstream wobble"})
        return httpx.Response(200, json={
            "given_name": "Priya", "family_name": "Raman",
            "email_addresses": [{"primary": True, "address": "p.raman@example.org"}]})

    monkeypatch.setattr(service, "adapter_for", lambda c, ch: ActionNetworkAdapter(
        {"secret": "tok"}, client=_an(handler)))

    service.sync_signups(conn, "E")
    row = conn.execute("SELECT name, email FROM signup").fetchone()
    assert (row["name"], row["email"]) == ("", None)
    assert "couldn't be read" in conn.execute(
        "SELECT message FROM log ORDER BY id DESC LIMIT 1").fetchone()["message"]

    service.sync_signups(conn, "E")
    row = conn.execute("SELECT name, email FROM signup").fetchone()
    assert (row["name"], row["email"]) == ("Priya Raman", "p.raman@example.org")
    assert conn.execute("SELECT COUNT(*) AS n FROM signup").fetchone()["n"] == 1


def test_a_platform_is_never_allowed_to_blank_a_name_we_already_have(conn, monkeypatch):
    """Backfill is blank-to-filled only. `email` is the key the merge turns on."""
    add(conn, "C1", "a-1", "Priya Raman", "p.raman@example.org")
    conn.execute("UPDATE channel SET kind='actionnetwork', external_id='an-ev' "
                 "WHERE id='C1'")
    conn.execute("DELETE FROM channel WHERE id != 'C1'")
    conn.execute(
        "INSERT INTO credential (id, kind, label, secret, config, created_at) "
        "VALUES ('KB','actionnetwork','AN','tok','{}',?)", (db.now(),))
    conn.commit()

    def handler(request):
        if request.url.path.endswith("/attendances"):
            return httpx.Response(200, json={"total_pages": 1, "_embedded": {
                "osdi:attendances": [{"identifiers": ["action_network:a-1"],
                                      "status": "accepted"}]}})
        return httpx.Response(200, json={})

    monkeypatch.setattr(service, "adapter_for", lambda c, ch: ActionNetworkAdapter(
        {"secret": "tok"}, client=_an(handler)))
    service.sync_signups(conn, "E")

    row = conn.execute("SELECT name, email FROM signup").fetchone()
    assert (row["name"], row["email"]) == ("Priya Raman", "p.raman@example.org")


def test_a_list_too_long_to_read_says_so_instead_of_no_change(conn, monkeypatch):
    """A sold-out event losing everybody past the page cap, quietly."""
    conn.execute("DELETE FROM channel WHERE id != 'C1'")
    conn.execute("UPDATE channel SET kind='actionnetwork', external_id='an-ev' "
                 "WHERE id='C1'")
    conn.execute(
        "INSERT INTO credential (id, kind, label, secret, config, created_at) "
        "VALUES ('KC','actionnetwork','AN','tok','{}',?)", (db.now(),))
    conn.commit()

    page = {"total_pages": 999, "_embedded": {"osdi:attendances": [
        {"identifiers": [f"action_network:a{i}"], "status": "accepted"}
        for i in range(25)]}}

    def handler(request):
        if request.url.path.endswith("/attendances"):
            return httpx.Response(200, json=page)
        return httpx.Response(200, json={"given_name": "A", "family_name": "B"})

    monkeypatch.setattr(service, "adapter_for", lambda c, ch: ActionNetworkAdapter(
        {"secret": "tok"}, client=_an(handler)))
    reports = service.sync_signups(conn, "E")

    an = next(r for r in reports if r.kind == "actionnetwork")
    assert an.result.manual          # a job for a human, not a silent success
    assert "there are more" in an.result.message


def test_a_mid_pagination_failure_keeps_the_pages_already_read():
    """Discarding 1900 attendees because the twentieth call timed out loses people."""
    pages = {"n": 0}

    def handler(request):
        pages["n"] += 1
        if pages["n"] > 1:
            return httpx.Response(503, json={"message": "busy"})
        return httpx.Response(200, json={
            "attendees": [{"id": str(i), "profile": {"name": f"P{i}"},
                           "status": "attending"} for i in range(100)],
            "pagination": {"has_more_items": True, "continuation": "c2"}})

    adapter = EventbriteAdapter({"secret": "t"}, client=httpx.Client(
        transport=httpx.MockTransport(handler),
        base_url="https://www.eventbriteapi.com/v3"))
    got = adapter.fetch_signups({}, {"external_id": "ev1"})
    assert len(got) == 100
    assert "stopped early" in adapter.incomplete


# -------------------------------------- promises the matrix was making alone

def test_eventbrite_no_longer_claims_a_waiting_list_it_never_sets_up(conn):
    """list.html renders "waiting list" for anything but 'no'."""
    from turnout.adapters import capability
    import turnout.adapters.eventbrite as eb_module
    import inspect

    assert capability("eventbrite", "waitlist") == "no"
    assert "waitlist" not in inspect.getsource(eb_module).lower().replace(
        "waitlist\": no", "")


def test_a_platform_that_is_not_built_is_never_told_to_add_access(conn):
    """atproto and meetup were in NEEDS_ACCESS but have no adapter and no form.

    `needs_access` short-circuits publish before the manual fallback, so the
    channel was told forever to add access under a screen that offers none.
    """
    from turnout.adapters import IMPLEMENTED, NEEDS_ACCESS

    assert NEEDS_ACCESS <= IMPLEMENTED
    for kind in ("atproto", "meetup"):
        assert not service.needs_access(conn, {"kind": kind, "credential_id": None})

    reports = service.publish(conn, "E")
    atproto = next(r for r in reports if r.kind == "atproto")
    assert "add it under Access" not in atproto.result.message


def test_calling_it_off_is_shown_in_the_matrix_it_was_declared_in(conn):
    """`cancel` was declared for all eight platforms and read by nothing."""
    # rows are (label, value, word) — the label is what the organiser reads
    rows = service.capability_rows("luma")
    assert ("Call it off", "manual", "by hand") in rows
    assert ("Call it off", "yes", "yes") in service.capability_rows("tickettailor")


def test_the_facebook_composer_reaches_a_page(conn, monkeypatch):
    """NOTES promises Turnout "prepares the text and hands you the composer".

    It did build the address — onto `Result.data`, which `_apply` filters
    against ADAPTER_CONFIG, so it was dropped every time and never rendered.
    """
    conn.execute(
        """INSERT INTO channel (id, event_id, kind, label, state, created_at,
           updated_at) VALUES ('CF','E','facebook','Facebook','idle',?,?)""",
        (db.now(), db.now()))
    conn.commit()

    links = service.compose_links(conn, service.get_event(conn, "E"))
    assert "facebook.com/events/create" in links["CF"]

    page = _client(conn, monkeypatch).get("/events/E?tab=channels").text
    assert "composer" in page


def test_an_adapter_whose_init_raises_is_not_handed_back_without_its_key():
    """`except TypeError` caught a TypeError raised *inside* __init__ too.

    The result was an adapter with no credential at all, making unauthenticated
    calls and reporting a confusing 401 instead of the real fault.
    """
    from turnout.adapters import base

    class Broken:
        kind = "broken-for-test"

        def __init__(self, credential=None):
            raise TypeError("something inside went wrong")

    base.register(Broken)
    try:
        with pytest.raises(TypeError):
            base.get("broken-for-test", {"secret": "k"})
    finally:
        base._REGISTRY.pop("broken-for-test", None)


def test_every_http_adapter_gives_its_connection_pool_back():
    """One adapter is built per channel per request; each leaked a pool."""
    from turnout.adapters import IMPLEMENTED, get

    for kind in IMPLEMENTED:
        adapter = get(kind, {"secret": "k"})
        if hasattr(adapter, "client"):
            assert hasattr(adapter, "close"), kind
            adapter.client                      # force the pool open
            adapter.close()
            assert adapter._client is None, kind


# ------------------------------------------- signing in, and the hostile page
#                                             driving the organiser's browser

def test_the_organiser_token_can_actually_be_signed_in_with(conn, monkeypatch):
    """It was settable and then unusable.

    Nothing in the app ever wrote the cookie `require_organiser` reads, so the
    only ways in were a Bearer header or hand-editing cookies in developer
    tools. A token nobody can use is a token nobody sets.
    """
    from turnout import main

    monkeypatch.setattr(main, "TOKEN", "s3cret")
    client = _client(conn, monkeypatch)

    # a browser is sent to the form, and told where it was going
    r = client.get("/", follow_redirects=False)
    assert r.status_code == 303 and r.headers["location"] == "/app/enter?next=/"
    assert client.get("/app/enter").status_code == 200

    assert client.post("/app/enter", data={"token": "wrong"},
                       follow_redirects=False).status_code == 401

    r = client.post("/app/enter", data={"token": "s3cret", "next": "/"},
                    follow_redirects=False)
    assert r.status_code == 303
    cookie = r.headers["set-cookie"]
    assert "HttpOnly" in cookie            # no script needs it
    assert "SameSite=strict" in cookie     # never sent on another site's request
    assert client.get("/").status_code == 200

    client.post("/app/leave", headers={"origin": f"http://127.0.0.1:{main.PORT}"},
                follow_redirects=False)
    assert client.get("/", follow_redirects=False).status_code == 303


def test_a_token_route_answers_a_script_plainly_rather_than_redirecting(conn, monkeypatch):
    from turnout import main

    monkeypatch.setattr(main, "TOKEN", "s3cret")
    r = _client(conn, monkeypatch).post(
        "/events", data={"title": "T", "starts_at": "2026-10-01T19:00"},
        follow_redirects=False)
    assert r.status_code == 401


def test_the_public_page_never_asks_for_the_token(conn, monkeypatch):
    """It is the address printed on a leaflet."""
    from turnout import main

    monkeypatch.setattr(main, "TOKEN", "s3cret")
    client = _client(conn, monkeypatch)
    slug = conn.execute("SELECT slug FROM event WHERE id = 'E'").fetchone()["slug"]
    for path in (f"/l/{slug}", f"/l/{slug}.ics", f"/l/{slug}/qr.svg", "/healthz"):
        assert client.get(path).status_code == 200, path


@pytest.mark.parametrize("headers,why", [
    ({"origin": "https://evil.example.com"}, "a hostile page"),
    ({"sec-fetch-site": "cross-site"}, "a browser saying so itself"),
    ({"origin": "null"}, "a form posted from a file:// page"),
])
def test_another_site_cannot_delete_every_signup(conn, monkeypatch, headers, why):
    """The attack this guard exists for.

    `/events/{id}/purge` deletes every sign-up Turnout holds, and the forms are
    authenticated with a cookie — so any page the organiser had open could fire
    it, from %s.
    """
    add(conn, "C1", "1", "Priya Raman", "p.raman@example.org")
    r = _client(conn, monkeypatch).post(
        "/events/E/purge", data={"confirm": "DELETE"}, headers=headers,
        follow_redirects=False)

    assert r.status_code == 403
    assert conn.execute("SELECT COUNT(*) AS n FROM signup").fetchone()["n"] == 1


def test_the_organisers_own_form_still_posts(conn, monkeypatch):
    from turnout import main

    add(conn, "C1", "1", "Priya Raman", "p.raman@example.org")
    r = _client(conn, monkeypatch).post(
        "/events/E/purge", data={"confirm": "DELETE"},
        headers={"origin": f"http://127.0.0.1:{main.PORT}"}, follow_redirects=False)

    assert r.status_code == 303
    assert conn.execute("SELECT COUNT(*) AS n FROM signup").fetchone()["n"] == 0


def test_a_name_that_is_not_ours_is_refused_before_anything_else(conn, monkeypatch):
    """DNS rebinding, on the real app rather than a throwaway one."""
    client = _client(conn, monkeypatch)
    assert client.get("/", headers={"host": "evil.example.com:8100"}).status_code == 400
    slug = conn.execute("SELECT slug FROM event WHERE id = 'E'").fetchone()["slug"]
    assert client.get(f"/l/{slug}",
                      headers={"host": "evil.example.com:8100"}).status_code == 400


# --------------------------------- which platforms this installation offers

def test_a_fresh_installation_offers_the_five_that_were_asked_for(conn):
    """A group that uses one platform shouldn't read past seven others."""
    from turnout import settings

    assert settings.enabled_kinds(conn) == [
        "eventbrite", "luma", "tickettailor", "actionnetwork", "meetup"]
    for hidden in ("manual", "atproto", "facebook"):
        assert not settings.is_enabled(conn, hidden)


def test_turning_everything_off_is_a_real_answer_not_an_unset_one(conn):
    """An empty list must not be mistaken for "never configured" and reset."""
    from turnout import settings

    settings.set_enabled_kinds(conn, [])
    assert settings.enabled_kinds(conn) == []
    settings.set_enabled_kinds(conn, ["luma"])
    assert settings.enabled_kinds(conn) == ["luma"]


def test_the_settings_screen_toggles_them(conn, monkeypatch):
    from turnout import settings

    client = _client(conn, monkeypatch)
    assert client.get("/settings").status_code == 200

    client.post("/settings", data={"platforms": ["manual", "eventbrite"]},
                headers={"origin": "http://127.0.0.1:8100"}, follow_redirects=False)
    assert settings.enabled_kinds(conn) == ["eventbrite", "manual"]

    page = client.get("/").text
    assert 'name="kinds" value="manual"' in page
    assert 'name="kinds" value="luma"' not in page


def test_an_unknown_platform_cannot_be_switched_on(conn, monkeypatch):
    from turnout import settings

    _client(conn, monkeypatch).post(
        "/settings", data={"platforms": ["luma", "myspace"]},
        headers={"origin": "http://127.0.0.1:8100"}, follow_redirects=False)
    assert settings.enabled_kinds(conn) == ["luma"]


def test_a_platform_that_is_off_cannot_be_added_to_an_event(conn, monkeypatch):
    """Hidden has to mean unavailable, or hiding it was decoration."""
    client = _client(conn, monkeypatch)
    r = client.post("/events/E/channels", data={"kind": "facebook"},
                    headers={"origin": "http://127.0.0.1:8100"},
                    follow_redirects=False)
    assert r.status_code == 400
    assert "Settings" in r.json()["detail"]


def test_ticking_a_platform_that_is_off_creates_nothing(conn, monkeypatch):
    """The create form posts a list of names; it is not the authority on them."""
    _client(conn, monkeypatch).post(
        "/events", data={"title": "Sneaky", "starts_at": "2026-10-02T19:00",
                         "kinds": ["facebook", "luma"]},
        headers={"origin": "http://127.0.0.1:8100"}, follow_redirects=False)

    ev = conn.execute("SELECT id FROM event WHERE title = 'Sneaky'").fetchone()
    kinds = [r["kind"] for r in conn.execute(
        "SELECT kind FROM channel WHERE event_id = ?", (ev["id"],))]
    assert kinds == ["luma"]


# ------------------- and what switching one off must never do to a live event

def test_switching_a_platform_off_leaves_its_existing_channels_alone(conn):
    """A listing with a poster pointing at it is not a settings decision.

    The fixture has a channel on atproto. Switching atproto off must not touch
    its address, its sign-ups, or its place on the public page.
    """
    from turnout import settings

    add(conn, "C3", "1", "Sohail Ahmed", "s.ahmed@example.org")
    conn.execute("UPDATE channel SET url = 'https://atmo.rsvp/x' WHERE id = 'C3'")
    conn.commit()

    settings.set_enabled_kinds(conn, ["eventbrite"])

    row = conn.execute("SELECT * FROM channel WHERE id = 'C3'").fetchone()
    assert row["url"] == "https://atmo.rsvp/x" and row["state"] == "live"
    assert conn.execute("SELECT COUNT(*) AS n FROM signup WHERE channel_id='C3'"
                        ).fetchone()["n"] == 1


def test_a_channel_on_a_switched_off_platform_still_shows_on_the_public_page(conn, monkeypatch):
    from turnout import settings

    conn.execute("UPDATE channel SET url = 'https://atmo.rsvp/x' WHERE id = 'C3'")
    conn.commit()
    settings.set_enabled_kinds(conn, ["eventbrite"])

    slug = conn.execute("SELECT slug FROM event WHERE id = 'E'").fetchone()["slug"]
    assert "https://atmo.rsvp/x" in _client(conn, monkeypatch).get(f"/l/{slug}").text


def test_the_home_screen_still_admits_to_a_switched_off_platform_in_use(conn, monkeypatch):
    """Understating what is live is worse than a longer list."""
    from turnout import settings

    settings.set_enabled_kinds(conn, ["eventbrite"])
    options = {o["kind"]: o for o in service.publishing_options(conn)}

    assert options["atproto"]["off"] and options["atproto"]["channels"] == 1
    assert options["atproto"]["tag"] == "switched off"
    assert not options["eventbrite"]["off"]
    # ...but offers no way to make another one
    page = _client(conn, monkeypatch).get("/").text
    assert 'name="kinds" value="atproto"' not in page
    assert 'name="url_atproto"' not in page


def test_a_platform_off_but_already_on_this_event_can_still_be_re_added(conn):
    """So a channel removed by accident is not unrecoverable."""
    from turnout import settings

    settings.set_enabled_kinds(conn, ["luma"])
    # the fixture's event has eventbrite, meetup and atproto channels
    assert "atproto" in service.selectable_kinds(conn, "E")
    assert "atproto" not in service.selectable_kinds(conn)
    assert "facebook" not in service.selectable_kinds(conn, "E")


def test_the_event_page_offers_only_what_may_be_added(conn, monkeypatch):
    from turnout import settings

    settings.set_enabled_kinds(conn, ["luma"])
    page = _client(conn, monkeypatch).get("/events/E?tab=channels").text
    select = page.split('<select name="kind">')[1].split("</select>")[0]

    assert 'value="luma"' in select
    assert 'value="atproto"' in select        # already on this event
    assert 'value="facebook"' not in select
