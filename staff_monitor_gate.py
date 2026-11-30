"""Mandatory, consent-based screen-monitor gate for Admin and Analyst sessions."""
from __future__ import annotations

import re
from typing import Iterable, Mapping

STAFF_ROLES = frozenset({"admin", "analyst"})
ONLINE_MAX_AGE_SECONDS = 90


def detect_device_kind(user_agent: str) -> str:
    """Classify the current browser session as phone/tablet or desktop."""
    ua = (user_agent or "").lower()
    if any(token in ua for token in ("android", "iphone", "ipad", "ipod", "mobile")):
        return "android"
    return "pc"


def matching_online_device(
    devices: Iterable[Mapping], username: str, kind: str
) -> Mapping | None:
    """Return only a live device heartbeat owned by this exact staff account."""
    target = (username or "").strip().casefold()
    if not target or kind not in {"android", "pc"}:
        return None
    for device in devices or ():
        if not isinstance(device, Mapping):
            continue
        owner = str(device.get("login_user") or "").strip().casefold()
        device_kind = "pc" if device.get("kind") == "pc" else "android"
        if owner == target and device_kind == kind and device.get("online") is True:
            return device
    return None


def gate_allows(role: str, configured: bool, active_device: bool) -> bool:
    """Fail closed for staff; never impose staff monitoring on ordinary users."""
    if (role or "").strip().lower() not in STAFF_ROLES:
        return True
    return bool(configured and active_device)
