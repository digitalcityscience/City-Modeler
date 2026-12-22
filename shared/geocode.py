"""Place name -> WGS 84 point with OpenStreetMap Nominatim (free, no key). No bpy.

Usage policy (https://operations.osmfoundation.org/policies/nominatim/): at most one request per
second, an identifying User-Agent, no bulk geocoding. Only a button press of the user calls this.
"""
from __future__ import annotations

import json
import threading
import time
import urllib.parse
import urllib.request

NOMINATIM_URL = "https://nominatim.openstreetmap.org/search"
USER_AGENT = "City-Modeler-Blender-add-on/1 (place search)"
ATTRIBUTION = "© OpenStreetMap contributors (Nominatim)"
_lock = threading.Lock()
_last = [0.0]


def search(query: str, *, timeout: float = 10.0, opener=None) -> tuple:
    """``(lon, lat, display name)`` of the best match for ``query``; ``ValueError`` when none."""
    q = " ".join(str(query or "").split())
    if not q:
        raise ValueError("type a place name, e.g. 'Rathausmarkt Hamburg' or 'Delft'")
    url = NOMINATIM_URL + "?" + urllib.parse.urlencode({"q": q, "format": "jsonv2", "limit": 1})
    with _lock:   # one request per second, whatever calls this
        wait = 1.0 - (time.monotonic() - _last[0])
        if wait > 0:
            time.sleep(wait)
        _last[0] = time.monotonic()
    req = urllib.request.Request(url, headers={"User-Agent": USER_AGENT, "Accept-Language": "en"})
    try:
        with (opener or urllib.request.urlopen)(req, timeout=timeout) as r:
            hits = json.loads(r.read().decode("utf-8"))
    except (OSError, ValueError) as exc:
        raise ValueError(f"place search failed: {exc}") from None
    if not hits:
        raise ValueError(f"no place found for '{q}'")
    h = hits[0]
    return float(h["lon"]), float(h["lat"]), str(h.get("display_name") or q)
