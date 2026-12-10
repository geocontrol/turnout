"""Entry point for the packaged app and for `python -m turnout`.

Briefcase runs this module. It does not set `sys.frozen` (it is a packager,
not a freezer), so this is where the app learns it is the packaged one:
without TURNOUT_FROZEN, `paths.data_dir()` falls back to ./data under the
working directory, which for a double-clicked macOS app is `/`. Set before
anything from Turnout is imported, so every module sees the same answer.

`setdefault`, so the packaged-artifact tests can still point it elsewhere.
"""

import os

os.environ.setdefault("TURNOUT_FROZEN", "1")

from turnout.desktop import main  # noqa: E402

if __name__ == "__main__":
    raise SystemExit(main())
