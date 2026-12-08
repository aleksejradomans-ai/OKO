"""ollama_probe.py -- B35 part 8 (review Q5 of parts 4-5): ONE fast Ollama check shared by the daily report and the
TOLK "model not loaded" path. Network: only http://127.0.0.1:11434 (no proxy, no HTTP redirects: 3xx = no
answer), GET /api/version and /api/ps, 1 s timeout. Any failure -> None ("no answer"), never an exception and never "model unloaded"."""
from __future__ import annotations

import json
import urllib.error
import urllib.request
from typing import Callable, Optional

BASE = "http://127.0.0.1:11434"
TIMEOUT_S = 1.0


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    """fix3 D-21: any 3xx is a failed probe. The Location is never followed, so no other host/port is contacted."""

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        raise urllib.error.HTTPError(req.full_url, code, "redirect refused (ollama_probe: local only)", headers, fp)


# local only: never via a proxy (explicit empty ProxyHandler: env/registry proxies are not read), never redirected
_OPENER = urllib.request.build_opener(urllib.request.ProxyHandler({}), _NoRedirect())


def _fetch(path: str, timeout: float) -> dict:
    if path not in ("/api/version", "/api/ps"):
        raise ValueError("path")
    with _OPENER.open(BASE + path, timeout=timeout) as r:
        return json.loads(r.read(1 << 20).decode("utf-8"))


def version(timeout: float = TIMEOUT_S, fetch: Optional[Callable[[str, float], dict]] = None) -> Optional[str]:
    try:
        v = (fetch or _fetch)("/api/version", timeout).get("version")
        return str(v) if v else None
    except Exception:  # noqa: BLE001 -- no answer
        return None


def loaded(timeout: float = TIMEOUT_S, fetch: Optional[Callable[[str, float], dict]] = None) -> Optional[list]:
    """-> [(name, vram_gb), ...] of the models in memory; [] = none loaded; None = Ollama did not answer."""
    try:
        d = (fetch or _fetch)("/api/ps", timeout)
        out = []
        for m in d.get("models", []) or []:
            out.append((str(m.get("name", "?")), round(float(m.get("size_vram", 0) or 0) / 1024 ** 3, 1)))
        return out
    except Exception:  # noqa: BLE001
        return None


def model_loaded(timeout: float = TIMEOUT_S, fetch: Optional[Callable[[str, float], dict]] = None) -> Optional[bool]:
    """True = a model is in memory; False = Ollama answered, nothing loaded; None = no answer (unknown)."""
    m = loaded(timeout, fetch)
    return None if m is None else bool(m)
