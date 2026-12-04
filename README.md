# Redmi Pulse

**A safe, interactive check-up and speed helper for Redmi, Xiaomi, POCO, and Android phones.**

Redmi Pulse inspects what is actually slowing your phone down, adapts automatically to your phone's hardware (60 / 90 / 120 / 144 Hz screens, 4 GB / 6 GB / 8+ GB RAM, HyperOS/MIUI or standard Android), walks you through reversible speed fixes one by one, and benchmarks before vs. after so you can see real numbers instead of guessing.

> **Community project** — not made, endorsed, or supported by Xiaomi or Google.

---

## Safety Promise

- **Zero apps uninstalled:** Redmi Pulse never runs `pm uninstall` or deletes any user or system app.
- **Zero data cleared:** It never wipes storage, resets settings, or clears app data (`pm clear`).
- **No root or unlocked bootloader required.**
- **Read-only first:** The initial scan only reads diagnostics and shows you a plain-English diagnosis card.
- **Explicit confirmation + automatic undo:** Every change shows `current value -> new value` and asks `[y/N]` first. Original values are saved locally in `~/.redmi-pulse/journal.json` so you can undo any single change or restore everything at once.
- **100% local & private:** Zero telemetry, zero analytics, zero network calls. Full device serials are masked (`…8GIW4`) in reports.

---

## Adapts Automatically to Any Phone

Redmi Pulse probes your device at runtime instead of hardcoding values for a single phone model:

| Capability | How Redmi Pulse adapts |
|---|---|
| **Refresh rate (60 / 90 / 120 / 144 Hz)** | Reads your screen's `supportedRefreshRates` and `supportedModes` directly from `dumpsys display`. Offers only the exact rates your display actually supports (`90 Hz`, `120 Hz`, `144 Hz`, etc.) via HyperOS (`miui_refresh_rate`) or standard Android (`min_refresh_rate` / `peak_refresh_rate`). |
| **RAM size (3–4 GB vs 6 GB vs 8+ GB)** | Reads `/proc/meminfo`. Low-RAM devices (`<= 4.5 GiB`) get swap-pressure warnings and cached-process optimization; 8+ GB devices skip aggressive cached-process caps so multitasking isn't crippled. |
| **OEM / Android differences** | Detects HyperOS/MIUI controls (`miui_refresh_rate`, `speed_mode`) only when present; falls back cleanly to standard Android settings on Pixel, Samsung, Motorola, Nothing, etc. |
| **Core apps (Launcher, Dialer, SMS, Keyboard)** | Discovers your phone's active HOME launcher, default Dialer, default SMS app, and active keyboard dynamically via Android roles and `package resolve-activity` instead of assuming fixed package names. |
| **Thermal vs HAL health** | Separates stale framework thermal cache from live HAL sensor temperatures (`SKIN`, `CPU`, `BATTERY`), flagging when a stuck thermal status is throttling your phone or blocking background app compilation (`bg-dexopt`). |

---

## How to Use It (Choose Any Method)

### Method 1 — Directly on Your Phone (Recommended, No PC Needed)

You can run the full Python Redmi Pulse tool **right on your phone** using **Termux** + Android's built-in **Wireless Debugging** (Android 11+):

1. **Install Termux** from F-Droid (or GitHub Releases) — avoid the outdated Play Store build.
2. Inside Termux, install Python, ADB (`android-tools`), and git:
   ```bash
   pkg update && pkg upgrade -y
   pkg install python android-tools git -y
   ```
3. **Clone this repository:**
   ```bash
   git clone <your-repo-url>
   cd redmi-pulse
   ```
4. **Enable Wireless Debugging on your phone:**
   - Open **Settings → About phone** and tap **OS version / Build number** 7 times to unlock **Developer options**.
   - Open **Settings → Additional settings → Developer options** (or **System → Developer options**).
   - Enable **Wireless debugging** (and **USB debugging (Security settings)** on Xiaomi/HyperOS if you want to toggle settings smoothly).
5. **Pair Termux with your own phone once (using split-screen):**
   - Open **Wireless debugging → Pair device with pairing code** to view the `IP:PORT` and 6-digit code.
   - Put Termux and Settings in split-screen (or floating window) so the pairing code stays visible, then run:
     ```bash
     adb pair IP:PAIR_PORT
     ```
     Enter the 6-digit pairing code when prompted.
   - Back on the main Wireless debugging screen, note the main **IP address & Port** (different from the pairing port) and connect:
     ```bash
     adb connect IP:CONNECT_PORT
     ```
6. **Run Redmi Pulse:**
   ```bash
   python redmi_boost.py
   ```
   Pick your phone from the numbered list to run a check-up, Guided Speed Boost, app compilation, benchmarks, or Undo!

---

### Method 2 — Directly on Your Phone with Shizuku (No PC, Lightweight Menu)

If you already use **Shizuku** (`rish`), you can run the standalone on-phone shell helper without `adb connect`:

