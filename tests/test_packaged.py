"""Tests that run against a built app, not against the source tree.

Almost every packaging bug is invisible from source and obvious here: a
template folder that was not collected, an import that was not followed, a
CA bundle or a timezone database left out, an entry point that forgets it is
the packaged one. So these start the real executable and talk to it.

Set TURNOUT_PACKAGED_APP to the executable of a built or installed app:

    macOS    build/turnout/macos/app/Turnout.app/Contents/MacOS/Turnout
    Linux    /usr/bin/turnout (installed .deb), or the build tree's usr/bin/turnout
    Windows  build\\turnout\\windows\\app\\src\\Turnout.exe

Unset, the whole module is skipped, so it costs nothing in normal runs.

These import nothing from `turnout`: they run beside an installed app, often
on a machine (or in a container) with no source checkout's dependencies, and
need only pytest and httpx. One of them is allowed to touch the network: the
self-test's HTTPS check is the point of it.
"""

from __future__ import annotations

import json
import os
import re
import subprocess
import sys
import time
from pathlib import Path

import pytest

APP = os.environ.get("TURNOUT_PACKAGED_APP")
# Absolute, because the app is started from a scratch working directory: a
# relative path would then name nothing (POSIX resolves it against the
# child's cwd; Windows happened to resolve it against the parent's).
if APP:
    APP = str(Path(APP).resolve())

pytestmark = pytest.mark.skipif(
    not APP, reason="set TURNOUT_PACKAGED_APP to a built app to run these")

if APP:
    import httpx


def _clean_env(**extra: str) -> dict[str, str]:
    """The caller's environment without anything that redirects Turnout."""
    env = {k: v for k, v in os.environ.items()
           if not k.startswith("TURNOUT_") or k == "TURNOUT_PACKAGED_APP"}
    env.update(extra)
    return env


def _per_user_data_dir(home: Path) -> Path:
    """Where the packaged app must keep its data, given a fake home."""
    if sys.platform == "darwin":
        return home / "Library" / "Application Support" / "Turnout"
    if sys.platform == "win32":
        return home / "AppData" / "Local" / "Turnout"
    return home / ".local" / "share" / "turnout"


def _wait_for_port(data_dir: Path, proc: subprocess.Popen) -> int:
    state = data_dir / "state.json"
    for _ in range(300):
        if proc.poll() is not None:
            pytest.fail(f"the packaged app exited early with {proc.returncode}")
        port = None
        if state.exists():
            try:
                port = json.loads(state.read_text()).get("port")
            except ValueError:
                port = None
        if port:
            try:
                r = httpx.get(f"http://127.0.0.1:{port}/healthz", timeout=1)
                if r.json().get("app") == "turnout":
                    return port
            except Exception:  # noqa: BLE001
                pass
        time.sleep(0.2)
    proc.kill()
    pytest.fail("the packaged app never started serving")


