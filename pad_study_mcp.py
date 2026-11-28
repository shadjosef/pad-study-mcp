#!/usr/bin/env python3
"""pad-study-mcp: Fast, privacy-guarded, ink-auto-cropping MCP server for Android study tablets.

Designed for students writing math, accounting, finance, or STEM notes on an Android tablet
(Samsung Galaxy Tab, Xiaomi Pad, OnePlus Pad, Boox, Pixel Tablet, etc.) over USB-C, local Wi-Fi,
or Tailscale ADB.

Key features:
  1. Fail-closed multi-window privacy guard: inspects wake/lock state across AOSP, OneUI,
     HyperOS, and OxygenOS, plus ALL visible windows (split-screen, floating windows, dialogs,
     autofill overlays, NotificationShade, BiometricPrompt, and FLAG_SECURE). Refuses capture
     whenever any non-study or sensitive app is co-visible on screen.
  2. Orientation-aware smart ink auto-crop: preserves thin strokes, colored dark-mode ink,
     highlighters, and top-of-page portrait headers while stripping toolbars, ruled lines,
     and empty infinite-canvas margins.
  3. High-precision ETag diff check (`if_changed_since`): skips sending duplicate image bytes
     on unchanged follow-up turns (0 image tokens) while still detecting single-character edits.
  4. Smart USB / Wi-Fi / Tailscale device resolution with stale-offline auto-reconnect and a
     `pad-study-mcp doctor` CLI check.
"""

from __future__ import annotations

import argparse
import base64
import fnmatch
import hashlib
import io
import ipaddress
import json
import os
import re
import shutil
import subprocess
import sys
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Iterable

from mcp.server.fastmcp import FastMCP
from mcp.types import ImageContent, TextContent
from PIL import Image as PILImage
from PIL import ImageChops, ImageFilter, UnidentifiedImageError

# Allowlisted note-taking, study, diagramming, PDF, and calculator packages.
# Matched strictly by exact package name or dot-boundary prefix (never arbitrary substring).
DEFAULT_STUDY_PACKAGES: tuple[str, ...] = (
    # Handwriting & tablet note apps
    "com.onyx.galaxy.global.note",      # StarNote (Global)
    "com.onyx.galaxy.note",             # StarNote (CN)
    "com.orion.notein.global",          # Notein (Global)
    "com.orion.notein",                 # Notein (CN)
    "com.notewise.app",                 # Notewise
    "com.flexcil.flexcilnote",          # Flexcil
    "com.myscript.nebo",                # MyScript Notes / Nebo
    "com.goodnotes.android.app",        # Goodnotes
    "com.samsung.android.app.notes",    # Samsung Notes
    "com.onyx.android.note",            # Boox Notes
    "com.onyx.kreader",                 # Boox NeoReader
    "com.steadfastinnovation.android.projectpapyrus",  # Squid
    "com.newskyer.draw",                # Touchnotes
    "com.jideos.jnotes",                # Jnotes
    "com.miui.creation",                # Mi Canvas
    "com.miui.notes",                   # Xiaomi Notes
    "com.adilhanney.saber",             # Saber (FOSS)
    "dev.linwood.butterfly",            # Butterfly (FOSS)
    "com.tophatch.concepts",            # Concepts
    "org.krita",                        # Krita
    # Knowledge, flashcards, PDF & office readers
    "md.obsidian",                      # Obsidian
    "notion.id",                        # Notion
    "com.microsoft.office.onenote",     # OneNote
    "com.ichi2.anki",                   # AnkiDroid
    "org.koreader.launcher",            # KOReader
    "com.xodo.pdf.reader",              # Xodo PDF
    "com.adobe.reader",                 # Adobe Acrobat Reader
    "cn.wps.moffice_eng",               # WPS Office / PDF
    "cn.wps.xiaomi.abroad.lite",        # WPS Lite
    # Calculators
    "com.google.android.calculator",
    "com.android.calculator2",
    "com.sec.android.app.popupcalculator",
    "com.oneplus.calculator",
    "com.miui.calculator",
)

# Sensitive packages that ALWAYS block capture whenever visible on screen — even when
# allow_any_app=True (unless the user explicitly sets PAD_STUDY_ALLOW_BLOCKED=1 on the server).
# Supports exact names, dot-boundary prefixes, and explicit wildcard globs (*pattern*).
DEFAULT_BLOCKED_PACKAGES: tuple[str, ...] = (
    # Password managers & 2FA authenticators
    "com.x8bit.bitwarden",
    "com.bitwarden.authenticator",
    "com.google.android.apps.authenticator2",
    "com.azure.authenticator",
    "com.onepassword",
    "com.agilebits.onepassword",
    "com.dashlane",
    "com.lastpass.lpandroid",
    "proton.android.pass",
    "com.authy.authy",
    "com.beemdevelopment.aegis",
    "io.ente.auth",
    "com.samsung.android.samsungpass",
    "*keepass*",
    # Email
    "ch.protonmail.android",
    "com.google.android.gm",
    "com.microsoft.office.outlook",
    # Messaging & chat
    "com.google.android.apps.messaging",
    "com.samsung.android.messaging",
    "com.facebook.orca",
    "org.thoughtcrime.securesms",
    "com.whatsapp",
    "org.telegram.messenger",
    "com.snapchat.android",
    "com.discord",
    "com.Slack",
    "com.microsoft.teams",
    # Finance & wallets
    "com.transferwise.android",
    "com.revolut.revolut",
    "com.paypal.android.p2pmobile",
    "com.google.android.apps.walletnfcrel",
    "com.samsung.android.spay",
    # System settings & security locks
    "com.android.settings",
    "com.xiaomi.misettings",
    "com.miui.securitycenter",
)

FRIENDLY_APP_NAMES: dict[str, str] = {
    "com.onyx.galaxy.global.note": "StarNote",
    "com.onyx.galaxy.note": "StarNote",
    "com.orion.notein.global": "Notein",
    "com.orion.notein": "Notein",
    "com.notewise.app": "Notewise",
    "com.flexcil.flexcilnote": "Flexcil",
    "com.myscript.nebo": "MyScript Notes",
    "com.goodnotes.android.app": "Goodnotes",
    "com.samsung.android.app.notes": "Samsung Notes",
    "com.onyx.android.note": "Boox Notes",
    "com.onyx.kreader": "Boox NeoReader",
    "md.obsidian": "Obsidian",
    "com.adilhanney.saber": "Saber",
    "dev.linwood.butterfly": "Butterfly",
    "com.miui.creation": "Mi Canvas",
    "com.miui.notes": "Xiaomi Notes",
    "org.koreader.launcher": "KOReader",
    "com.xodo.pdf.reader": "Xodo",
    "com.adobe.reader": "Adobe Reader",
    "com.tophatch.concepts": "Concepts",
    "org.krita": "Krita",
    "notion.id": "Notion",
    "com.microsoft.office.onenote": "OneNote",
    "com.ichi2.anki": "AnkiDroid",
    "com.x8bit.bitwarden": "Bitwarden",
    "com.facebook.orca": "Messenger",
    "org.thoughtcrime.securesms": "Signal",
    "com.whatsapp": "WhatsApp",
    "org.telegram.messenger": "Telegram",
    "com.Slack": "Slack",
    "com.microsoft.teams": "Microsoft Teams",
    "com.google.android.gm": "Gmail",
    "ch.protonmail.android": "Proton Mail",
    "com.android.settings": "Settings",
}

