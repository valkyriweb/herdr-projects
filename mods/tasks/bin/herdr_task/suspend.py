"""Suspended lanes (SHEP-9): a task whose agent has waited on the person past suspend_after hours
ends that agent (a pi lane held pi and its MCP servers, about 400 MB, for days while nobody answered).
The task keeps its question and its agent's session; commands.start_again brings the same session back
with the person's answer (resume --message, tell, the web chat) and launch() forgets the suspension."""
import os
import signal
import subprocess
import time

from .agents import agent_running, asking, detail, live_agents, own_work, task_status, status_word
from .base import hc_json, now, stop_note, STORE
from .launch import resume_argv
from .news import typing
from .output import view
from .sessions import kids, refresh_sessions
from .settings import machine_option
from .store import locate, read_list, Store, store_files

SUSPEND_AFTER_H = 4            # Settings > Machines "Suspend waiting agents after" (machine_option suspend_after); 0: never
# Only an agent that ended its turn: one blocked on a question or permission card is mid-turn (its tool call and
# the card's hook would be lost), so it is never suspended.
WAITS = ("reply", "attention")
TERM_WAIT_S = 30               # a graceful exit (pi closes its MCP servers) before SIGKILL
LEFT_WAIT_S = 5                # what outlived its agent (an MCP server, a tool) after SIGTERM, before SIGKILL
WHY_MAX = 120
EVERY_MS = 5 * 60000           # how often the pass looks (each look asks hc about every running task)


def suspend_after_ms(machine=None):
    try:
        h = float(machine_option("suspend_after", SUSPEND_AFTER_H, machine))
    except (TypeError, ValueError):
        h = SUSPEND_AFTER_H
    return int(h * 3600000) if h > 0 else 0


def quiet_since(k, a):
    """When the agent last did anything: its status's last change, its log's last write."""
    at = [k.get("status_ms") or 0, (a or {}).get("at") or 0]
    log = (a or {}).get("log")
    try:
        at.append(int(os.path.getmtime(log) * 1000) if log else 0)
    except OSError:
        pass
    return max(at)


def waited_since(t, k, a, needs):
    """Since when it has needed the person: a problem (needs attention) counts from when it appeared, not from the
    agent's last turn (a ready task can sit idle for hours on its checks before they fail)."""
    at = quiet_since(k, a)
    return max(at, t.get("attention_at") or 0) if needs == "attention" else at


def candidate(s, t, limit):
    """(its one worker's hc get, its agent record, needs, why) when this task may be suspended now, else None."""
    if t.get("state") not in ("running", "ready") or t.get("suspended") or t.get("lane"):
        return None
    live = [detail(k) for k in live_agents(s.key(t))]
    running = [k for k in live if agent_running(k)]
    # One worker on this machine, no reviewer or helper of its own at work beside it.
    if len(running) != 1 or "/" in running[0]["address"] or (running[0].get("labels") or {}).get("herdr.role") not in (None, "worker"):
        return None
    k = running[0]
    if not at_rest(t, k):
        return None
    status, needs, _ = task_status(t, running)
    if status != "needs" or needs not in WAITS:
        return None
    a = next((a for a in t.get("agents") or [] if a.get("address") == k["address"]), None)
    if not a or now() - waited_since(t, k, a, needs) < limit:
        return None
    return k, a, needs, view(s, t, running).get("why")


def at_rest(t, k):
    """Its turn ended and nothing of it runs on: not working or asking, no background job, Monitor or helper of its
    own at work (own_work()), and no words the person is writing to it (its chat box or its input line)."""
    return status_word(k) in ("idle", "done") and not asking(k) and not own_work(t, [k]) and not typing(k["address"], k)


def alive(pid):
    try:
        os.kill(int(pid), 0)
    except ProcessLookupError:
        return False
    except (PermissionError, ValueError):
        return True
    return True


def started(pids):
    """{pid: its start time} for those still running: a pid saved before a wait is signalled only while it still
    names the same process (one that ended may have had its pid reused by then)."""
    pids = [str(p) for p in pids]
    if not pids:
        return {}
    try:
        out = subprocess.run(["ps", "-o", "pid=,lstart=", "-p", ",".join(pids)], capture_output=True, text=True, timeout=10).stdout
    except (OSError, subprocess.SubprocessError):
        return None
    return {pid: rest.strip() for pid, _, rest in (line.strip().partition(" ") for line in out.splitlines()) if pid}


def same(pids, ids):
    """Those of pids still the processes ids saw (all of them when ps couldn't say)."""
    now_ids = started(pids) if ids is not None else None
    if now_ids is None:
        return list(pids)
    return [p for p in pids if str(p) in now_ids and now_ids[str(p)] == ids.get(str(p))]


