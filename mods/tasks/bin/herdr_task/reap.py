"""A lane's background servers (SHEP-10). Ending an agent's terminal ends its children, but a server it
started in a process group of its own (nohup, &, setsid) is handed to launchd (pid 1) and outlives the lane.
Every process a task's agent starts inherits HERDR_BROWSER_TASK=<its herdr.task key> (launch()), so when
the lane closes (Done and its terminals ended, rm, its last terminal killed) reap() stops what still carries
that key: SIGTERM, then SIGKILL after GRACE_S, a whole process group only when everything in it is the task's.
An Apple binary hides its environment: such a process is the task's under one that is (npm's sh -c), or as an
orphan (pid 1 its parent) whose cwd is inside the task's own worktree. Before each signal the process is checked
to be the same one (its start time). Never touched: another user's processes, anything whose HC_TERMINAL_ID
terminal is still live, another task's key or none, herdr-task itself and its callers, Herdr's own processes,
and the task's browser (browser_pass() closes that)."""

import ctypes
import ctypes.util
import os
import re
import signal
import struct
import subprocess
import sys
import time

from .base import Fail, hc_json, stop_note

TAG = "HERDR_BROWSER_TASK"
TERMINAL = "HC_TERMINAL_ID"
GRACE_S = 5
KILL_WAIT_S = 2
# Herdr's own processes, by the program's name or folder, whatever they inherited.
KEEP_NAMES = {"hc", "herdr", "herdr-core", "herdr-app", "herdr-task", "herdr-browser", "herdr-browser-view",
              "herdr-artifact", "herdr-secret", "herdr-automations", "agent-browser", "Herdr", "HerdrServer"}
KEEP_IN = ("/Herdr.app/", "/HerdrServer.app/", "/Herdr Core.app/", "/herdr-core/", "/shepherdr/service/",
           "/shepherdr/browser/", "/shepherdr/agent-browser/", "/.herdr/browser/", "/.agent-browser/")


def _table():
    """{pid: (ppid, pgid, uid, start)} of every process still running (a zombie has ended), or None when ps can't
    say. start (ps's lstart) tells a process from a later one given the same pid."""
    try:
        r = subprocess.run(["ps", "-A", "-o", "pid=,ppid=,pgid=,uid=,stat=,lstart="], stdout=subprocess.PIPE,
                           stderr=subprocess.DEVNULL, universal_newlines=True, timeout=10,
                           env=dict(os.environ, LC_ALL="C"))
    except (OSError, subprocess.SubprocessError):
        return None
    if r.returncode != 0:
        return None
    out = {}
    for line in r.stdout.splitlines():
        f = line.split(None, 5)
        if len(f) == 6 and all(x.isdigit() for x in f[:4]) and "Z" not in f[4]:
            out[int(f[0])] = (int(f[1]), int(f[2]), int(f[3]), " ".join(f[5].split()))
    return out or None


_libc = _libproc = None


def _darwin_args(pid):
    """(argv, env) from the kernel (KERN_PROCARGS2), env None when hidden (an Apple binary's), or (None, None)."""
    global _libc
    _libc = _libc or ctypes.CDLL(ctypes.util.find_library("c"), use_errno=True)
    argmax, size = ctypes.c_int(0), ctypes.c_size_t(ctypes.sizeof(ctypes.c_int))
    if _libc.sysctl((ctypes.c_int * 2)(1, 8), 2, ctypes.byref(argmax), ctypes.byref(size), None, 0) != 0:
        return None, None
    buf, size = ctypes.create_string_buffer(argmax.value), ctypes.c_size_t(argmax.value)
    if _libc.sysctl((ctypes.c_int * 3)(1, 49, pid), 3, buf, ctypes.byref(size), None, 0) != 0 or size.value < 4:
        return None, None
    raw = buf.raw[:size.value]
    argc = struct.unpack("i", raw[:4])[0]
    parts = raw[4:].split(b"\0")
    i = 1  # past the executable's path and its padding
    while i < len(parts) and parts[i] == b"":
        i += 1
    argv = [p.decode("utf-8", "replace") for p in parts[i:i + argc]]
    env = {}
    for p in parts[i + argc:]:
        if not p:
            break
        k, eq, v = p.decode("utf-8", "replace").partition("=")
        if eq:
            env.setdefault(k, v)
    return argv, env or None


