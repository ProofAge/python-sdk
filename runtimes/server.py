"""A local ProofAge look-alike for the runtime checks: standard library only.

It re-checks every signature with code of its own (not the SDK's), the way the app's middleware
does, so a runtime that mangles a body, a query or a header is caught here. A `GET
/v1/verifications/<id>` answers a valid verification whose `id` is the one asked for; a client
that is handed somebody else's response sees the wrong id.
"""

from __future__ import annotations

import hashlib
import hmac
import json
import threading
from email.parser import BytesParser
from email.policy import HTTP
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qsl, quote, urlsplit

API_KEY = "pk_test_runtime"
SECRET = "sk_test_runtime_secret"
NOW = "2026-12-06T10:00:00+00:00"


def _enc(value: str) -> str:
    return quote(value, safe="~")


def _canonical_query(raw: str) -> str:
    if not raw:
        return ""
    pairs = sorted(parse_qsl(raw, keep_blank_values=True))
    return "?" + "&".join(f"{_enc(k)}={_enc(v)}" for k, v in pairs)


def _multipart(content_type: str, body: bytes) -> tuple[dict[str, str], list[bytes]]:
    message = BytesParser(policy=HTTP).parsebytes(
        b"Content-Type: " + content_type.encode() + b"\r\n\r\n" + body
    )
    fields: dict[str, str] = {}
    files: list[bytes] = []
    for part in message.iter_parts():
        name = part.get_param("name", header="content-disposition")
        if part.get_filename():
            files.append(part.get_payload(decode=True))
        else:
            fields[str(name)] = part.get_content()
    return fields, files


class Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def log_message(self, *args: object) -> None:
        pass

    def _reply(self, status: int, payload: dict) -> None:
        raw = json.dumps(payload).encode()
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(raw)))
        self.end_headers()
        self.wfile.write(raw)

    def _handle(self) -> None:
        length = int(self.headers.get("Content-Length") or 0)
        body = self.rfile.read(length) if length else b""
        parts = urlsplit(self.path)
        timestamp = self.headers.get("X-Timestamp", "")
        if self.headers.get("X-API-Key") != API_KEY or not self.headers.get("X-ProofAge-Sdk"):
            return self._reply(401, {"message": "bad key or missing sdk header"})
        content_type = self.headers.get("Content-Type", "")
        if content_type.startswith("multipart/form-data"):
            fields, files = _multipart(content_type, body)
            digests = sorted(hashlib.sha256(f).hexdigest() for f in files)
            query = "&".join(f"{_enc(k)}={_enc(v)}" for k, v in sorted(fields.items()))
            canonical = f"{self.command}{parts.path}\n{query}\n{','.join(digests)}"
        else:
            canonical = f"{self.command}{parts.path}{_canonical_query(parts.query)}"
            canonical += body.decode()
        expected = hmac.new(
            SECRET.encode(), f"{timestamp}.{canonical}".encode(), hashlib.sha256
        ).hexdigest()
        if not hmac.compare_digest(expected, self.headers.get("X-HMAC-Signature", "")):
            return self._reply(401, {"message": "bad signature", "code": "INVALID_SIGNATURE"})
        segments = parts.path.strip("/").split("/")
        if self.command == "GET" and segments[-1].startswith("flaky-"):
            # The first request for an id fails, the retry works: proves a retry sleeps.
            seen = self.server.__dict__.setdefault("seen", set())
            if segments[-1] not in seen:
                seen.add(segments[-1])
                return self._reply(503, {"message": "try again"})
        if self.command == "GET" and segments == ["v1", "verifications"]:
            return self._reply(200, {"data": [verification("listed-1")], "next_cursor": None})
        if self.command == "GET" and segments[:2] == ["v1", "verifications"] and len(segments) == 3:
            return self._reply(200, verification(segments[2]))
        if self.command == "POST" and segments[-1] == "media":
            return self._reply(201, {"ok": True, "bytes": len(files[0])})
        if self.command == "POST" and segments == ["v1", "verifications"]:
            return self._reply(201, {**verification("created-1"), "url": "https://v.test/x"})
        self._reply(404, {"message": "not found"})

    do_GET = do_POST = do_DELETE = _handle


def verification(identifier: str) -> dict:
    return {
        "id": identifier,
        "external_id": None,
        "external_metadata": None,
        "redirect_url": None,
        "status": "pending",
        "reason": None,
        "duplicate_check": {"checked": False, "duplicate_count": 0, "duplicates": []},
        "erasure": None,
        "consent_accepted_at": None,
        "created_at": NOW,
        "updated_at": NOW,
    }


def start(port: int = 0, host: str = "127.0.0.1") -> ThreadingHTTPServer:
    server = ThreadingHTTPServer((host, port), Handler)
    server.daemon_threads = True
    threading.Thread(target=server.serve_forever, daemon=True).start()
    return server


if __name__ == "__main__":
    import sys

    chosen = start(int(sys.argv[1]) if len(sys.argv) > 1 else 0, "0.0.0.0")
    print(chosen.server_address[1], flush=True)
    threading.Event().wait()
