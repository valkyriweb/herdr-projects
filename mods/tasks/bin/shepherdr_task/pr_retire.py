"""Retire completed PR worktrees without deleting any branches or stopping processes."""
from datetime import datetime
import os
from pathlib import Path
import re
import stat
import subprocess

from .base import Fail, GIT_QUIET, WORKTREES, hc_json, now
from .github import TIDY_AGAIN_MS, _cwds, released, remote_github, require_task_route, task_remote
from .settings import configured_push_remote
from .pull_batch import lifecycle

GRACE = 24 * 60 * 60 * 1000
# Same known build directories as the finished-worktree cleanup on the 3.1 line. Never add ignores.
CACHES = {"target", "node_modules", ".venv", "dist", ".next", ".turbo", "__pycache__",
          ".pytest_cache", ".mypy_cache", ".ruff_cache", ".vite", ".svelte-kit"}
OID = re.compile(r"(?:[0-9a-f]{40}|[0-9a-f]{64})")


class Keep(Exception):
    pass


def managed(t):
    # Even paths outside the managed root must not fall through to legacy force-removal/branch deletion.
    pr = t.get("pr") or {}
    return bool(t.get("worktree") and t.get("mode") == "worktree" and pr.get("repo") and pr.get("number"))


def due(t):
    pr = t.get("pr") or {}
    return (t.get("state") == "done" and managed(t) and not t.get("kept_open") and not t.get("lane")
            and not t.get("parked_lanes") and now() - (retired_at(pr.get("terminal")) or 0) >= GRACE
            and now() - (t.get("worktree_kept") or 0) >= TIDY_AGAIN_MS and os.path.isdir(t["worktree"]))


def retired_at(pr):
    timestamp = (pr or {}).get({"MERGED": "mergedAt", "CLOSED": "closedAt"}.get((pr or {}).get("state")))
    if not timestamp:
        return None
    try:
        dt = datetime.fromisoformat(timestamp.replace("Z", "+00:00"))
        return int(dt.timestamp() * 1000) if dt.tzinfo else None
    except (ValueError, TypeError, AttributeError, OverflowError):
        return None


def git_result(path, *args, ssh_command=None):
    env = {k: v for k, v in os.environ.items() if not k.startswith("GIT_")}
    env.update(GIT_QUIET, GIT_OPTIONAL_LOCKS="0", GIT_NO_LAZY_FETCH="1", SSH_ASKPASS_REQUIRE="never")
    if ssh_command:
        env["GIT_SSH_COMMAND"] = ssh_command
    return subprocess.run(["git", "--no-replace-objects", "-c", "core.fsmonitor=false", "-C", str(path), *args],
                          stdin=subprocess.DEVNULL, capture_output=True, timeout=30, env=env)


def git(path, *args):
    r = git_result(path, *args)
    if r.returncode:
        raise Keep(f"git {args[0]} could not verify or remove the worktree")
    return os.fsdecode(r.stdout)


def identity(main, tree, branch):
    out = git(main, "worktree", "list", "--porcelain", "-z")
    for record in out.rstrip("\0").split("\0\0"):
        fields = record.split("\0")
        if (len(fields) == 3 and fields[0] == f"worktree {tree}" and fields[1].startswith("HEAD ")
                and fields[2] == f"branch refs/heads/{branch}"):
            head = fields[1][len("HEAD "):]
            if OID.fullmatch(head) and git(tree, "rev-parse", "--show-toplevel", "HEAD").splitlines() == [str(tree), head]:
                gitdir = Path(git(tree, "rev-parse", "--absolute-git-dir").strip())
                common = Path(git(main, "rev-parse", "--path-format=absolute", "--git-common-dir").strip())
                if gitdir.parent == common / "worktrees" and not any((gitdir / f).exists() for f in (
                        "MERGE_HEAD", "CHERRY_PICK_HEAD", "REVERT_HEAD", "BISECT_START", "rebase-apply", "rebase-merge", "sequencer", "index.lock")):
                    return head
    raise Keep("not a registered, unlocked task branch or a Git operation is in progress")


def published(tree, head, branch, base, number, remote=None):
    remotes = git(tree, "remote").splitlines()
    if not remotes or (remote and remote not in remotes):
        return False
    remote = remote or ("origin" if "origin" in remotes else remotes[0])
    # A stale remote-tracking ref is not evidence that the commit still exists upstream.
    # GitHub keeps a read-only PR head ref even when the source branch is deleted. Trust it only if Git advertises it.
    refs = (f"refs/heads/{branch}", f"refs/heads/{base}", f"refs/pull/{number}/head")
    # Let a repository's configured core.sshCommand win; keep default OpenSSH non-interactive.
    ssh = git_result(tree, "config", "--get", "core.sshCommand")
    r = git_result(tree, "ls-remote", "--", remote, *refs,
                   ssh_command="ssh -o BatchMode=yes" if ssh.returncode == 1 else None)
    if r.returncode:
        raise Keep("git ls-remote could not verify the published worktree head")
    for line in os.fsdecode(r.stdout).splitlines():
        oid, sep, ref = line.partition("\t")
        if sep and ref in refs and OID.fullmatch(oid):
            if oid == head or git_result(tree, "merge-base", "--is-ancestor", head, oid).returncode == 0:
                return True
    return False


