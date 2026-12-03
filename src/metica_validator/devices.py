"""Finding adb / idevicesyslog and building the capture commands."""

from __future__ import annotations

import glob
import os
import shutil
import subprocess
from pathlib import Path


class DeviceError(Exception):
    pass


WINDOWS = os.name == "nt"
ADB = "adb.exe" if WINDOWS else "adb"

# The Android SDK that ships inside a Unity install (Unity Hub's default locations).
UNITY_ADB_GLOBS = [
    "/Applications/Unity/Hub/Editor/*/PlaybackEngines/AndroidPlayer/SDK/platform-tools/adb",
    "C:/Program Files/Unity/Hub/Editor/*/Editor/Data/PlaybackEngines/AndroidPlayer/SDK/platform-tools/adb.exe",
    str(Path.home() / "Unity/Hub/Editor/*/Editor/Data/PlaybackEngines/AndroidPlayer/SDK/platform-tools/adb"),
]


def find_adb() -> str | None:
    """adb on PATH, else the Android SDK, else the SDK bundled with the newest Unity install."""
    found = shutil.which("adb")
    if found:
        return found
    candidates = []
    for env in ("ANDROID_HOME", "ANDROID_SDK_ROOT"):
        if os.environ.get(env):
            candidates.append(Path(os.environ[env]) / "platform-tools" / ADB)
    candidates.append(Path.home() / "Library/Android/sdk/platform-tools/adb")                   # macOS
    if os.environ.get("LOCALAPPDATA"):
        candidates.append(Path(os.environ["LOCALAPPDATA"]) / "Android/Sdk/platform-tools/adb.exe")  # Windows
    candidates.append(Path.home() / "Android/Sdk/platform-tools/adb")                           # Linux
    for pattern in UNITY_ADB_GLOBS:
        candidates += [Path(p) for p in sorted(glob.glob(pattern), reverse=True)]
    return next((str(p) for p in candidates if p.is_file() and os.access(p, os.X_OK)), None)


def android_devices(adb: str) -> list[tuple[str, str, str]]:
    """(serial, state, description) for each attached device."""
    res = subprocess.run([adb, "devices", "-l"], capture_output=True, text=True, timeout=30)
    out = []
    for line in res.stdout.splitlines()[1:]:
        parts = line.split()
        if len(parts) >= 2:
            out.append((parts[0], parts[1], " ".join(parts[2:])))
    return out


def pick_android_device(adb: str, serial: str | None) -> str:
    devices = android_devices(adb)
    ready = [d for d in devices if d[1] == "device"]
    if serial:
        match = next((d for d in devices if d[0] == serial), None)
        if match is None:
            raise DeviceError(f"device {serial} not attached (attached: {', '.join(d[0] for d in devices) or 'none'})")
        if match[1] != "device":
            raise DeviceError(f"device {serial} is '{match[1]}' (unlock it and accept the USB debugging prompt)")
        return serial
    if not ready:
        if devices:
            states = ", ".join(f"{d[0]} ({d[1]})" for d in devices)
            raise DeviceError(f"no ready Android device: {states}. Unlock it and accept the USB debugging prompt.")
        raise DeviceError("no Android device attached. Connect it over USB with USB debugging on.")
    if len(ready) > 1:
        raise DeviceError("several devices attached; pick one with --serial: " + ", ".join(d[0] for d in ready))
    return ready[0][0]


def android_label(adb: str, serial: str) -> str:
    def prop(name):
        r = subprocess.run([adb, "-s", serial, "shell", "getprop", name], capture_output=True, text=True, timeout=15)
        return r.stdout.strip()
    try:
        return f"{prop('ro.product.manufacturer')} {prop('ro.product.model')}, Android {prop('ro.build.version.release')} ({serial})"
    except (subprocess.SubprocessError, OSError):
        return serial


def android_command(adb: str, serial: str, from_buffer: bool, all_tags: bool) -> list[str]:
    cmd = [adb, "-s", serial, "logcat", "-v", "threadtime"]
    if not from_buffer:
        cmd += ["-T", "1"]          # start from now (plus the latest line)
    if not all_tags:
        cmd += ["Unity:V", "*:S"]   # Debug.Log goes to the "Unity" tag
    return cmd


def clear_android_log(adb: str, serial: str) -> None:
    subprocess.run([adb, "-s", serial, "logcat", "-c"], capture_output=True, timeout=30)


def find_idevicesyslog() -> str | None:
    return shutil.which("idevicesyslog")


def ios_command(tool: str, udid: str | None, process: str | None) -> list[str]:
    cmd = [tool]
    if udid:
        cmd += ["-u", udid]
    if process:
        cmd += ["-p", process]
    return cmd


def ios_devices() -> list[tuple[str, str]]:
    """(udid, name) for each attached iOS device; empty without libimobiledevice."""
    tool = shutil.which("idevice_id")
    if not tool:
        return []
    try:
        res = subprocess.run([tool, "-l"], capture_output=True, text=True, timeout=15)
    except (subprocess.SubprocessError, OSError):
        return []
    out = []
    for udid in (u.strip() for u in res.stdout.splitlines()):
        if not udid:
            continue
        name = udid
        info = shutil.which("ideviceinfo")
        if info:
            try:
                r = subprocess.run([info, "-u", udid, "-k", "DeviceName"], capture_output=True, text=True, timeout=10)
                name = r.stdout.strip() or udid
            except (subprocess.SubprocessError, OSError):
                pass
        out.append((udid, name))
    return out


def list_devices() -> dict:
    """Everything the GUI's device picker needs."""
    adb = find_adb()
    devices = []
    if adb:
        try:
            for serial, state, desc in android_devices(adb):
                model = next((p.split(":", 1)[1].replace("_", " ") for p in desc.split() if p.startswith("model:")), serial)
                devices.append({"platform": "android", "id": serial, "state": state,
                                "label": f"{model} (Android)" if state == "device" else f"{model} (Android, {state})"})
        except (subprocess.SubprocessError, OSError):
            pass
    for udid, name in ios_devices():
        devices.append({"platform": "ios", "id": udid, "state": "device", "label": f"{name} (iOS)"})
    return {"devices": devices, "adb": adb, "idevicesyslog": find_idevicesyslog()}


def build_capture(platform: str, device_id: str | None = None, *, adb: str | None = None, clear: bool = False,
                  from_buffer: bool = False, all_tags: bool = False, process: str | None = None
                  ) -> tuple[list[str], str, str]:
    """(command, device label, platform label) for a capture; raises DeviceError when it can't start."""
    if platform == "android":
        adb = adb or find_adb()
        if not adb:
            raise DeviceError("adb not found. Install Android platform-tools (see the README), or Unity with Android support.")
        serial = pick_android_device(adb, device_id)
        label = android_label(adb, serial)
        if clear:
            clear_android_log(adb, serial)
        return android_command(adb, serial, from_buffer, all_tags), label, "Android (logcat)"
    if platform == "ios":
        tool = find_idevicesyslog()
        if not tool:
            raise DeviceError("idevicesyslog not found. Install it with: brew install libimobiledevice")
        name = next((n for u, n in ios_devices() if u == device_id), None)
        return ios_command(tool, device_id, process), name or device_id or "first attached iOS device", "iOS (idevicesyslog)"
    raise DeviceError(f"unknown platform {platform!r}")
