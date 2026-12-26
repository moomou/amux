#!/usr/bin/env python3
"""amux plugin: recent-panes — jump through recently visited panes.

Recent panes appear before the normal session/window hierarchy in choose-tree.
Press prefix R, then Enter (or 0) for the most recent prior pane; 1, 2, ...
jump farther back. The normal session organization remains below the quick
rows.

At most five rows are shown. Configure a smaller number if preferred:

    set -g @recent-panes-limit 3

Install:
    amux plugin install https://raw.githubusercontent.com/moomou/amux/main/examples/plugins/recent-panes.py
    (or locally: amux plugin install examples/plugins/recent-panes.py)
Turn off/on: amux plugin disable recent-panes
             amux plugin enable recent-panes
"""

import json
import os
import re

import amux_plugin as amux


_PANE_RE = re.compile(r"^%[0-9]+$")
_STATE_PATH = os.path.join(amux.data_dir, "recent.json")
_recent = []
_published = []
_initialized = False


def _load():
    try:
        with open(_STATE_PATH, encoding="utf-8") as src:
            value = json.load(src)
    except FileNotFoundError:
        return []
    except (OSError, UnicodeError, json.JSONDecodeError) as error:
        amux.log("recent-panes: cannot read state:", error)
        return []
    if not isinstance(value, list):
        amux.log("recent-panes: ignoring state with a non-list root")
        return []
    out = []
    for pane in value:
        if isinstance(pane, str) and _PANE_RE.fullmatch(pane) and pane not in out:
            out.append(pane)
    return out[:64]


def _save():
    os.makedirs(amux.data_dir, mode=0o700, exist_ok=True)
    temporary = "%s.tmp-%d" % (_STATE_PATH, os.getpid())
    try:
        with open(temporary, "w", encoding="utf-8") as dst:
            json.dump(_recent[:64], dst)
            dst.write("\n")
            dst.flush()
            os.fsync(dst.fileno())
        os.chmod(temporary, 0o600)
        os.replace(temporary, _STATE_PATH)
    except OSError as error:
        try:
            os.unlink(temporary)
        except FileNotFoundError:
            pass
        amux.log("recent-panes: cannot save state:", error)


def _limit():
    try:
        value = int(amux.run("show-options", "-gqv", "@recent-panes-limit").strip() or 5)
    except (amux.AmuxError, ValueError):
        value = 5
    return max(1, min(value, 5))


def _short_path(path):
    home = os.path.expanduser("~")
    if path == home:
        return "~"
    if path.startswith(home + os.sep):
        path = "~" + path[len(home) :]
    parts = path.rstrip(os.sep).split(os.sep)
    return path if len(parts) <= 3 else "…/" + "/".join(parts[-2:])


def _pane_info():
    fmt = "#{pane_id}\t#{session_name}\t#{window_index}\t#{pane_current_command}\t#{pane_current_path}"
    info = {}
    for line in amux.run("list-panes", "-a", "-F", fmt).splitlines():
        fields = line.split("\t", 4)
        if len(fields) == 5 and _PANE_RE.fullmatch(fields[0]):
            info[fields[0]] = fields[1:]
    return info


def _publish():
    global _published
    info = _pane_info()
    before = list(_recent)
    _recent[:] = [pane for pane in _recent if pane in info]
    if _recent != before:
        _save()
    rows = []
    for pane in _recent[1 : _limit() + 1]:
        session, window, command, cwd = info[pane]
        label = "%s:%s  %s  %-10s %s" % (session, window, pane, command, _short_path(cwd))
        rows.append({"pane": pane, "label": label.rstrip()})
    amux.navigation(rows)
    _published = rows
    return rows


def _touch(pane, refresh=False):
    if not pane or not _PANE_RE.fullmatch(pane):
        return _publish()
    if _recent and _recent[0] == pane:
        return _publish() if refresh else list(_published)
    if pane in _recent:
        _recent.remove(pane)
    _recent.insert(0, pane)
    del _recent[64:]
    _save()
    return _publish()


_recent[:] = _load()


@amux.command("recent-panes", help="open choose-tree with recently visited panes first")
def recent_panes(ctx, *args):
    if args:
        raise amux.AmuxError("usage: recent-panes")
    rows = _touch(ctx.pane, refresh=True)
    if not rows:
        return "no previously visited panes yet"
    amux.run("choose-tree", "-s", "-I", "0")


@amux.on("pane-selected")
def selected(ev):
    _touch(ev.pane)


@amux.on("pane-closed")
def closed(ev):
    if ev.pane in _recent:
        _recent.remove(ev.pane)
        _save()
    _publish()


@amux.every(0.5)
def initialize():
    global _initialized
    if not _initialized:
        _initialized = True
        _publish()


amux.key("R", "recent-panes", table="prefix", note="recent panes")
amux.main()
