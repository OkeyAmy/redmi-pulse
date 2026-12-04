# Redmi Pulse

**A safe, interactive check-up and speed helper for Redmi, Xiaomi, POCO, and Android phones.**

Redmi Pulse inspects what is actually slowing your phone down, adapts automatically to your phone's hardware (60 / 90 / 120 / 144 Hz screens, 4 GB / 6 GB / 8+ GB RAM, HyperOS/MIUI or standard Android), walks you through reversible speed fixes one by one, and benchmarks before vs. after so you can see real numbers instead of guessing.

> **Community project** — [`OkeyAmy/redmi-pulse`](https://github.com/OkeyAmy/redmi-pulse) (not made, endorsed, or supported by Xiaomi or Google).

---

## Safety Promise

- **Zero apps uninstalled:** Redmi Pulse never runs `pm uninstall` or deletes any user or system app.
- **Zero data cleared:** It never wipes storage, resets settings, or clears app data (`pm clear`).
- **No root or unlocked bootloader required.**
- **Read-only first:** The initial scan only reads diagnostics and shows you a plain-English diagnosis card.
- **Explicit confirmation + automatic undo:** Every change shows `current value -> new value` and asks `[y/N]` first. Original values are saved locally in `~/.redmi-pulse/journal.json` so you can undo any single change or restore everything at once.
- **100% local & private:** Zero telemetry, zero analytics, zero network calls. Full device serials are masked (`…8GIW4`) in reports.

---

## Real Benchmark Results (Redmi A3 Pro — Android 16 / HyperOS 3)

Measured on a real **Redmi A3 Pro (`2409BRN2CG`, 4 GB RAM / 3.6 GiB usable, 90 Hz screen, Mali-G52 GPU)** using Redmi Pulse's reversible fixes + low-level ActivityManager/tracing/scan optimizations + ART compilation (with **zero apps uninstalled**):

| What was measured | Before (Stock / Pre-Opt) | After Optimization | Real Improvement |
|---|---:|---:|---|
| **WhatsApp cold launch** (median of 3) | 7,519 ms (stock run 1) / 1,605 ms (pre-deep) | **986 ms** (1628 / 986 / 966) | **−87%** vs stock · **−39%** vs pre-deep |
| **Discord cold launch** (median of 3) | 1,731 ms (stock) / 896 ms (pre-deep) | **787 ms** (802 / 787 / 679) | **−55%** vs stock · **−12%** vs pre-deep |
| **Chrome cold launch** (median of 3) | 3,048 ms (stock WaitTime) | **775 ms** (best **658 ms**) | **−75%** vs stock |
| **Settings cold launch** (median of 3) | 3,334 ms (stock) | **1,339 ms** (`speed-profile`) | **−60%** (~2.5× faster) |
| **Settings warm return** (median of 3) | 503 ms (pre-deep) | **373 ms** (703 / 373 / 353) | **−26%** faster switching back |
| **Background zRAM swap-out rate** | 17.85 GiB/h | **9.03 GiB/h** | **−49.4%** less memory churn |
| **Settings scroll smoothness** (`10_input_latency.sh`) | p90 = 11 ms, 0.21% janky | **p90 = 8 ms, 0.13% janky** | Smooth inside 90 Hz (`11.1 ms`) budget |
| **Active display rate while scrolling** | 60.00 Hz | **90.00 Hz** (`miui_refresh_rate 90`) | Real 90 Hz unlocked |

> **Honest note:** Your exact speed-up depends on your phone model, free storage, how many apps are open, and phone temperature. Note also that compiling very large system apps (like Settings) with full `-m speed` rather than `speed-profile` can trade slightly slower cold start (`2,986 ms` under 628 MiB free RAM) for faster warm returns (`373 ms`) and scrolling (`p90 8 ms`) — which is why Redmi Pulse defaults to `speed-profile` and treats `-m speed` as an explicit option.

---

## Adapts Automatically to Any Phone

Redmi Pulse probes your device at runtime instead of hardcoding values for a single phone model:

| Capability | How Redmi Pulse adapts |
|---|---|
| **Refresh rate (60 / 90 / 120 / 144 Hz)** | Reads your screen's `supportedRefreshRates` and `supportedModes` directly from `dumpsys display`. Offers only the exact rates your display actually supports (`90 Hz`, `120 Hz`, `144 Hz`, etc.) via HyperOS (`miui_refresh_rate`) or standard Android (`min_refresh_rate` / `peak_refresh_rate`). |
| **RAM size (3–4 GB vs 6 GB vs 8+ GB)** | Reads `/proc/meminfo`. Low-RAM devices (`<= 4.5 GiB`) get 24-slot cached-process caps and a 25% low-swap proactive cleanup threshold; 8+ GB devices skip the 24-slot cap so multitasking isn't crippled while still enabling OOM re-ranking and proactive kills. |
| **Low-level system overhead** | Probes whether `device_config`, `looper_stats`, `interaction_jank_monitor`, `binder_calls_stats`, and always-on Wi-Fi/BLE background scans are readable/writable before offering them, and snapshots every original value for Undo. |
| **OEM / Android differences** | Detects HyperOS/MIUI controls (`miui_refresh_rate`, `speed_mode`) only when present; falls back cleanly to standard Android settings on Pixel, Samsung, Motorola, Nothing, etc. |
| **Core apps (Launcher, Dialer, SMS, Keyboard)** | Discovers your phone's active HOME launcher, default Dialer, default SMS app, and active keyboard dynamically via Android roles and `package resolve-activity` instead of assuming fixed package names. |
| **Thermal vs HAL health** | Separates stale framework thermal cache from live HAL sensor temperatures (`SKIN`, `CPU`, `BATTERY`), flagging when a stuck thermal status is throttling your phone or blocking background app compilation (`bg-dexopt`). |

---

## How to Read Redmi Pulse's Output (No Tech Jargon)

### 1. Real Sample Scan Output (from a Redmi A3 Pro)

```text
# Redmi Pulse phone check-up

- **Device:** 2409BRN2CG
- **Android:** 16
- **Build:** Redmi/pond_y_global/pond:16/BP2A.250605.031.A3/OS3.0.307.0.WGTMIXM:user/release-keys
- **Device ID:** …8GIW4
- **Collected (UTC):** 2026-12-04T15:50:11+00:00

> This report is local to this computer. Unknown means the phone did not expose a
> reliable value; it does not mean zero.

## What we saw
- **Total memory:** 3646.5 MiB
- **Available memory:** 929.6 MiB
- **Swap capacity:** 4096.0 MiB
- **Available swap:** 2054.1 MiB
- **Battery and charging:** level: 43; AC: False; USB: True; wireless: False; status code: 2; temperature °C: 41.0
- **Data storage usage:** 75% used
- **Window and transition animations:** 0.0, 0.0, 0.0
- **Window blur setting:** disabled (1)

## What may be happening
- **Thermal state:** framework status 3; live HAL status 1; BATTERY: 41 °C; CPU: 50.9 °C; SKIN: 44 °C ...
- **Display refresh rate:** requested: 90 Hz, 90 Hz; miui_refresh_rate: 90 Hz; supported: 60/90 Hz; active: 60 Hz
- **ART app compilation:** 99 speed-compiled; 352 uncompiled/verify-only

What may be slowing this phone down:
  • Compact RAM (3.6 GiB total): keeping heavy background apps restricted prevents swap thrashing.
  • Stale thermal status reported by framework while live sensors are cooler — this can throttle UI and block background app optimization.
  • Display refresh rate can be tuned (requested: 90 Hz, 90 Hz; miui_refresh_rate: 90 Hz; supported: 60/90 Hz; active: 60 Hz).
  • Many apps are uncompiled (99 speed-compiled; 352 uncompiled/verify-only) — compiling core & daily apps speeds up cold launches.
```

### 2. What Each Section & Badge Means

| Section / Badge | Plain-English Meaning |
|---|---|
| **`## What we saw`** (`[OK]`) | Facts the phone reported directly (your RAM, battery, storage %, animation settings). |
| **`## What may be happening`** (`[TIP]`) | Things that look suspicious or tunable — such as uncompiled apps, a lower refresh rate than your screen supports, or a stale temperature reading. |
| **`## What we could not check`** (`[?]`) | Items marked **`Unknown`**. This **never** means "broken" or "zero" — it just means your phone didn't share that reading over ADB without root, so Redmi Pulse refuses to guess. |
| **`What may be slowing this phone down:`** | Your **Diagnosis Card** — a short plain-English to-do list summarizing the biggest bottlenecks found on your phone. |

### 3. What Each Scan Metric Means

- **Total memory vs. Available memory:** Think of RAM like a **desk**. `3646.5 MiB` (3.6 GiB) is the total size of the desk; `929.6 MiB` is how much free space is left on it right now without closing anything.
- **Swap capacity vs. Available swap:** Android keeps a compressed storage box (called **zRAM**, `4096.0 MiB` here) for background apps. When `Available swap` gets very low (more than half full), the phone works hard compressing and unpacking apps, which feels like lag.
- **Thermal state (`framework status` vs `live HAL status`):**
  - `0` = cool/normal, `1` = slightly warm, `2` = moderate throttling, `3` = severe throttling.
  - If `framework status` is `3` while `live HAL status` is `0` or `1`, Android's temperature cache is **stuck** — it thinks the phone is hot even when it isn't, which blocks automatic background app optimization (`bg-dexopt`).
- **Display refresh rate (`requested` vs `active`):**
  - Higher Hz (`90 Hz` or `120 Hz`) means smoother scrolling.
  - **Why `active` can say `60 Hz` even after unlocking `90 Hz`:** Modern phones save battery by dropping to `60 Hz` while your screen is sitting still (like during an ADB scan) and ramping back up to `90 Hz` as soon as you touch or scroll.
- **ART app compilation (`speed-compiled` vs `verify-only`):**
  - `verify-only` means an app's code hasn't been pre-translated into fast native phone instructions yet, so the CPU translates pieces every time you open it.
  - `speed-profile` pre-translates the parts you actually use (best all-around balance). `speed` pre-translates the entire app (best for small core UI apps like launcher, keyboard, dialer).

### 4. How to Read Benchmark Output

- **Cold launch (`3 runs`):** Redmi Pulse closes the chosen app completely and opens it 3 times from scratch.
  - **1,000 ms = 1 second.** Under `1,000 ms` feels snappy; `2,500+ ms` feels noticeably slow.
  - **`median`** is the middle of the 3 runs (ignores a single fluke); **`min` / `max`** show your fastest and slowest runs.
- **Warm return (`3 runs`):** Switches to Home and right back into the already-open app 3 times. Measures how fast multitasking feels (`200–400 ms` is healthy).
- **Interactive scroll frames:** Counts real frames while *you* scroll for 10 seconds (`dumpsys gfxinfo`).
  - **`frames`**: how many frames were drawn (must be at least `30` to be valid).
  - **`janky frames` / `% janky`**: frames that took too long and caused a visible stutter. Under `1%` is very smooth.
  - **`p90` (90th percentile)**: 9 out of 10 frames finished within this many milliseconds. For **60 Hz** you want `p90 <= 16.7 ms`; for **90 Hz**, `<= 11.1 ms`; for **120 Hz**, `<= 8.3 ms`.
- **`Session comparison`:** When you benchmark the same app twice in one session (once before applying fixes, once after), Redmi Pulse prints `Before -> After` in milliseconds and percentage.
- **`Valid: yes / no` & `Inconclusive`:** If your phone was thermally throttled (`Thermal Status >= 2`), an app failed to report `TotalTime`, or fewer than 30 scroll frames were drawn, Redmi Pulse refuses to fake a pass and marks the run **Inconclusive** (`Valid: no`).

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
   git clone https://github.com/OkeyAmy/redmi-pulse.git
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
   bash redmi_pulse_on_phone.sh boost     # adaptive Hz + animations + blur + OOM/tracing/scan boost
   bash redmi_pulse_on_phone.sh compile   # ART compile core apps (speed-profile or speed) or any app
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

1. **Guided Speed Boost (recommended)** — Walks you one-by-one through every reversible tweak supported by your phone:
   - Lowering animations to `0.5×`
   - Disabling window blurs & wallpaper zoom
   - Unlocking your display's highest supported Hz (`90 Hz`, `120 Hz`, or `144 Hz`)
   - Enabling HyperOS Speed Mode (if present)
   - Tuning ActivityManager's OOM re-ranker & proactive low-swap cleanup (adapts to your RAM size)
   - Disabling background Looper/Binder/Jank profiling overhead inside `system_server`
   - Disabling always-on background Wi-Fi & Bluetooth scans
   - Optionally ART-compiling your discovered core apps (`speed-profile` or `speed`)
2. **Choose an individual safe fix** — Pick any single tweak above (including `0.0×` instant animations, `speed` or `speed-profile` ART compilation, or background restriction `RUN_ANY_IN_BACKGROUND ignore` on a chosen app).
3. **Compile core phone apps (ART speed-profile or speed)** — Compiles your phone's discovered launcher, dialer, SMS app, keyboard, SystemUI, and Settings ahead-of-time (`cmd package compile -m speed-profile|speed -f`). Especially helpful when thermal bugs or updates leave apps running uncompiled (`verify`).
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
