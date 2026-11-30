"""The guard, tested on its own behaviour against a throwaway app.

Localhost is not a security boundary: the organiser's own browser will send
requests to 127.0.0.1 on behalf of any page they happen to be reading, and
Turnout authenticates HTML forms with cookies.
"""

import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from fastapi import FastAPI  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402

from turnout.localguard import (LocalGuard, SAME_SITE, SAFE_METHODS,  # noqa: E402
                                allowed_hosts, configured_hosts)

PORT = 8100
ORIGIN = f"http://127.0.0.1:{PORT}"


def client(token=None, port=PORT, hosts=None):
    app = FastAPI()

    @app.get("/ping")
    def ping():
        return {"ok": True}

    @app.post("/ping")
    def ping_post():
        return {"ok": True}

    @app.get("/l/some-event")
    def public():
        return {"public": True}

    @app.get("/app/enter")
    def enter():
        return {"entered": True}

    @app.get("/app/enterprise")
    def enterprise():
        return {"enterprise": True}

    app.add_middleware(LocalGuard, port=port, token=token, hosts=hosts)
    return TestClient(app, base_url=f"http://127.0.0.1:{port}")


# ------------------------------------------------------------------ the host

def test_a_normal_local_request_goes_through():
    assert client().get("/ping").status_code == 200


def test_a_rebound_hostname_is_refused():
    """DNS rebinding: a name somebody else controls, resolving to 127.0.0.1.

    It is how a page reaches a local server that the browser's same-origin
    rules would otherwise keep it away from.
    """
    r = client().get("/ping", headers={"host": f"evil.example.com:{PORT}"})
    assert r.status_code == 400


@pytest.mark.parametrize("host", [
    "127.0.0.1:8100", "localhost:8100", "LOCALHOST:8100", "[::1]:8100",
])
def test_the_names_this_machine_calls_itself_are_all_accepted(host):
    assert client().get("/ping", headers={"host": host}).status_code == 200


def test_the_right_name_on_the_wrong_port_is_refused():
    """Another local server is not this one."""
    r = client().get("/ping", headers={"host": "127.0.0.1:9999"})
    assert r.status_code == 400


def test_a_bare_hostname_is_only_accepted_on_port_80():
    """Port 80 is the one case a browser omits the port from the header.

    Accepting it everywhere would hand back the rebinding protection.
    """
    assert "localhost" not in allowed_hosts(8100)
    assert "localhost" in allowed_hosts(80)


def test_a_deployment_can_say_what_name_it_answers_to(monkeypatch):
    """A reverse proxy passes its own name, and guessing it here never works."""
    monkeypatch.setenv("TURNOUT_HOSTS", "turnout.union.org, events.union.org")
    hosts = configured_hosts(8100)
    assert "turnout.union.org" in hosts and "events.union.org" in hosts
    assert "127.0.0.1:8100" in hosts            # and the local names still work

    c = client(hosts=hosts)
    assert c.get("/ping", headers={"host": "turnout.union.org"}).status_code == 200
    assert c.get("/ping", headers={"host": "evil.example.com"}).status_code == 400


# ------------------------------------------------------------ cross-site

def test_a_same_origin_post_goes_through():
    assert client().post("/ping", headers={"origin": ORIGIN}).status_code == 200


def test_a_cross_site_post_is_refused():
    """The CSRF case: a hostile page driving the organiser's own browser.

    Without this, any page the organiser had open could fire
    /events/{id}/purge and delete every sign-up Turnout holds.
    """
    r = client().post("/ping", headers={"origin": "https://evil.example.com"})
    assert r.status_code == 403


def test_an_opaque_origin_is_nobody_and_so_is_not_us():
    """A sandboxed iframe or a form posted from a file:// page sends `null`."""
    assert client().post("/ping", headers={"origin": "null"}).status_code == 403


def test_the_same_host_on_another_scheme_or_port_is_still_cross_site():
    for origin in (f"http://127.0.0.1:{PORT + 1}", "http://evil.example.com:8100"):
        assert client().post("/ping", headers={"origin": origin}).status_code == 403


def test_sec_fetch_site_is_believed_when_origin_is_absent():
    r = client().post("/ping", headers={"sec-fetch-site": "cross-site"})
    assert r.status_code == 403


@pytest.mark.parametrize("site", sorted(SAME_SITE))
def test_a_request_the_browser_calls_its_own_goes_through(site):
    r = client().post("/ping", headers={"sec-fetch-site": site})
    assert r.status_code == 200


