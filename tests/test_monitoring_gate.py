import unittest
from unittest.mock import patch, MagicMock

import monitoring_gate


class MonitoringGateTests(unittest.TestCase):
    def setUp(self):
        self.state = {}
        self.secrets = {"MOBILE_MONITOR_API_URL": "https://monitor.example", "MOBILE_MONITOR_API_KEY": "x" * 40}

    def test_user_role_does_not_require_monitoring(self):
        with patch.object(monitoring_gate.st, "session_state", self.state):
            self.assertTrue(monitoring_gate.enforce_staff_monitoring_gate("citizen", "user"))

    def test_admin_does_not_require_monitoring_configuration(self):
        with patch.object(monitoring_gate, "_config", return_value=("", "")), \
             patch.object(monitoring_gate.st, "header") as header, \
             patch.object(monitoring_gate.st, "warning") as warning:
            self.assertTrue(monitoring_gate.enforce_staff_monitoring_gate("admin", "admin"))
            header.assert_not_called()
            warning.assert_not_called()

    def test_analyst_missing_configuration_fails_closed(self):
        with patch.object(monitoring_gate, "_config", return_value=("", "")), \
             patch.object(monitoring_gate.st, "header"), \
             patch.object(monitoring_gate.st, "warning"), \
             patch.object(monitoring_gate.st, "error"):
            self.assertFalse(monitoring_gate.enforce_staff_monitoring_gate("analyst", "analyst"))

    def test_capitalized_analyst_role_is_normalized_for_monitoring_api(self):
        challenge_response = MagicMock()
        challenge_response.raise_for_status.return_value = None
        status_response = MagicMock()
        status_response.ok = True
        status_response.json.return_value = {"active": False}
        with patch.object(monitoring_gate, "_config", return_value=("https://monitor.example", "x" * 40)), \
             patch.object(monitoring_gate, "_device_kind", return_value="android"), \
             patch.object(monitoring_gate.st, "session_state", self.state), \
             patch.object(monitoring_gate.st, "header"), patch.object(monitoring_gate.st, "warning"), \
             patch.object(monitoring_gate.st, "markdown"), patch.object(monitoring_gate.st, "caption"), \
             patch.object(monitoring_gate.st, "link_button"), patch.object(monitoring_gate.st, "info"), \
             patch.object(monitoring_gate, "st_autorefresh"), \
             patch.object(monitoring_gate.requests, "post", return_value=challenge_response) as post, \
             patch.object(monitoring_gate.requests, "get", return_value=status_response):
            self.assertFalse(monitoring_gate.enforce_staff_monitoring_gate("staff", " Analyst "))
        self.assertEqual(post.call_args.kwargs["json"]["role"], "analyst")

    def test_status_must_be_active(self):
        self.state["mandatory_monitoring_challenge"] = {
            "id": "challenge", "username": "staff", "kind": "pc",
            "share_url": "https://monitor.example/pc?launch=abc"
        }
        response = MagicMock()
        response.ok = True
        response.json.return_value = {"active": False}
        with patch.object(monitoring_gate, "_config", return_value=("https://monitor.example", "x" * 40)), \
             patch.object(monitoring_gate, "_device_kind", return_value="pc"), \
             patch.object(monitoring_gate.st, "session_state", self.state), \
             patch.object(monitoring_gate.st, "header"), patch.object(monitoring_gate.st, "warning"), \
             patch.object(monitoring_gate.st, "link_button"), patch.object(monitoring_gate.st, "button", return_value=False), \
             patch.object(monitoring_gate.st, "markdown"), patch.object(monitoring_gate.st, "caption"), patch.object(monitoring_gate.st, "info"), \
             patch.object(monitoring_gate.st, "success"), patch.object(monitoring_gate.st, "fragment", return_value=lambda fn: fn), \
             patch.object(monitoring_gate, "st_autorefresh"), \
             patch.object(monitoring_gate.requests, "get", return_value=response):
            self.assertFalse(monitoring_gate.enforce_staff_monitoring_gate("staff", "analyst"))

    def test_live_status_grants_access(self):
        self.state["mandatory_monitoring_challenge"] = {
            "id": "challenge", "username": "staff", "kind": "pc",
            "share_url": "https://monitor.example/pc?launch=abc"
        }
        response = MagicMock()
        response.ok = True
        response.json.return_value = {"active": True}
        with patch.object(monitoring_gate, "_config", return_value=("https://monitor.example", "x" * 40)), \
             patch.object(monitoring_gate, "_device_kind", return_value="pc"), \
             patch.object(monitoring_gate.st, "session_state", self.state), \
             patch.object(monitoring_gate.st, "header"), patch.object(monitoring_gate.st, "warning"), \
             patch.object(monitoring_gate.st, "link_button"), patch.object(monitoring_gate.st, "button", return_value=False), \
             patch.object(monitoring_gate.st, "markdown"), patch.object(monitoring_gate.st, "caption"), patch.object(monitoring_gate.st, "success"), \
             patch.object(monitoring_gate.st, "fragment", return_value=lambda fn: fn), \
             patch.object(monitoring_gate.requests, "get", return_value=response):
            self.assertTrue(monitoring_gate.enforce_staff_monitoring_gate("staff", "analyst"))


if __name__ == "__main__":
    unittest.main()
