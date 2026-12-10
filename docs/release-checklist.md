# Release checklist

CI builds and tests every installer (`build.yml`), and a tag makes a **draft**
release (`release.yml`). What CI can't do is double-click an icon, read a
Gatekeeper or SmartScreen warning, or see whether a tray icon turns up. That's
this list. Nothing is public until the draft is published, so work through it
first.

## Before tagging

- [ ] `__version__` in `turnout/__init__.py` bumped. `version` in
      `pyproject.toml` matches (`tests/test_packaging_config.py` checks).
- [ ] `CHANGELOG` has a section for the new version. Its first bullet becomes
      the update notice and the release notes, so write it for organisers.
- [ ] The `build` workflow is green on `main`, all three platforms, including
      **Test the built app**.
- [ ] Tag the merged commit on `main`: `git tag -a vX.Y.Z -m "..."` then
      `git push origin vX.Y.Z`. The release workflow refuses a tag that doesn't
      match `__version__`.

## The draft release

- [ ] It has a `.dmg`, an `.msi`, a `.deb` and `latest.json`.
- [ ] `latest.json` has the new `version`, and its `url` is the release page.
- [ ] The release notes read sensibly to someone who isn't a developer.

## On a clean machine, for each of macOS, Windows and Ubuntu 24.04

Use a computer, user account or virtual machine that has never run Turnout.

- [ ] Download the installer from the draft release.
- [ ] **Write down exactly what the system warns**, word for word, and take a
      screenshot. Check `docs/installing.md` says the same thing. If it
      doesn't, fix the guide before publishing. A paraphrased security
      warning is how people get stuck.
- [ ] Install it by following `docs/installing.md` and nothing else.
- [ ] Launch from the icon: a browser tab opens on Turnout. The address bar
      shows no `?k=` token once the page has loaded.
- [ ] The tray or menu bar icon appears, with **Open Turnout**, **Reveal log**
      and **Quit Turnout**. On Ubuntu, note whether it appeared.
- [ ] Create an event with a capacity, and add one platform.
- [ ] **This computer → Back up now**, with the platform-access box unticked.
      The `.zip` appears in the `backups` folder. It contains the event and
      no saved access.
- [ ] Quit from the tray (or from **This computer → Quit Turnout**). The
      process has gone.
- [ ] Launch again: the event is still there.
- [ ] Launch a second time while it's running: a new tab opens, not a second
      Turnout.
- [ ] Uninstall as `docs/installing.md` says. Note what's left behind: the
      data folder should be, and nothing else.

## Upgrade, the one people skip

From the second release onwards:

- [ ] Install the **previous** release.
- [ ] Create an event, a channel and a sign-up.
- [ ] Install the new release over the top, without uninstalling.
- [ ] Launch: the event, channel and sign-up are all still there.
- [ ] Check `turnout.log` (**Reveal log**) for migration errors.
      `db._migrate()` runs at startup, so every schema change makes this path
      matter more.

## Publish

- [ ] Publish the draft on GitHub. This is the moment it becomes public and
      every installed copy's update check can see it.
- [ ] `https://github.com/geocontrol/turnout/releases/latest/download/latest.json`
      now returns the new version.
- [ ] An older install shows the update notice (within a day, or on restart).
