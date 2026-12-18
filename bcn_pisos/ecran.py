"""Locks or unlocks this computer's screen from the phone, to pass a captcha over remote desktop.

GNOME refuses screen sharing (RDP) while the screen is locked, and it locks after a few minutes
without activity. `loginctl unlock-session` on the graphical session opens it again without the
password, so only the user's own devices may ask: those reaching the server through Tailscale
(100.64.0.0/10, fd7a:115c:a1e0::/48). The home network and other machines are refused.
"""
from __future__ import annotations

import getpass
import ipaddress
import subprocess

TAILSCALE = (ipaddress.ip_network("100.64.0.0/10"), ipaddress.ip_network("fd7a:115c:a1e0::/48"))


def allowed(ip: str) -> bool:
    """True for a device of the user's Tailscale network."""
    try:
        a = ipaddress.ip_address(ip.split("%")[0])
    except ValueError:
        return False
    if a.version == 6 and a.ipv4_mapped:
        a = a.ipv4_mapped
    return any(a.version == n.version and a in n for n in TAILSCALE)


def _loginctl(*args: str) -> str:
    try:
        r = subprocess.run(["loginctl", *args], capture_output=True, text=True, timeout=10)
    except (OSError, subprocess.TimeoutExpired):
        return ""
    return r.stdout.strip() if r.returncode == 0 else ""


def session() -> str:
    """The user's graphical session (the one shown on the screen), or ""."""
    return _loginctl("show-user", getpass.getuser(), "-p", "Display", "--value")


def state() -> dict:
    sid = session()
    if not sid:
        return {"session": "", "verrouille": None}
    hint = _loginctl("show-session", sid, "-p", "LockedHint", "--value")
    return {"session": sid, "verrouille": {"yes": True, "no": False}.get(hint)}


def act(action: str) -> dict:
    """action: "deverrouiller" or "verrouiller". Returns the new state, with "ok"."""
    sid = session()
    if not sid or action not in ("deverrouiller", "verrouiller"):
        return {**state(), "ok": False}
    cmd = "unlock-session" if action == "deverrouiller" else "lock-session"
    try:
        ok = subprocess.run(["loginctl", cmd, sid], capture_output=True, timeout=10).returncode == 0
    except (OSError, subprocess.TimeoutExpired):
        ok = False
    return {**state(), "ok": ok}
