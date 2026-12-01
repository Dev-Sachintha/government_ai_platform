from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]
CSS = (ROOT / "holomotion" / "styles.css").read_text(encoding="utf-8")
APP = (ROOT / "holomotion" / "src" / "app.js").read_text(encoding="utf-8")
HTML = (ROOT / "holomotion" / "index.html").read_text(encoding="utf-8")


def test_holomotion_has_phone_tablet_and_desktop_breakpoints():
    assert "@media (max-width: 480px)" in CSS
    assert "@media (max-width: 820px)" in CSS
    assert "@media (min-width: 821px)" in CSS
    assert "@media (max-width: 600px) and (orientation: portrait)" in CSS
    assert "@media (max-width: 820px) and (orientation: landscape)" in CSS


def test_mobile_controls_are_touch_friendly_and_safe_area_aware():
    assert "--holo-safe-bottom: env(safe-area-inset-bottom" in CSS
    assert "--holo-touch: 44px" in CSS
    assert "overflow-x: auto" in CSS
    assert ".catalog" in CSS
    assert ".icons" in CSS
    assert "max-height: 104px" in CSS
    assert "min-height: 44px" in CSS


def test_mobile_layout_preserves_scene_space_and_reduces_hud_overlap():
    assert ".panel .status," in CSS
    assert ".panel .buttons { display: none !important; }" in CSS
    assert "max-height: 94px" in CSS
    assert "visualViewport" in HTML
    assert "100dvh" in CSS


def test_mobile_and_tablet_use_lower_default_particle_budgets():
    assert "DEFAULT_PARTICLES = DEVICE_PROFILE === 'phone' ? 65000 : DEVICE_PROFILE === 'tablet' ? 115000 : 200000" in APP
    assert "Math.min(window.devicePixelRatio || 1, DEFAULT_DPR)" in APP
    assert "parseInt(qs.get('n')" in APP


def test_existing_holomotion_features_remain_available():
    for element_id in ("bStartCam", "bStartNoCam", "bUpload", "bCam", "bQuiz", "bVoice", "bRec", "bFull"):
        assert f'id="{element_id}"' in HTML
    assert 'id="partCard"' in HTML
    assert 'id="catalog"' in HTML
