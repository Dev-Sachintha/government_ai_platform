import os
import unittest
from unittest.mock import patch

os.environ.setdefault("MOBILE_MONITOR_API_KEY", "test-api-key-" + "x" * 40)
from fastapi import HTTPException
from pydantic import ValidationError
from mobile_monitor_service import main as api


class MonitoringApiSecurityTests(unittest.TestCase):
    def setUp(self):
        api.login_challenges.clear()
        api.pc_launch_tickets.clear()
        api.pc_sessions.clear()
        api.devices.clear()

    def make_challenge(self, kind="pc", role="admin", user="staff"):
        challenge_id = "c" * 48
        payload = api.LoginChallengeRequest(
            challenge_id=challenge_id, login_user=user, role=role, kind=kind
        )
        api.create_login_challenge(payload, x_monitor_key=api.API_KEY)
        return challenge_id

    def test_only_admin_and_analyst_roles_can_create_challenges(self):
        with self.assertRaises(ValidationError):
            api.LoginChallengeRequest(
                challenge_id="u" * 48, login_user="citizen", role="user", kind="pc"
            )
        for role in ("admin", "analyst"):
            challenge_id = ("a" if role == "admin" else "b") * 48
            api.create_login_challenge(
                api.LoginChallengeRequest(
                    challenge_id=challenge_id, login_user="staff", role=role, kind="pc"
                ),
                x_monitor_key=api.API_KEY,
            )
            self.assertIn(challenge_id, api.login_challenges)

    def test_heartbeat_activates_only_matching_login_challenge(self):
        challenge_id = self.make_challenge(kind="pc", user="staff")
        payload = api.Heartbeat(
            device_id="device-12345678", kind="pc", login_user="staff",
            login_challenge=challenge_id,
        )
        api.heartbeat(payload, x_monitor_key=api.API_KEY)
        self.assertTrue(api.login_challenge_status(challenge_id, x_monitor_key=api.API_KEY)["active"])

    def test_wrong_user_or_device_kind_cannot_activate_challenge(self):
        challenge_id = self.make_challenge(kind="pc", user="staff")
        payload = api.Heartbeat(
            device_id="device-12345678", kind="android", login_user="other",
            login_challenge=challenge_id,
        )
        with self.assertRaises(HTTPException) as raised:
            api.heartbeat(payload, x_monitor_key=api.API_KEY)
        self.assertEqual(raised.exception.status_code, 401)
        self.assertFalse(api.login_challenge_status(challenge_id, x_monitor_key=api.API_KEY)["active"])

    def test_pc_session_cannot_be_reused_for_another_login_challenge(self):
        challenge_id = self.make_challenge(kind="pc")
        other_id = "d" * 48
        api.create_login_challenge(
            api.LoginChallengeRequest(
                challenge_id=other_id, login_user="staff", role="analyst", kind="pc"
            ),
            x_monitor_key=api.API_KEY,
        )
        launch = api.create_pc_launch(
            api.PCLaunchRequest(login_user="staff", challenge_id=challenge_id),
            x_monitor_key=api.API_KEY,
        )
        ticket = launch["url"].split("launch=", 1)[1]
        session = api.exchange_pc_launch(
            api.PCSessionRequest(launch=ticket, device_id="device-12345678")
        )
        with self.assertRaises(HTTPException):
            api.heartbeat(
                api.Heartbeat(
                    device_id="device-12345678", kind="pc", login_user="staff",
                    login_challenge=other_id,
                ),
                x_monitor_key=session["session_token"],
            )

    def test_stale_heartbeat_expires_access(self):
        challenge_id = self.make_challenge()
        api.heartbeat(
            api.Heartbeat(
                device_id="device-12345678", kind="pc", login_user="staff",
                login_challenge=challenge_id,
            ),
            x_monitor_key=api.API_KEY,
        )
        with patch.object(api.time, "time", return_value=api.login_challenges[challenge_id]["last_seen"] + 26):
            self.assertFalse(api.login_challenge_status(challenge_id, x_monitor_key=api.API_KEY)["active"])

    def test_explicit_stop_revokes_challenge_immediately_and_blocks_late_heartbeats(self):
        challenge_id = self.make_challenge(kind="android", user="staff")
        device_id = "android-device-123"
        api.heartbeat(
            api.Heartbeat(
                device_id=device_id, kind="android", login_user="staff",
                login_challenge=challenge_id,
            ),
            x_monitor_key=api.API_KEY,
        )
        result = api.stop_login_monitoring(
            api.StopLoginMonitoring(challenge_id=challenge_id, device_id=device_id),
            x_monitor_key=api.API_KEY,
        )
        self.assertFalse(result["active"])
        status = api.login_challenge_status(challenge_id, x_monitor_key=api.API_KEY)
        self.assertFalse(status["active"])
        self.assertEqual(status["reason"], "stopped")
        with self.assertRaises(HTTPException):
            api.heartbeat(
                api.Heartbeat(
                    device_id=device_id, kind="android", login_user="staff",
                    login_challenge=challenge_id,
                ),
                x_monitor_key=api.API_KEY,
            )

    def test_another_device_cannot_stop_a_login_challenge(self):
        challenge_id = self.make_challenge(kind="android", user="staff")
        api.heartbeat(
            api.Heartbeat(
                device_id="android-device-123", kind="android", login_user="staff",
                login_challenge=challenge_id,
            ),
            x_monitor_key=api.API_KEY,
        )
        with self.assertRaises(HTTPException) as raised:
            api.stop_login_monitoring(
                api.StopLoginMonitoring(challenge_id=challenge_id, device_id="other-device-123"),
                x_monitor_key=api.API_KEY,
            )
        self.assertEqual(raised.exception.status_code, 403)
        self.assertTrue(api.login_challenge_status(challenge_id, x_monitor_key=api.API_KEY)["active"])

    def test_expired_challenge_is_denied(self):
        challenge_id = self.make_challenge()
        api.login_challenges[challenge_id]["expires_at"] = 0
        result = api.login_challenge_status(challenge_id, x_monitor_key=api.API_KEY)
        self.assertFalse(result["active"])
        self.assertNotIn(challenge_id, api.login_challenges)

    def test_pc_session_is_bound_to_device_and_expiry(self):
        challenge_id = self.make_challenge(kind="pc")
        launch = api.create_pc_launch(
            api.PCLaunchRequest(login_user="staff", challenge_id=challenge_id),
            x_monitor_key=api.API_KEY,
        )
        ticket = launch["url"].split("launch=", 1)[1]
        session = api.exchange_pc_launch(
            api.PCSessionRequest(launch=ticket, device_id="device-12345678")
        )
        token = session["session_token"]
        self.assertEqual(session["challenge_id"], challenge_id)
        with self.assertRaises(HTTPException):
            api.authorize(token, "different-device", allow_pc_session=True)
        api.pc_sessions[token]["expires_at"] = 0
        with self.assertRaises(HTTPException):
            api.authorize(token, "device-12345678", allow_pc_session=True)


if __name__ == "__main__":
    unittest.main()