# Android window types that represent benign system chrome / IME / gesture strips rather than
# user-visible application content.
BENIGN_SYSTEM_WINDOW_TYPES: set[str] = {
    "STATUS_BAR",
    "NAVIGATION_BAR",
    "NAVIGATION_BAR_PANEL",
    "INPUT_METHOD",
    "INPUT_METHOD_DIALOG",
    "WALLPAPER",
    "DOCK_DIVIDER",
    "MAGNIFICATION_OVERLAY",
    "POINTER",
    "SCREEN_DECOR",
    "SCREEN_DECOR_OVERLAY",
    "STATUS_BAR_ADDITIONAL",
    "DRAG",
}

# Benign window title prefixes that are invisible gesture edge handles / launchers background.
BENIGN_WINDOW_NAME_PREFIXES: tuple[str, ...] = (
    "GestureStub",
    "StatusBar",
    "NavigationBar",
    "Taskbar",
    "ScreenDecorOverlay",
    "EdgeBackGestureHandler",
    "MiuiShellDropTarget",
    "ImageWallpaper",
    "InputMethod",
)

# Launcher packages that sit behind apps (ignored only when NOT the focused app and NOT Recents).
LAUNCHER_PACKAGES: set[str] = {
    "com.miui.home",
    "com.mi.android.globallauncher",
    "com.sec.android.app.launcher",
    "com.google.android.apps.nexuslauncher",
    "com.android.launcher3",
    "com.oneplus.launcher",
    "com.oppo.launcher",
    "com.huawei.android.launcher",
}

# Window titles indicating private system overlays (notifications, OTP heads-up, PIN/biometric,
# lockscreen, or app-switcher previews).
SENSITIVE_SYSTEM_WINDOW_KEYWORDS: tuple[str, ...] = (
    "notificationshade",
    "notificationmodal",
    "headsup",
    "biometricprompt",
    "sysuibiometric",
    "keyguard",
    "bouncer",
    "quicksettings",
    "credential",
    "applock",
    "securityinput",
)

MIN_MAX_SIZE = 128
MAX_MAX_SIZE = 4096


def _parse_env_list(name: str) -> tuple[str, ...]:
    raw = os.environ.get(name, "").strip()
    if not raw:
        return ()
    return tuple(x.strip() for x in raw.split(",") if x.strip())


def get_study_packages() -> tuple[str, ...]:
    return DEFAULT_STUDY_PACKAGES + _parse_env_list("PAD_STUDY_EXTRA_APPS")


def get_blocked_packages() -> tuple[str, ...]:
    return DEFAULT_BLOCKED_PACKAGES + _parse_env_list("PAD_STUDY_BLOCKED_APPS")


def get_default_port() -> int:
    raw = os.environ.get("PAD_STUDY_PORT", "").strip()
    if not raw:
        return 5555
    try:
        port = int(raw)
        return port if 1 <= port <= 65535 else 5555
    except ValueError:
        return 5555


def get_cache_file() -> Path:
    raw = os.environ.get("PAD_STUDY_IP_CACHE", "").strip()
    if raw:
        return Path(raw).expanduser()
    return Path.home() / ".config/pad-study-mcp/device"


def allow_blocked_override() -> bool:
    return os.environ.get("PAD_STUDY_ALLOW_BLOCKED", "").strip().lower() in ("1", "true", "yes")


def find_adb() -> str:
    env_adb = os.environ.get("PAD_STUDY_ADB", "").strip()
    if env_adb:
        p = Path(env_adb).expanduser()
        if p.exists():
            return str(p)
        raise FileNotFoundError(f"PAD_STUDY_ADB points to missing path: {env_adb}")

    found = shutil.which("adb")
    if found:
        return found

    candidates = [
        Path.home() / ".local/bin/adb",
        Path.home() / "Library/Android/sdk/platform-tools/adb",
        Path.home() / "Android/Sdk/platform-tools/adb",
        Path("/opt/homebrew/bin/adb"),
        Path("/usr/local/bin/adb"),
    ]
    if os.name == "nt":
        local_app = os.environ.get("LOCALAPPDATA", "")
        if local_app:
            candidates.insert(0, Path(local_app) / "Android/Sdk/platform-tools/adb.exe")

    for candidate in candidates:
        if candidate.exists():
            return str(candidate)

    raise FileNotFoundError(
        "adb binary not found. Install Android Platform-Tools, add adb to PATH, or set PAD_STUDY_ADB."
    )


def _run_adb(args: list[str], timeout: float = 10.0, text: bool = True) -> subprocess.CompletedProcess:
    cmd = [find_adb(), *args]
    return subprocess.run(cmd, capture_output=True, text=text, timeout=timeout)


def classify_transport(serial: str) -> str:
    if ":" in serial or "_adb-tls-" in serial or serial.endswith("._tcp"):
        return "wireless"
    return "usb"


def _is_bare_ip(value: str) -> bool:
    try:
        ipaddress.ip_address(value)
        return True
    except ValueError:
        return False


def format_target_spec(raw: str) -> str:
    """Normalize a device selector: preserve USB serials & host:port, add :port only for bare IPs."""
    s = raw.strip()
    if not s:
        return ""
    if _is_bare_ip(s):
        port = get_default_port()
        if ":" in s:  # bare IPv6
            return f"[{s}]:{port}"
        return f"{s}:{port}"
    return s


def _list_adb_devices() -> list[tuple[str, str]]:
    """Return list of (serial, state) pairs from `adb devices`."""
    res = _run_adb(["devices"], timeout=5.0)
    if res.returncode != 0:
        return []
    out: list[tuple[str, str]] = []
    for line in res.stdout.splitlines()[1:]:
        parts = line.split()
        if len(parts) >= 2:
            out.append((parts[0], parts[1]))
    return out


def get_configured_device() -> str | None:
    env_dev = os.environ.get("PAD_STUDY_DEVICE", "").strip()
    if env_dev:
        return format_target_spec(env_dev)
    cache_file = get_cache_file()
    try:
        if cache_file.exists():
            for line in cache_file.read_text(encoding="utf-8").splitlines():
                stripped = line.strip()
                if stripped and not stripped.startswith("#"):
                    return format_target_spec(stripped)
    except OSError:
        return None
    return None


def _try_wireless_connect(target: str, force_disconnect: bool = False) -> None:
    if force_disconnect:
        try:
            _run_adb(["disconnect", target], timeout=2.5)
        except subprocess.TimeoutExpired:
            pass
    try:
        _run_adb(["connect", target], timeout=3.5)
    except subprocess.TimeoutExpired:
        pass


