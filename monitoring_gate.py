"""Mandatory device-monitoring gate for Analyst sessions.

Only Analyst access is gated: access is granted only while the monitoring API
confirms a fresh heartbeat for the current login challenge. Admin and regular
User accounts bypass this gate. Screen capture still requires explicit
browser/Android OS consent.
"""
from __future__ import annotations

import os
import secrets
from urllib.parse import urlencode

import requests
import streamlit as st
from streamlit_autorefresh import st_autorefresh


def _config():
    try:
        url = str(st.secrets.get("MOBILE_MONITOR_API_URL", "")).strip().rstrip("/")
        key = str(st.secrets.get("MOBILE_MONITOR_API_KEY", "")).strip()
    except Exception:
        url = str(os.environ.get("MOBILE_MONITOR_API_URL", "")).strip().rstrip("/")
        key = str(os.environ.get("MOBILE_MONITOR_API_KEY", "")).strip()
    return url, key


def _device_kind() -> str:
    try:
        ua = str(st.context.headers.get("User-Agent", "")).lower()
    except Exception:
        ua = ""
    if "android" in ua:
        return "android"
    if any(x in ua for x in ("iphone", "ipad", "ipod", "mobile")):
        return "unsupported"
    return "pc"


def enforce_staff_monitoring_gate(username: str, role: str) -> bool:
    """Return whether access is permitted.

    Only Analysts require verified live monitoring. Admin and regular User
    accounts bypass this gate, so True means access is permitted, not
    necessarily that live monitoring is active.
    """
    normalized_role = str(role).strip().lower()
    if normalized_role != "analyst":
        return True

    base_url, api_key = _config()
    st.header("🔐 Mandatory Analyst device security monitoring")
    st.warning(
        "Analyst access requires live screen monitoring on this device. "
        "Your browser/Android system will ask you to approve screen sharing. "
        "No capture starts before you approve it."
    )
    if not base_url or len(api_key) < 32:
        st.error("Monitoring service is not configured. Access is blocked until the administrator configures it.")
        return False

    kind = _device_kind()
    if kind == "unsupported":
        st.error("This mobile operating system is not supported by the approved monitoring companion. Access remains blocked; use a supported Android device or a PC.")
        return False
    state_key = "mandatory_monitoring_challenge"
    challenge = st.session_state.get(state_key)
    if not isinstance(challenge, dict) or challenge.get("username") != username or challenge.get("kind") != kind:
        challenge_id = secrets.token_urlsafe(32)
        try:
            response = requests.post(
                f"{base_url}/v1/login/challenge",
                headers={"X-Monitor-Key": api_key},
                json={"challenge_id": challenge_id, "login_user": username, "role": normalized_role, "kind": kind},
                timeout=12,
            )
            response.raise_for_status()
            challenge = {"id": challenge_id, "username": username, "kind": kind}
            if kind == "pc":
                launch = requests.post(
                    f"{base_url}/v1/pc/launch",
                    headers={"X-Monitor-Key": api_key},
                    json={"login_user": username, "challenge_id": challenge_id},
                    timeout=12,
                )
                launch.raise_for_status()
                launch_url = str(launch.json().get("url", ""))
                challenge["share_url"] = launch_url if launch_url.startswith("https://") else base_url + launch_url
            else:
                query = urlencode({"login_user": username, "service_url": base_url, "challenge_id": challenge_id})
                challenge["share_url"] = "govmonitor://monitor?" + query
            st.session_state[state_key] = challenge
        except Exception:
            st.error("Could not create a secure monitoring challenge. Access remains blocked.")
            return False

    if kind == "pc":
        st.markdown("**Computer detected:** open the secure link below on this same computer, then approve the browser screen-sharing prompt.")
        if challenge.get("share_link_refreshed"):
            st.success("A new one-time PC consent link was generated. Open it using the button below.")
            link_label = "🖥️ Open New PC Consent Link"
        else:
            link_label = "🖥️ Open PC Screen Consent"
        st.link_button(link_label, challenge["share_url"])
        if st.button("Generate a new PC consent link", key="refresh_pc_monitor_link"):
            try:
                launch = requests.post(
                    f"{base_url}/v1/pc/launch",
                    headers={"X-Monitor-Key": api_key},
                    json={"login_user": username, "challenge_id": challenge["id"]},
                    timeout=12,
                )
                launch.raise_for_status()
                launch_url = str(launch.json().get("url", ""))
                if not launch_url.startswith("https://"):
                    launch_url = base_url + launch_url
                challenge["share_url"] = launch_url
                challenge["share_link_refreshed"] = True
                st.session_state[state_key] = challenge
                st.rerun()
            except Exception:
                st.error("Could not generate a new consent link. Access remains blocked.")
        st.caption("Choose the screen/window you intend to share. Keep sharing active while using the platform.")
    else:
        st.markdown("**Mobile device detected:** open the Government AI Mobile Monitor companion app and approve Android's screen-capture prompt.")
        st.link_button("📱 Open Android Monitoring App", challenge["share_url"])
        st.caption("Android displays an ongoing screen-sharing notification. You can stop sharing there; doing so blocks staff access.")

    try:
        status = requests.get(
            f"{base_url}/v1/login/status/{challenge['id']}",
            headers={"X-Monitor-Key": api_key},
            timeout=8,
        )
        if status.ok and status.json().get("reason") == "stopped":
            # Rotate explicitly revoked challenges before showing the next consent link.
            st.session_state.pop(state_key, None)
            st.session_state["mandatory_monitoring_verified"] = False
            st.rerun()
        if status.ok and status.json().get("active") is True:
            @st.fragment(run_every=5)
            def _monitoring_watchdog():
                try:
                    live_check = requests.get(
                        f"{base_url}/v1/login/status/{challenge['id']}",
                        headers={"X-Monitor-Key": api_key},
                        timeout=6,
                    )
                    still_live = live_check.ok and live_check.json().get("active") is True
                except requests.RequestException:
                    still_live = False
                if not still_live:
                    st.session_state["mandatory_monitoring_verified"] = False
                    st.error("Screen monitoring stopped or the heartbeat was lost. Staff access is being locked.")
                    st.rerun(scope="app")

            _monitoring_watchdog()
            st.success("Live monitoring verified. Staff access is enabled for this active session.")
            st.session_state["mandatory_monitoring_verified"] = True
            return True
    except requests.RequestException:
        pass

    st.session_state["mandatory_monitoring_verified"] = False
    st.info("Waiting for a verified live heartbeat. App features remain locked until monitoring is active.")
    st_autorefresh(interval=5000, key="mandatory_monitoring_poll")
    return False