def _linux_args(pid):
    def read(name):
        try:
            with open(f"/proc/{pid}/{name}", "rb") as f:
                return f.read()
        except OSError:
            return None
    cmd = read("cmdline")
    if cmd is None:
        return None, None
    argv = [a.decode("utf-8", "replace") for a in cmd.split(b"\0") if a]
    env = {}
    for p in (read("environ") or b"").split(b"\0"):
        k, eq, v = p.decode("utf-8", "replace").partition("=")
        if eq:
            env.setdefault(k, v)
    return argv, env or None


def proc_args(pid):
    """(argv, env) of a process of this user; env None when it can't be read."""
    try:
        return _darwin_args(pid) if sys.platform == "darwin" else _linux_args(pid)
    except (OSError, ValueError, struct.error, AttributeError):
        return None, None


def proc_cwd(pid):
    if sys.platform != "darwin":
        try:
            return os.readlink(f"/proc/{pid}/cwd")
        except OSError:
            return None
    global _libproc
    try:
        _libproc = _libproc or ctypes.CDLL(ctypes.util.find_library("proc") or "/usr/lib/libproc.dylib")
        # proc_vnodepathinfo: the cwd's vnode_info (152 bytes), then its path (MAXPATHLEN), then the root's.
        size = 2 * (152 + 1024)
        buf = ctypes.create_string_buffer(size)
        if _libproc.proc_pidinfo(ctypes.c_int(pid), 9, ctypes.c_uint64(0), buf, ctypes.c_int(size)) != size:
            return None
        return buf.raw[152:152 + 1024].split(b"\0", 1)[0].decode("utf-8", "replace") or None
    except (OSError, AttributeError):
        return None


def kept(argv):
    """Herdr's own processes and the task browser: never signalled here."""
    if not argv:
        return True
    names = {os.path.basename(a) for a in argv[:2]}
    return bool(names & KEEP_NAMES) or any(k in a for a in argv for k in KEEP_IN)


def _inside(path, folder):
    path = os.path.realpath(path)
    return path == folder or path.startswith(folder + os.sep)