def resolve_device(
    preferred_device: str = "",
    allow_reconnect: bool = True,
) -> tuple[str | None, str]:
    """Return (serial, transport) or (None, human_reason)."""
    entries = _list_adb_devices()
    online = [s for s, st in entries if st == "device"]
    offline = [s for s, st in entries if st == "offline"]
    unauthorized = [s for s, st in entries if st == "unauthorized"]

    # 1. Explicit call override or PAD_STUDY_DEVICE takes strict precedence over unrelated phones/emulators.
    explicit = format_target_spec(preferred_device) if preferred_device.strip() else ""
    env_explicit = (
        format_target_spec(os.environ.get("PAD_STUDY_DEVICE", ""))
        if os.environ.get("PAD_STUDY_DEVICE", "").strip()
        else ""
    )
    pinned_target = explicit or env_explicit

    if pinned_target:
        if pinned_target in online:
            return pinned_target, classify_transport(pinned_target)
        if pinned_target in unauthorized:
            return None, f"Device {pinned_target} is unauthorized — tap 'Allow USB debugging' on the tablet."
        if allow_reconnect and classify_transport(pinned_target) == "wireless":
            _try_wireless_connect(pinned_target, force_disconnect=(pinned_target in offline))
            entries = _list_adb_devices()
            online = [s for s, st in entries if st == "device"]
            unauthorized = [s for s, st in entries if st == "unauthorized"]
            if pinned_target in online:
                return pinned_target, "wireless_reconnected"
            if pinned_target in unauthorized:
                return None, f"Device {pinned_target} is unauthorized — tap 'Allow' on the tablet."
        return None, f"Configured device {pinned_target} is offline or not connected."

    # 2. No pinned device: prefer online USB, then online wireless.
    if online:
        usb = [s for s in online if classify_transport(s) == "usb"]
        net = [s for s in online if classify_transport(s) == "wireless"]
        chosen = (usb + net)[0]
        return chosen, classify_transport(chosen)

    # 3. Try reconnecting to cached wireless/Tailscale target (or stale offline wireless device).
    if allow_reconnect:
        cached = get_configured_device()
        stale_net = [s for s in offline if classify_transport(s) == "wireless"]
        candidate = cached or (stale_net[0] if stale_net else None)
        if candidate and classify_transport(candidate) == "wireless":
            _try_wireless_connect(candidate, force_disconnect=(candidate in offline))
            entries = _list_adb_devices()
            online = [s for s, st in entries if st == "device"]
            unauthorized = [s for s, st in entries if st == "unauthorized"]
            if online:
                return online[0], "wireless_reconnected"

    if unauthorized:
        return (
            None,
            f"Android device {unauthorized[0]} is unauthorized — accept the 'Allow USB debugging' prompt on the tablet.",
        )
    if offline:
        return None, f"Android device {offline[0]} is offline — reconnect USB or run adb connect."
    return None, "No authorized Android tablet online via USB or Wi-Fi/Tailscale."


@dataclass
class DeviceState:
    parse_ok: bool
    awake: bool
    locked: bool
    focused_package: str | None
    focused_window_name: str | None
    visible_packages: list[str]
    study_packages: list[str]
    blocked_packages: list[str]
    untrusted_packages: list[str]
    secure_flag_visible: bool = False
    sensitive_system_overlay: str | None = None
    battery_level: int | None = None
    parse_errors: list[str] = field(default_factory=list)


def matches_allowlist(pkg: str, patterns: Iterable[str]) -> bool:
    """Strict exact or dot-boundary prefix match (prevents substring spoofing)."""
    pkg_l = pkg.lower()
    for pat in patterns:
        pat_l = pat.lower().strip()
        if not pat_l or "." not in pat_l:
            continue
        if pkg_l == pat_l or pkg_l.startswith(pat_l + "."):
            return True
    return False


def matches_blocklist(pkg: str, patterns: Iterable[str]) -> bool:
    """Match exact package, dot-boundary prefix, wildcard glob, or dot-segment keyword."""
    pkg_l = pkg.lower()
    segments = pkg_l.split(".")
    for pat in patterns:
        pat_l = pat.lower().strip()
        if not pat_l:
            continue
        if any(ch in pat_l for ch in "*?["):
            if fnmatch.fnmatchcase(pkg_l, pat_l):
                return True
        elif "." in pat_l:
            if pkg_l == pat_l or pkg_l.startswith(pat_l + "."):
                return True
        else:
            # Single-word blocklist token (e.g. "bank", "slack"): match whole package segment
            # (ignoring generic TLD prefixes like com/org/net/app/android).
            if pat_l in ("com", "org", "net", "io", "app", "android"):
                continue
            if pat_l in segments or any(pat_l in seg for seg in segments[1:]):
                return True
    return False


def friendly_name(pkg: str | None) -> str:
    if not pkg:
        return "unknown"
    return FRIENDLY_APP_NAMES.get(pkg, pkg)


def _extract_sections(raw_output: str) -> dict[str, str]:
    sections: dict[str, list[str]] = {}
    current = "DEFAULT"
    sections[current] = []
    for line in raw_output.splitlines():
        m = re.fullmatch(r"---([A-Z_]+)---", line.strip())
        if m:
            current = m.group(1)
            sections.setdefault(current, [])
        else:
            sections.setdefault(current, []).append(line)
    return {k: "\n".join(v) for k, v in sections.items()}


def _is_sensitive_system_window(win_name: str) -> bool:
    low = win_name.lower()
    return any(kw in low for kw in SENSITIVE_SYSTEM_WINDOW_KEYWORDS)


def _is_benign_window(win_name: str, win_type: str | None) -> bool:
    if win_type and win_type in BENIGN_SYSTEM_WINDOW_TYPES:
        return True
    short = win_name.split("/")[-1]
    return any(short.startswith(pref) or win_name.startswith(pref) for pref in BENIGN_WINDOW_NAME_PREFIXES)


