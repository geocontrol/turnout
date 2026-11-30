"""Turnout — HTTP surface.

Two audiences on one server:

  /                 the organiser app (needs the token, if one is set)
  /l/{slug}         the public link list — no auth, no cookies, no scripts

The public page is deliberately the plainest thing here. It is what gets
printed on a leaflet and opened on a decade-old Android phone in a hall with
one bar of signal.
"""

from __future__ import annotations

import csv
import io
import json
import logging
import os
import secrets
import threading
from pathlib import Path
from urllib.parse import quote

from fastapi import Depends, FastAPI, File, Form, HTTPException, Request, UploadFile
from fastapi.responses import HTMLResponse, PlainTextResponse, RedirectResponse, Response
from fastapi.templating import Jinja2Templates

from . import __version__, backup, paths, update
from . import capacity as cap
from . import db, service, settings
from .adapters import (ACCESS_FIELDS, CODES, IMPLEMENTED, KINDS, NAMES,
                       NEEDS_ACCESS, NOTES, can, capability, get)
from .adapters.base import TimeError, event_timezone, utc_iso
from .localguard import LocalGuard, configured_hosts
from .merge import suggest_merges, to_csv_rows

#: Desktop mode: launched from an icon rather than a terminal or a container.
DESKTOP = os.environ.get("TURNOUT_DESKTOP") == "1"

log = logging.getLogger("turnout.main")

templates = Jinja2Templates(directory=str(paths.resource_dir() / "templates"))
templates.env.filters["from_json"] = lambda v: json.loads(v or "{}")
templates.env.globals.update(
    NAMES=NAMES, NOTES=NOTES, CODES=CODES, KINDS=KINDS,
    IMPLEMENTED=IMPLEMENTED, can=can, capability=capability,
    capability_rows=service.capability_rows,
    NEEDS_ACCESS=NEEDS_ACCESS, ACCESS_FIELDS=ACCESS_FIELDS,
    desktop=DESKTOP,
    version=__version__,
    # base.html's update banner. A global rather than per-route context
    # because it belongs on every organiser page; a cached read, because a
    # page render must never wait on the network. turnout/desktop.py does
    # the fetching, once per launch, on its own thread.
    update_available=update.cached,
)

app = FastAPI(title="Turnout", docs_url=None, redoc_url=None)
_conn = None
TOKEN = os.environ.get("TURNOUT_TOKEN")

# The port the browser will be using, which is what arrives in the Host header.
# Set it if you serve on anything else, or every request answers "bad host".
PORT = int(os.environ.get("TURNOUT_PORT") or 8100)

# Desktop mode generates one of these per install (local_token, below) and
# hands it to the browser; other software on the same machine can reach
# 127.0.0.1 too. Outside desktop mode a deployment may set one itself.
LOCAL_TOKEN = os.environ.get("TURNOUT_LOCAL_TOKEN")

#: Set by POST /app/quit. turnout/desktop.py watches this and stops the server.
QUIT = threading.Event()


