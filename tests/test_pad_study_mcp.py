import json
import subprocess
from unittest.mock import patch

from PIL import Image as PILImage, ImageDraw

import pad_study_mcp as psm


def _make_dump(
    wake: str = "Awake",
    keyguard_showing: str = "false",
    focus: str = "com.onyx.galaxy.global.note/com.onyx.galaxy.note.editor.ui.NoteScribbleActivity",
    windows: str = "",
    activities: str = "",
    battery: str = "level: 82",
) -> str:
    return f"""---POWER---
  mWakefulness={wake}
---POLICY---
    KeyguardServiceDelegate
      showing={keyguard_showing}
---DISPLAYS---
  mCurrentFocus=Window{{1afcf22 u0 {focus}}}
---ACTIVITIES---
    topResumedActivity=ActivityRecord{{32372390 u0 {focus} t685}}
    mKeyguardShowing={keyguard_showing}
{activities}
---WINDOWS---
{windows}
---BATTERY---
  {battery}
"""


# ---------------------------------------------------------------------------
# 1. Privacy Guard & Multi-Window Security Tests
# ---------------------------------------------------------------------------


def test_privacy_blocks_floating_bitwarden_next_to_starnote():
    windows = """
  Window #13 Window{1afcf22 u0 com.onyx.galaxy.global.note/com.onyx.galaxy.note.editor.ui.NoteScribbleActivity}:
    mDisplayId=0 package=com.onyx.galaxy.global.note
    mAttrs={(0,0)(1600x2136) ty=BASE_APPLICATION}
    isOnScreen=true
    isVisible=true
  Window #14 Window{9bc1234 u0 com.x8bit.bitwarden/com.x8bit.bitwarden.MainActivity}:
    mDisplayId=0 package=com.x8bit.bitwarden
    mAttrs={(1600,0)(1600x2136) ty=BASE_APPLICATION}
    isOnScreen=true
    isVisible=true
"""
    state = psm.parse_device_state(_make_dump(windows=windows))
    gate = psm._evaluate_privacy_gate(state, allow_any_app=False)
    assert gate is not None
    assert gate["status"] == "blocked_for_privacy"
    assert "Bitwarden" in gate["blocked_apps"]


def test_privacy_blocks_unlisted_covisible_app_in_split_screen():
    windows = """
  Window #13 Window{1afcf22 u0 com.onyx.galaxy.global.note/NoteScribbleActivity}:
    mDisplayId=0 package=com.onyx.galaxy.global.note
    mAttrs={ty=BASE_APPLICATION}
    isOnScreen=true
    isVisible=true
  Window #14 Window{a1b2c3 u0 com.android.chrome/org.chromium.chrome.browser.ChromeTabbedActivity}:
    mDisplayId=0 package=com.android.chrome
    mAttrs={ty=BASE_APPLICATION}
    isOnScreen=true
    isVisible=true
"""
    state = psm.parse_device_state(_make_dump(windows=windows))
    gate = psm._evaluate_privacy_gate(state, allow_any_app=False)
    assert gate is not None
    assert gate["status"] == "untrusted_covisible_app"
    assert "com.android.chrome" in gate["other_visible_apps"]


def test_privacy_catches_autofill_overlay_without_slash():
    windows = """
  Window #13 Window{1afcf22 u0 com.onyx.galaxy.global.note/NoteScribbleActivity}:
    mDisplayId=0 package=com.onyx.galaxy.global.note
    mAttrs={ty=BASE_APPLICATION}
    isOnScreen=true
    isVisible=true
  Window #15 Window{77aa88 u0 PopupWindow:autofill}:
    mDisplayId=0 package=com.x8bit.bitwarden
    mAttrs={ty=APPLICATION_SUB_PANEL}
    isOnScreen=true
    isVisible=true
"""
    state = psm.parse_device_state(_make_dump(windows=windows))
    assert "com.x8bit.bitwarden" in state.blocked_packages
    gate = psm._evaluate_privacy_gate(state, allow_any_app=False)
    assert gate is not None and gate["status"] == "blocked_for_privacy"


def test_privacy_blocks_notification_shade_and_flag_secure():
    shade_win = """
  Window #6 Window{735f17b u0 NotificationShade}:
    mDisplayId=0 package=com.android.systemui
    mAttrs={ty=NOTIFICATION_SHADE}
    isOnScreen=true
    isVisible=true
"""
    state = psm.parse_device_state(_make_dump(windows=shade_win))
    gate = psm._evaluate_privacy_gate(state, allow_any_app=True)
    assert gate is not None and gate["status"] == "blocked_for_privacy"

    secure_win = """
  Window #13 Window{1afcf22 u0 com.onyx.galaxy.global.note/NoteScribbleActivity}:
    mDisplayId=0 package=com.onyx.galaxy.global.note
    mAttrs={ty=BASE_APPLICATION fl=LAYOUT_IN_SCREEN SECURE}
    isOnScreen=true
    isVisible=true
"""
    state2 = psm.parse_device_state(_make_dump(windows=secure_win))
    assert state2.secure_flag_visible is True
    gate2 = psm._evaluate_privacy_gate(state2, allow_any_app=True)
    assert gate2 is not None and gate2["status"] == "blocked_for_privacy"


