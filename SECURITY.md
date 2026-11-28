# Security & Privacy Policy

`pad-study-mcp` is designed so an AI coding/study agent can read your handwritten notes from an Android tablet **without ever silently seeing your private messages, banking apps, password managers, notifications, or lock screen**.

---

## 1. Fail-Closed Privacy Model

Before `pad_peek` or `pad_zoom` captures a single pixel (`adb exec-out screencap -p`), it inspects device power state and **every visible Android window** in a single ADB shell pass:

1. **Wake & Lock Gate:** Parses `dumpsys power` and `dumpsys window` across AOSP, Samsung OneUI, Xiaomi HyperOS, and OnePlus OxygenOS. If the screen is off, dozing, or the keyguard/lock screen is active, capture is refused (`screen_off_or_locked`).
2. **All-Window Inspection (Split-Screen, Floating & Picture-in-Picture):** Parses every `Window #N` block — not just the top focused activity — so a floating chat bubble, split-screen banking app, or autofill overlay co-visible alongside your note app is always detected.
3. **Hard-Blocked Surfaces:**
   - Any window with `FLAG_SECURE`
   - `NotificationShade`, `Keyguard`, `StatusBar`, or `BiometricPrompt`
   - Built-in sensitive package list & patterns (password managers, authenticators, banking/payment apps, messaging, email, VPN/system settings) plus any custom `PAD_STUDY_BLOCKED_APPS`
   - Passing `allow_any_app=True` **cannot** bypass hard-blocked packages or `FLAG_SECURE` unless the user explicitly sets `PAD_STUDY_ALLOW_BLOCKED=1` in their own local MCP environment.
4. **Strict Study Allowlist:** By default, capture proceeds only when **at least one** allowlisted study app is visible **and** every non-system co-visible window is also an allowlisted study app (e.g., split-screen PDF viewer + note app is allowed; note app + WhatsApp is refused).
5. **Local-Only Processing:** All ADB commands, window checks, Pillow ink auto-cropping, and ETag hashing run locally on your machine. No external servers, telemetry, or cloud relays are used by `pad-study-mcp`.

---

## 2. Network & Campus / Public Wi-Fi Hygiene

When using wireless ADB on school, café, or public Wi-Fi:

- **Prefer USB-C** on untrusted networks where possible — zero open network ports and sub-second latency.
- **Tailscale / WireGuard encrypts transport, but note `adb tcpip 5555` binding:** Tailscale encrypts traffic between your computer and tablet end-to-end over WireGuard (you do **not** need a commercial VPN on top of it, and Android only allows one active VPN slot at a time). However, `adb tcpip 5555` listens on `0.0.0.0:5555` (both the Tailscale interface and local Wi-Fi). Although ADB still requires explicit RSA host-key authorization on the tablet screen before any unknown host can execute commands, leaving port `5555` open on public Wi-Fi without AP client isolation is unnecessary exposure.
- **Recommended wireless hygiene:**
  - Use Android's built-in **Wireless debugging** (TLS + 6-digit pairing code, auto-disables on untrusted Wi-Fi networks) when on shared Wi-Fi, **or**
  - Close TCP ADB when leaving your desk by running `adb -s <target> usb` (or rebooting the tablet, which resets `tcpip 5555`).

---

## 3. Reporting a Vulnerability

If you discover a privacy-gate bypass, window-parser edge case on an Android OEM skin, or security issue:

- Please open a **GitHub Security Advisory** (private vulnerability report) on [`shadjosef/pad-study-mcp`](https://github.com/shadjosef/pad-study-mcp/security/advisories), or open an issue with sanitized `dumpsys window` output (strip any personal package names or window titles first).
- Never commit personal Tailscale/LAN IPs, ADB serial numbers, or screenshots containing personal data to issues or PRs.
