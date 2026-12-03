# Security policy

Redmi Pulse is a local helper that controls an Android phone through the owner's
authorized ADB connection. Treat ADB as privileged access to the selected device.

## Scope

- The tool must never bypass Android's USB debugging authorization.
- The tool must not send data to a server, analytics endpoint, or issue tracker.
- The tool must not uninstall apps, clear app data, wipe storage, reboot, root, unlock the
  bootloader, or flash a device.
- Only documented, allowlisted setting changes may be offered, each with explicit
  confirmation and a tested restore path.
- Never share reports containing a full device serial, phone number, contact, message,
  Wi-Fi credential, or other personal data.

## Reporting an issue

Open a GitHub issue with:

- Redmi Pulse version and operating system.
- Phone manufacturer/model and Android version; mask the serial number.
- The exact menu step and sanitized error text.
- Whether the issue is reproducible with a read-only scan.

Do not attach raw `logcat`, full ADB dumps, or unredacted reports without reviewing them
for private data first.