def _parse_window_blocks(windows_text: str, target_display: int = 0) -> tuple[set[str], bool, str | None]:
    """Parse `Window #N` blocks to catch split-screen, floating windows, dialogs, overlays & FLAG_SECURE."""
    visible_pkgs: set[str] = set()
    secure_visible = False
    sensitive_overlay: str | None = None

    blocks = re.split(r"(?=^\s*Window #\d+\s+Window\{)", windows_text, flags=re.MULTILINE)
    for block in blocks:
        header = re.search(r"Window #\d+\s+Window\{[^\s]+\s+u\d+\s+([^}]+)\}", block)
        if not header:
            continue
        win_name = header.group(1).strip()

        m_disp = re.search(r"\bmDisplayId=(\d+)\b", block)
        if m_disp and int(m_disp.group(1)) != target_display:
            continue

        on_screen = bool(re.search(r"\bisOnScreen=true\b", block))
        is_visible = bool(re.search(r"\bisVisible=true\b", block))
        # Require window to actually be on screen (and visible if isVisible is reported).
        if not on_screen:
            continue
        if re.search(r"\bisVisible=false\b", block):
            continue
        if not is_visible and re.search(r"\bmViewVisibility=0x[48]\b", block):
            continue

        m_type = re.search(r"\bty=([A-Z0-9_]+)\b", block)
        win_type = m_type.group(1) if m_type else None

        # Check FLAG_SECURE on any visible non-benign window.
        m_attrs = re.search(r"mAttrs=\{([^\n]+)", block)
        attrs_str = m_attrs.group(1) if m_attrs else ""
        if re.search(r"\bSECURE\b", attrs_str) and not _is_benign_window(win_name, win_type):
            secure_visible = True

        # Detect visible private system overlays (NotificationShade, BiometricPrompt, Keyguard, etc.).
        if _is_sensitive_system_window(win_name):
            sensitive_overlay = win_name
            continue

        if _is_benign_window(win_name, win_type):
            continue

        # Extract owning package from `package=<pkg>` (handles dialogs/PopupWindow/autofill without `/`).
        m_pkg = re.search(r"\bpackage=([a-zA-Z0-9_.]+)\b", block)
        pkg = m_pkg.group(1) if m_pkg else None
        if not pkg:
            m_hdr_pkg = re.match(r"([a-zA-Z0-9_]+\.[a-zA-Z0-9_.]+)(?:/|$)", win_name)
            if m_hdr_pkg:
                pkg = m_hdr_pkg.group(1)

        if not pkg or pkg in ("android", "com.android.systemui", "miui.systemui.plugin"):
            continue
        if pkg in LAUNCHER_PACKAGES:
            # Launcher stays behind floating windows; treat launcher only if it is the focused window.
            continue

        visible_pkgs.add(pkg)

    return visible_pkgs, secure_visible, sensitive_overlay


def parse_device_state(
    raw_output: str,
    study_packages: Iterable[str] | None = None,
    blocked_packages: Iterable[str] | None = None,
) -> DeviceState:
    """Fail-closed parser for combined sectioned ADB `dumpsys` output across Android OEMs."""
    study_pats = tuple(study_packages) if study_packages is not None else get_study_packages()
    blocked_pats = tuple(blocked_packages) if blocked_packages is not None else get_blocked_packages()

    if not raw_output or not raw_output.strip():
        return DeviceState(
            parse_ok=False,
            awake=False,
            locked=True,
            focused_package=None,
            focused_window_name=None,
            visible_packages=[],
            study_packages=[],
            blocked_packages=[],
            untrusted_packages=[],
            parse_errors=["Empty dumpsys output from device."],
        )

    sections = _extract_sections(raw_output)
    power_txt = sections.get("POWER", raw_output)
    policy_txt = sections.get("POLICY", raw_output)
    displays_txt = sections.get("DISPLAYS", raw_output)
    activities_txt = sections.get("ACTIVITIES", raw_output)
    windows_txt = sections.get("WINDOWS", raw_output)
    battery_txt = sections.get("BATTERY", "")

    parse_errors: list[str] = []

    # 1. Wakefulness (fail closed if neither mWakefulness nor Display Power state is found).
    awake: bool | None = None
    m_wake = re.search(r"\bmWakefulness=(\w+)", power_txt)
    if m_wake:
        awake = m_wake.group(1).lower() == "awake"
    else:
        m_disp_state = re.search(r"Display Power:\s*state=(\w+)", power_txt)
        if m_disp_state:
            awake = m_disp_state.group(1).upper() == "ON"
        else:
            m_scr_on = re.search(r"\bmScreenOn\s*=\s*(true|false)\b", policy_txt)
            if m_scr_on:
                awake = m_scr_on.group(1) == "true"

    if awake is None:
        awake = False
        parse_errors.append("Could not determine screen wakefulness.")

    # 2. Keyguard / Lockscreen detection across AOSP 12-16, Samsung OneUI, Xiaomi HyperOS, OxygenOS.
    locked_signals: list[bool] = []

    for pat in (
        r"\bmKeyguardShowing=(true|false)\b",
        r"\bmAodShowing=(true|false)\b",
        r"\bmShowingLockscreen=(true|false)\b",
        r"\bmDreamingLockscreen=(true|false)\b",
        r"\bisStatusBarKeyguard=(true|false)\b",
    ):
        for m in re.finditer(pat, activities_txt + "\n" + policy_txt):
            locked_signals.append(m.group(1) == "true")

    # KeyguardServiceDelegate block (`showing=true|false`) — match specifically inside that block.
    m_ksd = re.search(r"KeyguardServiceDelegate[\s\S]{0,160}?\bshowing=(true|false)\b", policy_txt)
    if m_ksd:
        locked_signals.append(m_ksd.group(1) == "true")

    if not locked_signals:
        # Fail closed if no keyguard field could be read.
        locked = True
        parse_errors.append("Could not determine lockscreen/keyguard state.")
    else:
        locked = any(locked_signals)

    # 3. Focused window & sensitive system overlay checks.
    focused_pkg: str | None = None
    focused_win: str | None = None
    sensitive_overlay: str | None = None

    m_focus = re.search(r"mCurrentFocus=Window\{[^\s]+\s+u\d+\s+([^}]+)\}", displays_txt)
    if m_focus:
        focused_win = m_focus.group(1).strip()
        if _is_sensitive_system_window(focused_win):
            sensitive_overlay = focused_win
        m_fpkg = re.match(r"([a-zA-Z0-9_]+\.[a-zA-Z0-9_.]+)(?:/|$)", focused_win)
        if m_fpkg:
            focused_pkg = m_fpkg.group(1)

    # 4. Collect all visible user packages from Windows + ResumedActivities + Focused window.
    visible, secure_visible, win_overlay = _parse_window_blocks(windows_txt)
    if win_overlay and not sensitive_overlay:
        sensitive_overlay = win_overlay

    # Resumed activities across AOSP/OEM formats (topResumedActivity=, mResumedActivity=, ResumedActivity:).
    for m in re.finditer(
        r"(?:topResumedActivity|mResumedActivity|ResumedActivity)[=:\s]+ActivityRecord\{[^\s]+\s+u\d+\s+([a-zA-Z0-9_.]+)/",
        activities_txt,
    ):
        pkg = m.group(1)
        if pkg not in ("android", "com.android.systemui") and pkg not in LAUNCHER_PACKAGES:
            visible.add(pkg)

    if focused_pkg and focused_pkg not in ("android", "com.android.systemui"):
        if focused_pkg not in LAUNCHER_PACKAGES:
            visible.add(focused_pkg)
        elif not visible:
            # Home screen / launcher is focused with no study app visible.
            visible.add(focused_pkg)

    # 5. Battery (strictly scoped to BATTERY section so `level:` never cross-matches).
    battery_level: int | None = None
    if battery_txt:
        m_batt = re.search(r"^\s*level:\s*(\d+)\s*$", battery_txt, flags=re.MULTILINE)
        if m_batt:
            battery_level = int(m_batt.group(1))

    visible_sorted = sorted(visible)
    blocked_found = [p for p in visible_sorted if matches_blocklist(p, blocked_pats)]
    study_found = [p for p in visible_sorted if p not in blocked_found and matches_allowlist(p, study_pats)]
    untrusted_found = [p for p in visible_sorted if p not in blocked_found and p not in study_found]

    return DeviceState(
        parse_ok=(len(parse_errors) == 0),
        awake=awake,
        locked=locked,
        focused_package=focused_pkg,
        focused_window_name=focused_win,
        visible_packages=visible_sorted,
        study_packages=study_found,
        blocked_packages=blocked_found,
        untrusted_packages=untrusted_found,
        secure_flag_visible=secure_visible,
        sensitive_system_overlay=sensitive_overlay,
        battery_level=battery_level,
        parse_errors=parse_errors,
    )