def signal_all(pids, sig, ids=None):
    pids = same(pids, ids) if ids is not None else pids
    for p in pids:
        try:
            os.kill(int(p), sig)
        except (ProcessLookupError, PermissionError, ValueError):
            pass


def wait_gone(pids, seconds, sleep=time.sleep):
    end = time.time() + seconds
    while True:
        left = [p for p in pids if alive(p)]
        if not left or time.time() >= end:
            return left
        sleep(0.25)


def end_tree(pid, sleep=time.sleep):
    """Ends an agent the way its terminal closing would (SIGTERM: pi, Claude Code and Codex save their session and
    stop their MCP servers), SIGKILL only when it won't go; then whatever it left behind. Returns the pids still
    alive after that (none, normally)."""
    pid = str(pid)
    tree = [pid] + kids(pid, fresh=True)
    ids = started(tree)
    signal_all([pid], signal.SIGTERM, ids)
    if wait_gone([pid], TERM_WAIT_S, sleep):
        signal_all([pid], signal.SIGKILL, ids)
        wait_gone([pid], LEFT_WAIT_S, sleep)
    rest = [p for p in tree[1:] if alive(p)]
    signal_all(rest, signal.SIGTERM, ids)
    rest = wait_gone(rest, LEFT_WAIT_S, sleep)
    signal_all(rest, signal.SIGKILL, ids)
    return same(wait_gone(tree, LEFT_WAIT_S, sleep), ids)


def suspend(s, t, k, a, needs, why, report, hc=None, limit=0):
    """Ends the task's waiting agent and keeps what brings it back. False when its session isn't known (it could
    only come back with a handoff, losing what it had in mind)."""
    from .tick import quiet_hc
    refresh_sessions(s, t, [k])
    # It may have taken up work or been written to since the pass looked: look again just before ending it, and
    # only on a fresh read of the same agent (detail() falls back to the old record when hc get fails).
    fresh = hc_json("get", k["address"])
    pid = (k.get("foreground") or {}).get("pid")
    if not fresh or (fresh.get("foreground") or {}).get("pid") != pid or not agent_running(fresh) or not at_rest(t, fresh):
        return False
    if now() - waited_since(t, fresh, a, needs) < limit:  # a short turn taken since, ending on a new question
        return False
    k = fresh
    session = a.get("session")
    if not session or not resume_argv(a.get("argv") or [], session, t.get("worktree") or s.loc["folder"]):
        report.setdefault("suspend_skipped", []).append({"task": s.ref(t), "why": "no session to resume"})
        return False
    t["suspended"] = {"at": now(), "address": k["address"], "agent": a.get("agent"), "session": session,
                      "needs": needs, "why": (why or "")[:WHY_MAX] or None}
    s.dirty = True
    s.save()
    left = end_tree((k.get("foreground") or {}).get("pid"))
    (hc or quiet_hc)("kill", k)
    time.sleep(1)  # hc rm takes a finished terminal only
    (hc or quiet_hc)("rm", k)
    stop_note("suspend", task=s.ref(t), terminal=k["address"], session=session, left=left)
    report.setdefault("suspended", []).append({"task": s.ref(t), "terminal": k["address"], "session": session, "left": left})
    return True


def due(folder):
    """Once per EVERY_MS for the whole store (a tick for one folder looks at that folder only, any time)."""
    if folder:
        return True
    stamp = os.path.join(STORE, ".suspend-at")
    try:
        if now() - int(os.path.getmtime(stamp) * 1000) < EVERY_MS:
            return False
    except OSError:
        pass
    try:
        with open(stamp, "w"):
            pass
    except OSError:
        pass
    return True


def suspend_pass(report, folder=None):
    """Every task here whose agent has waited on the person past suspend_after hours: suspend()."""
    limit = suspend_after_ms()
    if not limit or not due(folder):
        return []
    out = []
    for p in store_files(folder):
        d = read_list(p)
        tasks = (d or {}).get("tasks") or []
        if not d or not os.path.isdir(d.get("folder") or "") or not any(
                t.get("state") in ("running", "ready") and not t.get("suspended") for t in tasks):
            continue
        with Store(locate(d["folder"])) as s:
            for t in s.data["tasks"]:
                try:
                    c = candidate(s, t, limit)
                    if c and suspend(s, t, *c, report, limit=limit):
                        out.append(s.ref(t))
                except Exception as e:  # never stops the others
                    report.setdefault("suspend_error", []).append(f"{s.ref(t)}: {e}")
    return out
