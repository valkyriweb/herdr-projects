"""Inspect and remove only verified, locally finished Shepherdr worktrees."""
from contextlib import closing
import os
from pathlib import Path
import re
import sqlite3
import stat
import subprocess
import sys
import tempfile

from .base import HOME, WORKTREES, hc_json, now

CACHES = frozenset(("target", "node_modules", ".venv", "dist", ".next", ".turbo", "__pycache__",
                    ".pytest_cache", ".mypy_cache", ".ruff_cache", ".vite", ".svelte-kit"))
PROTECTED = re.compile(r"(?<![a-z0-9])(ve-12|t1qs|t1rq|t1rr|t1rt|t1s1)(?![a-z0-9])|(?:^|/)lue-t-", re.I)
OID = re.compile(r"[0-9a-f]{40}|[0-9a-f]{64}")
LEGACY_PROTECTED = ("vera", "lue-async-ask-tui", "agent-relay", "skillbox_", "centaur-wt", "harness", "vanilla", "orbstack")
PI_PATH = re.compile(r"(^|[/_-])(my-pi|pii?|pi-[^/]*)(/|$)", re.I)
AUDIT_END_MS = 1794441600000  # 12 Nov 2026 UTC; older M2 worktrees may be on the 11 Nov hold.


class Keep(Exception):
    """A failed or missing check keeps the entire worktree."""


def git_command(path, *args, timeout=15):
    env = {k: v for k, v in os.environ.items() if not k.startswith("GIT_")}
    env.update(GIT_OPTIONAL_LOCKS="0", GIT_TERMINAL_PROMPT="0", GIT_NO_LAZY_FETCH="1",
               GIT_SSH_COMMAND="ssh -o BatchMode=yes", GCM_INTERACTIVE="never")
    return subprocess.run(["git", "--no-replace-objects", "-c", "core.fsmonitor=false", "-C", str(path), *args],
                          stdin=subprocess.DEVNULL, capture_output=True, timeout=timeout, env=env)


def checked(path, *args):
    result = git_command(path, *args)
    if result.returncode:
        raise Keep(f"git {args[0]} could not verify the worktree")
    return os.fsdecode(result.stdout)


def inside(path, tree):
    path = os.path.realpath(path)
    # macOS tools may report the Data volume's physical path instead of its firmlink.
    prefix = "/System/Volumes/Data"
    if path.startswith(prefix + "/"):
        path = path[len(prefix):]
    return path == str(tree) or path.startswith(str(tree) + os.sep)


def protected(s, task):
    agents = (task.get("agents") or []) + (task.get("reviewers") or [])
    if any(PROTECTED.search(str(value or "")) for value in (
            s.ref(task), task.get("worktree"), task.get("branch"), *(a.get("address") for a in agents))):
        return True
    for path in (s.loc["folder"], task["worktree"]):
        name = str(path).removeprefix(HOME + os.sep).lower()
        if name.startswith(".pi/") or PI_PATH.search(name) or any(word in name for word in LEGACY_PROTECTED):
            return True
    return False


def idle(tree, key, task):
    terms = hc_json("ls", "--all")
    if not isinstance((terms or {}).get("terminals"), list):
        raise Keep("could not check live terminals")
    agents = {(a.get("address") or "") for a in (task.get("agents") or []) + (task.get("reviewers") or [])}
    for term in terms["terminals"]:
        if term.get("state") not in ("live", "finished"):
            raise Keep("could not verify terminal state")
        if term["state"] == "live":
            cwd = term.get("cwd")
            if not cwd or not os.path.isabs(cwd):
                raise Keep("could not verify a live terminal folder")
            if (inside(cwd, tree) or term.get("address") in agents
                    or (term.get("labels") or {}).get("herdr.task") == key):
                raise Keep("a live terminal still holds this task or worktree")
    result = subprocess.run(["lsof", "-nP", "-d", "cwd", "-F0n"],
                            stdin=subprocess.DEVNULL, capture_output=True, timeout=15)
    paths = [os.fsdecode(field.lstrip(b"\n")[1:]) for field in result.stdout.split(b"\0")
             if field.lstrip(b"\n").startswith(b"n/")]
    if result.returncode or result.stderr or not paths:
        raise Keep("could not check live process folders")
    if any(inside(path, tree) for path in paths):
        raise Keep("a live process still uses this worktree")
    # Open files too: a process working elsewhere can hold a file in the tree's caches.
    # lsof exits 1 both when nothing is open and (on macOS) when some files were listed, so the
    # listing decides; any other status, or an error message, leaves it unverified.
    held = subprocess.run(["lsof", "-nP", "-F0n", "+D", str(tree)],
                          stdin=subprocess.DEVNULL, capture_output=True, timeout=60)
    if any(field.lstrip(b"\n").startswith(b"n/") for field in held.stdout.split(b"\0")):
        raise Keep("a live process has a file open in this worktree")
    if held.returncode not in (0, 1) or held.stderr.strip():
        raise Keep("could not check open files in this worktree")
    # Keep a t3-owned worktree even when its live thread has no process cwd there.
    from json import loads
    db = Path(HOME) / ".t3/userdata/statev2.sqlite"
    if db.parent.exists():
        with closing(sqlite3.connect(db.as_uri() + "?mode=ro", uri=True, timeout=1)) as conn:
            for (payload,) in conn.execute("SELECT payload_json FROM orchestration_v2_projection_threads "
                                           "WHERE archived_at IS NULL AND deleted_at IS NULL"):
                path = loads(payload).get("worktreePath")
                if path and inside(path, tree):
                    raise Keep("a t3 thread still holds this worktree")


