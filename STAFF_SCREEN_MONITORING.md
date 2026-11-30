# Mandatory staff screen-monitor gate (Option A)

This feature gates **Admin** and **Analyst** sessions by the device used to sign in:

- Android/iPhone/iPad browser session -> matching Android Companion heartbeat and recent screen frame.
- Desktop browser session -> matching PC browser-sharing heartbeat and recent screen frame.
- Ordinary User accounts are not gated.

## Privacy and consent

Screen capture is never silent. Android requires the MediaProjection system consent prompt. Desktop browsers require the user to choose and approve a screen/window in the browser picker. A visible sharing indicator is shown by the operating system/browser. Stop sharing immediately removes the active frame and causes the staff gate to fail on its next refresh.

Only the current device class is required (Option A); the other device is not required.

## Required deployment configuration

Configure these Streamlit secrets (values must match the monitor service):

```toml
MOBILE_MONITOR_API_URL = "https://YOUR-MONITOR-SERVICE.onrender.com"
MOBILE_MONITOR_API_KEY = "A_RANDOM_SECRET_AT_LEAST_32_CHARACTERS_LONG"
```

The Render service must use the same `MOBILE_MONITOR_API_KEY`.

## Android first-time setup

1. Install the Government AI Mobile Monitor companion APK.
2. In Connection Settings, save the monitor HTTPS URL and pairing key once.
3. Sign in to the platform using Chrome on Android.
4. At the mandatory gate, tap **Open Android Monitor**. Approve opening the companion app.
5. Tap **Auto Screen Monitoring**, then approve Android's screen-capture prompt.
6. Return to the platform. Access is granted only after the service sees this account's live Android heartbeat and screen frame.

Android can revoke MediaProjection at any time; access is then blocked.

## Desktop setup

1. Sign in from Chrome or Edge on the PC.
2. At the mandatory gate, create and open the one-time PC monitor link.
3. Click **Start sharing this screen** and choose the screen/window in the browser picker.
4. Return to the platform. Access is granted only after the account-matched PC heartbeat and frame are visible.

## Verification

Run:

```bash
python -m pytest -q tests/test_staff_monitor_gate.py
```

The tests cover device classification, role exemptions, fail-closed behavior and exact account/device matching.

## Important operational note

The monitor API currently keeps device heartbeats and frames in process memory. Deploy it as a single instance or move session state to shared storage before horizontal scaling. The gate fails closed if the service is unavailable, the device goes offline, the user does not consent, or no recent frame is available.

## Security limitation before production merge

The current companion heartbeat carries the platform username as device metadata and the PC launch ticket is one-time. The Android username field is not yet backed by a per-user cryptographic enrollment credential. Therefore, matching `login_user` is an operational gate, not strong proof of device ownership. Before enabling this as a high-assurance security control in production, add per-user signed enrollment/session tokens for Android and bind them to the authenticated platform session. Do not treat a client-supplied username as an authentication factor.
