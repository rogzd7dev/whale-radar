"""Injectable read-only transport layer.

Transport signature: transport(method, url, params=None, json_body=None) -> (status:int, payload)
- The default implementation is based on urllib and is only used for public
  read-only query endpoints.
- This project has no signing/order-placement transport path at all:
  Polymarket uses GET only; the Hyperliquid Info API is the official
  read-only query interface (queries carried in POST bodies, no signing,
  no action endpoints), and the client layer additionally enforces a
  query-type allowlist.
Unit tests inject a mock transport and never issue real network requests.
"""
from __future__ import annotations

import json as _json
import urllib.parse
import urllib.request


class TransportError(Exception):
    pass


def urllib_transport(method: str, url: str, params=None, json_body=None, timeout: int = 15):
    if params:
        url = url + "?" + urllib.parse.urlencode(params)
    data = None
    headers = {"Accept": "application/json", "User-Agent": "whale-radar/0.1 (read-only)"}
    if json_body is not None:
        data = _json.dumps(json_body).encode("utf-8")
        headers["Content-Type"] = "application/json"
    req = urllib.request.Request(url, data=data, headers=headers, method=method.upper())
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            body = resp.read().decode("utf-8")
            return resp.status, (_json.loads(body) if body else None)
    except urllib.error.HTTPError as e:  # type: ignore[attr-defined]
        body = e.read().decode("utf-8", "replace")
        try:
            payload = _json.loads(body) if body else None
        except ValueError:
            payload = body
        return e.code, payload
    except Exception as e:  # Network-layer errors are wrapped uniformly
        raise TransportError(str(e)) from e


def require_ok(status: int, payload, what: str):
    if status != 200:
        raise TransportError(f"{what} HTTP {status}: {str(payload)[:200]}")
    return payload
