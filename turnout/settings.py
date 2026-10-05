"""Installation-wide settings.

Separate from the event data, and separate from `credential`, because these are
decisions about *this copy of Turnout* rather than about any one event or any
one platform account. A group that only ever uses Eventbrite should not have to
read past seven platforms it will never touch.

Stored as one row per setting, so adding one is not a migration.
"""

from __future__ import annotations

from . import db
from .adapters import KINDS

#: The platforms offered on a fresh installation. The rest are real and stay
#: available — they are a toggle away on the settings screen — but they are not
#: what a campaigning group is looking for on the first screen, and a list of
#: eight when five are wanted is a list nobody reads.
DEFAULT_PLATFORMS = ("eventbrite", "tickettailor", "luma", "actionnetwork",
                     "meetup")

PLATFORMS_KEY = "platforms"


def get(conn, key: str, default: str | None = None) -> str | None:
    row = conn.execute("SELECT value FROM setting WHERE key = ?", (key,)).fetchone()
    return row["value"] if row else default


def put(conn, key: str, value: str) -> None:
    conn.execute(
        "INSERT INTO setting (key, value, updated_at) VALUES (?,?,?) "
        "ON CONFLICT(key) DO UPDATE SET value = excluded.value, "
        "updated_at = excluded.updated_at",
        (key, value, db.now()))
    conn.commit()


def enabled_kinds(conn) -> list[str]:
    """The platforms this installation offers, in the usual display order.

    An unset value means a fresh installation, which gets the defaults. An
    empty string is a real answer — somebody turned everything off — and is
    not the same thing, so it is not overwritten with the defaults.
    """
    raw = get(conn, PLATFORMS_KEY)
    if raw is None:
        chosen = set(DEFAULT_PLATFORMS)
    else:
        chosen = {k.strip() for k in raw.split(",") if k.strip()}
    return [k for k in KINDS if k in chosen]


def set_enabled_kinds(conn, kinds) -> list[str]:
    """Record which platforms are offered. Unknown names are dropped."""
    chosen = [k for k in KINDS if k in set(kinds)]
    put(conn, PLATFORMS_KEY, ",".join(chosen))
    return chosen


def is_enabled(conn, kind: str) -> bool:
    return kind in enabled_kinds(conn)


def kinds_in_use(conn) -> dict[str, int]:
    """How many channels exist per platform, enabled or not.

    Turning a platform off hides it from the lists you pick from; it does not
    reach into events that already use it. The settings screen says so, with
    the number, because "hidden" and "gone" have to be obviously different
    when the thing in question is a live listing with a poster pointing at it.
    """
    return {r["kind"]: r["n"] for r in conn.execute(
        "SELECT kind, COUNT(*) AS n FROM channel GROUP BY kind")}
