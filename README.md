# pad-study-mcp

A lightweight, privacy-guarded, ink-auto-cropping MCP server that lets AI agents (**Antigravity**, **Codex**, **Claude Code**, or any MCP client) read live handwritten math, accounting, finance, or STEM notes directly off an Android tablet (Samsung Galaxy Tab, Xiaomi Pad, OnePlus Pad, Boox, Pixel Tablet) over USB-C, local Wi-Fi, or Tailscale ADB — with zero cursor hijacking.

## Why this exists

General mobile-automation MCP servers are great for tapping UI buttons, but fall short when you want an AI tutor to proactively check your handwritten work while you study:

1. **Fail-closed multi-window privacy guard:** Inspects wake/lock state across AOSP, OneUI, HyperOS, and OxygenOS **and every visible window on screen** (including split-screen, floating windows, autofill overlays, `NotificationShade`, `BiometricPrompt`, and `FLAG_SECURE`) before capturing a single pixel. Automatically refuses capture if any sensitive or non-study app is co-visible alongside your note app.
2. **Orientation-aware smart ink auto-crop:** Preserves thin strokes, colored dark-mode ink, yellow highlighters, and portrait page headers while stripping toolbars, ruled/grid lines, outer dark PDF gutters, and empty infinite-canvas whitespace — turning a `3200×2136` infinite canvas into a crisp `~25 KB` focused crop for sharper OCR and lower token usage.
3. **High-precision ETag diff (`if_changed_since`):** Uses a status-bar-immune canvas hash that skips sending image bytes on unchanged follow-up turns (`0` image tokens, preventing context compaction) while still catching single-character edits like a minus sign or decimal point.
4. **USB → Wi-Fi / Tailscale auto-reconnect:** Prefers USB-C when plugged in and silently reconnects to a cached or configured wireless `<IP>:5555` target (including automatic stale-`offline` recovery) when unplugged.

## Tools

| Tool | Description |
| :--- | :--- |
| `pad_peek(auto_crop=True, max_size=1200, if_changed_since="", allow_any_app=False, device="")` | Privacy-checked, ink-auto-cropped canvas capture with ETag diffing. |
| `pad_zoom(x, y, width, height, max_size=1200, allow_any_app=False, device="")` | Validated high-detail crop of a specific region in full-screen coordinates. |
| `pad_status(device="")` | Fast (`~0.2–0.4s`) health & privacy status check: transport, lock state, battery, visible apps. |

## Quick Start (`uvx` — 1-line MCP install)

Requires Python 3.10+, `adb` (Android Platform-Tools), and USB or wireless debugging enabled on your Android tablet.

### MCP Configuration (Antigravity / Claude Code / Codex / Cursor)

```json
{
  "mcpServers": {
    "pad-study": {
      "command": "uvx",
      "args": ["--from", "git+https://github.com/shadjosef/pad-study-mcp", "pad-study-mcp"],
      "env": {
        "PAD_STUDY_DEVICE": "100.x.y.z:5555"
      }
    }
  }
}
```

### Local Editable Install & Diagnostics

```bash
git clone https://github.com/shadjosef/pad-study-mcp.git
cd pad-study-mcp
uv venv .venv
uv pip install --python .venv/bin/python -e ".[dev]"

# Verify ADB, lock state, visible apps, and privacy gate:
.venv/bin/pad-study-mcp doctor
```

## Configuration (Optional Environment Variables)

| Variable | Description |
| :--- | :--- |
| `PAD_STUDY_ADB` | Explicit path to the `adb` binary (otherwise auto-detected from `PATH` & common SDK paths). |
| `PAD_STUDY_DEVICE` | Explicit USB serial or wireless `<ip>:5555` target (takes priority if multiple Android devices are attached). |
| `PAD_STUDY_IP_CACHE` | File containing a cached wireless/Tailscale IP (defaults to `~/.config/pad-study-mcp/device`). |
| `PAD_STUDY_PORT` | Default ADB TCP port when a bare IP is supplied (default `5555`). |
| `PAD_STUDY_EXTRA_APPS` | Comma-separated extra Android package names to allowlist as study apps. |
| `PAD_STUDY_BLOCKED_APPS` | Comma-separated extra package names or `*glob*` patterns to always block. |
| `PAD_STUDY_ALLOW_BLOCKED` | Set to `1` only if you explicitly want to permit overriding `BLOCKED_PACKAGES` / `FLAG_SECURE` (default off). |

## Testing

```bash
.venv/bin/pytest -v
```

## License

MIT