def inspect_device_state(serial: str, include_battery: bool = False) -> DeviceState:
    shell_parts = [
        "echo '---POWER---'",
        "dumpsys power | grep -E 'mWakefulness=|Display Power: state=' | head -n 4",
        "echo '---POLICY---'",
        "dumpsys window policy | grep -E 'Keyguard|showing=|mShowingLockscreen|mDreamingLockscreen|isStatusBarKeyguard|mScreenOn' | head -n 16",
        "echo '---DISPLAYS---'",
        "dumpsys window displays | grep -E 'mCurrentFocus=|mFocusedApp=' | head -n 4",
        "echo '---ACTIVITIES---'",
        "dumpsys activity activities | grep -E 'mKeyguardShowing|mAodShowing|mKeyguardOccluded|topResumedActivity|mResumedActivity|ResumedActivity:' | head -n 16",
        "echo '---WINDOWS---'",
        "dumpsys window windows | grep -E 'Window #[0-9]+|package=|mDisplayId=|mAttrs=|mViewVisibility=|isOnScreen=|isVisible='",
    ]
    if include_battery:
        shell_parts.extend([
            "echo '---BATTERY---'",
            "dumpsys battery | grep -E '^ *level:' | head -n 1",
        ])

    res = _run_adb(["-s", serial, "shell", "; ".join(shell_parts)], timeout=6.0)
    if res.returncode != 0:
        return DeviceState(
            parse_ok=False,
            awake=False,
            locked=True,
            focused_package=None,
            focused_window_name=None,
            visible_packages=[],
            study_packages=[],
            blocked_packages=[],
            untrusted_packages=[],
            parse_errors=[f"adb shell failed (rc={res.returncode}): {res.stderr.strip()}"],
        )
    return parse_device_state(res.stdout)