def origin_contains(tree, head, fetch=False):
    # Use live origin heads, not possibly stale remote-tracking refs. Squash-only ancestry is
    # deliberately not sufficient here: the old squash-merged worktrees need separate approval.
    output = checked(tree, "ls-remote", "--heads", "origin")
    tips = []
    for line in output.splitlines():
        oid, _, ref = line.partition("\t")
        if not OID.fullmatch(oid) or not ref.startswith("refs/heads/"):
            raise Keep("could not verify origin branch tips")
        if oid == head:
            return
        tips.append(oid)
    # ls-remote names the tips without fetching them; a tip not here yet (origin/main moved since
    # the last fetch) is fetched by id, objects only: no refs or FETCH_HEAD change.
    missing = [oid for oid in tips if git_command(tree, "cat-file", "-e", oid + "^{commit}").returncode]
    if missing and not fetch:
        # Previews and the disk warning stay read-only: no download. Apply fetches.
        for oid in tips:
            if oid not in missing and git_command(tree, "merge-base", "--is-ancestor", head, oid).returncode == 0:
                return
        raise Keep("origin has branch tips not fetched here yet; removal fetches them to check")
    if missing:
        fetched = git_command(tree, "fetch", "--quiet", "--no-tags", "--no-write-fetch-head",
                              "--no-recurse-submodules", "origin", *missing, timeout=120)
        if fetched.returncode:
            raise Keep("could not fetch origin branch tips to verify the commits are saved")
    for oid in tips:
        if git_command(tree, "merge-base", "--is-ancestor", head, oid).returncode == 0:
            return
    raise Keep("origin does not prove the commits are saved; squash-only worktrees are excluded")


def cache_entries(tree):
    fields = checked(tree, "status", "--porcelain=v1", "-z", "--untracked-files=all",
                     "--ignore-submodules=none", "--ignored=matching").split("\0")
    caches = set()
    for field in filter(None, fields):
        code, rel = field[:2], field[3:]
        if code not in ("??", "!!"):
            raise Keep("it has uncommitted tracked changes")
        name, sep, _ = rel.partition("/")
        if not sep or name not in CACHES or not (tree / name).is_dir() or (tree / name).is_symlink():
            raise Keep("it has untracked or ignored files outside the build cache list")
        caches.add(name)
    if any(entry[:1].islower() or entry.startswith("S ")
           for entry in checked(tree, "ls-files", "-v", "-z").split("\0")):
        raise Keep("the Git index hides tracked changes")
    return sorted(caches)


def mounted_below(tree):
    if sys.platform != "linux":
        return False
    # ismount cannot spot bind mounts on the same filesystem. mountinfo can.
    with open("/proc/self/mountinfo", encoding="utf-8", errors="surrogateescape") as mounts:
        for line in mounts:
            path = line.split()[4]
            path = re.sub(r"\\([0-7]{3})", lambda match: chr(int(match[1], 8)), path)
            if path == str(tree) or path.startswith(str(tree) + os.sep):
                return True
    return False


def footprint(tree):
    """Reject mounts and nested repos; count allocated bytes without following links."""
    root = tree.lstat()
    if os.path.ismount(tree) or mounted_below(tree):
        raise Keep("the worktree is or contains a mount")
    size = root.st_blocks * 512

    def failed(exc):
        raise exc

    for folder, dirs, files, fd in os.fwalk(tree, onerror=failed, follow_symlinks=False):
        if (Path(folder) != tree and ".git" in dirs + files) or {"HEAD", "objects", "refs"} <= set(dirs + files):
            raise Keep("the worktree contains a nested Git repository")
        for name in dirs + files:
            entry = os.stat(name, dir_fd=fd, follow_symlinks=False)
            if entry.st_dev != root.st_dev or (stat.S_ISDIR(entry.st_mode) and os.path.ismount(Path(folder) / name)):
                raise Keep("the worktree contains a mount")
            if not (stat.S_ISDIR(entry.st_mode) or stat.S_ISREG(entry.st_mode) or stat.S_ISLNK(entry.st_mode)):
                raise Keep("the worktree contains a special file")
            size += entry.st_blocks * 512
    return size