def test_allow_any_app_cannot_bypass_blocked_packages():
    state = psm.parse_device_state(
        _make_dump(focus="com.x8bit.bitwarden/com.x8bit.bitwarden.MainActivity")
    )
    gate = psm._evaluate_privacy_gate(state, allow_any_app=True)
    assert gate is not None
    assert gate["status"] == "blocked_for_privacy"


def test_allows_clean_starnote_session_with_benign_system_chrome():
    windows = """
  Window #1 Window{3427ae8 u0 GestureStubRight}:
    mDisplayId=0 package=com.miui.home
    mAttrs={ty=MAGNIFICATION_OVERLAY}
    isOnScreen=true
    isVisible=true
  Window #6 Window{735f17b u0 NotificationShade}:
    mDisplayId=0 package=com.android.systemui
    mAttrs={ty=NOTIFICATION_SHADE}
    isOnScreen=false
    isVisible=false
  Window #7 Window{d8668b7 u0 StatusBar}:
    mDisplayId=0 package=com.android.systemui
    mAttrs={ty=STATUS_BAR}
    isOnScreen=true
    isVisible=true
  Window #13 Window{1afcf22 u0 com.onyx.galaxy.global.note/com.onyx.galaxy.note.editor.ui.NoteScribbleActivity}:
    mDisplayId=0 package=com.onyx.galaxy.global.note
    mAttrs={ty=BASE_APPLICATION}
    isOnScreen=true
    isVisible=true
"""
    state = psm.parse_device_state(_make_dump(windows=windows))
    assert state.parse_ok is True
    assert state.study_packages == ["com.onyx.galaxy.global.note"]
    assert state.blocked_packages == []
    assert state.untrusted_packages == []
    assert state.battery_level == 82
    assert psm._evaluate_privacy_gate(state, allow_any_app=False) is None


# ---------------------------------------------------------------------------
# 2. Cross-OEM Dumpsys & Fail-Closed Tests
# ---------------------------------------------------------------------------


def test_empty_or_unparseable_dumpsys_fails_closed():
    state = psm.parse_device_state("")
    assert state.parse_ok is False
    gate = psm._evaluate_privacy_gate(state, allow_any_app=True)
    assert gate is not None and gate["status"] == "state_unverified"

    partial = psm.parse_device_state("---POWER---\nrandom garbage")
    assert partial.parse_ok is False
    assert psm._evaluate_privacy_gate(partial, allow_any_app=False)["status"] == "state_unverified"


def test_samsung_oneui_and_aosp_keyguard_formats():
    aosp_locked = """---POWER---
  Display Power: state=ON
---POLICY---
---DISPLAYS---
  mCurrentFocus=Window{abc u0 com.samsung.android.app.notes/NoteActivity}
---ACTIVITIES---
  mResumedActivity=ActivityRecord{123 u0 com.samsung.android.app.notes/NoteActivity t1}
  mKeyguardShowing=true
---WINDOWS---
"""
    state = psm.parse_device_state(aosp_locked)
    assert state.parse_ok is True
    assert state.awake is True
    assert state.locked is True
    assert psm._evaluate_privacy_gate(state, allow_any_app=False)["status"] == "screen_off_or_locked"


def test_matching_boundaries_and_short_blocklist_keywords():
    assert psm.matches_allowlist("notion.id", psm.DEFAULT_STUDY_PACKAGES) is True
    assert psm.matches_allowlist("com.evil.notion.id.phish", psm.DEFAULT_STUDY_PACKAGES) is False
    assert psm.matches_blocklist("com.agilebits.onepassword", psm.DEFAULT_BLOCKED_PACKAGES) is True
    assert psm.matches_blocklist("keepass2android.keepass2android", psm.DEFAULT_BLOCKED_PACKAGES) is True
    assert psm.matches_blocklist("com.chase.bank.mobile", ["bank"]) is True
    assert psm.matches_blocklist("com.Slack", ["slack"]) is True
    assert psm.matches_blocklist("com.example.notes", ["com"]) is False


# ---------------------------------------------------------------------------
# 3. Smart Ink Auto-Crop & High-Precision Hash Tests
# ---------------------------------------------------------------------------


