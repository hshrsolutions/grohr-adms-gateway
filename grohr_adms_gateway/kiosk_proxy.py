"""Kiosk proxy: lets old kiosk screens on the customer LAN reach the GroSuite Smart Access Display lite kiosk.

Windows Embedded CE 6.0 thin clients (e.g. N380) speak TLS 1.0 at most and no SNI, so they cannot open the
cloud site. The screen opens http://<gateway>:<port>/ ; this module forwards ONLY the lite kiosk paths to the
site over modern HTTPS and adds `X-AD-Lite-Proxy: 1` (the site then issues its cookies without `Secure`,
because the screen talks plain HTTP). Everything else answers 404. Only clients in `allow_cidrs` (default:
private networks) are served. When the site cannot be reached, the screen gets a small page that retries
on its own, so a kiosk never needs a person to recover from an internet outage."""

import ipaddress
import logging
import re
import time
from urllib.parse import urlparse

import httpx
from fastapi import Request
from fastapi.responses import HTMLResponse, PlainTextResponse, RedirectResponse, Response

log = logging.getLogger("grohr_adms.kiosk")

ALLOWED = re.compile(
    r"^/(kiosk-lite/?"
    r"|api/method/grosuite_access_display\.api\.lite\.[a-z_]+"
    r"|assets/grosuite_access_display/kiosk/assets/assets/sounds/[A-Za-z0-9_-]+\.wav)$")
SECURE_ATTR = re.compile(r";\s*Secure(?=;|$)", re.I)
FWD_REQ = ("cookie", "content-type", "user-agent", "accept", "accept-language")
FWD_RESP = ("content-type", "cache-control", "expires", "pragma", "content-disposition")
OFFLINE = """<!DOCTYPE HTML PUBLIC "-//W3C//DTD HTML 4.01 Transitional//EN">
<html><head><meta http-equiv="Content-Type" content="text/html; charset=utf-8">
<meta http-equiv="refresh" content="10;URL=/kiosk-lite"><title>Smart Access Display</title></head>
<body style="margin:0;background:#0F6E66;font-family:Tahoma,Arial,sans-serif">
<table width="100%" height="90%" cellpadding="20" border="0"><tr><td align="center" valign="middle">
<div style="color:#FFFFFF;font-size:44px;font-weight:bold">Connecting to the server&hellip;</div>
<div style="color:#CFE8E5;font-size:26px;padding-top:14px">Punches are still recorded. This screen will come back by itself.</div>
</td></tr></table></body></html>"""


class KioskProxy:
    def __init__(self, cfg, transport: httpx.AsyncBaseTransport | None = None):
        self.cfg = cfg
        self.upstream = cfg.kiosk_upstream
        self.origin = "{0.scheme}://{0.netloc}".format(urlparse(self.upstream))
        self.nets = [ipaddress.ip_network(c, strict=False) for c in cfg.kiosk_proxy.allow_cidrs]
        self.client = httpx.AsyncClient(base_url=self.upstream, timeout=cfg.kiosk_proxy.timeout_s,
                                        follow_redirects=False, verify=cfg.tls_verify, transport=transport,
                                        headers={"X-AD-Lite-Proxy": "1"})
        self.stats = {"requests": 0, "upstream_errors": 0, "denied": 0, "last_error": None, "last_ok": None}

    def allowed_client(self, request: Request) -> bool:
        host = request.client.host if request.client else ""
        try:
            ip = ipaddress.ip_address(host)
        except ValueError:
            return host == "testclient"          # FastAPI TestClient
        return any(ip in n for n in self.nets)

    async def handle(self, request: Request, path: str) -> Response:
        if not self.allowed_client(request):
            self.stats["denied"] += 1
            return PlainTextResponse("Forbidden\n", status_code=403)
        if not ALLOWED.match(path):
            return PlainTextResponse("Not found\n", status_code=404)
        self.stats["requests"] += 1
        headers = {k: v for k, v in request.headers.items() if k.lower() in FWD_REQ}
        headers["X-Forwarded-For"] = request.client.host if request.client else ""
        body = await request.body() if request.method in ("POST", "PUT") else None
        if body is not None and len(body) > 64 * 1024:
            return PlainTextResponse("Too large\n", status_code=413)
        try:
            r = await self.client.request(request.method, path, params=request.query_params, content=body,
                                          headers=headers)
        except httpx.HTTPError as e:
            self.stats["upstream_errors"] += 1
            self.stats["last_error"] = f"{time.strftime('%Y-%m-%d %H:%M:%S')} {type(e).__name__}: {e}"[:300]
            log.warning("kiosk upstream unreachable: %s", e)
            return self.offline(path)
        if r.status_code >= 502:
            self.stats["upstream_errors"] += 1
            self.stats["last_error"] = f"{time.strftime('%Y-%m-%d %H:%M:%S')} upstream {r.status_code}"
            return self.offline(path)
        self.stats["last_ok"] = time.strftime("%Y-%m-%d %H:%M:%S")
        out = Response(content=r.content, status_code=r.status_code)
        for k in FWD_RESP:
            if k in r.headers:
                out.headers[k] = r.headers[k]
        loc = r.headers.get("location")
        if loc:
            if loc.startswith(self.origin):
                loc = loc[len(self.origin):] or "/"
            out.headers["location"] = loc
        for c in r.headers.get_list("set-cookie"):
            # The screen talks plain HTTP to us: a Secure cookie would never come back. The site already drops
            # Secure for X-AD-Lite-Proxy requests; strip it here too so older site versions work.
            out.headers.append("set-cookie", SECURE_ATTR.sub("", c))
        return out

    def offline(self, path: str) -> Response:
        if path.startswith("/api/"):
            # the page's change-check: answer "offline" so it keeps polling quietly
            return Response('{"message":"offline"}', media_type="application/json", status_code=200)
        return HTMLResponse(OFFLINE, status_code=503)

    def root(self, request: Request) -> Response:
        if not self.allowed_client(request):
            self.stats["denied"] += 1
            return PlainTextResponse("Forbidden\n", status_code=403)
        return RedirectResponse("/kiosk-lite", status_code=302)

    async def aclose(self):
        await self.client.aclose()