def verify_git_identity(main, tree, head, branch):
    expected = {f"worktree {tree}", f"HEAD {head}", f"branch refs/heads/{branch}"}
    listing = checked(main, "worktree", "list", "--porcelain", "-z")
    if not any(set(row.split("\0")) == expected for row in listing.rstrip("\0").split("\0\0")):
        raise Keep("worktree is locked, unregistered, or changed since the task finished")
    if checked(tree, "rev-parse", "--show-toplevel", "HEAD").splitlines() != [str(tree), head]:
        raise Keep("worktree Git root or commit could not be verified")
    gitdir = Path(checked(tree, "rev-parse", "--absolute-git-dir").rstrip("\n"))
    common = Path(checked(main, "rev-parse", "--path-format=absolute", "--git-common-dir").rstrip("\n"))
    if gitdir.parent != common / "worktrees" or gitdir.resolve() != gitdir:
        raise Keep("worktree Git record does not belong to this repository")
    if any((gitdir / name).exists() for name in ("MERGE_HEAD", "CHERRY_PICK_HEAD", "REVERT_HEAD", "BISECT_START",
                                               "rebase-apply", "rebase-merge", "sequencer", "index.lock")):
        raise Keep("a Git operation is in progress")


def inspect(s, task, apply=False):
    tree = Path(task["worktree"])
    main = Path(s.loc["folder"]).resolve()
    if protected(s, task):
        raise Keep("protected lane or audit worktree")
    if task.get("state") != "done" or task.get("mode") != "worktree":
        raise Keep("task is not a finished worktree lane")
    if task.get("lane") or task.get("parked_lanes"):
        raise Keep("remote or parked lane; local cleanup does not touch it")
    root = Path(WORKTREES).resolve()
    # Only the normal Shepherdr worktree layout. A custom or unowned location needs a separate go.
    if tree.resolve() != tree or tree.parent.parent != root or tree.parent.name != main.name or tree == main:
        raise Keep("worktree location is not a verified Shepherdr lane")
    if not stat.S_ISREG((tree / ".git").lstat().st_mode):
        raise Keep("not a linked worktree")
    done = task.get("done_at")
    marker = (tree / ".git").stat()
    created_ms = int(getattr(marker, "st_birthtime", marker.st_ctime) * 1000)
    if type(done) is not int or not created_ms <= done <= now():
        raise Keep("finished worktree identity could not be verified")
    if done < AUDIT_END_MS or (hasattr(marker, "st_birthtime") and created_ms < AUDIT_END_MS):
        raise Keep("may be covered by the 11 Nov audit; separate approval is required")
    head = task.get("own") or (task.get("start") if task.get("nothing_to_merge") else None)
    branch = task.get("branch")
    if not branch or not head or not OID.fullmatch(head):
        raise Keep("finished branch or commit could not be verified")
    verify_git_identity(main, tree, head, branch)
    if checked(tree, "stash", "list", "--format=%H"):
        raise Keep("the repository has a stash")
    idle(tree, s.key(task), task)
    caches = cache_entries(tree)
    origin_contains(tree, head, fetch=apply)
    return tree, main, caches, footprint(tree), head, branch


def finished_worktree(s, task, *, apply=False):
    """Return the same verdict for preview and apply, without touching caches separately."""
    row = {"task": s.ref(task), "path": task["worktree"]}
    try:
        tree, main, caches, size, head, branch = inspect(s, task, apply)
        if apply:
            with tempfile.NamedTemporaryFile(mode="w") as excludes:
                # Git's normal cleanliness check still runs. The only added ignores are the
                # verified build directories. If Git refuses removal, no cache was pre-deleted.
                excludes.write("".join(f"/{name}/\n" for name in caches))
                excludes.flush()
                verify_git_identity(main, tree, head, branch)
                idle(tree, s.key(task), task)
                if cache_entries(tree) != caches:
                    raise Keep("files changed while checking the worktree")
                if checked(tree, "stash", "list", "--format=%H"):
                    raise Keep("the repository has a stash")
                size = footprint(tree)
                result = git_command(main, "-c", f"core.excludesFile={excludes.name}", "worktree", "remove", str(tree))
                if result.returncode or os.path.lexists(tree):
                    raise Keep("git worktree remove refused; inspect Git's worktree list and status")
            preview = git_command(main, "worktree", "prune", "--dry-run", "--verbose")
            if preview.returncode or preview.stdout or preview.stderr:
                row["prune"] = "Skipped prune: it might touch other worktrees"
            elif git_command(main, "worktree", "prune").returncode:
                row["prune"] = "Git could not prune worktree metadata"
        return {**row, "decision": "removed" if apply else "would remove", "bytes": size, "caches": caches}
    except Keep as exc:
        return {**row, "decision": "kept", "why": str(exc)}
    except (OSError, ValueError, sqlite3.Error, subprocess.SubprocessError) as exc:
        return {**row, "decision": "kept", "why": f"Could not verify cleanup ({type(exc).__name__})"}
