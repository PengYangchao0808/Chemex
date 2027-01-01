"""Shared in-process HTTP request helper for workbench tests."""
from __future__ import annotations

import json


def _request(server, method, path, body=None, headers=None):
    """Exercise HTTP parsing and responses without requiring a socket client."""
    from io import BytesIO
    from types import SimpleNamespace

    data = body if isinstance(body, bytes) else (
        (body if isinstance(body, str) else json.dumps(body)).encode() if body is not None else b"")
    fields = {"Origin": f"http://127.0.0.1:{server.server_port}", "Host": f"127.0.0.1:{server.server_port}", "Content-Type": "application/json",
              "Content-Length": len(data), **(headers or {})}
    head = f"{method} {path} HTTP/1.1\r\n" + "".join(f"{k}: {v}\r\n" for k, v in fields.items())
    stream, reply = BytesIO(head.encode() + b"\r\n" + data), BytesIO()
    req = SimpleNamespace(makefile=lambda *args: stream, sendall=reply.write)
    server.RequestHandlerClass(req, ("127.0.0.1", 0), server)
    header_block, raw = reply.getvalue().split(b"\r\n\r\n", 1)
    lines = header_block.decode().splitlines()
    headers_text = next((x.split(": ", 1)[1] for x in lines if x.startswith("Content-Type:")), "")
    return int(lines[0].split()[1]), raw, headers_text
