import home_guard  # noqa: F401
from contextlib import contextmanager
from datetime import datetime, timezone
import json
from pathlib import Path
import subprocess
import sys
import tempfile
from types import SimpleNamespace
import unittest
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "mods/tasks/bin"))
from shepherdr_task import github, pr_retire, pull_batch


def iso(ms):
    return datetime.fromtimestamp(ms / 1000, timezone.utc).isoformat()


class Retirement(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve()
        self.main, self.remote = self.root / "repo", self.root / "remote.git"
        worktrees = self.root / "worktrees"
        self.tree = worktrees / self.main.name / "t1"
        self.git(self.root, "init", "-q", "--bare", str(self.remote))
        self.git(self.root, "init", "-qb", "main", str(self.main))
        (self.main / "tracked").write_text("initial\n")
        (self.main / ".gitignore").write_text("node_modules/\n.env\n")
        self.git(self.main, "add", ".")
        self.git(self.main, "commit", "-qm", "base")
        self.git(self.main, "remote", "add", "origin", str(self.remote))
        self.git(self.main, "push", "-q", "origin", "main")
        self.git(self.main, "worktree", "add", "-qb", "task", str(self.tree))
        self.git(self.tree, "commit", "--allow-empty", "-qm", "task work")
        self.git(self.tree, "push", "-q", "origin", "task")
        self.closed_head = self.git(self.tree, "rev-parse", "HEAD")
        self.now = 1796900000000
        self.task = {"state": "done", "mode": "worktree", "done_at": self.now - pr_retire.GRACE,
                     "worktree": str(self.tree), "branch": "task", "pr": {"repo": "o/r", "number": 1}}
        self.store = SimpleNamespace(loc={"folder": str(self.main)}, data={"tasks": [self.task]},
                                     ref=lambda _: "R-1", key=lambda _: "key")
        for name, value in {"WORKTREES": str(worktrees), "now": lambda: self.now,
                            "hc_json": lambda *a: {"terminals": []}, "_cwds": lambda: [(1, 0, "shell", str(self.main))]}.items():
            p = mock.patch.object(pr_retire, name, value)
            p.start()
            self.addCleanup(p.stop)

    def git(self, path, *args):
        return subprocess.run(["git", "-C", str(path), "-c", "user.name=Test", "-c", "user.email=test@example.com", *args],
                              check=True, text=True, capture_output=True).stdout.strip()

    def terminal(self, state="MERGED", age=pr_retire.GRACE):
        return {"state": state, "closedAt": iso(self.now - age), "mergedAt": iso(self.now - age), "headRefOid": self.closed_head}

    def test_removes_registered_tree_at_24h_but_keeps_both_branches(self):
        cache = self.tree / "node_modules"
        cache.mkdir()
        (cache / "large").write_text("generated")
        head = self.git(self.tree, "rev-parse", "HEAD")
        report = {}
        with mock.patch.object(pr_retire, "lifecycle", return_value={1: self.terminal()}) as read:
            pr_retire.retire(self.store, report)
        read.assert_called_once_with("o/r", [1])
        self.assertFalse(self.tree.exists())
        self.assertNotIn(str(self.tree), self.git(self.main, "worktree", "list"))
        self.assertEqual(self.git(self.main, "rev-parse", "refs/heads/task"), head)
        self.assertEqual(self.git(self.remote, "rev-parse", "refs/heads/task"), head)
        self.assertEqual(report["worktrees_removed"][0]["task"], "R-1")

    def test_can_use_the_live_pr_ref_when_the_merged_branch_is_gone(self):
        self.git(self.remote, "update-ref", "refs/pull/1/head", self.closed_head)
        self.git(self.remote, "update-ref", "-d", "refs/heads/task")
        pr_retire.remove(self.store, self.task, self.terminal())
        self.assertFalse(self.tree.exists())
        self.assertEqual(self.git(self.main, "rev-parse", "refs/heads/task"), self.closed_head)

    def test_keeps_published_work_added_after_the_pr_closed(self):
        self.git(self.tree, "commit", "--allow-empty", "-qm", "continued after close")
        self.git(self.tree, "push", "-q", "origin", "task")
        with self.assertRaisesRegex(pr_retire.Keep, "no longer matches"):
            pr_retire.remove(self.store, self.task, self.terminal("CLOSED"))
        self.assertTrue(self.tree.exists())

    def test_legacy_finish_and_tidy_leave_a_managed_pr_checkout_for_retirement(self):
        self.task["state"] = "ready"
        self.task["merged"] = True
        with mock.patch.object(github, "remove_worktree") as eager:
            github.finish(self.store, self.task, quiet=True)
            self.assertFalse(github.tidy_due(self.task))
            eager.assert_not_called()
        github.drop_branch(self.store, self.task)
        self.assertEqual(self.git(self.remote, "rev-parse", "refs/heads/task"), self.closed_head)
        self.task["pr"]["terminal"] = self.terminal(age=pr_retire.GRACE - 1)
        self.assertFalse(pr_retire.due(self.task))
        self.now += 1
        self.assertTrue(pr_retire.due(self.task))

    def test_closed_pr_keeps_ready_or_working_task(self):
        self.task["pr"].update(closed=True, terminal=self.terminal("CLOSED"))
        with mock.patch.object(pr_retire, "lifecycle") as read:
            for state in ("ready", "running"):
                self.task["state"] = state
                self.assertFalse(pr_retire.due(self.task))
                pr_retire.retire(self.store, {})
        read.assert_not_called()
        self.assertTrue(self.tree.exists())

    def test_reopened_task_stays_when_store_lock_is_released_for_publication(self):
        unlocked = False

        @contextmanager
        def released():
            nonlocal unlocked
            unlocked = True
            yield
            unlocked = False
            self.task["state"] = "running"

        self.store.released = released
        published = pr_retire.published

        def verify_publication(*args):
            self.assertTrue(unlocked)
            return published(*args)

        with mock.patch.object(pr_retire, "lifecycle", return_value={1: self.terminal()}), \
                mock.patch.object(pr_retire, "published", side_effect=verify_publication) as seen:
            pr_retire.retire(self.store, {})
        seen.assert_called_once()
        self.assertTrue(self.tree.exists())

    def test_custom_root_never_falls_through_to_legacy_branch_deletion(self):
        with mock.patch.object(pr_retire, "WORKTREES", str(self.root / "different-root")):
            self.task["merged"] = True
            self.assertFalse(github.tidy_due(self.task))
            with mock.patch.object(github, "remove_worktree") as eager:
                github.finish(self.store, self.task, quiet=True)
                eager.assert_not_called()
            github.drop_branch(self.store, self.task)
            with self.assertRaisesRegex(pr_retire.Keep, "not a managed linked worktree"):
                pr_retire.remove(self.store, self.task, self.terminal())
        self.assertEqual(self.git(self.remote, "rev-parse", "refs/heads/task"), self.closed_head)
        self.assertTrue(self.tree.exists())

    def test_no_proven_terminal_pr_or_less_than_24h_is_never_removed(self):
        for pr in (None, {"state": "OPEN"}, self.terminal("CLOSED", age=pr_retire.GRACE - 1),
                   {"state": "MERGED", "mergedAt": "invalid"}):
            with self.subTest(pr=pr), self.assertRaisesRegex(pr_retire.Keep, "24 hours"):
                pr_retire.remove(self.store, self.task, pr)
        self.assertTrue(self.tree.exists())

    def test_keeps_uncommitted_and_untracked_and_unknown_ignored_files(self):
        for file in ("tracked", "untracked", ".env"):
            p = self.tree / file
            original = p.read_text() if p.exists() else None
            p.write_text("uncommitted\n")
            with self.subTest(file=file), self.assertRaisesRegex(pr_retire.Keep, "uncommitted"):
                pr_retire.remove(self.store, self.task, self.terminal("CLOSED"))
            self.assertEqual(p.read_text(), "uncommitted\n")
            p.unlink() if original is None else p.write_text(original)

    def test_keeps_unpushed_head_even_with_a_stale_remote_tracking_ref(self):
        self.git(self.tree, "commit", "--allow-empty", "-qm", "not pushed")
        self.git(self.tree, "update-ref", "refs/remotes/origin/task", "HEAD")
        with self.assertRaisesRegex(pr_retire.Keep, "not verified on a live remote"):
            pr_retire.remove(self.store, self.task, dict(self.terminal(), headRefOid=self.git(self.tree, "rev-parse", "HEAD")))
        self.assertTrue(self.tree.exists())

    def test_keeps_worktree_when_a_process_has_its_cwd_there(self):
        with mock.patch.object(pr_retire, "_cwds", return_value=[(1, 0, "shell", str(self.tree / "child"))]):
            with self.assertRaisesRegex(pr_retire.Keep, "a process uses the worktree"):
                pr_retire.remove(self.store, self.task, self.terminal())
        self.assertTrue(self.tree.exists())

    def test_keeps_worktree_when_terminal_is_live_or_git_locked(self):
        with mock.patch.object(pr_retire, "hc_json", return_value={"terminals": [{"state": "live", "cwd": str(self.tree)}]}):
            with self.assertRaisesRegex(pr_retire.Keep, "live terminal"):
                pr_retire.remove(self.store, self.task, self.terminal())
        self.git(self.main, "worktree", "lock", str(self.tree))
        with self.assertRaisesRegex(pr_retire.Keep, "unlocked"):
            pr_retire.remove(self.store, self.task, self.terminal())
        self.assertTrue(self.tree.exists())


class Batch(unittest.TestCase):
    def result(self, *, errors=None, **rows):
        data = {"data": {"repository": rows}}
        if errors:
            data["errors"] = errors
        return not errors, json.dumps(data), ""

    def test_branch_discovery_pages_without_checks_or_rest(self):
        def page(more, *rows):
            return {"data": {"repository": {"pullRequests": {"pageInfo": {"hasNextPage": more}, "nodes": rows}}}}

        pages = [page(True, {"number": 6, "state": "MERGED"}), page(False, {"number": 7, "state": "OPEN"})]
        with mock.patch.object(pull_batch, "gh", return_value=(True, json.dumps(pages), "")) as gh:
            self.assertEqual(list(pull_batch.open_pulls("o/r")), [7])
        gh.assert_called_once()
        self.assertEqual(gh.call_args.args[:4], ("api", "graphql", "--paginate", "--slurp"))
        self.assertIn("states: [OPEN]", gh.call_args.args[-1])
        self.assertNotIn("statusCheckRollup", gh.call_args.args[-1])
        with mock.patch.object(pull_batch, "gh", return_value=(True, json.dumps(pages[:1]), "")):
            self.assertIsNone(pull_batch.open_pulls("o/r"))

    def test_lifecycle_keeps_valid_aliases_from_gh_nonzero_partial_result(self):
        evidence = {"state": "CLOSED", "closedAt": "2026-12-10T10:00:00Z"}
        data = self.result(p2=evidence, p3=None, errors=[{"type": "NOT_FOUND", "path": ["repository", "p3"]}])
        with mock.patch.object(pull_batch, "gh", return_value=data) as gh:
            self.assertEqual(pull_batch.lifecycle("o/r", [2, 3, 2]), {2: evidence})
        query = gh.call_args.args[-1]
        self.assertEqual(query.count("pullRequest(number:"), 2)
        self.assertNotIn("statusCheckRollup", query)

    def test_only_open_tracked_prs_read_checks_and_permission_errors_keep_state(self):
        meta = self.result(p1={"state": "MERGED"}, p2={"state": "OPEN", "headRefOid": "sha"},
                           p3={"state": "OPEN", "headRefOid": "sha"}, p4={"state": "CLOSED"})
        check = {"headRefOid": "sha", "statusCheckRollup": None, "commits": {"nodes": [{"commit": {"oid": "sha",
                 "checkSuites": {"totalCount": 1, "nodes": [{"status": "QUEUED", "workflowRun": {"id": "run"}}]}}}]}}
        ext = self.result(p2=None, p3=check, errors=[{"type": "FORBIDDEN", "path": ["repository", "p2", "statusCheckRollup"]}])
        with mock.patch.object(pull_batch, "gh", side_effect=[meta, ext]) as gh, \
                mock.patch.object(pull_batch, "check_rows", return_value=([], False)) as rest:
            rows = pull_batch.views("o/r", [1, 2, 3, 4])
        rest.assert_called_once_with("o/r", "sha")
        self.assertEqual(rows[1], {"state": "MERGED"})
        self.assertEqual(rows[4], {"state": "CLOSED"})
        self.assertEqual(rows[2]["state"], "OPEN")
        self.assertTrue(rows[2]["checks_unknown"])
        self.assertNotIn("runs_pending", rows[2])  # unavailable checks are not necessarily running
        self.assertNotIn("checks_unknown", rows[3])
        self.assertTrue(rows[3]["runs_pending"])
        self.assertEqual([c.args[-1].count("pullRequest(number:") for c in gh.call_args_list], [4, 2])
        with mock.patch.object(pull_batch, "gh", side_effect=[meta, self.result(p2=dict(check, headRefOid="new"), p3=check)]), \
                mock.patch.object(pull_batch, "check_rows") as rest:
            moved = pull_batch.views("o/r", [1, 2, 3, 4])[2]
        rest.assert_not_called()
        self.assertTrue(moved["checks_incomplete"])
        self.assertTrue(moved["runs_pending"])
        self.assertNotIn("checks_unknown", moved)

    def test_alias_batches_are_bounded(self):
        with mock.patch.object(pull_batch, "gh", return_value=self.result()) as gh:
            self.assertEqual(pull_batch.lifecycle("o/r", range(1, 45)), {})
        self.assertEqual([c.args[-1].count("pullRequest(number:") for c in gh.call_args_list], [20, 20, 4])