def local_token() -> str | None:
    """This install's browser token, created on first use.

    Written 0600 so other users on a shared machine cannot read it. Only
    meaningful in desktop mode; the hosted deployment uses TURNOUT_TOKEN.
    """
    if not DESKTOP:
        return None
    p = paths.token_path()
    if not p.exists():
        paths.ensure_data_dir()
        fd = os.open(p, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        with os.fdopen(fd, "w") as f:
            f.write(secrets.token_urlsafe(32))
    return p.read_text().strip()


# Localhost is not a security boundary. The organiser's browser will send
# requests to 127.0.0.1 for any page they happen to be reading, and these forms
# are authenticated with a cookie, so without this a hostile page could fire
# /events/{id}/purge and delete every sign-up Turnout holds.
#
# Mounted here for every deployment except the desktop one. The launcher
# (turnout/desktop.py) only learns its port once it has bound one — 8100 may be
# taken — so it mounts the same guard itself, with the real port and this
# install's token. Mounting both would leave a guard here expecting 8100 and
# answering "bad host" to every request on any other port.
if not DESKTOP:
    app.add_middleware(LocalGuard, port=PORT, token=LOCAL_TOKEN,
                       hosts=configured_hosts(PORT))


def get_conn():
    global _conn
    if _conn is None:
        _conn = db.connect()
    return _conn


class NotSignedIn(Exception):
    """No valid organiser token on a route that needs one."""


@app.exception_handler(NotSignedIn)
def _not_signed_in(request: Request, exc: NotSignedIn) -> Response:
    """Send a browser to the sign-in form; answer anything else plainly."""
    if request.method in ("GET", "HEAD"):
        return RedirectResponse(
            f"/app/enter?next={quote(request.url.path)}", status_code=303)
    return PlainTextResponse("not signed in", status_code=401)


def require_organiser(request: Request):
    """Organiser routes only. The public link list never calls this.

    Two deployments, two secrets. A hosted Turnout sets TURNOUT_TOKEN and
    that is the check. A desktop Turnout has no TURNOUT_TOKEN, and used to
    return True to everything — which left /app/restore, a route that
    replaces the whole database from an upload, standing on LocalGuard alone.
    LocalGuard is mounted by the launcher, in one line, in another module: a
    single deletion there would have opened every organiser route with no
    test noticing. So the route layer checks the same per-install token
    itself, and the two defences are genuinely two.

    /app/enter is not routed through here — it is the door both cookies come
    from, and it does its own comparison against the same tokens.
    """
    if TOKEN:
        supplied = (request.headers.get("authorization", "").removeprefix("Bearer ").strip()
                    or request.cookies.get("turnout_token", ""))
        # Constant time, because a token is compared on every single request
        # and the early-exit of `!=` leaks its length and then its content.
        if not supplied or not secrets.compare_digest(supplied, TOKEN):
            raise NotSignedIn()
        return True
    if DESKTOP:
        expected = local_token() or ""
        supplied = request.cookies.get("turnout_local", "")
        if not expected or not secrets.compare_digest(supplied, expected):
            raise HTTPException(403, "Open Turnout from its icon.")
    return True


@app.get("/app/enter", response_class=HTMLResponse)
def enter(request: Request, next: str = "/", k: str = ""):
    """The way in: the launch token in desktop mode, the sign-in form otherwise.

    One address for both, because both branches grew a door here and two
    routes on one path means the first one registered silently wins.

    **Desktop.** The launcher opens `/app/enter?k=<token>`. The token arrives
    as a query parameter because that is the only thing you can hand a browser
    you are opening. It does not stay there: a URL lives in history, in the
    address bar, and in whatever the organiser pastes into a support email. So
    it is traded for a cookie and redirected away.

    **Hosted.** `TURNOUT_TOKEN` used to be settable and then unusable: nothing
    in the app ever wrote the cookie `require_organiser` reads, so the only
    ways in were a Bearer header or hand-editing cookies in developer tools.
    """
    if DESKTOP and (k or not TOKEN):
        expected = local_token()
        if not secrets.compare_digest(k, expected or ""):
            raise HTTPException(403, "open Turnout from its icon")
        response = RedirectResponse("/", status_code=303)
        response.set_cookie("turnout_local", expected, httponly=True,
                            samesite="lax", path="/")
        return response
    if not TOKEN:
        return RedirectResponse(next or "/", status_code=303)
    return templates.TemplateResponse(request, "enter.html",
                                      {"next": next, "failed": False})


@app.post("/app/enter")
def do_enter(request: Request, token: str = Form(""), next: str = Form("/")):
    if not TOKEN:
        return RedirectResponse("/", status_code=303)
    if not token or not secrets.compare_digest(token.strip(), TOKEN):
        return templates.TemplateResponse(
            request, "enter.html", {"next": next, "failed": True},
            status_code=401)
    response = RedirectResponse(next if next.startswith("/") else "/",
                                status_code=303)
    response.set_cookie(
        "turnout_token", TOKEN,
        httponly=True,          # no script needs it, so no script may read it
        samesite="strict",      # never sent on a request another site started
        secure=request.url.scheme == "https",
        max_age=60 * 60 * 24 * 30,
    )
    return response


@app.post("/app/leave")
def leave():
    response = RedirectResponse("/app/enter", status_code=303)
    response.delete_cookie("turnout_token")
    return response


def _event_or_404(conn, key: str) -> dict:
    ev = service.get_event(conn, key)
    if ev is None:
        raise HTTPException(404, "no such event")
    return ev


def _opt_int(raw: str | None, what: str, minimum: int | None = None,
             maximum: int | None = None) -> int | None:
    """A number from a form field that is allowed to be left blank.

    Blank is a real answer — an event with no cap, a channel with no share of
    its own — so it comes back as None rather than an error. Anything else that
    isn't a number is a typo worth saying out loud, because bare `int()` on it
    is a 500 and a composed form the organiser has to type again.
    """
    s = (raw or "").strip()
    if not s:
        return None
    try:
        n = int(s)
    except ValueError:
        raise HTTPException(400, f"{what} has to be a whole number, not {s!r}") from None
    if minimum is not None and n < minimum:
        raise HTTPException(400, f"{what} can't be less than {minimum}")
    if maximum is not None and n > maximum:
        raise HTTPException(400, f"{what} can't be more than {maximum}")
    return n


def _one_of(raw: str, what: str, allowed: tuple[str, ...]) -> str:
    """Check a value the database has a CHECK constraint on.

    Letting it through to SQLite turns a mistyped form into an IntegrityError
    and a 500. The constraint is still the backstop; this is so the organiser
    gets told which values exist.
    """
    v = (raw or "").strip()
    if v not in allowed:
        raise HTTPException(400, f"{what} has to be one of {', '.join(allowed)}")
    return v


# The deliberate no-show margin. Negative would quietly shrink the room below
# the capacity the organiser typed, which is the one thing `oversell_pct` is
# documented never to do; past 100% is a typo rather than a plan.
OVERSELL_MAX = 100

POLICIES = ("waitlist", "close", "open")
CAPACITY_MODES = ("pool", "allocated")


def _timezones() -> list[str]:
    """Zones to offer, commonest first, then everything the build knows.

    A packaged build with no timezone database knows none, and that is worth
    finding out on this screen rather than when a publish refuses: the adapters
    convert the typed clock time to UTC and cannot do it without one.
    """
    try:
        from zoneinfo import available_timezones
        known = available_timezones()
    except Exception:                                 # pragma: no cover
        known = set()
    common = ["Europe/London", "Europe/Dublin", "Europe/Paris", "Europe/Berlin",
              "Europe/Madrid", "Europe/Lisbon", "UTC"]
    head = [z for z in common if z in known]
    return head + sorted(known - set(head))


TIMEZONES = _timezones()
templates.env.globals["TIMEZONES"] = TIMEZONES


def _timezone(raw: str) -> str:
    """A zone this build can actually place a time in."""
    tz = (raw or "").strip() or "Europe/London"
    if TIMEZONES and tz not in TIMEZONES:
        raise HTTPException(400, f"{tz!r} is not a timezone this build knows")
    return tz


# ---------------------------------------------------------------- organiser

@app.get("/", response_class=HTMLResponse)
def index(request: Request, _=Depends(require_organiser)):
    conn = get_conn()
    rows = conn.execute("SELECT * FROM event ORDER BY starts_at DESC").fetchall()
    events = []
    for r in rows:
        c = cap.read(conn, r["id"])
        events.append({"e": dict(r), "cap": c})
    return templates.TemplateResponse(request, "index.html", {
        "events": events,
        "options": service.publishing_options(conn),
    })


@app.get("/settings", response_class=HTMLResponse)
def settings_page(request: Request, saved: str = "", _=Depends(require_organiser)):
    """Decisions about this copy of Turnout, rather than any one event."""
    conn = get_conn()
    enabled = settings.enabled_kinds(conn)
    in_use = settings.kinds_in_use(conn)
    return templates.TemplateResponse(request, "settings.html", {
        "platforms": [{
            "kind": k, "name": NAMES[k], "code": CODES.get(k, "··"),
            "on": k in enabled,
            "built": k in IMPLEMENTED,
            "in_use": in_use.get(k, 0),
            "note": NOTES.get(k, ""),
        } for k in KINDS],
        "defaults": settings.DEFAULT_PLATFORMS,
        "saved": saved,
    })


@app.post("/settings")
async def save_settings(request: Request, _=Depends(require_organiser)):
    """Which platforms this installation offers.

    Turning one off hides it from the lists you pick from. It does not reach
    into events that already use it: an existing channel keeps its address, its
    sign-ups and its place on the public page, because a listing with a poster
    pointing at it is not something a settings screen gets to retire.
    """
    conn = get_conn()
    form = await request.form()
    chosen = [k for k in form.getlist("platforms") if k in KINDS]
    settings.set_enabled_kinds(conn, chosen)
    return RedirectResponse(f"/settings?saved={len(chosen)}", status_code=303)


@app.post("/events")
async def create_event(request: Request, _=Depends(require_organiser),
                       title: str = Form(...), strap: str = Form(""),
                       body: str = Form(""), starts_at: str = Form(...),
                       ends_at: str = Form(""), venue: str = Form(""),
                       address: str = Form(""), accessibility: str = Form(""),
                       contact: str = Form(""), capacity: str = Form(""),
                       oversell_pct: str = Form("0"),
                       capacity_mode: str = Form("pool"),
                       timezone: str = Form("Europe/London")):
    """Everything the home page asked for, in one go.

    The whole event and every platform it should appear on arrive together,
    because the alternative — a title and a date, then five more screens — is
    how a group ends up with an event published without its access notes.
    Only the title and the start are required; the rest can stay blank and be
    filled in later on the event page, which is the same form.
    """
    conn = get_conn()
    cap_n = _opt_int(capacity, "the capacity", minimum=0)
    oversell = _opt_int(oversell_pct, "the no-show margin",
                        minimum=0, maximum=OVERSELL_MAX) or 0
    mode = _one_of(capacity_mode, "the capacity mode", CAPACITY_MODES)
    tz = _timezone(timezone)
    eid = db.new_id()
    slug = service.slugify(title, eid[:4])
    conn.execute(
        """INSERT INTO event (id, slug, title, strap, body, starts_at, ends_at,
           timezone, venue, address, accessibility, contact, capacity,
           oversell_pct, capacity_mode, created_at, updated_at)
           VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
        (eid, slug, title.strip(), strap, body, starts_at, ends_at or None, tz,
         venue, address, accessibility, contact, cap_n, oversell,
         mode, db.now(), db.now()))
    db.log(conn, eid, "··", "event created in Turnout")

    # Platforms are ticked on the same form, each with an optional address for
    # anything the organiser has already put up themselves.
    form = await request.form()
    offered = set(service.selectable_kinds(conn))
    for kind in form.getlist("kinds"):
        if kind not in offered:
            continue
        service.add_channel(conn, eid, kind,
                            url=str(form.get(f"url_{kind}", "")).strip())
    conn.commit()
    return RedirectResponse(f"/events/{eid}", status_code=303)


@app.get("/events/{eid}", response_class=HTMLResponse)
def event_page(eid: str, request: Request, tab: str = "event",
               since: int | None = None, _=Depends(require_organiser)):
    conn = get_conn()
    ev = _event_or_404(conn, eid)
    people = service.people(conn, ev["id"])
    outcome = []
    if since is not None:
        outcome = conn.execute(
            "SELECT * FROM log WHERE event_id = ? AND id > ? ORDER BY id",
            (ev["id"], since)).fetchall()
    return templates.TemplateResponse(request, "event.html", {
        "e": ev,
        "tab": tab,
        "outcome": outcome,
        "acted": since is not None,
        "channels": service.get_channels(conn, ev["id"]),
        "cap": cap.read(conn, ev["id"]),
        "drift": service.drift(ev),
        "people": people,
        "suggestions": suggest_merges(people),
        "log": conn.execute(
            "SELECT * FROM log WHERE event_id = ? ORDER BY id DESC LIMIT 80",
            (ev["id"],)).fetchall(),
        "credentials": service.credentials(conn),
        "compose": service.compose_links(conn, ev),
        "selectable": service.selectable_kinds(conn, ev["id"]),
        "needs_access": {c["id"]: service.needs_access(conn, c)
                         for c in service.get_channels(conn, ev["id"])},
    })


@app.post("/events/{eid}")
def edit_event(eid: str, request: Request, _=Depends(require_organiser),
               title: str = Form(...), strap: str = Form(""), body: str = Form(""),
               starts_at: str = Form(...), ends_at: str = Form(""),
               venue: str = Form(""), address: str = Form(""),
               accessibility: str = Form(""), contact: str = Form(""),
               capacity: str = Form(""), oversell_pct: str = Form("0"),
               capacity_mode: str = Form("pool"),
               timezone: str = Form("Europe/London")):
    conn = get_conn()
    ev = _event_or_404(conn, eid)
    cap_n = _opt_int(capacity, "the capacity", minimum=0)
    oversell = _opt_int(oversell_pct, "the no-show margin",
                        minimum=0, maximum=OVERSELL_MAX) or 0
    mode = _one_of(capacity_mode, "the capacity mode", CAPACITY_MODES)
    conn.execute(
        """UPDATE event SET title=?, strap=?, body=?, starts_at=?, ends_at=?,
           timezone=?, venue=?, address=?, accessibility=?, contact=?, capacity=?,
           oversell_pct=?, capacity_mode=?, updated_at=? WHERE id=?""",
        (title.strip(), strap, body, starts_at, ends_at or None,
         _timezone(timezone), venue, address, accessibility, contact, cap_n,
         oversell, mode, db.now(), ev["id"]))
    conn.commit()
    return RedirectResponse(f"/events/{ev['id']}", status_code=303)


@app.post("/events/{eid}/channels")
def add_channel(eid: str, kind: str = Form(...), label: str = Form(""),
                url: str = Form(""), allocation: str = Form(""),
                policy: str = Form("waitlist"), _=Depends(require_organiser)):
    conn = get_conn()
    ev = _event_or_404(conn, eid)
    if kind not in service.selectable_kinds(conn, ev["id"]):
        raise HTTPException(400, "that platform is not switched on — see Settings")
    service.add_channel(
        conn, ev["id"], kind, label=label, url=url,
        allocation=_opt_int(allocation, "the channel's share", minimum=0),
        policy=_one_of(policy, "the when-full policy", POLICIES))
    conn.commit()
    return RedirectResponse(f"/events/{ev['id']}?tab=channels", status_code=303)


@app.post("/channels/{cid}")
async def edit_channel(cid: str, request: Request, _=Depends(require_organiser)):
    """Save a channel, touching only the fields the form actually carried.

    This form renders a different set of controls for every row: a share only
    in allocated mode, a when-full policy only where the platform can close it,
    a choice of access only where there are two to choose between. Reading a
    control that was never on the page as "blank" is how a channel's share
    became NULL because the organiser switched the event to pool mode and
    pressed Save on something else — and how a channel deliberately left open
    was quietly put back on the waiting list.

    So: absent means unchanged, and only present keys are written.
    """
    conn = get_conn()
    row = conn.execute("SELECT * FROM channel WHERE id = ?", (cid,)).fetchone()
    if row is None:
        raise HTTPException(404, "no such channel")
    form = await request.form()

    fields: list[str] = []
    params: list = []

    def put(column: str, value) -> None:
        fields.append(f"{column} = ?")
        params.append(value)

    if "url" in form:
        put("url", str(form["url"]).strip())
    if "allocation" in form:
        put("allocation", _opt_int(str(form["allocation"]),
                                   "the channel's share", minimum=0))
    if "policy" in form:
        put("policy", _one_of(str(form["policy"]), "the when-full policy", POLICIES))
    if "credential_id" in form:
        put("credential_id", str(form["credential_id"]).strip() or None)
    # An unticked checkbox sends nothing at all, which is indistinguishable from
    # a form that never drew one. The marker beside it says it was on the page.
    if "show_on_list_sent" in form:
        put("show_on_list", 1 if form.get("show_on_list") else 0)

    url = str(form.get("url", row["url"])).strip()
    if url and row["state"] == "idle" and row["kind"] in ("manual", "facebook"):
        put("state", "live")

    put("updated_at", db.now())
    params.append(cid)
    conn.execute(f"UPDATE channel SET {', '.join(fields)} WHERE id = ?", params)
    conn.commit()
    return RedirectResponse(f"/events/{row['event_id']}?tab=channels", status_code=303)


@app.post("/channels/{cid}/delete")
def delete_channel(cid: str, _=Depends(require_organiser)):
    conn = get_conn()
    row = conn.execute("SELECT * FROM channel WHERE id = ?", (cid,)).fetchone()
    if row is None:
        raise HTTPException(404, "no such channel")
    conn.execute("DELETE FROM channel WHERE id = ?", (cid,))
    conn.commit()
    db.log(conn, row["event_id"], CODES.get(row["kind"], "··"), "channel removed")
    return RedirectResponse(f"/events/{row['event_id']}?tab=channels", status_code=303)


# ------------------------------------------------------------------ actions

@app.post("/events/{eid}/publish")
def do_publish(eid: str, _=Depends(require_organiser)):
    conn = get_conn()
    ev = _event_or_404(conn, eid)
    since = db.last_log_id(conn, ev["id"])
    service.publish(conn, ev["id"])
    return RedirectResponse(f"/events/{ev['id']}?tab=channels&since={since}",
                            status_code=303)


@app.post("/events/{eid}/push")
def do_push(eid: str, _=Depends(require_organiser)):
    conn = get_conn()
    ev = _event_or_404(conn, eid)
    since = db.last_log_id(conn, ev["id"])
    service.push_update(conn, ev["id"])
    return RedirectResponse(f"/events/{ev['id']}?tab=channels&since={since}",
                            status_code=303)


@app.post("/events/{eid}/close")
def do_close(eid: str, open_: str = Form(""), _=Depends(require_organiser)):
    conn = get_conn()
    ev = _event_or_404(conn, eid)
    since = db.last_log_id(conn, ev["id"])
    service.set_open(conn, ev["id"], bool(open_))
    return RedirectResponse(f"/events/{ev['id']}?tab=channels&since={since}",
                            status_code=303)


@app.post("/events/{eid}/sync")
def do_sync(eid: str, _=Depends(require_organiser)):
    conn = get_conn()
    ev = _event_or_404(conn, eid)
    since = db.last_log_id(conn, ev["id"])
    # Ask first whether the listings are still there. A deleted one has to be
    # noticed here rather than by somebody following a link off a poster.
    service.recheck_listings(conn, ev["id"])
    service.sync_signups(conn, ev["id"])
    service.auto_close_if_full(conn, ev["id"])
    return RedirectResponse(f"/events/{ev['id']}?tab=signups&since={since}",
                            status_code=303)


@app.post("/events/{eid}/promote")
async def do_promote(eid: str, request: Request, _=Depends(require_organiser)):
    conn = get_conn()
    ev = _event_or_404(conn, eid)
    form = await request.form()
    service.promote_from_waitlist(conn, ev["id"], form.getlist("signup_id"))
    return RedirectResponse(f"/events/{ev['id']}?tab=signups", status_code=303)


@app.post("/events/{eid}/purge")
def do_purge(eid: str, confirm: str = Form(""), _=Depends(require_organiser)):
    """Delete every sign-up Turnout holds for this event."""
    conn = get_conn()
    ev = _event_or_404(conn, eid)
    if confirm.strip().lower() != "delete":
        raise HTTPException(400, "type DELETE to confirm")
    service.purge_signups(conn, ev["id"])
    return RedirectResponse(f"/events/{ev['id']}?tab=signups", status_code=303)


@app.get("/events/{eid}/signups.csv")
def export_csv(eid: str, _=Depends(require_organiser)):
    conn = get_conn()
    ev = _event_or_404(conn, eid)
    buf = io.StringIO()
    csv.writer(buf).writerows(to_csv_rows(service.people(conn, ev["id"])))
    return Response(buf.getvalue(), media_type="text/csv", headers={
        "Content-Disposition": f'attachment; filename="{ev["slug"]}-signups.csv"'})


@app.get("/access", response_class=HTMLResponse)
def access_page(request: Request, kind: str = "", next: str = "",
                _=Depends(require_organiser)):
    """Saved platform access — add, replace, test, remove."""
    conn = get_conn()
    return templates.TemplateResponse(request, "access.html", {
        "credentials": service.credentials(conn),
        "open_kind": kind,
        "next": next,
        "fields": ACCESS_FIELDS,
    })


@app.post("/access")
def add_access(kind: str = Form(...), secret: str = Form(...),
               label: str = Form(""), extra: str = Form(""),
               next: str = Form(""), _=Depends(require_organiser)):
    conn = get_conn()
    field = (ACCESS_FIELDS.get(kind, {}).get("extra") or ("extra",))[0]
    conn.execute(
        "INSERT INTO credential (id, kind, label, secret, config, created_at) "
        "VALUES (?,?,?,?,?,?)",
        (db.new_id(), kind, label.strip() or NAMES.get(kind, kind), secret.strip(),
         json.dumps({field: extra.strip() or None}), db.now()))
    conn.commit()
    return RedirectResponse(next or "/access", status_code=303)


@app.post("/access/{cid}")
def update_access(cid: str, secret: str = Form(""), label: str = Form(""),
                  extra: str = Form(""), next: str = Form(""),
                  _=Depends(require_organiser)):
    """Replace the token or the destination details. Blank secret keeps the old one."""
    conn = get_conn()
    row = conn.execute("SELECT * FROM credential WHERE id = ?", (cid,)).fetchone()
    if row is None:
        raise HTTPException(404, "no such access")
    field = (ACCESS_FIELDS.get(row["kind"], {}).get("extra") or ("extra",))[0]
    conn.execute(
        "UPDATE credential SET secret = ?, label = ?, config = ? WHERE id = ?",
        (secret.strip() or row["secret"], label.strip() or row["label"],
         json.dumps({field: extra.strip() or None}), cid))
    conn.commit()
    return RedirectResponse(next or "/access", status_code=303)


@app.post("/access/{cid}/delete")
def delete_access(cid: str, _=Depends(require_organiser)):
    conn = get_conn()
    conn.execute("UPDATE channel SET credential_id = NULL WHERE credential_id = ?", (cid,))
    conn.execute("DELETE FROM credential WHERE id = ?", (cid,))
    conn.commit()
    return RedirectResponse("/access?checked=removed", status_code=303)


@app.post("/access/{cid}/check")
def check_access(cid: str, _=Depends(require_organiser)):
    """Ask the platform whether the token works, before an event depends on it."""
    conn = get_conn()
    row = conn.execute("SELECT * FROM credential WHERE id = ?", (cid,)).fetchone()
    if row is None:
        raise HTTPException(404, "no such access")
    cred = dict(row)
    try:
        adapter = get(cred["kind"], cred)
        # Each adapter names what its key actually opened — an Eventbrite
        # organisation, a Luma calendar — because a token pasted from the
        # wrong account is otherwise silent until an event lands in it.
        who = adapter.check() if hasattr(adapter, "check") else None
        msg = f"working{' — ' + str(who) if who else ''}"
    except Exception as exc:
        msg = f"not working: {exc}"
    return RedirectResponse(f"/access?checked={quote(msg)}", status_code=303)


# --------------------------------------------------------------- public page

def _ics_text(value: str) -> str:
    """A TEXT value, escaped the way RFC 5545 asks.

    A comma is a value separator and a semicolon a parameter one, so a venue
    called "Hall, Main Street" used to split into two values. A newline in a
    pasted title injected whole properties into the file.
    """
    return (str(value or "")
            .replace("\\", "\\\\").replace(";", "\\;").replace(",", "\\,")
            .replace("\r\n", "\\n").replace("\n", "\\n").replace("\r", "\\n"))


def _ics_fold(line: str) -> str:
    """Content lines are limited to 75 octets; longer ones continue indented."""
    out, raw = [], line.encode()
    while len(raw) > 73:
        cut = 73
        while cut > 1 and (raw[cut] & 0xC0) == 0x80:     # never split a character
            cut -= 1
        out.append(raw[:cut].decode())
        raw = raw[cut:]
    out.append(raw.decode())
    return "\r\n ".join(out)


@app.get("/l/{slug}.ics")
def ics(slug: str):
    """Add to calendar — free, and it stops the 'what time was it again?' emails.

    The time goes out as UTC with a `Z`, converted from the event's own zone.
    It used to go out as the typed wall clock with the punctuation stripped,
    which was both a floating time — 19:00 in London opened as 19:00 wherever
    the reader was — and, for the commonest case of a `datetime-local` field
    that submits no seconds, thirteen characters where the format needs fifteen.
    """
    conn = get_conn()
    ev = service.get_event(conn, slug)
    if ev is None:
        raise HTTPException(404, "no such event")

    def stamp(value: str | None) -> str | None:
        if not value:
            return None
        try:
            return utc_iso(value, event_timezone(ev)).replace("-", "").replace(":", "")
        except TimeError:
            return None

    start = stamp(ev["starts_at"])
    if start is None:
        raise HTTPException(409, "this event's start time can't be converted")
    lines = [
        "BEGIN:VCALENDAR", "VERSION:2.0", "PRODID:-//Turnout//EN",
        "CALSCALE:GREGORIAN", "METHOD:PUBLISH", "BEGIN:VEVENT",
        f"UID:{ev['id']}@turnout",
        # DTSTAMP is required, and some readers reject a VEVENT without one.
        f"DTSTAMP:{db.now().replace('-', '').replace(':', '').replace('+0000', 'Z')}",
        f"SUMMARY:{_ics_text(ev['title'])}",
        f"DTSTART:{start}",
    ]
    end = stamp(ev["ends_at"])
    if end:
        lines.append(f"DTEND:{end}")
    if ev["strap"]:
        lines.append(f"DESCRIPTION:{_ics_text(ev['strap'])}")
    where = " ".join(x for x in (ev["venue"], ev["address"]) if x)
    if where:
        lines.append(f"LOCATION:{_ics_text(where)}")
    lines += ["END:VEVENT", "END:VCALENDAR"]
    return PlainTextResponse("\r\n".join(_ics_fold(ln) for ln in lines),
                             media_type="text/calendar")


# NOTE: this must stay below the .ics route. A single path segment matches
# "slug.ics" too, and Starlette takes the first route that matches.
@app.get("/l/{slug}", response_class=HTMLResponse)
def link_list(slug: str, request: Request):
    """The one URL. No auth, no cookies, no JavaScript."""
    conn = get_conn()
    ev = service.get_event(conn, slug)
    if ev is None:
        raise HTTPException(404, "no such event")
    c = cap.read(conn, ev["id"])
    channels = [ch for ch in service.get_channels(conn, ev["id"])
                if ch["show_on_list"] and ch["url"]]
    return templates.TemplateResponse(request, "list.html", {
        "e": ev, "channels": channels, "cap": c,
        "remaining_for": c.remaining_for, "capability": capability,
    })


@app.get("/l/{slug}/qr.svg")
def qr(slug: str, request: Request):
    """A QR for the poster, the wall and the door."""
    import qrcode
    import qrcode.image.svg

    conn = get_conn()
    if service.get_event(conn, slug) is None:
        raise HTTPException(404, "no such event")
    url = str(request.url_for("link_list", slug=slug))
    img = qrcode.make(url, image_factory=qrcode.image.svg.SvgPathImage, border=2)
    buf = io.BytesIO()
    img.save(buf)
    return Response(buf.getvalue(), media_type="image/svg+xml")


@app.get("/healthz")
def healthz():
    """Also how a second launch recognises an already-running Turnout."""
    return {"ok": True, "app": "turnout", "version": __version__}


# ----------------------------------------------------------- this computer
#
# Only mounted when Turnout was launched from its icon. A hosted deployment
# has no business offering "quit" or a filesystem path to a log file.
#
# The door, /app/enter, is not here: it is shared with the hosted sign-in
# form and lives beside it, above.

if DESKTOP:

    @app.get("/app", response_class=HTMLResponse)
    def app_page(request: Request, said: str = "", _=Depends(require_organiser)):
        return templates.TemplateResponse(request, "app.html", {
            "version": __version__,
            "data_dir": str(paths.data_dir()),
            "backups": sorted((p.name for p in paths.backup_dir().glob("*.zip")),
                              reverse=True)[:10],
            "update_check": update.enabled(),
            "said": said,
        })

    @app.post("/app/backup")
    def app_backup(include_credentials: str = Form(""), _=Depends(require_organiser)):
        archive = backup.write(get_conn(), paths.backup_dir(),
                               include_credentials=bool(include_credentials))
        return RedirectResponse(f"/app?said=Backed+up+to+{archive.name}", status_code=303)

    @app.post("/app/restore")
    async def app_restore(file: UploadFile = File(...), _=Depends(require_organiser)):
        global _conn
        paths.ensure_data_dir()
        staged = paths.backup_dir() / "incoming.zip"
        staged.parent.mkdir(parents=True, exist_ok=True)
        staged.write_bytes(await file.read())
        try:
            safety = backup.restore(staged, Path(paths.db_path()), get_conn(),
                                    paths.backup_dir())
        except backup.Unsupported:
            return RedirectResponse(
                "/app?said=That+backup+was+written+by+a+newer+Turnout+than+this+one",
                status_code=303)
        except ValueError:
            return RedirectResponse("/app?said=That+file+is+not+a+Turnout+backup",
                                    status_code=303)
        except Exception:  # a full disk must not brick the app
            # restore() closes the connection before it copies anything, so
            # anything escaping it leaves _conn pointing at a closed handle.
            # Letting that propagate turned one failed restore into a 500 on
            # every organiser page afterwards, which from where the volunteer
            # sits looks exactly like having destroyed the database.
            log.exception("restore failed")
            return RedirectResponse(
                "/app?said=The+restore+did+not+finish.+Your+data+has+not+been+changed.",
                status_code=303)
        finally:
            # Order matters. This cannot fail, and it is the thing that stops
            # a closed handle outliving the request; anything after it might
            # fail and must not be allowed to skip it.
            _conn = None  # cheap to reopen; never leave a closed handle here
            try:
                staged.unlink(missing_ok=True)
            except OSError:
                # Windows antivirus still holding the upload, a read-only
                # backups directory. By here the restore has either worked or
                # already been reported, and the next one overwrites this file
                # anyway — a staging file nobody could delete is not something
                # to put in front of a volunteer.
                log.warning("could not remove the staged upload %s", staged,
                            exc_info=True)
        return RedirectResponse(
            f"/app?said=Restored.+Your+previous+data+is+in+{safety.name}",
            status_code=303)

    @app.post("/app/update-check")
    def app_update_check(on: str = Form(""), _=Depends(require_organiser)):
        update.set_enabled(bool(on))
        return RedirectResponse("/app?said=Saved", status_code=303)

    @app.get("/app/log", response_class=PlainTextResponse)
    def app_log(_=Depends(require_organiser)):
        """The last of the log, because there is no terminal to read it in."""
        try:
            return paths.log_path().read_text()[-200_000:]
        except OSError:
            return "No log yet."

    @app.post("/app/quit", response_class=HTMLResponse)
    def app_quit(request: Request, _=Depends(require_organiser)):
        QUIT.set()
        return templates.TemplateResponse(request, "app.html", {
            "stopped": True,
            "version": __version__,
            "data_dir": str(paths.data_dir()),
            "backups": [],
            "update_check": update.enabled(),
            "said": "",
        })
