"""Outgoing HTTP to addresses other people chose (webhook subscriptions).

A webhook URL is an instruction to make our server call something, so it may only reach the public
internet. check_url() refuses what can be refused from the text alone; LiveWebhooks resolves the name at
delivery, refuses it if any address is private, and connects to the address it checked (so the name can't
change between the check and the call). Redirects are not followed."""
import http.client
import ipaddress
import socket
import ssl
from urllib.parse import urlsplit

from .adapters import Live
from .jobs import Permanent

PORTS = (443, 8443)
LOCAL_NAMES = (".localhost", ".local", ".internal", ".lan", ".home.arpa")


class Refused(Permanent, ValueError):
    """The address isn't one this service may call."""


def public_ip(text):
    ip = ipaddress.ip_address(text.split("%")[0])
    inner = getattr(ip, "ipv4_mapped", None) or getattr(ip, "sixtofour", None)
    if ip.version == 6 and ip in ipaddress.ip_network("64:ff9b::/96"):
        inner = ipaddress.ip_address(int(ip) & 0xFFFFFFFF)
    if inner is not None:
        return public_ip(str(inner))
    return ip.is_global and not ip.is_multicast and not ip.is_reserved


def check_url(url):
    """(host, port, path) of a URL that may be called, or Refused with the reason."""
    if not isinstance(url, str) or len(url) > 500 or any(ord(c) <= 32 or ord(c) == 127 for c in url):
        raise Refused("not a valid URL")
    try:
        u = urlsplit(url)
        host, port = (u.hostname or "").rstrip("."), u.port or 443
    except ValueError:
        raise Refused("not a valid URL")
    if u.scheme != "https":
        raise Refused("webhook URLs must use https")
    if u.username is not None or u.password is not None:
        raise Refused("webhook URLs can't carry a user name or password")
    if port not in PORTS:
        raise Refused(f"webhook URLs must use port {' or '.join(map(str, PORTS))}")
    try:
        ok = public_ip(host)
    except ValueError:  # a name, not an address
        ok = "." in host and not host.endswith(LOCAL_NAMES) and not host.rsplit(".", 1)[1].isdigit()
    if not ok:
        raise Refused("webhook URLs must point at a public address")
    return host, port, (u.path or "/") + (f"?{u.query}" if u.query else "")


def resolve(host, port):
    return sorted({a[4][0] for a in socket.getaddrinfo(host, port, type=socket.SOCK_STREAM)})


def open_tls(ip, port, host, timeout):
    raw = socket.create_connection((ip, port), timeout=timeout)
    try:
        return ssl.create_default_context().wrap_socket(raw, server_hostname=host)
    except BaseException:
        raw.close()
        raise


class LiveWebhooks(Live):
    """POSTs a signed event to a subscriber. Used when PRODUCT_LIVE=1."""
    TIMEOUT = 10

    def __init__(self, name, env=(), resolve=resolve, open_socket=open_tls):
        super().__init__(name, env)
        self.resolve, self.open_socket = resolve, open_socket

    def request(self, op, url=None, body="", headers=None, **kw):
        host, port, path = check_url(url)
        try:
            ips = self.resolve(host, port)
        except socket.gaierror as e:
            raise ConnectionError(f"{host}: {e}")
        if not ips or not all(public_ip(ip) for ip in ips):
            raise Refused(f"{host} resolves to a private address")
        conn = http.client.HTTPConnection(host, port, timeout=self.TIMEOUT)
        try:
            conn.sock = self.open_socket(ips[0], port, host, self.TIMEOUT)
            conn.request("POST", path, body=body.encode(), headers={"Content-Type": "application/json", "User-Agent": "Lantern-Webhooks", **(headers or {})})
            status = conn.getresponse().status
        except (OSError, http.client.HTTPException) as e:
            raise ConnectionError(f"{host}: {type(e).__name__}")
        finally:
            conn.close()
        if 200 <= status < 300:
            return {"ok": True, "status": status}
        if status in (408, 425, 429) or status >= 500:
            raise ConnectionError(f"{host} answered {status}")
        raise Permanent(f"{host} answered {status}")
