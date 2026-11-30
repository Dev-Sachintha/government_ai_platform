import pytest

from staff_monitor_gate import detect_device_kind, gate_allows, matching_online_device


@pytest.mark.parametrize("ua", [
    "Mozilla/5.0 (Linux; Android 13; SM-A226B) AppleWebKit/537.36 Chrome/120 Mobile",
    "Mozilla/5.0 (iPhone; CPU iPhone OS 17_0 like Mac OS X)",
    "Mozilla/5.0 (iPad; CPU OS 17_0 like Mac OS X)",
])
def test_mobile_user_agents_require_phone_monitor(ua):
    assert detect_device_kind(ua) == "android"


def test_desktop_user_agent_requires_pc_monitor():
    assert detect_device_kind("Mozilla/5.0 (Windows NT 10.0; Win64; x64) Chrome/120") == "pc"


@pytest.mark.parametrize("role", ["admin", "analyst"])
def test_staff_fail_closed_without_config_or_live_device(role):
    assert not gate_allows(role, configured=False, active_device=True)
    assert not gate_allows(role, configured=True, active_device=False)
    assert gate_allows(role, configured=True, active_device=True)


def test_ordinary_user_is_not_subject_to_staff_monitor_gate():
    assert gate_allows("user", configured=False, active_device=False)


def test_device_match_is_exact_by_user_and_device_kind():
    devices = [
        {"login_user": "other", "kind": "pc", "online": True},
        {"login_user": "Analyst1", "kind": "android", "online": True},
        {"login_user": "Analyst1", "kind": "pc", "online": False},
    ]
    assert matching_online_device(devices, "analyst1", "android") == devices[1]
    assert matching_online_device(devices, "analyst1", "pc") is None
    assert matching_online_device(devices, "analyst", "android") is None
