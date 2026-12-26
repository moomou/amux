#!/usr/bin/env python3
"""amux plugin: copilot-session — remember Copilot session IDs per pane.

The plugin installs a namespaced Copilot sessionStart hook. When Copilot starts
or resumes inside an amux pane, the hook records its exact session ID. After an
amux server crash or reboot, the restarted plugin shows the previous ID and the
exact resume command for each restored Copilot pane.

    amux copilot-session [%PANE]       # show recorded IDs
    amux copilot-session clear [%PANE] # forget one pane (or all panes)

Install:
    amux plugin install https://raw.githubusercontent.com/moomou/amux/main/examples/plugins/copilot-session.py
    (or locally: amux plugin install examples/plugins/copilot-session.py)
Turn off/on: amux plugin disable copilot-session
             amux plugin enable copilot-session
"""

import json
import os
import re
import time

import amux_plugin as amux


_PANE_RE = re.compile(r"^%[0-9]+$")
_SESSION_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._:-]{0,255}$")
_STATE_PATH = os.path.join(amux.data_dir, "sessions.json")
_HOOK_BASENAME = "amux-copilot-session"
_HOOK_HELPER = r'''#!/usr/bin/env python3
import json
import os
import subprocess
import sys


def main():
    try:
        event = json.load(sys.stdin)
    except (UnicodeError, json.JSONDecodeError):
        sys.stdout.write("{}\n")
        return
    if not isinstance(event, dict):
        sys.stdout.write("{}\n")
        return
    session_id = event.get("sessionId")
    if not isinstance(session_id, str) or not session_id or not os.environ.get("AMUX_PANE"):
        sys.stdout.write("{}\n")
        return
    try:
        subprocess.run(
            ["amux", "copilot-session-record", session_id],
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            timeout=4,
            check=False,
        )
    except (OSError, subprocess.TimeoutExpired):
        pass
    sys.stdout.write("{}\n")


if __name__ == "__main__":
    main()
'''


def _empty_state():
    return {"version": 1, "server": None, "panes": {}}


def _valid_session_id(value):
    return isinstance(value, str) and _SESSION_RE.fullmatch(value) is not None


def _clean_record(pane, value):
    if not isinstance(pane, str) or not _PANE_RE.fullmatch(pane) or not isinstance(value, dict):
        return None
    session_id = value.get("session_id")
    if not _valid_session_id(session_id):
        return None
    try:
        updated = int(value.get("updated") or 0)
    except (TypeError, ValueError):
        updated = 0
    window = value.get("window")
    if not isinstance(window, (int, str)):
        window = None
    return {
        "session_id": session_id,
        "cwd": str(value.get("cwd") or "")[:4096],
        "session": str(value.get("session") or "")[:128],
        "window": window,
        "updated": updated,
    }


def _load_state():
    try:
        with open(_STATE_PATH, encoding="utf-8") as src:
            raw = json.load(src)
    except FileNotFoundError:
        return _empty_state()
    except (OSError, UnicodeError, json.JSONDecodeError) as error:
        amux.log("copilot-session: cannot read state:", error)
        return _empty_state()
    if not isinstance(raw, dict):
        amux.log("copilot-session: ignoring state with a non-object root")
        return _empty_state()
    raw_panes = raw.get("panes")
    if not isinstance(raw_panes, dict):
        amux.log("copilot-session: ignoring state with a non-object panes field")
        raw_panes = {}
    panes = {}
    for pane, value in raw_panes.items():
        record = _clean_record(pane, value)
        if record is not None:
            panes[pane] = record
    server = raw.get("server")
    return {"version": 1, "server": server if isinstance(server, str) else None, "panes": panes}


def _atomic_write(path, text, mode):
    directory = os.path.dirname(path)
    os.makedirs(directory, mode=0o700, exist_ok=True)
    temporary = "%s.tmp-%d" % (path, os.getpid())
    try:
        with open(temporary, "w", encoding="utf-8") as dst:
            dst.write(text)
            dst.flush()
            os.fsync(dst.fileno())
        os.chmod(temporary, mode)
        os.replace(temporary, path)
    except OSError:
        try:
            os.unlink(temporary)
        except FileNotFoundError:
            pass
        raise


def _write_if_changed(path, text, mode):
    encoded = text.encode()
    try:
        with open(path, "rb") as src:
            current = src.read()
    except FileNotFoundError:
        current = None
    if current != encoded:
        _atomic_write(path, text, mode)
    else:
        os.chmod(path, mode)


def _install_hook():
    home = os.environ.get("COPILOT_HOME") or os.path.expanduser("~/.copilot")
    hook_dir = os.path.join(home, "hooks")
    helper = os.path.join(hook_dir, _HOOK_BASENAME + ".py")
    config = os.path.join(hook_dir, _HOOK_BASENAME + ".json")
    hook = {
        "version": 1,
        "hooks": {
            "sessionStart": [
                {
                    "type": "command",
                    "bash": 'python3 "$COPILOT_HOOK_DIR/%s.py"' % _HOOK_BASENAME,
                    "timeoutSec": 5,
                }
            ]
        },
    }
    _write_if_changed(helper, _HOOK_HELPER, 0o700)
    _write_if_changed(config, json.dumps(hook, indent=2, sort_keys=True) + "\n", 0o600)