def compute_canvas_hash(img: PILImage.Image) -> str:
    """Status-bar-immune high-precision canvas hash (detects single minus-sign / decimal edits)."""
    w, h = img.size
    # Ignore thin top status bar (4%) and bottom gesture bar (3%) so clock ticks don't bust cache.
    interior = img.crop((0, int(h * 0.04), w, int(h * 0.97)))
    small = interior.convert("L").resize((320, 240), PILImage.Resampling.BILINEAR)
    # Light quantization (// 2) keeps sensitivity to tiny 10-20px math marks while absorbing 1-bit jitter.
    quantized = bytes(p // 2 for p in small.tobytes())
    return hashlib.blake2b(quantized, digest_size=8).hexdigest()


def detect_ink_crop_box(
    img: PILImage.Image,
    contrast_threshold: int = 38,
) -> tuple[int, int, int, int] | None:
    """Find a tight, generously padded bounding box around handwritten ink on a note canvas.

    Improvements over naive thresholding:
      - Orientation-aware chrome margins (preserves portrait top headers & avoids clipping).
      - Uses per-channel max-difference + MaxFilter(3) before downsampling so thin 2px strokes,
        dark-mode red/blue ink, yellow highlighter, and light graphite pencil all survive.
      - Two-pass ruled/grid-line suppression so full-width notebook lines don't blow up width.
      - Strips outer dark page gutters on bounded PDF views & side-docked toolbar strips.
      - Proportional padding and minimum crop size across all tablet resolutions.
    """
    orig_w, orig_h = img.size
    if orig_w < 100 or orig_h < 100:
        return None

    rgb = img.convert("RGB")
    is_portrait = orig_h > orig_w

    # Analysis proxy capped at <= 640px on the longest edge (never upscales small screens).
    max_dim = max(orig_w, orig_h)
    scale = min(1.0, 640.0 / max_dim)
    proxy_w = max(1, int(round(orig_w * scale)))
    proxy_h = max(1, int(round(orig_h * scale)))

    # 1. Estimate dominant canvas background RGB from the interior center region.
    sample_img = rgb.resize((proxy_w, proxy_h), PILImage.Resampling.BILINEAR)
    spx = sample_img.load()
    cx0, cx1 = int(proxy_w * 0.15), int(proxy_w * 0.85)
    cy0, cy1 = int(proxy_h * 0.20), int(proxy_h * 0.85)
    rs: list[int] = []
    gs: list[int] = []
    bs: list[int] = []
    step_x = max(1, (cx1 - cx0) // 20)
    step_y = max(1, (cy1 - cy0) // 16)
    for y in range(cy0, cy1, step_y):
        for x in range(cx0, cx1, step_x):
            r, g, b = spx[x, y]
            rs.append(r)
            gs.append(g)
            bs.append(b)
    if not rs:
        return None
    rs.sort()
    gs.sort()
    bs.sort()
    mid = len(rs) // 2
    bg_rgb = (rs[mid], gs[mid], bs[mid])

    # 2. Compute per-channel max-difference image in Pillow C-speed, dilate slightly so thin 2px
    # strokes don't vanish during downsampling, then downsample to proxy.
    bg_img = PILImage.new("RGB", (orig_w, orig_h), bg_rgb)
    diff_rgb = ImageChops.difference(rgb, bg_img)
    r_ch, g_ch, b_ch = diff_rgb.split()
    max_diff = ImageChops.lighter(ImageChops.lighter(r_ch, g_ch), b_ch)
    if scale < 0.75:
        # 3x3 max filter preserves thin 1-3px ink strokes through downscaling.
        max_diff = max_diff.filter(ImageFilter.MaxFilter(3))
    diff_proxy = max_diff.resize((proxy_w, proxy_h), PILImage.Resampling.BILINEAR)
    dpx = diff_proxy.load()

    # 3. Orientation-aware chrome exclusion bounds.
    # Portrait tablets have proportionally thinner top toolbars (~9%), landscape has ~18%.
    top_frac = 0.09 if is_portrait else 0.18
    bottom_frac = 0.94
    left_frac = 0.03
    right_frac = 0.97

    scan_x0 = int(proxy_w * left_frac)
    scan_x1 = int(proxy_w * right_frac)
    scan_y0 = int(proxy_h * top_frac)
    scan_y1 = int(proxy_h * bottom_frac)

    # Detect narrow side-docked vertical toolbars (left/right 9% strips separated by a clean gap
    # from canvas content) so Notein/Concepts/Krita sidebars don't stretch the crop.
    side_band = max(4, int(proxy_w * 0.09))
    span_y = max(1, scan_y1 - scan_y0)

    def _has_gutter_band(x_start: int, x_end: int) -> bool:
        """True if an edge band is mostly non-background (e.g. dark PDF side gutter)."""
        total = 0
        high = 0
        for x in range(x_start, x_end):
            for y in range(scan_y0, scan_y1, 2):
                total += 1
                if dpx[x, y] >= contrast_threshold:
                    high += 1
        return total > 0 and (high / total) > 0.70

    # Trim dark outer PDF page gutters on left/right before ink scanning.
    while scan_x0 + 4 < int(proxy_w * 0.35) and _has_gutter_band(scan_x0, scan_x0 + 4):
        scan_x0 += 4
    while scan_x1 - 4 > int(proxy_w * 0.65) and _has_gutter_band(scan_x1 - 4, scan_x1):
        scan_x1 -= 4

    # 4. Two-pass ruled/grid-line suppression BEFORE side-toolbar gap detection
    # so horizontal notebook lines don't mask the empty gap beside a docked left/right toolbar.
    span_x = max(1, scan_x1 - scan_x0)
    if span_x < 20 or span_y < 20:
        return None

    raw_row_counts = [0] * proxy_h
    raw_col_counts = [0] * proxy_w
    for y in range(scan_y0, scan_y1):
        rc = 0
        for x in range(scan_x0, scan_x1):
            if dpx[x, y] >= contrast_threshold:
                rc += 1
                raw_col_counts[x] += 1
        raw_row_counts[y] = rc

    rule_rows = {y for y in range(scan_y0, scan_y1) if raw_row_counts[y] > int(span_x * 0.65)}
    rule_cols = {x for x in range(scan_x0, scan_x1) if raw_col_counts[x] > int(span_y * 0.65)}

    # Detect isolated vertical floating/docked toolbar on left or right edge (ignoring ruled lines).
    col_hits = [0] * proxy_w
    for y in range(scan_y0, scan_y1):
        if y in rule_rows:
            continue
        for x in range(scan_x0, scan_x1):
            if x in rule_cols:
                continue
            if dpx[x, y] >= contrast_threshold:
                col_hits[x] += 1

    left_limit = min(scan_x1 - 1, scan_x0 + side_band)
    min_bar_hits = max(6, int(span_y * 0.12))
    left_bar_cols = [x for x in range(scan_x0, left_limit) if col_hits[x] >= min_bar_hits]
    if left_bar_cols:
        bar_end = left_bar_cols[-1]
        for gap_x in range(bar_end + 1, min(scan_x1 - 1, bar_end + 8)):
            if col_hits[gap_x] == 0 and col_hits[gap_x + 1] == 0:
                scan_x0 = gap_x + 2
                break

    right_limit = max(scan_x0 + 1, scan_x1 - side_band)
    right_bar_cols = [x for x in range(right_limit, scan_x1) if col_hits[x] >= min_bar_hits]
    if right_bar_cols:
        bar_start = right_bar_cols[0]
        for gap_x in range(bar_start - 1, max(scan_x0 + 1, bar_start - 8), -1):
            if col_hits[gap_x] == 0 and col_hits[gap_x - 1] == 0:
                scan_x1 = gap_x - 1
                break

    if (scan_x1 - scan_x0) < 20:
        return None

    # Detect isolated floating corner nav pill in landscape (e.g. StarNote/Notein `<- o ->` widget
    # near top-right) ONLY when surrounded by empty canvas whitespace on its left and bottom edges
    # so real continuous handwriting reaching the top-right corner is never clipped.
    ignore_tr_pill = False
    pill_x0 = int(proxy_w * 0.82)
    pill_y1 = int(proxy_h * 0.28)
    if not is_portrait and scan_x1 > pill_x0 + 4 and scan_y0 < pill_y1 - 4:
        left_moat_clean = all(
            all(dpx[mx, my] < contrast_threshold for my in range(scan_y0, min(scan_y1, pill_y1 + 4)))
            for mx in range(max(scan_x0, pill_x0 - 3), pill_x0 + 1)
        )
        bottom_moat_clean = all(
            all(dpx[mx, my] < contrast_threshold for mx in range(pill_x0, scan_x1))
            for my in range(pill_y1, min(scan_y1, pill_y1 + 4))
        )
        if left_moat_clean and bottom_moat_clean:
            ignore_tr_pill = True

    # Pass 2: Accumulate true ink counts EXCLUDING ruled/grid rows & columns, stripped sidebars,
    # and any isolated top-right floating nav pill.
    row_counts = [0] * proxy_h
    col_counts = [0] * proxy_w
    total_ink = 0
    for y in range(scan_y0, scan_y1):
        if y in rule_rows:
            continue
        rc = 0
        for x in range(scan_x0, scan_x1):
            if x in rule_cols:
                continue
            if ignore_tr_pill and x >= pill_x0 and y <= pill_y1:
                continue
            if dpx[x, y] >= contrast_threshold:
                rc += 1
                col_counts[x] += 1
        row_counts[y] = rc
        total_ink += rc

    if total_ink < 6:
        return None

    # Keep rows/cols with real ink (allow >=1 hit per col so thin horizontal lines aren't dropped,
    # while requiring the bounding box to have real area/ink density).
    active_rows = [y for y in range(scan_y0, scan_y1) if row_counts[y] >= 2]
    active_cols = [x for x in range(scan_x0, scan_x1) if col_counts[x] >= 1]

    # Fallback if a single very thin horizontal stroke exists (1px tall in proxy).
    if not active_rows:
        active_rows = [y for y in range(scan_y0, scan_y1) if row_counts[y] >= 1]
    if not active_rows or not active_cols:
        return None

    ix0, ix1 = active_cols[0], active_cols[-1]
    iy0, iy1 = active_rows[0], active_rows[-1]

    # Map back to original full-resolution coordinates.
    x0 = int(ix0 / scale)
    x1 = int((ix1 + 1) / scale)
    y0 = int(iy0 / scale)
    y1 = int((iy1 + 1) / scale)

    # Proportional padding so edge exponents, minus signs, and headers are never clipped.
    crop_w = x1 - x0
    crop_h = y1 - y0
    pad_x = max(int(orig_w * 0.05), int(crop_w * 0.14))
    pad_y = max(int(orig_h * 0.05), int(crop_h * 0.16))

    min_top = int(orig_h * (0.04 if is_portrait else 0.15))
    x0 = max(0, x0 - pad_x)
    x1 = min(orig_w, x1 + pad_x)
    y0 = max(min_top, y0 - pad_y)
    y1 = min(orig_h, y1 + pad_y)

    # Proportional minimum crop window (scales cleanly from 1280x800 to 3200x2136).
    min_crop_w = min(orig_w, max(480, int(orig_w * 0.30)))
    min_crop_h = min(orig_h - min_top, max(320, int(orig_h * 0.30)))

    if (x1 - x0) < min_crop_w:
        cx = (x0 + x1) // 2
        x0 = max(0, cx - min_crop_w // 2)
        x1 = min(orig_w, x0 + min_crop_w)
        x0 = max(0, x1 - min_crop_w)
    if (y1 - y0) < min_crop_h:
        cy = (y0 + y1) // 2
        y0 = max(min_top, cy - min_crop_h // 2)
        y1 = min(orig_h, y0 + min_crop_h)
        y0 = max(min_top, y1 - min_crop_h)

    # If the padded crop already covers >= 80% of the full screen, keep the full frame cleanly.
    if ((x1 - x0) * (y1 - y0)) >= (orig_w * orig_h * 0.80):
        return None

    return (x0, y0, x1, y1)


def clamp_max_size(max_size: int) -> int:
    return max(MIN_MAX_SIZE, min(MAX_MAX_SIZE, int(max_size)))


def encode_jpeg(img: PILImage.Image, max_size: int = 1200, quality: int = 86) -> tuple[bytes, tuple[int, int]]:
    out = img.convert("RGB")
    limit = clamp_max_size(max_size)
    if max(out.size) > limit:
        out.thumbnail((limit, limit), PILImage.Resampling.LANCZOS)
    buf = io.BytesIO()
    out.save(buf, format="JPEG", quality=quality, optimize=True)
    return buf.getvalue(), out.size


class CaptureError(RuntimeError):
    def __init__(self, message: str, likely_flag_secure: bool = False) -> None:
        super().__init__(message)
        self.likely_flag_secure = likely_flag_secure


def capture_raw_png(serial: str) -> PILImage.Image:
    res = _run_adb(["-s", serial, "exec-out", "screencap", "-p"], timeout=12.0, text=False)
    if res.returncode != 0:
        err = res.stderr.decode("utf-8", errors="replace").strip() if isinstance(res.stderr, bytes) else str(res.stderr)
        raise CaptureError(f"screencap failed (rc={res.returncode}): {err}")
    if not res.stdout:
        raise CaptureError(
            "screencap returned 0 bytes (likely blocked by FLAG_SECURE on a protected app).",
            likely_flag_secure=True,
        )
    try:
        img = PILImage.open(io.BytesIO(res.stdout))
        img.load()
        return img
    except (UnidentifiedImageError, OSError) as exc:
        raise CaptureError(f"Could not decode PNG from screencap: {exc}", likely_flag_secure=True) from exc


def _pick_active_study_app(state: DeviceState) -> str:
    if state.focused_package and state.focused_package in state.study_packages:
        return friendly_name(state.focused_package)
    if state.study_packages:
        return friendly_name(state.study_packages[0])
    return friendly_name(state.focused_package)


def _evaluate_privacy_gate(state: DeviceState, allow_any_app: bool) -> dict | None:
    """Return a refusal payload dict if capture must be blocked, else None."""
    if not state.parse_ok:
        return {
            "status": "state_unverified",
            "reason": "Failed to verify tablet wake/lock state; refusing capture (fail-closed).",
            "errors": state.parse_errors,
        }
    if not state.awake or state.locked:
        return {
            "status": "screen_off_or_locked",
            "awake": state.awake,
            "locked": state.locked,
        }
    if state.secure_flag_visible and not allow_blocked_override():
        return {
            "status": "blocked_for_privacy",
            "reason": "A FLAG_SECURE protected window is visible on screen.",
            "visible_apps": [friendly_name(p) for p in state.visible_packages],
        }
    if state.sensitive_system_overlay and not allow_blocked_override():
        return {
            "status": "blocked_for_privacy",
            "reason": f"Sensitive system overlay visible ({state.sensitive_system_overlay}).",
        }
    if state.blocked_packages and not allow_blocked_override():
        return {
            "status": "blocked_for_privacy",
            "reason": "A sensitive app is visible on screen.",
            "blocked_apps": [friendly_name(p) for p in state.blocked_packages],
        }
    if not allow_any_app:
        if state.untrusted_packages:
            if state.study_packages:
                return {
                    "status": "untrusted_covisible_app",
                    "reason": "A non-study app is co-visible alongside your note app (split-screen/floating window).",
                    "study_apps": [friendly_name(p) for p in state.study_packages],
                    "other_visible_apps": [friendly_name(p) for p in state.untrusted_packages],
                }
            return {
                "status": "skipped_non_study_app",
                "reason": "No allowlisted note/study app is currently visible.",
                "visible_apps": [friendly_name(p) for p in state.visible_packages],
            }
        if not state.study_packages:
            return {
                "status": "skipped_non_study_app",
                "reason": "No allowlisted note/study app is currently visible.",
                "visible_apps": [friendly_name(p) for p in state.visible_packages],
            }
    return None


def _text_block(payload: dict) -> TextContent:
    return TextContent(type="text", text=json.dumps(payload))


def _image_block(jpg_bytes: bytes) -> ImageContent:
    return ImageContent(
        type="image",
        data=base64.b64encode(jpg_bytes).decode("ascii"),
        mimeType="image/jpeg",
    )


mcp = FastMCP(
    "pad-study-mcp",
    instructions=(
        "Fast, privacy-guarded reader for the user's Android study tablet. "
        "Call pad_peek() directly when checking handwritten math, accounting, finance, or study notes — "
        "no need to list devices first. Pass if_changed_since=<previous canvas_hash> on follow-up turns "
        "in the same conversation to avoid re-sending unchanged images."
    ),
)


@mcp.tool()
def pad_status(device: str = "") -> str:
    """Fast (~0.2-0.4s) health & privacy check of the Android study tablet (transport, lock state, visible apps, battery)."""
    t0 = time.monotonic()
    try:
        serial, transport = resolve_device(preferred_device=device, allow_reconnect=True)
        if not serial:
            return json.dumps({"online": False, "reason": transport})

        state = inspect_device_state(serial, include_battery=True)
        gate = _evaluate_privacy_gate(state, allow_any_app=False)
        elapsed_ms = int((time.monotonic() - t0) * 1000)
        return json.dumps(
            {
                "online": True,
                "device": serial,
                "transport": transport,
                "awake": state.awake,
                "locked": state.locked,
                "battery_pct": state.battery_level,
                "focused_app": friendly_name(state.focused_package),
                "visible_apps": [friendly_name(p) for p in state.visible_packages],
                "study_app_open": gate is None,
                "privacy_gate": gate["status"] if gate else "ready",
                "blocked_apps": [friendly_name(p) for p in state.blocked_packages],
                "untrusted_covisible_apps": [friendly_name(p) for p in state.untrusted_packages],
                "elapsed_ms": elapsed_ms,
            },
            indent=2,
        )
    except (FileNotFoundError, subprocess.TimeoutExpired, OSError) as exc:
        return json.dumps({"online": False, "status": "error", "reason": str(exc)})


@mcp.tool()
def pad_peek(
    auto_crop: bool = True,
    max_size: int = 1200,
    if_changed_since: str = "",
    allow_any_app: bool = False,
    device: str = "",
) -> list[TextContent | ImageContent]:
    """Capture the user's study tablet canvas with privacy guard, ink auto-crop, and ETag diff check.

    Args:
        auto_crop: Crop empty infinite-canvas margins & toolbars around handwritten ink for sharper OCR.
        max_size: Max output image edge in pixels (clamped to 128-4096, default 1200).
        if_changed_since: Optional canvas_hash returned by a previous pad_peek call in this chat.
            If the canvas has not changed, skips sending image bytes (0 image tokens!).
        allow_any_app: Relaxes the study-app allowlist when the user explicitly asks to view another
            non-sensitive app. Never bypasses blocked sensitive apps, FLAG_SECURE, or NotificationShade.
        device: Optional explicit ADB serial or ip:port override.
    """
    t0 = time.monotonic()
    try:
        serial, transport = resolve_device(preferred_device=device, allow_reconnect=True)
        if not serial:
            return [_text_block({"status": "offline", "reason": transport})]

        state = inspect_device_state(serial, include_battery=False)
        gate = _evaluate_privacy_gate(state, allow_any_app=allow_any_app)
        if gate is not None:
            gate["elapsed_ms"] = int((time.monotonic() - t0) * 1000)
            return [_text_block(gate)]

        raw_img = capture_raw_png(serial)
        orig_w, orig_h = raw_img.size
        canvas_hash = compute_canvas_hash(raw_img)
        active_app = _pick_active_study_app(state)

        if if_changed_since and if_changed_since.strip() == canvas_hash:
            return [
                _text_block(
                    {
                        "status": "unchanged",
                        "device": serial,
                        "transport": transport,
                        "app": active_app,
                        "canvas_hash": canvas_hash,
                        "elapsed_ms": int((time.monotonic() - t0) * 1000),
                        "note": "Canvas has not changed since your last check; reuse the previous image in context.",
                    }
                )
            ]

        crop_box: tuple[int, int, int, int] | None = None
        work_img = raw_img
        if auto_crop:
            crop_box = detect_ink_crop_box(raw_img)
            if crop_box is not None:
                work_img = raw_img.crop(crop_box)

        jpg_bytes, out_size = encode_jpeg(work_img, max_size=max_size)
        meta = {
            "status": "ok",
            "device": serial,
            "transport": transport,
            "app": active_app,
            "canvas_hash": canvas_hash,
            "screen_size": [orig_w, orig_h],
            "crop_box": list(crop_box) if crop_box else None,
            "image_size": list(out_size),
            "bytes": len(jpg_bytes),
            "elapsed_ms": int((time.monotonic() - t0) * 1000),
        }
        return [_text_block(meta), _image_block(jpg_bytes)]
    except CaptureError as exc:
        return [
            _text_block(
                {
                    "status": "capture_failed",
                    "likely_flag_secure": exc.likely_flag_secure,
                    "reason": str(exc),
                    "elapsed_ms": int((time.monotonic() - t0) * 1000),
                }
            )
        ]
    except (FileNotFoundError, subprocess.TimeoutExpired, OSError) as exc:
        return [
            _text_block(
                {
                    "status": "error",
                    "reason": str(exc),
                    "elapsed_ms": int((time.monotonic() - t0) * 1000),
                }
            )
        ]


@mcp.tool()
def pad_zoom(
    x: int,
    y: int,
    width: int,
    height: int,
    max_size: int = 1200,
    allow_any_app: bool = False,
    device: str = "",
) -> list[TextContent | ImageContent]:
    """Capture a zoomed crop of a specific region on the tablet screen (in full screen coordinates)."""
    t0 = time.monotonic()
    if width <= 0 or height <= 0 or x < 0 or y < 0:
        return [
            _text_block(
                {
                    "status": "invalid_bounds",
                    "reason": "x and y must be >= 0, and width and height must be > 0.",
                }
            )
        ]

    try:
        serial, transport = resolve_device(preferred_device=device, allow_reconnect=True)
        if not serial:
            return [_text_block({"status": "offline", "reason": transport})]

        state = inspect_device_state(serial, include_battery=False)
        gate = _evaluate_privacy_gate(state, allow_any_app=allow_any_app)
        if gate is not None:
            gate["elapsed_ms"] = int((time.monotonic() - t0) * 1000)
            return [_text_block(gate)]

        raw_img = capture_raw_png(serial)
        orig_w, orig_h = raw_img.size
        if x >= orig_w or y >= orig_h:
            return [
                _text_block(
                    {
                        "status": "invalid_bounds",
                        "reason": f"Origin ({x}, {y}) is outside screen size {orig_w}x{orig_h}.",
                        "screen_size": [orig_w, orig_h],
                    }
                )
            ]

        x0 = x
        y0 = y
        x1 = min(orig_w, x + width)
        y1 = min(orig_h, y + height)

        cropped = raw_img.crop((x0, y0, x1, y1))
        jpg_bytes, out_size = encode_jpeg(cropped, max_size=max_size, quality=90)
        meta = {
            "status": "ok",
            "device": serial,
            "transport": transport,
            "app": _pick_active_study_app(state),
            "screen_size": [orig_w, orig_h],
            "crop_box": [x0, y0, x1, y1],
            "image_size": list(out_size),
            "bytes": len(jpg_bytes),
            "elapsed_ms": int((time.monotonic() - t0) * 1000),
        }
        return [_text_block(meta), _image_block(jpg_bytes)]
    except CaptureError as exc:
        return [
            _text_block(
                {
                    "status": "capture_failed",
                    "likely_flag_secure": exc.likely_flag_secure,
                    "reason": str(exc),
                    "elapsed_ms": int((time.monotonic() - t0) * 1000),
                }
            )
        ]
    except (FileNotFoundError, subprocess.TimeoutExpired, OSError) as exc:
        return [
            _text_block(
                {
                    "status": "error",
                    "reason": str(exc),
                    "elapsed_ms": int((time.monotonic() - t0) * 1000),
                }
            )
        ]


def run_doctor(device: str = "") -> int:
    """Human-friendly CLI diagnostics (`pad-study-mcp doctor`)."""
    print("pad-study-mcp doctor")
    print("=" * 40)
    try:
        adb_path = find_adb()
        ver = _run_adb(["version"], timeout=5.0).stdout.splitlines()[0]
        print(f"ADB binary : {adb_path} ({ver})")
    except Exception as exc:
        print(f"ADB binary : MISSING ({exc})")
        return 1

    print(f"Status     : {pad_status(device=device)}")
    return 0


def main() -> None:
    parser = argparse.ArgumentParser(
        prog="pad-study-mcp",
        description="Privacy-guarded, ink-auto-cropping MCP server for Android study tablets.",
    )
    parser.add_argument(
        "command",
        nargs="?",
        default="serve",
        choices=["serve", "doctor"],
        help="Run the stdio MCP server (default) or run 'doctor' to test tablet connectivity.",
    )
    parser.add_argument("--device", default="", help="Optional ADB serial or ip:port for doctor.")
    args = parser.parse_args()

    if args.command == "doctor":
        sys.exit(run_doctor(device=args.device))
    mcp.run(transport="stdio")


if __name__ == "__main__":
    main()