@pytest.fixture
def running(tmp_path):
    """The packaged app, serving, with no tray and no browser."""
    # PYTHONTZPATH="" hides the system timezone database, so `zoneinfo` can
    # only use the bundled `tzdata` package: every OS then behaves like
    # Windows, which has no system tzdata, and a build that left it out fails
    # here rather than on a volunteer's laptop.
    env = _clean_env(TURNOUT_DATA_DIR=str(tmp_path), PYTHONTZPATH="",
                     TURNOUT_NO_TRAY="1", TURNOUT_NO_BROWSER="1")
    proc = subprocess.Popen([APP], env=env, cwd=tmp_path,
                            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    port = _wait_for_port(tmp_path, proc)
    base = f"http://127.0.0.1:{port}"
    token = (tmp_path / "token").read_text().strip()
    # Same-origin, as the organiser's browser would be: LocalGuard refuses
    # an unsafe method from anywhere else.
    client = httpx.Client(base_url=base, cookies={"turnout_local": token},
                          headers={"origin": base}, timeout=20)
    try:
        yield client, tmp_path, proc
    finally:
        client.close()
        if proc.poll() is None:
            proc.terminate()
            try:
                proc.wait(timeout=20)
            except subprocess.TimeoutExpired:
                proc.kill()


def _make_event(client, title: str, starts_at: str = "2026-07-01T19:00") -> str:
    """Create an event and return its public slug."""
    r = client.post("/events", data={"title": title, "starts_at": starts_at,
                                     "timezone": "Europe/London"},
                    follow_redirects=False)
    assert r.status_code == 303, r.text[:500]
    page = client.get(r.headers["location"], params={"tab": "link"}).text
    m = re.search(r'/l/([a-z0-9-]+)"', page)
    assert m, "no public link on the event page"
    return m.group(1)


# ---------------------------------------------------------------- self-test

def test_the_self_test_passes_in_the_bundle(tmp_path):
    """Covers TLS: a build without its CA bundle fails every adapter."""
    done = subprocess.run([APP, "--self-test"], capture_output=True, text=True,
                          timeout=120, cwd=tmp_path,
                          env=_clean_env(TURNOUT_DATA_DIR=str(tmp_path)))
    report = tmp_path / "self-test.txt"
    detail = report.read_text() if report.exists() else done.stdout + done.stderr
    assert done.returncode == 0, detail


def test_the_self_test_leaves_a_report_file(tmp_path):
    """A packaged Mac app shows no stdout, so the file is the answer."""
    subprocess.run([APP, "--self-test"], capture_output=True, timeout=120,
                   cwd=tmp_path, env=_clean_env(TURNOUT_DATA_DIR=str(tmp_path)))
    text = (tmp_path / "self-test.txt").read_text()
    assert "templates were bundled" in text and str(tmp_path) in text


def test_the_data_goes_to_the_per_user_folder_not_the_working_one(tmp_path):
    """The entry point must mark the app as packaged.

    Briefcase never sets sys.frozen. Without TURNOUT_FROZEN from
    turnout/__main__.py the data directory is the working directory, which
    for a double-clicked Mac app is `/`.
    """
    home, work = tmp_path / "home", tmp_path / "work"
    home.mkdir()
    work.mkdir()
    env = _clean_env(HOME=str(home), USERPROFILE=str(home),
                     LOCALAPPDATA=str(home / "AppData" / "Local"))
    env.pop("XDG_DATA_HOME", None)
    subprocess.run([APP, "--self-test"], capture_output=True, timeout=120,
                   cwd=work, env=env)
    assert (_per_user_data_dir(home) / "self-test.txt").exists()
    assert not (work / "data").exists()


# ---------------------------------------------------------------- serving

def test_the_templates_were_collected(running):
    """A Jinja2 directory left out of the bundle breaks every page."""
    client, _, _ = running
    page = client.get("/").text
    assert 'name="title"' in page


def test_the_organiser_pages_need_the_launch_token(running):
    """The guard came along: no token, no console."""
    client, _, _ = running
    bare = httpx.get(f"{client.base_url}/", timeout=10)
    assert bare.status_code == 403


def test_an_event_can_be_made_and_read_back(running):
    client, _, _ = running
    _make_event(client, "Public meeting")
    assert "Public meeting" in client.get("/").text


def test_qr_codes_render_in_the_bundle(running):
    client, _, _ = running
    slug = _make_event(client, "Poster test")
    r = client.get(f"/l/{slug}/qr.svg")
    assert r.status_code == 200
    assert r.headers["content-type"].startswith("image/svg")


def test_times_are_placed_in_their_timezone(running):
    """The timezone database was bundled.

    A packaged Windows app has no system tzdata; without the `tzdata` package
    the conversion fails, and a calendar file that is an hour out is worse.
    The fixture hides the system database, so this holds on every OS.
    19:00 in London on 1 July is British Summer Time: 18:00 UTC.
    """
    client, _, _ = running
    slug = _make_event(client, "Summer meeting", "2026-07-01T19:00")
    ics = client.get(f"/l/{slug}.ics")
    assert ics.status_code == 200
    assert "DTSTART:20260701T180000Z" in ics.text


def test_the_database_lands_in_the_data_directory(running):
    """Opened on first use, not at start-up, so use it first."""
    client, data_dir, _ = running
    assert client.get("/").status_code == 200
    assert (Path(data_dir) / "turnout.db").exists()


def test_quit_stops_the_app(running):
    """Quit from the web UI must end the process, not just the page."""
    client, _, proc = running
    client.post("/app/quit")
    try:
        proc.wait(timeout=30)
    except subprocess.TimeoutExpired:
        pytest.fail("the app was still running 30s after Quit")
