"""HTTP transport on 127.0.0.1: strict framing and the checks that come before every route (contract, section 4)."""
import hmac
import json
import re
import socket
import threading
import time

from . import CONTRACT, Refused, router
from .control import Listener, receive

HEADER_LIMIT, LINE_LIMIT, BODY_LIMIT, DEADLINE = 16 * 1024, 8 * 1024, 256 * 1024, 5
MAX_REQUESTS, MAX_CONNECTIONS = 8, 32
ORIGINS = ("t3code://app", "t3code-dev://app")
ALLOWED_HEADERS = ("authorization", "content-type", "x-yoyo-lease")
SINGLE = ("host", "origin", "content-length", *ALLOWED_HEADERS)
_LINE = re.compile(rb"([A-Z]{1,16}) (/[!-~]*) HTTP/1\.[01]")
_FIELD = re.compile(rb"([!#$%&'*+.^_`|~0-9A-Za-z-]+):[ \t]*(.*?)[ \t]*")
_REASONS = {200: "OK", 204: "No Content"}


class Request:
    """One request whose framing is valid."""

    def __init__(self, method, target, headers, rest):
        self.method, self.headers, self.rest = method, headers, rest
        self.path, _, self.query = target.partition("?")

    def one(self, name):
        return self.headers.get(name, "")


def _bad(message):
    raise Refused("bad_request", message)


def parse_head(head, rest=b""):
    line, *fields = head.split(b"\r\n")
    if len(line) > LINE_LIMIT or len(head) - len(line) > HEADER_LIMIT:
        _bad("The headers are too long.")
    first, headers = _LINE.fullmatch(line), {}
    if not first:
        _bad("Invalid request line.")
    for field in fields:
        found = _FIELD.fullmatch(field)
        if not found or re.search(rb"[\x00-\x08\x0a-\x1f\x7f]", found[2]):
            _bad("Invalid header.")
        name = found[1].decode("ascii").lower()
        if name == "transfer-encoding" or name in SINGLE and name in headers:
            _bad("A header is repeated or not supported.")
        headers[name] = found[2].decode("latin-1")
    length = headers.get("content-length", "0")
    if not re.fullmatch(r"[0-9]{1,15}", length):
        _bad("Invalid length.")
    if first[1] == b"GET" and (int(length) or rest) or len(rest) > int(length):
        _bad("Unexpected body.")
    return Request(first[1].decode("ascii"), first[2].decode("ascii"), headers, rest)


def _receive(connection, *args):
    try:
        return receive(connection, DEADLINE, *args)
    except ValueError as exc:
        _bad(str(exc))


def read_body(connection, request):
    """The decoded object of a POST body."""
    if not re.fullmatch(r"application/json(\s*;\s*charset=\"?utf-8\"?)?", request.one("content-type"), re.I):
        raise Refused("unsupported_media_type")
    length = int(request.headers.get("content-length", "0"))
    if length > BODY_LIMIT:
        raise Refused("too_large")
    data = _receive(connection, BODY_LIMIT, lambda data: len(data) >= length, request.rest)
    if len(data) > length:
        _bad("Unexpected data after the body.")
    return router.decode_body(data)


class Server(Listener):
    def __init__(self, service, dev_origins=()):
        self.service, self.origins = service, (*ORIGINS, *dev_origins)
        listener = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        listener.bind(("127.0.0.1", 0))
        listener.listen(64)
        super().__init__(listener, MAX_CONNECTIONS)
        self.port, self.admitted = listener.getsockname()[1], 0
        self.requests = threading.BoundedSemaphore(MAX_REQUESTS)

    def answer(self, connection):
        request = None
        try:
            head, _, rest = _receive(connection, HEADER_LIMIT + LINE_LIMIT,
                                     lambda data: b"\r\n\r\n" in data).partition(b"\r\n\r\n")
            request = parse_head(head, rest)
            status, reply = self._answer(connection, request)
        except Refused as exc:
            status, reply = router.refusal(None, exc)
        self._send(connection, request, status, reply)

    def _answer(self, connection, request):
        service = self.service
        if request.one("host") != f"127.0.0.1:{self.port}":
            raise Refused("host_refused")
        if request.one("origin") not in self.origins:
            raise Refused("origin_refused")
        if request.method == "OPTIONS":
            wanted = [name.strip().lower() for name in request.one("access-control-request-headers").split(",")]
            if request.one("access-control-request-method") not in ("GET", "POST") or any(
                    name and name not in ALLOWED_HEADERS for name in wanted):
                raise Refused("preflight_refused")
            return 204, None
        scheme, _, bearer = request.one("authorization").partition(" ")
        if scheme != "Bearer" or not hmac.compare_digest(bearer.encode("latin-1"), service.bearer.encode()):
            raise Refused("unauthorized")
        lease = None
        if not (request.method == "GET" and request.path == "/v1/health"):
            lease = service.gate.find(request.one("x-yoyo-lease"))
            service.touch()
            if lease.contract != CONTRACT:
                raise Refused("contract_unsupported")
        if not self.requests.acquire(blocking=False):
            return router.refusal(service, Refused("capacity"))
        try:
            with self.counted("admitted"):
                return router.answer(service, lease, request, lambda: read_body(connection, request))
        finally:
            if lease:
                service.touch()
            self.requests.release()

    def _send(self, connection, request, status, reply):
        body = b"" if reply is None else json.dumps(reply, ensure_ascii=False).encode("utf-8", "replace")
        lines = [f"HTTP/1.1 {status} {_REASONS.get(status, 'Refused')}", "Vary: Origin", "Cache-Control: no-store",
                 "X-Content-Type-Options: nosniff", "Connection: close"]
        origin = request.one("origin") if request else ""
        if origin in self.origins:
            lines.append(f"Access-Control-Allow-Origin: {origin}")
        if status == 204:
            lines += ["Access-Control-Allow-Methods: GET, POST",
                      f"Access-Control-Allow-Headers: {', '.join(ALLOWED_HEADERS)}"]
        else:
            lines += ["Content-Type: application/json; charset=utf-8", f"Content-Length: {len(body)}"]
        connection.settimeout(DEADLINE)
        connection.sendall("\r\n".join([*lines, "", ""]).encode("latin-1") + body)
        connection.shutdown(socket.SHUT_WR)
        # A close with unread input would reset the connection and could destroy the reply on its way.
        connection.settimeout(0.2)
        deadline = time.monotonic() + 1
        while connection.recv(65536) and time.monotonic() < deadline:
            pass