1. Install **Shizuku** and **Termux** (from F-Droid / GitHub).
2. Open **Shizuku**, start it via Wireless Debugging, and tap **Use Shizuku in terminal apps** → export `rish` and `rish_shizuku.dex` into `redmi-pulse/on-phone/` (or anywhere on your Termux `PATH`).
3. Run:
   ```bash
   cd redmi-pulse/on-phone
   bash redmi_pulse_on_phone.sh
   ```
   You can also run subcommands directly:
   ```bash
   bash redmi_pulse_on_phone.sh scan      # read-only check-up
   bash redmi_pulse_on_phone.sh boost     # adaptive 60/90/120/144 Hz + animations + blur + RAM-aware boost
   bash redmi_pulse_on_phone.sh compile   # ART compile core apps or search/pick any app
   bash redmi_pulse_on_phone.sh restrict  # restrict background work on a chosen heavy app
   bash redmi_pulse_on_phone.sh undo      # restore all saved settings
   ```

---

### Method 3 — From a Laptop / PC (Windows, macOS, or Linux)

1. **Prerequisites:**
   - **Python 3.10+** (`python.org`)
   - **Android Platform Tools (`adb`)** installed and available on your `PATH`
   - A **USB data cable** (not charge-only)
2. **On the phone:**
   - Enable **Developer options → USB debugging** (and on Xiaomi/HyperOS, **USB debugging (Security settings)** if prompted when changing settings).
   - Plug the phone in, unlock the screen, choose **File Transfer** if asked, and tap **Allow USB debugging**.
3. **In your computer's terminal:**
   ```bash
   cd redmi-pulse
   python redmi_boost.py
   ```
   *(On Windows, if `python` is not recognized, run `py redmi_boost.py`.)*

---

## Menu & Command Walkthrough

When you run `python redmi_boost.py`, it performs a **read-only scan**, displays a **Diagnosis Card** highlighting what may be slowing *your* phone down, saves a private Markdown report under `~/.redmi-pulse/reports/`, and shows the interactive menu:

1. **Guided Speed Boost (recommended)** — Walks you one-by-one through every reversible tweak supported by your phone (lowering animations to `0.5×`, disabling window blurs & wallpaper zoom, unlocking your display's highest supported Hz — e.g. `90 Hz`, `120 Hz`, or `144 Hz`, enabling HyperOS Speed Mode if present, and optionally ART-compiling your core apps).
2. **Choose an individual safe fix** — Pick a single tweak: `0.5×` or `0.0×` animations, disable window blurs, disable wallpaper zoom, any detected display Hz rate, HyperOS Speed Mode, compile a chosen app, or restrict background work (`RUN_ANY_IN_BACKGROUND ignore`) on a chosen app.
3. **Compile core phone apps (ART speed-profile)** — Compiles your phone's discovered launcher, dialer, SMS app, keyboard, SystemUI, and Settings ahead-of-time (`cmd package compile -m speed-profile -f`). Especially helpful when thermal bugs or updates leave apps running uncompiled (`verify`).
4. **Benchmark an app (with before/after comparison)** — Search or pick any installed app (type e.g. `whats`, `disc`, `chrome` to filter!) and measure **Cold launch (n=3)**, **Warm return (n=3)**, or **Interactive scroll frames** (`dumpsys gfxinfo`). If you benchmark the same app again later in the session after applying fixes, Redmi Pulse prints the exact `Before -> After` delta in milliseconds and percentage.
5. **Undo a previous change** — Shows all active changes recorded for your phone, letting you restore one change or restore everything back to its exact original values.
6. **Re-scan phone** — Re-runs the read-only health check.

### Direct CLI Subcommands

```bash
python redmi_boost.py scan        # Read-only check-up + diagnosis card, then exit
python redmi_boost.py boost       # Run Guided Speed Boost directly
python redmi_boost.py fix         # Pick one safe fix
python redmi_boost.py benchmark   # Benchmark an app you choose
python redmi_boost.py undo        # Restore a previous change
python redmi_boost.py report      # Show the latest local report (no phone needed)
python redmi_boost.py --plain     # Disable terminal colors
```

---

## Troubleshooting

### "No phones are listed yet"
- Use a USB cable that supports data (not charging-only).
- Unlock the phone and set USB mode to **File Transfer (MTP)** if Android asks.
- Verify **Developer options → USB debugging** is enabled.
- Reconnect the cable or run `adb kill-server && adb start-server`.

### "Needs permission" (`unauthorized`)
Unlock the phone and tap **Allow USB debugging**. Redmi Pulse never attempts to bypass Android's authorization dialog.

### Setting fails with `SecurityException` on Xiaomi / HyperOS
On some Xiaomi/HyperOS builds, changing settings via ADB requires enabling **Developer options → USB debugging (Security settings)** in addition to standard USB debugging.

### ADB server / port conflict
Redmi Pulse prints the exact error and will not kill another ADB process automatically.

---

## Honest Limits

- Redmi Pulse cannot add physical RAM or bypass controls that strictly require root.
- Some vendor skins accept a preference via `settings put` but override it in firmware; Redmi Pulse checks effective state where possible (such as active refresh rate vs. requested rate) and reports mismatches honestly.
- Benchmark runs under heavy thermal throttling (`Thermal Status >= 2`) are marked **Inconclusive** so you aren't misled by noisy numbers.
- No single run proves a permanent speed-up; compare repeated medians under similar battery and temperature conditions.

---

## Development & Tests

Redmi Pulse uses Python's standard library only — zero third-party packages required. Run the full test suite without a phone:

```bash
python -m unittest discover -v
```

Tests run against fake ADB responses and synthetic fixtures only. They never touch a live device or send network traffic.
