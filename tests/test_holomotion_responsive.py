from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]
CSS = (ROOT / "holomotion" / "styles.css").read_text(encoding="utf-8")
APP = (ROOT / "holomotion" / "src" / "app.js").read_text(encoding="utf-8")
HTML = (ROOT / "holomotion" / "index.html").read_text(encoding="utf-8")


def test_holomotion_has_phone_tablet_and_desktop_breakpoints():
    assert "@media (max-width: 480px)" in CSS
    assert "@media (max-width: 820px)" in CSS
    assert "@media (min-width: 821px)" in CSS


def test_mobile_controls_are_touch_friendly_and_safe_area_aware():
    assert "--holo-safe-bottom: env(safe-area-inset-bottom" in CSS
    assert "--holo-touch: 44px" in CSS
    assert "overflow-x: auto" in CSS
    assert ".catalog" in CSS
    assert ".icons" in CSS


def test_mobile_and_tablet_use_lower_default_particle_budgets():
    assert "DEFAULT_PARTICLES = DEVICE_PROFILE === 'phone' ? 65000 : DEVICE_PROFILE === 'tablet' ? 115000 : 200000" in APP
    assert "Math.min(window.devicePixelRatio || 1, DEFAULT_DPR)" in APP
    assert "parseInt(qs.get('n')" in APP


def test_existing_holomotion_features_remain_available():
    for element_id in ("bStartCam", "bStartNoCam", "bUpload", "bCam", "bQuiz", "bVoice", "bRec", "bFull"):
        assert f'id="{element_id}"' in HTML
    assert 'id="partCard"' in HTML
    assert 'id="catalog"' in HTML


def test_phone_layout_uses_separate_header_toolbar_panel_and_catalog_bands():
    assert "@media (max-width: 600px)" in CSS
    assert "top: calc(42px + var(--holo-safe-top))" in CSS
    assert "top: calc(94px + var(--holo-safe-top))" in CSS
    assert ".panel .guide { display: none; }" in CSS
    assert "max-height: min(17dvh, 132px)" in CSS
    assert "min-height: 100svh" in CSS


def test_phone_layout_keeps_primary_actions_and_touch_targets_visible():
    assert "grid-template-columns: repeat(2, minmax(0, 1fr))" in CSS
    assert "min-height: 44px" in CSS
    assert "touch-action: pan-x" in CSS
    assert 'id="bStartCam"' in HTML
    assert 'id="bStartNoCam"' in HTML
