"""Starts the portal.

With PORTAL_TLS_CERT and PORTAL_TLS_KEY set, the portal is served over HTTPS on
PORTAL_HTTPS_PORT (8443), and port 8000 only redirects to it, except /health,
which carries no data and is used by Docker and the operations scripts.
Without them, the portal is served over HTTP on port 8000 as before.
"""

import asyncio
import os
import re
import ssl

import uvicorn

CERT = os.getenv("PORTAL_TLS_CERT", "")
KEY = os.getenv("PORTAL_TLS_KEY", "")
HTTPS_PORT = int(os.getenv("PORTAL_HTTPS_PORT", "8443"))
HOST_PATTERN = re.compile(r"^[A-Za-z0-9.-]+$|^\[[0-9A-Fa-f:]+\]$")


async def redirect(scope, receive, send):
    """Plain HTTP: answer /health, send everything else to HTTPS."""
    if scope["type"] != "http":
        return
    path = scope.get("path", "/")
    if path == "/health":
        from main import health  # Same check as on HTTPS.

        try:
            await asyncio.get_running_loop().run_in_executor(None, health)
            status, body = 200, b'{"status":"ok","database":"postgresql"}'
        except Exception:
            status, body = 503, b'{"detail":"Database unavailable"}'
        await send(
            {
                "type": "http.response.start",
                "status": status,
                "headers": [(b"content-type", b"application/json"), (b"cache-control", b"no-store")],
            }
        )
        await send({"type": "http.response.body", "body": body})
        return
    # Keep the name the user typed, without its port; anything unusual becomes localhost.
    host = dict(scope.get("headers") or []).get(b"host", b"localhost").decode("latin-1")
    host = host.split("]")[0] + "]" if host.startswith("[") else host.split(":")[0]
    if not HOST_PATTERN.match(host):
        host = "localhost"
    query = scope.get("query_string", b"").decode("latin-1")
    location = f"https://{host}:{HTTPS_PORT}{path}" + (f"?{query}" if query else "")
    await send(
        {
            "type": "http.response.start",
            "status": 308,
            "headers": [(b"location", location.encode("latin-1")), (b"content-length", b"0")],
        }
    )
    await send({"type": "http.response.body", "body": b""})


async def main():
    if not (CERT and KEY):
        await uvicorn.Server(uvicorn.Config("main:app", host="0.0.0.0", port=8000, proxy_headers=False)).serve()
        return
    secure = uvicorn.Config(
        "main:app",
        host="0.0.0.0",
        port=HTTPS_PORT,
        ssl_certfile=CERT,
        ssl_keyfile=KEY,
        ssl_version=ssl.PROTOCOL_TLS_SERVER,
        ssl_ciphers="ECDHE+AESGCM:ECDHE+CHACHA20",
        proxy_headers=False,
    )
    plain = uvicorn.Config(redirect, host="0.0.0.0", port=8000, proxy_headers=False, log_level="warning")
    servers = [uvicorn.Server(secure), uvicorn.Server(plain)]
    await asyncio.gather(*(server.serve() for server in servers))


if __name__ == "__main__":
    asyncio.run(main())
