# Turnout

*One event, every platform. Publish once, gather the sign-ups back into one
list, and hold a capacity across all of them.*

Built for campaigning and community groups — tenants' unions, mutual aid
groups, residents' associations — who currently choose between free consumer
platforms that own the relationship and organising suites priced for national
NGOs.

This is **steps 1–3 of the build**: the event record and public link, the
Eventbrite, Luma, Ticket Tailor and Action Network adapters, and the
consolidated sign-up list. It is a usable product
for one real group. Everything after this is widening.

## Quick start

**If you just want to use it:** download the installer for your computer
(Mac, Windows or Ubuntu 24.04) from the
[Releases](https://github.com/geocontrol/turnout/releases) page, and follow
**[Installing Turnout](docs/installing.md)**. That guide is written for the
volunteer who'll run it, and covers the warnings your computer shows, where
your data is kept, and backing up. Making an event and its link needs no
accounts; publishing to a platform needs that platform's access key, added
in Turnout.

**If you are working on it:**

```bash
python3 -m venv .venv && source .venv/bin/activate   # Python 3.10 or newer
pip install -r requirements-dev.txt
uvicorn turnout.main:app --reload --port 8100
```

Open <http://localhost:8100>. In a source checkout the database is
`data/turnout.db`, as it always was; the packaged app keeps it in your
computer's application-data folder instead.

| Path | What it is |
| --- | --- |
| `/` | start an event — the whole form, and every platform, on one page |
| `/events/{id}` | compose, channels, sign-ups, the link, the log |
| `/l/{slug}` | **the public page** — no auth, no cookies, no JavaScript |
| `/l/{slug}/qr.svg` | QR for the poster |
| `/l/{slug}.ics` | add to calendar |
| `/settings` | which platforms this installation offers |
| `/access` | the keys and tokens themselves |

Set `TURNOUT_TOKEN` to require a token on the organiser routes, then sign in
at `/app/enter`. The public page never checks it.

If you serve on another port, set `TURNOUT_PORT` to match — it is what arrives
in the `Host` header, and a request that doesn't match is refused. Behind a
reverse proxy, name it in `TURNOUT_HOSTS`.

## Localhost is not a security boundary

Binding to 127.0.0.1 keeps other machines out. It does nothing about the
organiser's own browser, which will send requests to 127.0.0.1 on behalf of any
page they happen to be reading — and these forms are authenticated with a
cookie, so those requests would arrive authenticated. `POST
/events/{id}/purge` deletes every sign-up Turnout holds.

`turnout/localguard.py` sits in front of everything and asks three questions:
the `Host` must be one of ours, so a name somebody else controls that resolves
to 127.0.0.1 is refused; an unsafe method must not have come from another site,
by `Origin` and `Sec-Fetch-Site`; and in desktop mode the caller must hold the
per-install token, because other software on the same machine can reach
127.0.0.1 too. The sign-in cookie is `HttpOnly` and `SameSite=strict`, which is
a second answer to the same question.

What it does not catch, said plainly: a request with no `Origin` and no
`Sec-Fetch-Site` at all is let through. Every browser in use sends `Origin` on
a cross-origin form post, so what is left is a script or a command line — which
this never kept out, and for which `TURNOUT_TOKEN` is the answer.

## Which platforms you see

A fresh installation offers **Eventbrite, Luma, Ticket Tailor, Action Network
and Meetup**. The rest — the typed-in link, Facebook, atproto — are built and
available, but switched off, because a group that uses one platform should not
have to read past seven others to find it.

`/settings` turns them on and off. Two rules there:

- **Turning one off hides it from the lists you pick from. It does not touch
  events that already use it.** An existing channel keeps its address, its
  sign-ups and its place on the public page — a listing with a poster pointing
  at it is not something a settings screen gets to retire. Anything still in use
  is marked, and the home screen keeps showing it as *switched off* rather than
  dropping it, because understating what is live is worse than a longer list.
- **A platform already on an event can still be re-added to that event**, so a
  channel removed by accident is not unrecoverable.

The typed-in link is off deliberately, not as an oversight: the groups this is
for are expected to use Eventbrite, and some of them Meetup and Luma, rather
than to put a page up themselves and paste the address back. It is a tick away
if that changes.

## The three steps, and what each gets you

**1 — Event record and the link.** Compose the event once. Add a channel for
every place it should appear and paste in addresses you made yourself. You
get a public page listing all of them, a QR code, and a calendar file.

This works with **no API access to anything**, and it is how every platform
Turnout cannot drive yet behaves — so it stays a first-class path in the code
rather than a placeholder. It is **switched off by default** on the settings
screen, because the groups this is for are expected to publish through
Eventbrite rather than to make a page themselves; turn it on there if yours
would. The printed URL never changes either way, which means a poster stays
correct when you add a platform later.

**2 — Eventbrite.** Add a private token and Turnout creates the listing
itself: draft, free ticket class, publish. Edits push through. Closing
sign-ups moves ticket sales to end now, because Eventbrite refuses to
unpublish once anyone has registered — which is exactly when you want to
close.

**2b — Luma.** Paste in an API key and Turnout creates the event in one
call — Luma has no draft step. Capacity maps onto Luma's own settings, so a
channel set to *waiting list* becomes `max_capacity` plus a Luma waitlist,
and *close it* becomes the same cap with the waitlist off. Closing sign-ups
closes registration and leaves the page readable. The v1 API has no cancel
and no guest delete, and the capability matrix says so rather than pretending.

A Luma key belongs to one calendar, so the key is the whole destination —
there is no calendar id to type in, and *Check it works* names the calendar
the key opened.

**2b (again) — Ticket Tailor.** The most capable of the lot, and the least
awkward: everything Turnout asks about is a real endpoint. Publishing is four
calls, because Ticket Tailor keeps what an event *is* apart from when it
happens — series, then the date, then a free ticket type, then status
`PUBLISHED`. Each step records what it made, so a failure halfway is picked
up rather than started again.

Closing sign-ups sets `CLOSE_SALES`, which is a real close that leaves the
page readable, and the waiting list is set to open only when the tickets run
out. Times are sent exactly as typed: Ticket Tailor has no per-event timezone
and reads the clock in the box office's, so **set the box office timezone to
the event's**. A key belongs to one box office, so the key is the whole
destination, and *Check it works* names the box office it opened.

**2c — Action Network.** The odd one, and deliberately so. Action Network's
own documentation says events posted through its API *"will not be given a
URL on actionnetwork.org where people can sign"* — so Turnout does not post
them. You make the event there, where it gets a real RSVP page, reminders and
autoresponses, and paste the address in. Turnout finds the matching event
through the API and reads the RSVPs back with names and email addresses,
into the same consolidated list as everything else, and pushes edits to it.

It will not offer what that API cannot do: `capacity` and `visibility` are
system-generated, a status change by the group that owns the event is
*silently ignored*, and neither events nor attendances can be deleted. All
four are declared as `manual` or `no`, so the controls never appear.

Not built yet, and the obvious next step: the Record Attendance Helper, to
push the consolidated list *into* the group's Action Network list — the
direction that matters most for a union that organises out of it.

**3 — The consolidated list.** Sign-ups come back from every platform that
will give them, and merge into one list of people. Capacity is held here, not
on any one platform. Waitlisted people can be given a place. Everything
exports to CSV, and everything can be deleted in one action.

## Publishing twice

Every action reports back per platform — what went out, what wants doing by
hand, what failed — in a banner on the event page, because a mixed result is
the normal case and a silent one hides the failure underneath.

**Publish is safe to press again.** A channel already up is left alone, and
the channel is claimed in one statement before the platform is called, so two
presses arriving together can't both create a listing. A publish that failed
partway carries back the id of whatever it did create, so the next press
finishes that event rather than making a second one. Two listings for one
meeting is the mistake with no undo: the posters are already printed, and
they point at whichever.

**And a list too long to read says so.** Every platform is paged with a hard
stop, and reaching it is reported rather than returned as a complete list —
"no change" for a sold-out event that lost everybody past the limit is the
failure that looks most like success. A failure partway through keeps the pages
already read instead of discarding them.

**And the platform is asked, not assumed.** Turnout's own state records what
happened when it last called; it cannot know somebody deleted the event on
the platform since. *Check listings and fetch sign-ups* asks. A listing that
has gone has its address cleared — the public page stops pointing at it that
moment — and Publish makes a fresh one. A listing still sitting in draft is
said to be a draft, rather than counted as published: a 200 answer saying
`published: false` is not a published event.

## Two rules the code enforces

**Never offer a control a platform cannot honour.** Every adapter declares
what it can do (`turnout/adapters/base.py`) and the interface reads that
matrix. atmo.rsvp cannot enforce a capacity — an RSVP there is somebody
writing a record to their own account — so when the room fills, its entry on
the public page says *still open*, not *waiting list*. There is a test for
that, because it is the kind of thing that quietly rots.

**Email is the only key we trust.** Two people with the same name and no
email address stay two rows, flagged, with a suggestion for a human to check.
The cost of a wrong guess lands on a real person at the door.

## Capacity

One room, several platforms each thinking they control it — the same problem
a hotel solves with channel allotments.

- **Shared** — every platform is told the full remainder; all are closed when
  the room fills. Nothing goes unused; two people signing up in the same
  second can both get in.
- **Fixed share** — each platform gets its own number. Nothing oversells;
  places can strand.

`oversell_pct` is the deliberate no-show margin, applied to the places
offered and never to the number the room actually holds. A free public
meeting routinely runs 20–30%.

## Deleting sign-ups

`POST /events/{id}/purge` deletes every sign-up Turnout holds, then reports
which platforms keep their own copy. The local delete runs first and
unconditionally, so a failing platform call can never leave the data sitting
here. Groups under pressure need this to work the first time.

## Layout

```
turnout/
  db.py           schema; the only table with personal data is `signup`
  capacity.py     pool vs allocated arithmetic
  merge.py        identity merging and merge suggestions
  service.py      publish, push, close, sync, promote, purge
  main.py         HTTP: organiser app + public page
  localguard.py   Host, cross-site and token checks in front of all of it
  settings.py     installation-wide settings: which platforms are offered
  adapters/
    base.py       capability matrix, Result type, shared UTC conversion
    manual.py     typed-in links, and assisted Facebook
    eventbrite.py the first real one
    luma.py       the second: one call to publish, guest list with emails
    tickettailor.py   series, date, ticket, publish — and a real close
    actionnetwork.py  reads RSVPs back out of the group's own list
  templates/      base, index, event, list; _fields.html is the event's own
                  fields, rendered by both the start form and the event page
tests/            161 tests, no network
                  test_localguard.py is the guard on its own
```

## Status

- **Desktop installers** are built and tested by CI for macOS, Windows and
  Ubuntu 24.04, and a version tag makes a draft release
  ([release checklist](docs/release-checklist.md)). The Windows installer
  isn't signed, so Windows warns on first launch; `docs/installing.md` says
  what to click. macOS signing is wired in and switches on when its secrets
  are added (#13). Homebrew, winget
  and Flathub come after a stable release; until then the in-app notice is
  the update path.
- Steps 1 and 3 are exercised end to end.
- **The clock.** The event carries its own timezone, chosen on the form, and
  every platform is told the instant in UTC converted from it. A build that
  cannot do that conversion — one with no timezone database, which is what a
  packaged app on Windows is without `tzdata` — now refuses the publish
  instead of sending the wall-clock time as though it were UTC. That is why
  `tzdata` is a dependency rather than a suggestion.
- **Taking a capacity off** reaches Luma, which can hold no ceiling. Eventbrite
  and Ticket Tailor hold a number and there is no value either adapter can send
  that means "no limit", so the push reports the limit as still set and names
  where to change it, rather than reporting success.
- **Eventbrite: the read path is verified against a live organisation**
  (2026-10-05, one organisation, 45 attendees across 2 events). What the probe
  confirmed, and what it could not:

  | | |
  | --- | --- |
  | Attendee statuses | `Attending` and `Checked In`, both counted as going — correct |
  | `cancelled` / `refunded` | **real booleans on the record**, which is the robust path: `_status()` checks the flags before the strings, so cancellation does not rest on guessing wording |
  | Ticket class fields | all of them — `quantity_total`, `free`, `sales_end`, `quantity_sold`, `minimum_quantity`, `maximum_quantity` |
  | Attendee pagination | `has_more_items` and `continuation` both present |
  | `profile.name` / `profile.email` | both present |
  | Event statuses | `completed`, `live` — both known to `remote_state()` |

  **Still unverified: the write path.** Nothing on that account was created by
  Turnout, so create, ticket class, publish and the close that moves `sales_end`
  have not run against a real organisation. `--write-probe` does that, by making
  a throwaway draft and deleting it again:

  ```bash
  python tools/probe_eventbrite.py --write-probe              # draft only
  python tools/probe_eventbrite.py --write-probe --publish    # and publish it
  ```

  It asks before it starts, and again before publishing, because a draft is not
  publicly visible and a published event is. It only ever deletes the event it
  created in that run. It also settles the capacity question below, and confirms
  that a deleted event reads as `gone` — which is what `recheck_listings()`
  relies on to stop the public page advertising a listing that is no longer
  there, and which is currently inferred from a 404 rather than observed.

  Also unverified: no cancelled or refunded attendee has been seen, so the
  `Not Attending` and `Deleted` string arms of `_status()` are still read from
  documentation. The flags make that a second line of defence rather than the
  only one.

  Also seen: `capacity_is_custom` is `false` on that event. That is the default
  for an event made in Eventbrite's own interface and **is not evidence that
  Eventbrite ignores the capacity `_event_payload()` sends** — no Turnout-made
  event exists there to check. Settle it by publishing one through Turnout and
  running `python tools/probe_eventbrite.py --event <id>` against it. If
  capacity turns out to be derived from the ticket classes, the cap is still
  enforced, because `quantity_total` is set too.

  To re-run the probe:

  ```bash
  export TURNOUT_EB_TOKEN=...          # the private token, not the public one
  python tools/probe_eventbrite.py
  ```

  Every call it makes is a GET, so it is safe to point at an account with real
  events in it, and it never prints a name or an email address — only which
  keys are present and the status strings themselves. It exits non-zero when
  something contradicts what the adapter assumes.

- The Luma adapter is written against the published v1 description
  (`https://public-api.luma.com/openapi.json`) and tested the same way, but
  **has not been run against a live Luma Plus calendar**. Verify the guest
  fields on first real use. Note that API access needs Luma Plus, so for
  most groups this remains the paid option and step 1 remains the main path.
- The Ticket Tailor adapter is written against the v1 documentation and
  tested the same way, but **has not been run against a live box office**.
  Verify the ticket-type fields on first real use, and two things in
  particular: `waitlist_active` goes out form-encoded as the four characters
  `false` on the reading that the field is a string enum, and if it is really a
  boolean then every truthy check at the far end reads that as *on* — one line
  in `_waitlist` either way. And `event_series_id` is used as the filter on
  `/v1/issued_tickets`; if that is the wrong parameter name and unknown ones are
  ignored, the read returns the whole box office and other events' attendees
  would merge into this one.
- The Action Network adapter is written against the v2 documentation and
  tested the same way, but **has not been run against a live API key**.
  Verify the attendance statuses on first real use. API access needs partner
  status. A person the API won't give up is no longer cached as empty: the
  RSVP is kept nameless for that pass and filled in on the next fetch.
- Not yet built: Meetup, atproto publishing, pushing sign-ups back into
  Action Network, evidence export, OAuth. Their capabilities are declared so
  the interface can be honest about what is coming; selecting one today gets
  you a typed-in link.

## Interop

Turnout shares a record shape with CultureBlocs and nothing else — no shared
library, no shared database, no dependency in either direction. When atproto
publishing lands (step 4) an event becomes a
`community.lexicon.calendar.event` in the group's own repository, which a
`com.cultureblocs.bead` can reference afterwards.

That interop stays **strictly optional**. A tenants' union must be able to
run Turnout end to end without knowing CultureBlocs exists.

## Licence

Turnout is free software, licensed under the **GNU Affero General Public
License v3.0 or later** (`AGPL-3.0-or-later`). The full text is in
[`LICENSE`](LICENSE).

In short, you can use it, change it and share it. If you share a changed copy,
or let people use a changed copy over a network, you must offer them its
source under the same licence. The "over a network" part is why this is the
Affero licence rather than the plain GPL: Turnout may gain an optional hosted
part, and a group that improves that should be able to get the improvements
back.

The libraries Turnout ships with are under permissive or weak-copyleft
licences (MIT, BSD, Apache-2.0, MPL-2.0, LGPL), all of which can be
distributed under AGPL-3.0.
