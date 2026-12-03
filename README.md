# Redmi Pulse

**A simple, local phone check-up for Redmi and Xiaomi phones.**

Redmi Pulse checks why a phone may feel slow, benchmarks apps you choose, and offers
careful fixes only when the phone confirms they are supported.

> Community project — not made, endorsed, or supported by Xiaomi.

## Safety first

- The first scan is read-only.
- You choose the phone from a numbered list every time.
- Every setting change is explained and requires a separate confirmation.
- No apps are uninstalled. No app data is cleared. No root or bootloader changes.
- The tool never reboots your phone.
- Reports and change history stay on your computer. Redmi Pulse has no telemetry and
  makes no network connections.
- Every setting changed by Redmi Pulse has a recorded undo value.

## What you need

- A Windows, macOS, or Linux laptop.
- Python 3.10 or later.
- Android Platform Tools (`adb`) installed and on your PATH.
- A USB data cable.
- USB debugging enabled on the phone. Android will ask you to approve the laptop.

ADB and Python should be installed from their official sources. Redmi Pulse does not
download or install either one.

## Start

1. Download and unzip this repository.
2. Connect your phone by USB, unlock it, and approve **Allow USB debugging**.
3. Open a terminal in the `redmi-pulse` folder.
4. Run:

   ```text
   python redmi_boost.py
   ```

   On Windows, if `python` is not recognized, try:

   ```text
   py redmi_boost.py
   ```

5. Choose the correct phone from the numbered list. Redmi Pulse will not guess if
   multiple devices are connected.

## What it does

1. Checks the ADB connection.
2. Reads the phone's model, Android version, battery/thermal status, memory, storage, and
   other available performance indicators.
3. Shows what it observed, what it thinks may be happening, and what it could not check.
4. Lets you choose installed apps to benchmark. It never uses usage-history permission.
5. Offers supported, reversible tweaks one at a time.
6. Benchmarks again and reports the sample count, median, spread, thermal state, and
   whether the result is conclusive.

Some phones hide metrics or ignore settings. In that case the result is **Unknown** or
**Unsupported**, not zero and not a claimed improvement.

## Benchmark honesty

Phone speed varies with temperature, battery charging, background updates, and cached
app state. Redmi Pulse records this context. It can label a run **Inconclusive** instead
of claiming a win.

“Default” means the settings captured on that phone before Redmi Pulse changes them. It
does **not** mean factory-fresh: Redmi Pulse will not reset the phone or reinstall apps
that were previously removed.

Cold-launch tests force-stop only apps you selected for benchmarking. Redmi Pulse warns
you first because this closes the selected app's current process. It does not erase the
app's data.

## Reports and undo

Reports are saved locally under your home folder in `.redmi-pulse/reports/`. The private
change journal is stored in `.redmi-pulse/` and is used to restore settings after an
interrupted test. Full device serials, contacts, messages, and phone numbers are not
included in reports.

Use the **Undo a previous change** menu to restore a value Redmi Pulse changed. If the
phone was disconnected during a change, reconnect the same phone and choose recovery
before starting another scan.

## Connection problems

### No phones listed

- Use a USB cable that supports data, not charging only.
- Unlock the phone and set USB mode to File Transfer if Android asks.
- Check that USB debugging is enabled in Developer options.
- Disconnect and reconnect the cable, then choose **Rescan**.

### “Needs permission”

Unlock the phone and tap **Allow USB debugging**. Redmi Pulse will not bypass Android's
authorization prompt.

### More than one phone listed

Choose by model and masked serial suffix. The full serial is used internally to direct
ADB to the selected phone, but is not printed in reports.

### ADB server/port conflict

Redmi Pulse explains the error and shows the manual recovery command. It will not kill
another ADB process automatically.

## Limitations

- Redmi Pulse cannot add physical RAM or override controls that require root.
- Xiaomi/HyperOS may store a requested value but ignore it. The tool checks effective
  state where possible and reports a mismatch.
- Some metrics, including input/frame timing, are unavailable on some Android versions
  or apps.
- ADB is powerful. Review each proposed action before accepting it.

## Development

The application uses only Python's standard library. Run tests without a phone:

```text
python -m unittest discover -v
```

Tests use fake ADB responses. They do not connect to a phone or send network traffic.