def idle(tree, key, task):
    terms = (hc_json("ls", "--all") or {}).get("terminals")
    if not isinstance(terms, list):
        raise Keep("could not verify live terminals")

    def inside(path):
        p = Path(os.path.realpath(path)).as_posix()
        if p.startswith("/System/Volumes/Data/"):
            p = p[len("/System/Volumes/Data"):]
        return p == str(tree) or p.startswith(str(tree) + "/")

    addresses = {a["address"] for a in (task.get("agents") or []) + (task.get("reviewers") or []) if a.get("address")}
    for term in terms:
        if term.get("state") not in ("live", "finished"):
            raise Keep("could not verify a terminal's state")
        if term.get("state") == "live" and (not os.path.isabs(term.get("cwd") or "") or inside(term["cwd"])
                or term.get("address") in addresses or (term.get("labels") or {}).get("shepherdr.task") == key):
            raise Keep("a live terminal holds the worktree or task")
    table = _cwds()
    if not table or any(inside(cwd) for _, _, _, cwd in table):
        raise Keep("a process uses the worktree or process folders could not be verified")


def clean(tree):
    if git(tree, "stash", "list", "--format=%H"):
        raise Keep("repository has a stash")
    if any(e[:1].islower() or e.startswith("S ") for e in git(tree, "ls-files", "-v", "-z").split("\0")):
        raise Keep("Git's index hides tracked changes")
    status = git(tree, "status", "--porcelain=v1", "-z", "--no-renames", "--untracked-files=all",
                 "--ignore-submodules=none", "--ignored=matching")
    for entry in filter(None, status.split("\0")):
        name = entry[3:].split("/", 1)[0]
        if not (entry.startswith("!! ") and name in CACHES and (tree / name).is_dir() and not (tree / name).is_symlink()):
            raise Keep("uncommitted, untracked or non-cache ignored files")
    # Even an ignored cache can contain a mount or another repo. Git's no-force check doesn't see those inside ignores.
    if os.path.exists("/proc/self/mountinfo"):
        with open("/proc/self/mountinfo", encoding="utf-8", errors="surrogateescape") as f:
            for line in f:
                point = re.sub(r"\\([0-7]{3})", lambda m: chr(int(m[1], 8)), line.split()[4])
                if point == str(tree) or point.startswith(str(tree) + "/"):
                    raise Keep("worktree contains a mount")
    device = tree.stat().st_dev

    def failed(exc):
        raise exc

    for folder, dirs, files in os.walk(tree, onerror=failed):
        if (folder != str(tree) and ".git" in dirs + files) or {"HEAD", "objects", "refs"} <= set(dirs + files):
            raise Keep("worktree contains a nested Git repository")
        for name in dirs + files:
            p = Path(folder) / name
            st = p.lstat()
            if st.st_dev != device or (stat.S_ISDIR(st.st_mode) and os.path.ismount(p)):
                raise Keep("worktree contains a mount")


def verify(s, t, pr):
    closed = retired_at(pr)
    if closed is None or now() - closed < GRACE:
        raise Keep("GitHub has not confirmed a merge or closure at least 24 hours ago")
    main, tree = Path(s.loc["folder"]).resolve(), Path(t["worktree"])
    if (tree != tree.resolve() or tree.parent.parent != Path(WORKTREES).resolve() or tree == main
            or not t.get("branch") or not stat.S_ISREG((tree / ".git").lstat().st_mode)):
        raise Keep("not a managed linked worktree")
    branch = t["branch"]
    head = identity(main, tree, branch)
    idle(tree, s.key(t), t)
    clean(tree)
    if head != pr.get("headRefOid"):
        raise Keep("the task branch no longer matches the finished pull request")
    remote = None
    try:
        require_task_route(s, t)
        if configured_push_remote(s) is not None:
            remote = task_remote(s)
            if remote_github(str(tree), remote).lower() != t["pr"]["repo"].lower():
                raise Keep("the finished pull request is not in the configured task repository")
    except Fail as e:
        raise Keep(str(e)) from e
    if not published(tree, head, branch, t.get("base") or "main", t["pr"]["number"], remote):
        raise Keep("local commits are not verified on a live remote ref")
    return main, tree, branch, head


def remove(s, t, pr, checked=None):
    main, tree, branch, head = checked or verify(s, t, pr)
    if tree != tree.resolve() or identity(main, tree, branch) != head:
        raise Keep("the worktree changed while checking publication")
    idle(tree, s.key(t), t)
    clean(tree)
    git(main, "worktree", "remove", "--", str(tree))
    if os.path.lexists(tree):
        raise Keep("Git did not remove the worktree folder")


def signature(t):
    pr = t.get("pr") or {}
    return (t.get("id"), t.get("done_at"), t["worktree"], t.get("branch"), t.get("base"), pr.get("repo"), pr.get("number"))


def retire(s, report):
    groups = {}
    for t in s.data["tasks"]:
        if due(t):
            groups.setdefault(t["pr"]["repo"], []).append((signature(t), dict(t, pr=dict(t["pr"]))))
    if not groups:
        return
    outcomes = {}
    errors = (Keep, OSError, subprocess.SubprocessError, RuntimeError)
    with released(s):
        for repo, tasks in groups.items():
            evidence = lifecycle(repo, [t["pr"]["number"] for _, t in tasks])
            for key, t in tasks:
                try:
                    outcomes[key] = verify(s, t, evidence.get(t["pr"]["number"]))
                except errors as e:
                    outcomes[key] = e
    for t in s.data["tasks"]:
        if not due(t) or (result := outcomes.get(signature(t))) is None:
            continue
        try:
            if isinstance(result, Exception):
                raise result
            remove(s, t, None, checked=result)
        except errors as e:
            t["worktree_kept"] = now()
            report.setdefault("worktrees_kept", []).append({"task": s.ref(t), "why": str(e)})
        else:
            t.pop("worktree_kept", None)
            t["worktree_removed_at"] = now()
            report.setdefault("worktrees_removed", []).append({"task": s.ref(t), "path": t["worktree"]})
        s.dirty = True
