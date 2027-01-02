"""Gets one PDF from a public link. Standard library only.

- http and https on the usual ports. Every address, also after a redirect, must be a public one: links into private networks are refused.
- The connection goes to the very address that was checked. No cookie, token or key is ever sent.
"""
import base64
import http.client
import ipaddress
import posixpath
import re
import socket
import ssl
import time
from urllib.parse import quote, unquote, urljoin, urlsplit

MAX_BYTES = 15_000_000
LIMIT_S = 30


class CannotGet(ValueError):
    """The file could not be downloaded. The sentence says why and what to do."""


def public_address(host, port):
    try:
        found = socket.getaddrinfo(host, port, type=socket.SOCK_STREAM)
    except (OSError, UnicodeError):
        raise CannotGet("the link's host name was not found. Check the spelling.") from None
    for f in found:
        a = ipaddress.ip_address(f[4][0].split("%")[0])
        a = getattr(a, "ipv4_mapped", None) or a
        if (not a.is_global or a.is_multicast or getattr(a, "sixtofour", None) or getattr(a, "teredo", None)
                or a in ipaddress.ip_network("64:ff9b::/96")):
            raise CannotGet("the link points into a private network. Only public links can be read.")
    return found[0][4][0]


# Places whose robots.txt refuses automatic downloads, as (name, site, pattern for "/path?query").
REFUSED = (("Google Drive share links", "drive.google.com", r"/"), ("Google Drive share links", "drive.usercontent.google.com", r"/"),
           ("Google links other than Docs, Sheets and Slides", "docs.google.com", r"/(?!(document|spreadsheets|presentation)/)"),
           ("Dropbox share links", "dropbox.com", r"/(s|sh|scl|sc)(/|\?|$)"), ("Dropbox share links", "dropboxusercontent.com", r"/"),
           ("OneDrive share links", "onedrive.live.com", r"/(downloadaszip|.*authkey=)"),
           ("GitHub archive, release and raw page links", "github.com", r"/[^/?]+/[^/?]+/(raw|archive|tarball|zipball|releases/(latest/)?download)/"))


def refused(host, path, query=""):
    """What kind of address this is when its site refuses automatic downloads, else None."""
    host = host.lower().rstrip(".")
    path = posixpath.normpath("/" + unquote(path).lstrip("/")) + ("/" if path.endswith("/") else "")
    return next((name for name, d, where in REFUSED if (host == d or host.endswith("." + d)) and re.match(where, f"{path}?{query}", re.I | re.S)), None)


def direct(url):
    """A GitHub page that shows a file -> the file itself."""
    m = re.match(r"https?://github\.com/([^/]+/[^/]+)/blob/(.+)", url)
    return f"https://raw.githubusercontent.com/{m[1]}/{m[2]}" if m else url


def inline(url):
    """The bytes of data:application/pdf;base64,..."""
    try:
        data = base64.b64decode(re.sub(r"\s", "", url.split(",", 1)[1]), validate=True)
    except (IndexError, ValueError):
        raise CannotGet("the base64 data is broken.") from None
    if len(data) > MAX_BYTES:
        raise CannotGet(f"the file is over {MAX_BYTES // 1_000_000} MB.")
    return data


def get(url, address=public_address):
    if str(url).strip()[:5].lower() == "data:":
        return inline(str(url).strip())
    end = time.monotonic() + LIMIT_S
    try:
        url = direct(str(url).strip())
    except ValueError:
        raise CannotGet("this is not a usable link.") from None
    for _ in range(6):
        try:
            p = urlsplit(url)
            port = p.port or (443 if p.scheme == "https" else 80)
        except ValueError:
            raise CannotGet("this is not a usable link.") from None
        if p.scheme not in ("http", "https") or not p.hostname or p.username or p.password:
            raise CannotGet("give a full link that starts with https:// and has no user name or password in it.")
        if port not in (80, 443, 8080, 8443):
            raise CannotGet("only the usual web ports (80, 443, 8080, 8443) can be used.")
        name = refused(p.hostname, p.path, p.query)
        if name:
            raise CannotGet(f"{name} are not accepted: that site does not allow automatic downloads. Send the file as data:application/pdf;base64,... or use a direct link.")
        sock = None
        try:
            sock = socket.create_connection((address(p.hostname, port), port), timeout=20)
            if p.scheme == "https":
                sock = ssl.create_default_context().wrap_socket(sock, server_hostname=p.hostname)
            c = http.client.HTTPConnection(p.hostname, port, timeout=20)
            c.sock = sock
            path = quote(p.path or "/", safe="/%:@!$&'()*+,;=~-._") + ("?" + quote(p.query, safe="/%:@!$&'()*+,;=~-._?") if p.query else "")
            c.request("GET", path, headers={"User-Agent": "jp-invoice-check (+https://apify.com/nexus-tools/jp-invoice-check-apify)", "Accept": "application/pdf,*/*;q=0.5",
                                            "Accept-Encoding": "identity", "Connection": "close"})
            r = c.getresponse()
            if r.status in (301, 302, 303, 307, 308) and r.getheader("Location"):
                try:
                    url = urljoin(url, r.getheader("Location"))
                except ValueError:
                    raise CannotGet("the link was sent on to an address that cannot be used.") from None
                continue
            if r.status != 200:
                hint = " It needs a login or its time has run out." if r.status in (401, 403, 410) else " Nothing is at this address." if r.status == 404 else ""
                raise CannotGet(f"the site answered {r.status}.{hint}")
            data = b""
            while chunk := r.read(65536):
                data += chunk
                if len(data) > MAX_BYTES:
                    raise CannotGet(f"the file is over {MAX_BYTES // 1_000_000} MB.")
                if time.monotonic() > end:
                    raise CannotGet(f"the download took over {LIMIT_S} seconds.")
            return data
        except (OSError, http.client.HTTPException) as e:
            raise CannotGet(f"the site could not be reached ({type(e).__name__}).") from None
        finally:
            if sock:
                sock.close()
    raise CannotGet("the link was sent on too many times.")