def test_a_post_with_no_origin_headers_is_allowed():
    """A script or a command line, not a browser.

    Every browser in use sends Origin on a cross-origin form post, so what is
    left here was never kept out by this check, and the organiser token is the
    answer for it. Documented rather than implied.
    """
    assert client().post("/ping").status_code == 200


@pytest.mark.parametrize("method", sorted(SAFE_METHODS))
def test_reading_is_never_treated_as_cross_site(method):
    """A GET changes nothing, and the public page is linked to from anywhere.

    The throwaway app only answers GET and POST, so HEAD and OPTIONS reach the
    router and are refused there — which is the point: the guard passed them
    on rather than answering 403 itself.
    """
    r = client().request(method, "/ping",
                         headers={"origin": "https://evil.example.com"})
    assert r.status_code not in (400, 403)


# ---------------------------------------------------------------- the token

def test_the_token_is_required_when_one_is_set():
    assert client(token="s3cret").get("/ping").status_code == 403


def test_the_token_admits_you_by_cookie():
    c = client(token="s3cret")
    c.cookies.set("turnout_local", "s3cret")
    assert c.get("/ping").status_code == 200


def test_the_wrong_token_is_refused():
    c = client(token="s3cret")
    c.cookies.set("turnout_local", "not-it")
    assert c.get("/ping").status_code == 403


def test_no_token_configured_means_no_token_asked_for():
    assert client(token=None).get("/ping").status_code == 200


@pytest.mark.parametrize("path", ["/l/some-event", "/healthz", "/app/enter"])
def test_the_routes_that_must_never_need_the_token(path):
    """The public page is printed on a leaflet; /app/enter is how you get in.

    Requiring the token on the entry route locks everybody out of the thing
    that hands out the token.
    """
    app = FastAPI()

    @app.get("/healthz")
    def healthz():
        return {"ok": True}

    @app.get("/l/some-event")
    def public():
        return {"public": True}

    @app.get("/app/enter")
    def enter():
        return {"entered": True}

    app.add_middleware(LocalGuard, port=PORT, token="s3cret")
    c = TestClient(app, base_url=ORIGIN)
    assert c.get(path).status_code == 200


def test_app_enterprise_is_not_exempt_from_the_token():
    """Only /app/enter itself is the door; a longer path that starts the same is not."""
    assert client(token="s3cret").get("/app/enterprise").status_code == 403


def test_the_host_check_still_applies_to_the_public_page():
    """Being public is not being exempt from the question of who is asking."""
    r = client(token="s3cret").get("/l/some-event",
                                   headers={"host": "evil.example.com:8100"})
    assert r.status_code == 400


def test_the_operator_is_told_what_went_wrong_and_a_stranger_is_not():
    """Most people who ever see this have just used the wrong port.

    A terse "bad host" is right for a page that should not be asking, and no
    use at all to somebody who cannot tell a misconfiguration from a bug.
    """
    app = FastAPI()

    @app.get("/ping")
    def ping():
        return {"ok": True}

    app.add_middleware(LocalGuard, port=PORT)
    # TestClient calls itself "testclient" unless told otherwise, and the whole
    # point of this branch is who the request came from.
    mine = TestClient(app, base_url=ORIGIN,
                      client=("127.0.0.1", 50000)).get(
        "/ping", headers={"host": "127.0.0.1:9999"})
    assert mine.status_code == 400
    assert "TURNOUT_PORT" in mine.text and "127.0.0.1:8100" in mine.text

    # A request that did not come from this machine is told nothing.
    stranger = TestClient(app, base_url=ORIGIN,
                          client=("203.0.113.9", 50000)).get(
        "/ping", headers={"host": "evil.example.com:8100"})
    assert stranger.status_code == 400
    assert stranger.text == "bad host"


def test_a_name_from_turnout_hosts_is_never_echoed_back():
    """The only entry in that list that isn't guessable, so it stays out."""
    app = FastAPI()

    @app.get("/ping")
    def ping():
        return {"ok": True}

    app.add_middleware(LocalGuard, port=PORT,
                       hosts=allowed_hosts(PORT) | {"turnout.union.org"})
    body = TestClient(app, base_url=ORIGIN, client=("127.0.0.1", 50000)).get(
        "/ping", headers={"host": "127.0.0.1:9999"}).text

    assert "turnout.union.org" not in body
    assert "1 name(s) from TURNOUT_HOSTS" in body     # said to exist, not named