def test_ink_autocrop_white_canvas_with_grid_and_top_toolbar():
    img = PILImage.new("RGB", (3200, 2136), (255, 255, 255))
    draw = ImageDraw.Draw(img)
    for x in range(0, 3200, 80):
        draw.line([(x, 0), (x, 2136)], fill=(232, 232, 232), width=2)
    for y in range(0, 2136, 80):
        draw.line([(0, y), (3200, y)], fill=(232, 232, 232), width=2)
    draw.rectangle([(0, 0), (3200, 320)], fill=(245, 245, 245))
    draw.rectangle([(200, 200), (3000, 280)], fill=(40, 40, 40))
    draw.line([(1300, 900), (1900, 900)], fill=(15, 15, 15), width=8)
    draw.line([(1400, 1020), (1850, 1100)], fill=(20, 40, 180), width=8)

    box = psm.detect_ink_crop_box(img)
    assert box is not None
    x0, y0, x1, y1 = box
    assert x0 < 1300 and x1 > 1900
    assert y0 < 900 and y1 > 1100
    assert (x1 - x0) < 2000 and (y1 - y0) < 1200


def test_ink_autocrop_portrait_preserves_top_header():
    img = PILImage.new("RGB", (2136, 3200), (255, 255, 255))
    draw = ImageDraw.Draw(img)
    # Problem 1 header near top of portrait page (y=360, ~11%) + work below
    draw.line([(300, 360), (900, 360)], fill=(20, 20, 20), width=8)
    draw.line([(400, 1200), (1200, 1250)], fill=(20, 20, 20), width=8)

    box = psm.detect_ink_crop_box(img)
    assert box is not None
    x0, y0, x1, y1 = box
    assert y0 <= 360, f"Top header at y=360 was clipped! y0={y0}"
    assert y1 >= 1250


def test_ink_autocrop_detects_dark_mode_red_ink_and_thin_strokes():
    img = PILImage.new("RGB", (3200, 2136), (24, 24, 28))
    draw = ImageDraw.Draw(img)
    draw.line([(800, 700), (1300, 740)], fill=(240, 240, 245), width=6)
    # Thin red correction to the right on dark canvas
    draw.line([(1700, 750), (2000, 780)], fill=(210, 45, 45), width=3)

    box = psm.detect_ink_crop_box(img)
    assert box is not None
    x0, y0, x1, y1 = box
    assert x0 < 800 and x1 > 2000


def test_ink_autocrop_detects_yellow_highlighter_and_2px_black_line():
    img = PILImage.new("RGB", (3200, 2136), (255, 255, 255))
    draw = ImageDraw.Draw(img)
    draw.line([(1200, 1000), (1700, 1000)], fill=(0, 0, 0), width=2)
    draw.rectangle([(1200, 1100), (1650, 1130)], fill=(255, 248, 120))

    box = psm.detect_ink_crop_box(img)
    assert box is not None
    x0, y0, x1, y1 = box
    assert x0 < 1200 and x1 > 1700
    assert y0 < 1000 and y1 > 1130


def test_ink_autocrop_ignores_ruled_lines_and_left_sidebar():
    img = PILImage.new("RGB", (3200, 2136), (255, 255, 255))
    draw = ImageDraw.Draw(img)
    # Left-docked vertical toolbar strip at x=120..190
    draw.rectangle([(120, 500), (190, 1500)], fill=(60, 60, 60))
    # Full-width ruled notebook lines
    for y in range(450, 1900, 120):
        draw.line([(250, y), (3150, y)], fill=(195, 205, 220), width=3)
    # Actual equation on the right half
    draw.line([(1900, 900), (2400, 950)], fill=(10, 10, 10), width=8)
    draw.line([(1950, 1050), (2350, 1080)], fill=(10, 10, 10), width=8)

    box = psm.detect_ink_crop_box(img)
    assert box is not None
    x0, y0, x1, y1 = box
    assert x0 > 500, f"Left toolbar or ruled lines stretched x0={x0}"
    assert x1 > 2400


def test_ink_autocrop_trims_dark_pdf_gutters():
    img = PILImage.new("RGB", (3200, 2136), (255, 255, 255))
    draw = ImageDraw.Draw(img)
    # Dark left/right PDF viewer gutters
    draw.rectangle([(0, 0), (500, 2136)], fill=(45, 45, 50))
    draw.rectangle([(2700, 0), (3200, 2136)], fill=(45, 45, 50))
    draw.line([(1200, 800), (1900, 860)], fill=(15, 15, 15), width=8)

    box = psm.detect_ink_crop_box(img)
    assert box is not None
    x0, y0, x1, y1 = box
    assert x0 >= 400 and x1 <= 2800
    assert (y1 - y0) < 1400