def reap(key, worktree=None, ref=None, why=None, grace=GRACE_S):
    """Stops what the task `key` left running (see the module's doc). `worktree`: the task's own worktree
    (never the project folder itself), for the cwd fallback. Returns what it stopped,
    [{"pid", "pgid", "command"}], each SIGKILLed one with "killed": True; None when hc or ps can't say, or one hasn't ended (asked again later)."""
    try:
        terms = hc_json("ls")
    except Fail:  # hc refused (not the account's own environment): nothing can be told live
        return None
    procs = _table()
    if terms is None or procs is None:
        return None
    live = {k["address"] for k in terms.get("terminals") or [] if k.get("state") == "live" and k.get("address")}
    uid, me = os.getuid(), os.getpid()
    mine, p = set(), me
    while p > 1 and p not in mine:  # herdr-task and whoever called it (an agent running rm, the scheduler)
        mine.add(p)
        p = procs.get(p, (1,))[0]
    my_groups = {procs[p][1] for p in mine if p in procs} | {os.getpgrp()}
    wt = os.path.realpath(worktree) if worktree else None
    seen = {}

    def owner(pid):
        """True: the task's; False: someone else's; None: can't tell (its environment is hidden)."""
        if pid not in seen:
            ppid, _, puid, _ = procs[pid]
            argv, env = (None, None) if puid != uid or pid <= 1 or pid in mine else proc_args(pid)
            if not argv or kept(argv):
                seen[pid] = (False, argv)
            elif env is None:
                # An Apple binary hides its environment: the task's only as an orphan inside its own worktree.
                seen[pid] = (True if wt and ppid == 1 and _inside(proc_cwd(pid) or "/", wt) else None, argv)
            else:
                seen[pid] = (env.get(TERMINAL) not in live and env.get(TAG) == key, argv)
        return seen[pid][0]

    def claimed(pid):
        """owner(), and a hidden one (sh, sleep) is the task's when the nearest process above it that can be
        told is (npm's sh -c under it)."""
        own, p, hops = owner(pid), procs[pid][0], 0
        while own is None and p > 1 and p in procs and hops < 64:
            if owner(p) is not None:
                return True if owner(p) else None
            p, hops = procs[p][0], hops + 1
        return own

    ours = [pid for pid, row in procs.items() if row[2] == uid and claimed(pid) is True]
    if not ours:
        return []
    groups, singles = set(), []
    for pid in ours:
        g = procs[pid][1]
        # A whole group only when every process in it is the task's.
        if g > 1 and g not in my_groups and all(claimed(m) is True for m, row in procs.items() if row[1] == g):
            groups.add(g)
        else:
            singles.append(pid)
    approved = {pid: procs[pid][3] for pid in ours}
    stopped = [{"pid": pid, "pgid": procs[pid][1], "command": " ".join(seen[pid][1] or [])[:200]} for pid in sorted(ours)]

    def same(now, pid):
        return pid in now and now[pid][3] == approved.get(pid)

    def send(sig):
        """Each signal goes only to processes checked above that are still the same ones (start time): a group
        whole while nobody new joined it, else its checked members one by one. False when ps can't say."""
        now = _table()
        if now is None:
            return False
        for g in groups:
            members = [m for m, row in now.items() if row[1] == g]
            whole = members and all(same(now, m) for m in members)
            for target in ([None] if whole else [m for m in members if same(now, m)]):
                try:
                    os.killpg(g, sig) if target is None else os.kill(target, sig)
                except OSError:
                    pass
        for pid in singles:
            if same(now, pid):
                try:
                    os.kill(pid, sig)
                except OSError:
                    pass
        return True

    def wait(secs):
        """The checked ones still running after up to secs; None when ps can't say."""
        end = time.time() + secs
        while True:
            now = _table()
            left = None if now is None else [pid for pid in approved if same(now, pid)]
            if not left or time.time() >= end:
                return left
            time.sleep(0.2)

    survivors = wait(grace) if send(signal.SIGTERM) else None
    if survivors:
        for s in stopped:
            if s["pid"] in survivors:
                s["killed"] = True
        survivors = wait(KILL_WAIT_S) if send(signal.SIGKILL) else None
    if survivors is None or survivors:
        # Not known to have ended: the closeout looks again later.
        stop_note("reap", task=ref or key, why=why, stopped=stopped, unconfirmed=survivors or "ps")
        return None
    stop_note("reap", task=ref or key, why=why, stopped=stopped)
    return stopped


def leftovers():
    """What any task might have left, read once for many (the tick's lane_close_pass()): the keys this user's
    processes carry, and the cwds of orphans whose environment is hidden. None when ps can't say."""
    procs = _table()
    if procs is None:
        return None
    uid, keys, cwds = os.getuid(), set(), []
    for pid, (ppid, _, puid, _) in procs.items():
        if puid != uid or pid <= 1:
            continue
        argv, env = proc_args(pid)
        if not argv or kept(argv):
            continue
        if env is None and ppid == 1:
            cwds.append(proc_cwd(pid) or "/")
        elif env and env.get(TAG):
            keys.add(env[TAG])
    return keys, cwds


def task_worktree(s, t):
    """The task's own worktree here, for the cwd fallback: never the project folder itself, nor a lane's on
    another machine."""
    wt = t.get("worktree") if t.get("mode") == "worktree" and not t.get("lane") else None
    return None if not wt or os.path.realpath(wt) == os.path.realpath(s.loc["folder"]) else os.path.realpath(wt)


def may_have_left(s, t, found):
    """Whether something running (found: leftovers()) can be the task's: its key, or a hidden orphan in its worktree."""
    wt = task_worktree(s, t)
    return s.key(t) in found[0] or bool(wt and any(_inside(c, wt) for c in found[1]))


def reap_task(s, t, why, found=None):
    """reap() for a task of this list, of this machine's processes: a lane on another machine has its helpers
    here, its worker's processes there (not stopped yet). None when hc or ps can't say now, or something hasn't
    ended (looked at again later); [] after an error (noted, never retried). With `found` (leftovers()), [] at
    once when nothing running can be the task's."""
    wt = task_worktree(s, t)
    if found is not None and not may_have_left(s, t, found):
        return []
    try:
        return reap(s.key(t), wt, s.ref(t), why)
    except Exception as e:  # noqa: BLE001 - never stops the closeout it is part of
        stop_note("reap-error", task=s.ref(t), why=why, error=str(e)[:200])
        return []
