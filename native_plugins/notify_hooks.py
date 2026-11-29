"""Local notification and sound hooks for Factory runs (hook mechanism only; no audio files ship)."""

import json
import os
from pathlib import Path
import shutil
import subprocess
import sys

EVENTS = ("run.waiting-approval", "run.succeeded", "run.failed", "run.cancelled")
SOUND_EXTS = frozenset({".wav", ".mp3", ".ogg", ".aiff", ".m4a"})
QUIET = getattr(subprocess, "CREATE_NO_WINDOW", 0)


def _config_path():
    import runtime

    return Path(runtime.DATA) / "notify-hooks.json"


def load_hooks(path=None):
    target = Path(path) if path else _config_path()
    try:
        data = json.loads(target.read_text(encoding="utf8"))
    except (OSError, ValueError):
        return {"enabled": False, "events": {}}
    if not isinstance(data, dict):
        return {"enabled": False, "events": {}}
    events = data.get("events") if isinstance(data.get("events"), dict) else {}
    return {"enabled": data.get("enabled") is True, "events": events}


def save_hooks(config, path=None):
    target = Path(path) if path else _config_path()
    target.parent.mkdir(parents=True, exist_ok=True)
    clean = {"enabled": bool(config.get("enabled")), "events": {}}
    for name, hook in (config.get("events") or {}).items():
        if name not in EVENTS or not isinstance(hook, dict):
            continue
        entry = {"desktop": bool(hook.get("desktop", True))}
        sound = str(hook.get("sound") or "").strip()
        if sound:
            p = Path(sound)
            if p.suffix.lower() not in SOUND_EXTS:
                raise ValueError(f"Sound file must end in one of: {', '.join(sorted(SOUND_EXTS))}.")
            entry["sound"] = str(p)
        clean["events"][name] = entry
    tmp = target.with_suffix(".tmp")
    tmp.write_text(json.dumps(clean, indent=2) + "\n", encoding="utf8")
    os.replace(tmp, target)
    return clean


def play_sound(sound_path):
    """Play a user-provided local audio file without invoking a shell; returns True if started."""
    if not sound_path:
        return False
    p = Path(sound_path)
    if not p.is_file() or p.suffix.lower() not in SOUND_EXTS:
        return False
    if os.name == "nt" and p.suffix.lower() == ".wav":
        try:
            import winsound

            winsound.PlaySound(str(p), winsound.SND_FILENAME | winsound.SND_ASYNC)
            return True
        except Exception:
            return False
    player = "afplay" if sys.platform == "darwin" else (shutil.which("paplay") or shutil.which("aplay") or "")
    if not player or not shutil.which(player):
        return False
    try:
        subprocess.Popen([player, str(p)], stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, creationflags=QUIET)
        return True
    except OSError:
        return False


def notify_desktop(title, body):
    """Send a best-effort local desktop notification without invoking a shell."""
    title = str(title or "Agent Workbench")[:120]
    body = str(body or "")[:300]
    if sys.platform == "darwin" and shutil.which("osascript"):
        safe_t = title.replace("\\", "\\\\").replace('"', '\\"')
        safe_b = body.replace("\\", "\\\\").replace('"', '\\"')
        try:
            subprocess.Popen(
                ["osascript", "-e", f'display notification "{safe_b}" with title "{safe_t}"'],
                stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
            )
            return True
        except OSError:
            return False
    if sys.platform.startswith("linux") and shutil.which("notify-send"):
        try:
            subprocess.Popen(
                ["notify-send", "--", title, body],
                stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
            )
            return True
        except OSError:
            return False
    return False


def notify_event(event_name, details=None, *, path=None):
    """Run configured local notification/sound hook for a factory event."""
    if event_name not in EVENTS:
        return {"fired": False, "reason": "unknown-event"}
    cfg = load_hooks(path)
    if not cfg.get("enabled"):
        return {"fired": False, "reason": "disabled"}
    hook = (cfg.get("events") or {}).get(event_name)
    if not isinstance(hook, dict):
        return {"fired": False, "reason": "no-hook"}
    info = details if isinstance(details, dict) else {}
    title = f"Factory: {info.get('factory_name') or info.get('factory_id') or event_name}"
    body = info.get("message") or event_name
    sent_desktop = notify_desktop(title, body) if hook.get("desktop") else False
    played = play_sound(hook.get("sound")) if hook.get("sound") else False
    return {"fired": True, "desktop": sent_desktop, "sound": played}