def test_ink_autocrop_ignores_isolated_tr_nav_pill_but_keeps_tr_writing():
    # Blank canvas with only an isolated top-right floating nav pill -> should return None (full view)
    blank = PILImage.new("RGB", (3200, 2136), (255, 255, 255))
    d = ImageDraw.Draw(blank)
    d.rounded_rectangle([(2730, 440), (2950, 520)], radius=20, outline=(120, 120, 120), width=4)
    assert psm.detect_ink_crop_box(blank) is None

    # Continuous math equation spanning into top-right corner -> must NOT be clipped!
    with_math = PILImage.new("RGB", (3200, 2136), (255, 255, 255))
    d2 = ImageDraw.Draw(with_math)
    d2.line([(2100, 460), (2950, 480)], fill=(15, 15, 15), width=8)
    box = psm.detect_ink_crop_box(with_math)
    assert box is not None
    assert box[2] >= 2950


def test_canvas_hash_ignores_clock_but_detects_small_minus_sign():
    img1 = PILImage.new("RGB", (3200, 2136), (255, 255, 255))
    img2 = PILImage.new("RGB", (3200, 2136), (255, 255, 255))
    d1, d2 = ImageDraw.Draw(img1), ImageDraw.Draw(img2)
    d1.line([(1000, 1000), (1600, 1000)], fill=(0, 0, 0), width=8)
    d2.line([(1000, 1000), (1600, 1000)], fill=(0, 0, 0), width=8)
    # Different status bar clock at top (y=10..55)
    d1.rectangle([(20, 10), (300, 55)], fill=(0, 0, 0))
    d2.rectangle([(20, 10), (300, 55)], fill=(255, 255, 255))
    assert psm.compute_canvas_hash(img1) == psm.compute_canvas_hash(img2)

    # Adding a small minus sign (24x4 px) MUST change the hash
    d2.rectangle([(920, 1000), (944, 1004)], fill=(0, 0, 0))
    assert psm.compute_canvas_hash(img1) != psm.compute_canvas_hash(img2)


# ---------------------------------------------------------------------------
# 4. Device Resolution & Tool Error Handling Tests
# ---------------------------------------------------------------------------


def test_resolve_device_honors_pad_study_device_over_usb_phone(monkeypatch):
    monkeypatch.setenv("PAD_STUDY_DEVICE", "100.64.0.10")
    with patch.object(
        psm,
        "_list_adb_devices",
        return_value=[("PHONE_USB_123", "device"), ("100.64.0.10:5555", "device")],
    ):
        serial, transport = psm.resolve_device(allow_reconnect=False)
    assert serial == "100.64.0.10:5555"
    assert transport == "wireless"


def test_format_target_spec_preserves_usb_serial_and_ipv6():
    assert psm.format_target_spec("TABLET01ABC") == "TABLET01ABC"
    assert psm.format_target_spec("100.64.0.10") == "100.64.0.10:5555"
    assert psm.format_target_spec("100.64.0.10:5556") == "100.64.0.10:5556"
    assert psm.format_target_spec("fd7a:115c:a1e0::1") == "[fd7a:115c:a1e0::1]:5555"
    assert psm.classify_transport("adb-TABLET01-abc._adb-tls-connect._tcp") == "wireless"


def test_resolve_device_reports_unauthorized_and_handles_stale_offline(monkeypatch):
    monkeypatch.delenv("PAD_STUDY_DEVICE", raising=False)
    with patch.object(psm, "_list_adb_devices", return_value=[("TABLET01ABC", "unauthorized")]):
        serial, reason = psm.resolve_device(allow_reconnect=False)
    assert serial is None
    assert "unauthorized" in reason.lower()


def test_pad_zoom_validates_bounds_and_pad_peek_handles_flag_secure_capture():
    res = psm.pad_zoom(x=-5, y=0, width=100, height=100)
    assert json.loads(res[0].text)["status"] == "invalid_bounds"

    res2 = psm.pad_zoom(x=10, y=10, width=0, height=100)
    assert json.loads(res2[0].text)["status"] == "invalid_bounds"

    clean_state = psm.parse_device_state(_make_dump())
    with (
        patch.object(psm, "resolve_device", return_value=("TABLET01ABC", "usb")),
        patch.object(psm, "inspect_device_state", return_value=clean_state),
        patch.object(
            psm,
            "_run_adb",
            return_value=subprocess.CompletedProcess(["adb"], returncode=0, stdout=b"", stderr=b""),
        ),
    ):
        out = psm.pad_peek()
        payload = json.loads(out[0].text)
        assert payload["status"] == "capture_failed"
        assert payload["likely_flag_secure"] is True
