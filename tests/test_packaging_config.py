"""Keeps the Briefcase config honest against the code it packages.

pyproject.toml repeats two facts that live elsewhere: the version (in
turnout/__init__.py, which the update check compares against latest.json)
and the runtime dependencies (in requirements.in). A packaged app that
reports the wrong version never sees its own update; one missing a
dependency fails only on a volunteer's laptop. Neither shows up in a
source checkout, so this test is where they get caught.
"""

import re
from pathlib import Path

import pytest

tomllib = pytest.importorskip("tomllib")  # 3.11+; CI's 3.12 job runs it

ROOT = Path(__file__).resolve().parents[1]


def _config() -> dict:
    return tomllib.loads((ROOT / "pyproject.toml").read_text())


def _name(req: str) -> str:
    return re.split(r"[\s<>=!~;\[]", req.strip(), maxsplit=1)[0].lower()


def test_the_packaged_version_is_the_code_version():
    from turnout import __version__

    assert _config()["tool"]["briefcase"]["version"] == __version__


def test_the_package_requires_exactly_what_requirements_in_lists():
    wanted = {_name(line) for line in (ROOT / "requirements.in").read_text().splitlines()
              if line.strip() and not line.lstrip().startswith("#")}
    app = _config()["tool"]["briefcase"]["app"]["turnout"]
    assert {_name(r) for r in app["requires"]} == wanted


def test_the_licence_is_agpl_and_the_file_ships():
    bc = _config()["tool"]["briefcase"]
    assert bc["license"] == "AGPL-3.0-or-later"
    assert all((ROOT / f).exists() for f in bc["license-files"])


def test_it_is_a_gui_app_not_a_console_one():
    """A console app opens a terminal window on double-click."""
    assert _config()["tool"]["briefcase"]["app"]["turnout"].get("console_app") is False


def test_the_entry_point_marks_the_app_as_packaged():
    """Briefcase runs turnout/__main__.py and never sets sys.frozen."""
    src = (ROOT / "turnout" / "__main__.py").read_text()
    assert 'os.environ.setdefault("TURNOUT_FROZEN", "1")' in src
    assert src.index("TURNOUT_FROZEN") < src.index("from turnout")


def test_latest_json_is_what_the_update_check_reads(tmp_path, monkeypatch):
    """The release writes it, a running copy reads it: they must agree.

    Built for a version above this one, it must come back from
    update.check() as a newer release, URL and notes intact.
    """
    import importlib.util
    import json

    import httpx

    from turnout import update

    spec = importlib.util.spec_from_file_location(
        "make_latest_json", ROOT / "scripts" / "make_latest_json.py")
    mlj = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mlj)

    assert mlj.version() == _config()["tool"]["briefcase"]["version"]
    body = mlj.build("99.0.0")
    assert body["url"].endswith("/releases/tag/v99.0.0")

    monkeypatch.setenv("TURNOUT_DATA_DIR", str(tmp_path))
    seen = []

    def reply(request):
        seen.append(str(request.url))
        return httpx.Response(200, content=json.dumps(body))

    with httpx.Client(transport=httpx.MockTransport(reply)) as client:
        found = update.check(client)
    assert seen == [update.FEED]
    assert found == {"version": "99.0.0", "url": body["url"], "notes": body["notes"]}