def _save_state(background=False):
    try:
        _atomic_write(_STATE_PATH, json.dumps(_state, indent=2, sort_keys=True) + "\n", 0o600)
    except OSError as error:
        if background:
            amux.log("copilot-session: cannot save state:", error)
            return False
        raise amux.AmuxError("cannot save Copilot session state: %s" % error)
    return True


def _pane_sort(pane):
    return int(pane[1:]) if _PANE_RE.fullmatch(pane) else 1 << 31


def _record_lines(records):
    lines = []
    for pane in sorted(records, key=_pane_sort):
        record = records[pane]
        where = ""
        if record["session"]:
            where = " %s" % record["session"]
            if record["window"] is not None:
                where += ":%s" % record["window"]
        lines.append("%s%s  %s" % (pane, where, record["session_id"]))
        lines.append("  copilot --resume %s" % record["session_id"])
    return lines


_install_hook()
_state = _load_state()
_boot_records = {pane: dict(record) for pane, record in _state["panes"].items()}
_server_checked = False
_pending = {}
_pending_until = 0.0


def _check_server():
    global _server_checked, _pending, _pending_until
    if _server_checked:
        return
    server = amux.run("display-message", "-p", "#{pid}:#{start_time}").strip()
    previous = _state.get("server")
    _state["server"] = server
    _save_state(background=True)
    _server_checked = True
    if previous and previous != server:
        _pending = {pane: dict(record) for pane, record in _boot_records.items()}
        _pending_until = time.monotonic() + 15


@amux.command("copilot-session-record", help="internal: record the current Copilot session ID")
def record(ctx, session_id=None, *extra):
    if extra or not _valid_session_id(session_id):
        raise amux.AmuxError("invalid Copilot session ID")
    if not ctx.pane or not _PANE_RE.fullmatch(ctx.pane):
        raise amux.AmuxError("run from inside an amux pane")
    _check_server()
    _state["panes"][ctx.pane] = {
        "session_id": session_id,
        "cwd": str(ctx.cwd or "")[:4096],
        "session": str(ctx.session or "")[:128],
        "window": ctx.window,
        "updated": int(time.time()),
    }
    _save_state()


@amux.command("copilot-session", help="copilot-session [%PANE] | clear [%PANE]: show or forget saved Copilot IDs")
def show(ctx, *args):
    args = list(args)
    if args and args[0] == "clear":
        args.pop(0)
        if len(args) > 1:
            raise amux.AmuxError("usage: copilot-session clear [%PANE]")
        pane = args[0] if args else ctx.pane
        if pane:
            if not _PANE_RE.fullmatch(pane):
                raise amux.AmuxError("pane must look like %3")
            existed = _state["panes"].pop(pane, None) is not None
            _save_state()
            return "forgot %s" % pane if existed else "no recorded session for %s" % pane
        count = len(_state["panes"])
        _state["panes"].clear()
        _save_state()
        return "forgot %d recorded session(s)" % count
    if len(args) > 1:
        raise amux.AmuxError("usage: copilot-session [%PANE]")
    pane = args[0] if args else ctx.pane
    if pane:
        if not _PANE_RE.fullmatch(pane):
            raise amux.AmuxError("pane must look like %3")
        record = _state["panes"].get(pane)
        if record is None:
            return "no recorded Copilot session for %s" % pane
        return _record_lines({pane: record})
    if not _state["panes"]:
        return "no recorded Copilot sessions"
    return _record_lines(_state["panes"])


@amux.on("pane-closed")
def pane_closed(ev):
    if _state["panes"].pop(ev.pane, None) is not None:
        _save_state(background=True)


@amux.every(1)
def announce_after_restore():
    _check_server()
    if not _pending:
        return
    panes = set(amux.run("list-panes", "-a", "-F", "#{pane_id}").splitlines())
    agents = {agent.pane: agent for agent in amux.agents()}
    changed = False
    for pane, record in list(_pending.items()):
        if pane not in panes:
            _pending.pop(pane, None)
            if _state["panes"].pop(pane, None) is not None:
                changed = True
            continue
        agent = agents.get(pane)
        if agent is not None and agent.agent == "copilot":
            session_id = record["session_id"]
            amux.notify(
                "recovered Copilot pane %s; previous session ID: %s; resume: copilot --resume %s"
                % (pane, session_id, session_id),
                pane=pane,
            )
            _pending.pop(pane, None)
    if changed:
        _save_state(background=True)
    if time.monotonic() >= _pending_until:
        _pending.clear()


amux.main()
