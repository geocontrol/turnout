"""The guard that makes a local server safe to run.

Binding to 127.0.0.1 stops other machines reaching Turnout. It does nothing
about the organiser's own browser, which will happily send requests to
127.0.0.1 on behalf of any page they happen to be reading — and Turnout
authenticates HTML forms with cookies, so those requests would arrive
authenticated. The database holds live platform API keys and the names and
email addresses of everyone who signed up.

Three checks, in order:

  1. **The Host header must be ours.** A name somebody else controls that
     resolves to 127.0.0.1 — DNS rebinding — is how a page reaches a local
     server the browser's same-origin rules would otherwise keep it away from.
  2. **An unsafe method must not have come from another site.** `Origin` and
     `Sec-Fetch-Site` are what a browser tells us about who sent the request.
  3. **The caller must hold this install's token**, when one is set. This is
     for desktop mode, where the token is generated per install and handed to
     the browser by the launcher; other software on the same machine can reach
     127.0.0.1 too.

What this is not: a replacement for the organiser token on the routes
themselves. `require_organiser` still decides who may act. This decides
whether the request is one the browser should have been allowed to make at
all, which is a different question and has to be answered first.
"""

from __future__ import annotations

import os
import secrets
from urllib.parse import urlparse

from starlette.middleware.base import BaseHTTPMiddleware
from starlette.requests import Request
from starlette.responses import PlainTextResponse, Response

SAFE_METHODS = {"GET", "HEAD", "OPTIONS"}

#: Routes that must work without the token. The public link list is printed on
#: leaflets and does not get to be private; `/app/enter` is how a browser is
#: given the token in the first place, so requiring it there locks everybody
#: out; `/healthz` is how a supervisor knows the process is alive.
#:
#: Exact paths and genuine prefixes are kept apart. Matching `/app/enter` as a
#: prefix would also wave through `/app/enterprise`, or anything else that
#: one day happens to start the same way.
PUBLIC_PATHS = ("/healthz", "/app/enter")
PUBLIC_PREFIXES = ("/l/",)

#: What a browser says about a request it generated itself rather than on
#: behalf of another site. `none` is a typed-in address or a bookmark.
SAME_SITE = {"same-origin", "same-site", "none"}


def allowed_hosts(port: int) -> set[str]:
    """The only Host values this server will answer to.

    The bare names are included for port 80 only, because that is the one case
    where a browser omits the port from the header. Accepting them always would
    hand back the rebinding protection this exists for.
    """
    hosts = {f"127.0.0.1:{port}", f"localhost:{port}", f"[::1]:{port}"}
    if port == 80:
        hosts |= {"127.0.0.1", "localhost", "[::1]"}
    return hosts


def configured_hosts(port: int) -> set[str]:
    """Allowed hosts, plus anything the deployment adds.

    A reverse proxy in front of Turnout passes its own name through, and no
    amount of guessing here will find it. `TURNOUT_HOSTS` is how a deployment
    says what it answers to — comma separated, host:port as the browser sends
    it.
    """
    extra = {h.strip().lower() for h in
             (os.environ.get("TURNOUT_HOSTS") or "").split(",") if h.strip()}
    return allowed_hosts(port) | extra


class LocalGuard(BaseHTTPMiddleware):
    """Host, cross-site and token checks for a server on localhost."""

    def __init__(self, app, port: int, token: str | None = None,
                 hosts: set[str] | None = None) -> None:
        super().__init__(app)
        self.port = port
        self.hosts = hosts if hosts is not None else configured_hosts(port)
        self.token = token

    def _is_ours(self, origin: str | None) -> bool:
        """True when an Origin names this server.

        An opaque origin arrives as the literal string `null` — a sandboxed
        iframe, or a form posted from a `file://` page. It is nobody, so it is
        not us.
        """
        if not origin or origin == "null":
            return False
        return urlparse(origin).netloc.lower() in self.hosts

    def _bad_host(self, request: Request, host: str) -> Response:
        """Say nothing to a stranger, and something useful on this machine.

        A terse "bad host" is no use at all to somebody who has just started
        the server on another port and cannot tell a misconfiguration from a
        bug — which is most of the people who will ever see this.

        A loopback client address means the request came from this machine. That
        is usually the operator, but it is also where a rebinding page's request
        comes from, so this is not a trust decision: what it discloses is the
        port the caller already connected to and three names for localhost that
        anybody could have guessed. Everything actually worth keeping back — any
        name from TURNOUT_HOSTS, which is the only entry here that is not
        predictable — is left out for exactly that reason.
        """
        client = request.client.host if request.client else ""
        if client not in ("127.0.0.1", "::1", "localhost"):
            return PlainTextResponse("bad host", status_code=400)
        # Only the predictable names. Anything from TURNOUT_HOSTS is left out.
        plain = sorted(allowed_hosts(self.port))
        extra = len(self.hosts) - len(set(plain) & self.hosts)
        return PlainTextResponse(
            f"Turnout is not expecting the address {host!r}.\n\n"
            f"It answers to: {', '.join(plain)}"
            + (f" (and {extra} name(s) from TURNOUT_HOSTS)" if extra else "")
            + "\n\nIf you are serving on another port, set TURNOUT_PORT to "
            "match it.\nBehind a reverse proxy, name it in TURNOUT_HOSTS "
            "(comma separated).\n",
            status_code=400)

    async def dispatch(self, request: Request, call_next) -> Response:
        host = request.headers.get("host", "").lower()
        if host not in self.hosts:
            return self._bad_host(request, host)

        path = request.url.path
        public = path in PUBLIC_PATHS or path.startswith(PUBLIC_PREFIXES)

        if request.method not in SAFE_METHODS:
            origin = request.headers.get("origin")
            site = request.headers.get("sec-fetch-site")
            if origin is not None and not self._is_ours(origin):
                return PlainTextResponse("cross-site request refused",
                                         status_code=403)
            if site is not None and site not in SAME_SITE:
                return PlainTextResponse("cross-site request refused",
                                         status_code=403)
            # A request with neither header is let through. Every browser in
            # use sends Origin on a cross-origin form post, so what is left is
            # a script or a command line — which was never kept out by anything
            # here, and for which the organiser token is the answer. Saying so
            # beats implying a guarantee this cannot give.

        if self.token and not public:
            # Constant time: compared on every request, and `!=` leaks.
            supplied = request.cookies.get("turnout_local") or ""
            if not secrets.compare_digest(supplied, self.token):
                return PlainTextResponse(
                    "Open Turnout from its icon.", status_code=403)

        return await call_next(request)
