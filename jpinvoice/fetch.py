"""Gets one PDF from a public link. Standard library only.

- http and https on the usual ports. Every address, also after a redirect, must be a public one: links into private networks are refused.
- The connection goes to the very address that was checked. No cookie, token or key is ever sent.
"""
import http.client
import ipaddress
import re
import socket
import ssl
import time
from urllib.parse import parse_qs, quote, urljoin, urlsplit

MAX_BYTES = 15_000_000
LIMIT_S = 60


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


def direct(url):
    """Share links of Google Drive and Dropbox open a preview page. The same file has a download address."""
    p = urlsplit(url)
    host = (p.hostname or "").lower()
    if host == "drive.google.com":
        m = re.match(r"/file/d/([\w-]+)", p.path)
        fid = m[1] if m else (parse_qs(p.query).get("id") or [None])[0]
        if fid:
            return f"https://drive.google.com/uc?export=download&id={fid}"
    if host in ("www.dropbox.com", "dropbox.com"):
        return re.sub(r"([?&])dl=0", r"\1dl=1", url) if "dl=0" in url else url
    return url


def get(url, address=public_address):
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
