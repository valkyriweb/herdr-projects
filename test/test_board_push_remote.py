import home_guard  # noqa: F401
import json
from pathlib import Path
import subprocess
import sys
import tempfile
from types import SimpleNamespace
import unittest
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "mods/tasks/bin"))
from shepherdr_task import commands, github, launch, settings, stack
from shepherdr_task.base import Fail


class BoardPushRemote(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve()
        self.main, self.origin, self.fork = (self.root / name for name in ("repo", "origin.git", "fork.git"))
        for remote in (self.origin, self.fork):
            self.git(self.root, "init", "-q", "--bare", str(remote))
        self.git(self.root, "init", "-qb", "main", str(self.main))
        self.git(self.main, "remote", "add", "origin", str(self.origin))
        self.git(self.main, "remote", "add", "fork", str(self.fork))
        self.git(self.main, "commit", "--allow-empty", "-qm", "common ancestor")
        self.git(self.main, "switch", "-qc", "deploy")
        self.git(self.main, "commit", "--allow-empty", "-qm", "fork deployment")
        self.git(self.main, "push", "-q", "fork", "deploy")
        self.fork_tip = self.git(self.main, "rev-parse", "HEAD")
        self.git(self.main, "symbolic-ref", "refs/remotes/fork/HEAD", "refs/remotes/fork/deploy")
        self.git(self.main, "switch", "-q", "main")
        self.git(self.main, "commit", "--allow-empty", "-qm", "upstream main")
        self.git(self.main, "push", "-q", "origin", "main", "main:deploy")
        self.git(self.main, "branch", "-f", "deploy", "main")  # same-name local branch diverges from the fork
        self.origin_tip = self.git(self.main, "rev-parse", "HEAD")
        self.config = self.root / "settings.json"
        self.store = SimpleNamespace(loc={"folder": str(self.main), "kind": "repo"}, data={"tasks": []},
                                     ref=lambda _: "REPO-1", name=lambda t: t["title"])
        for module, field, value in ((settings, "SETTINGS", str(self.config)),
                                     (launch, "WORKTREES", str(self.root / "worktrees"))):
            patch = mock.patch.object(module, field, value)
            patch.start()
            self.addCleanup(patch.stop)

    @staticmethod
    def git(folder, *args):
        return subprocess.run(["git", "-C", str(folder), "-c", "user.name=Tests", "-c", "user.email=test@example.com", *args],
                              check=True, capture_output=True, text=True).stdout.strip()

    def configure(self, **values):
        self.config.write_text(json.dumps({"repos": {str(self.main): {"tasks": values}}}))

    def new_task(self):
        task = {"id": 1, "title": "A task", "branch": "task/test", "mode": "worktree"}
        commands.set_base(self.store, task, None, new=True)
        return task

    def test_deployment_base_wins_over_same_named_divergent_local_branch(self):
        self.configure(pushRemote="fork", base="deploy")
        task = self.new_task()
        self.git(self.main, "symbolic-ref", "--delete", "refs/remotes/fork/HEAD")
        self.git(self.main, "update-ref", "-d", "refs/remotes/fork/deploy")
        path = launch.folder_for(self.store, task)
        self.assertEqual((task["base"], task["start"], self.git(path, "rev-parse", "HEAD")),
                         ("deploy", self.fork_tip, self.fork_tip))
        self.assertEqual(self.git(self.main, "rev-parse", "HEAD"), self.origin_tip)
        self.assertEqual(self.git(self.main, "rev-parse", "deploy"), self.origin_tip)

    def test_no_base_uses_fork_head_and_never_falls_back_to_origin(self):
        self.configure(pushRemote="fork")
        self.assertEqual(self.new_task()["base"], "deploy")
        self.git(self.main, "symbolic-ref", "--delete", "refs/remotes/fork/HEAD")
        with self.assertRaisesRegex(Fail, "No default branch is known for fork"):
            self.new_task()

    def test_missing_remote_or_deleted_deployment_branch_does_not_start(self):
        for remote, message in (("frokk", "not a Git remote"), ("--upload-pack", "must name a Git remote"),
                                ("fork", "Couldn't fetch main from fork")):
            with self.subTest(remote=remote):
                self.configure(pushRemote=remote, base="main")  # local and origin have main, fork does not
                task = self.new_task()
                with self.assertRaisesRegex(Fail, message):
                    launch.folder_for(self.store, task)
                self.assertNotIn("worktree", task)
        self.assertNotIn("[task/test]", self.git(self.main, "worktree", "list"))

    def test_default_and_other_scopes_leave_origin_unchanged(self):
        self.config.write_text(json.dumps({"everywhere": {"tasks": {"pushRemote": "fork"}},
                                           "repos": {"/other/repo": {"tasks": {"pushRemote": "fork"}}}}))
        task = self.new_task()
        launch.folder_for(self.store, task)
        self.assertEqual(github.task_remote(self.store), "origin")
        self.assertEqual((task["base"], task["start"]), ("main", self.origin_tip))

    def test_push_and_pr_use_fork_and_never_push_to_old_pr_repo(self):
        self.configure(pushRemote="fork", base="deploy")
        task = self.new_task()
        path = launch.folder_for(self.store, task)
        self.git(path, "commit", "--allow-empty", "-qm", "task work")
        task["pr"] = {"repo": "upstream/repo", "number": 7}
        self.store.data["github"] = {"at": github.now(), "repo": "upstream/repo"}

        def gh(*args, **_):
            if args[:2] == ("pr", "create"):
                return True, "https://github.com/example/fork/pull/1", ""
            return True, "[]", ""

        # Real local Git pushes, without GitHub network traffic. URL routing is tested separately.
        with mock.patch.object(github, "remote_github", return_value="example/fork"), \
                mock.patch.object(github.shutil, "which", return_value="gh"), mock.patch.object(github, "gh", side_effect=gh) as cli:
            self.assertEqual(github.github(self.store), "example/fork")  # ignores stale upstream metadata
            with self.assertRaisesRegex(Fail, "isn't in example/fork"):
                github.pr_open(self.store, task, "example/fork")
            cli.assert_not_called()
            self.assertEqual(self.git(self.main, "ls-remote", "fork", "refs/heads/task/test"), "")
            del task["pr"]
            self.git(self.main, "push", "-q", "fork", "main:refs/heads/task/test")
            with self.assertRaisesRegex(Fail, "Couldn't push task/test"):
                github.pr_open(self.store, task, "example/fork")
            self.assertEqual(self.git(self.fork, "rev-parse", "refs/heads/task/test"), self.origin_tip)
            self.git(self.fork, "update-ref", "-d", "refs/heads/task/test")
            self.assertEqual(github.pr_open(self.store, task, "example/fork")["repo"], "example/fork")
            create = cli.call_args_list[-1].args
            self.assertEqual(create[:8], ("pr", "create", "--repo", "example/fork", "--head", "task/test", "--base", "deploy"))
        self.assertEqual(self.git(self.main, "ls-remote", "origin", "refs/heads/task/test"), "")
        self.assertEqual(self.git(self.fork, "rev-parse", "refs/heads/task/test"), self.git(path, "rev-parse", "HEAD"))

    def test_failed_pr_creation_allows_rebase_but_removing_route_never_pushes_upstream(self):
        self.configure(pushRemote="fork", base="deploy")
        task = self.new_task()
        path = launch.folder_for(self.store, task)
        self.git(path, "commit", "--allow-empty", "-qm", "first version")
        first = self.git(path, "rev-parse", "HEAD")

        def gh(*args, **kwargs):
            return (False, "", "offline") if args[:2] == ("pr", "create") else (True, "[]", "")

        with mock.patch.object(github, "remote_github", return_value="example/fork"), mock.patch.object(github, "gh", side_effect=gh):
            with self.assertRaisesRegex(Fail, "Couldn't open a pull request"):
                github.pr_open(self.store, task, "example/fork")
            self.assertEqual(task["push_route"]["head"], first)
            self.git(path, "commit", "--amend", "--allow-empty", "-qm", "rebased version")
            latest = self.git(path, "rev-parse", "HEAD")
            with self.assertRaisesRegex(Fail, "Couldn't open a pull request"):
                github.pr_open(self.store, task, "example/fork")
            self.assertEqual(self.git(self.fork, "rev-parse", "refs/heads/task/test"), latest)
            self.config.unlink()
            with self.assertRaisesRegex(Fail, "restore tasks.pushRemote"):
                github.pr_push(self.store, task, "upstream/repo")
        self.assertEqual(self.git(self.main, "ls-remote", "origin", "refs/heads/task/test"), "")

    def test_unverified_pr_does_not_fall_back_to_local_merge_or_legacy_cleanup(self):
        self.configure(pushRemote="fork", base="deploy")
        task = self.new_task()
        launch.folder_for(self.store, task)
        with mock.patch.object(commands, "github", return_value="example/fork"), \
                mock.patch.object(commands, "pr_for_branch", return_value=None), \
                mock.patch.object(github, "remove_worktree") as cleanup:
            with self.assertRaisesRegex(Fail, "nothing merged"):
                commands.own_open_pr(self.store, task)
            task.update(merged=True)
            github.finish(self.store, task, quiet=True)
            self.assertFalse(github.tidy_done(self.store, task))
            cleanup.assert_not_called()
        self.assertTrue(Path(task["worktree"]).is_dir())

    def test_new_task_can_stack_on_an_unpublished_parent_task(self):
        self.configure(pushRemote="fork", base="deploy")
        parent = self.new_task()
        parent["branch"] = "task/parent"
        path = launch.folder_for(self.store, parent)
        self.git(path, "commit", "--allow-empty", "-qm", "local parent task work")
        parent_tip = self.git(path, "rev-parse", "HEAD")
        self.store.data["tasks"].append(parent)
        child = {"id": 2, "title": "Child", "branch": "task/child", "mode": "worktree"}
        commands.set_base(self.store, child, "task/parent", new=True)
        launch.folder_for(self.store, child)
        self.assertEqual(child["start"], parent_tip)
        self.assertEqual(github.base_tip_ref(self.store, child), "refs/heads/task/parent")

    def test_restack_unavailable_fork_base_does_not_retarget(self):
        self.configure(pushRemote="fork", base="deploy")
        task = self.new_task()
        launch.folder_for(self.store, task)
        task["pr"] = {"repo": "example/fork", "number": 7}
        old = dict(task)
        with mock.patch.object(stack, "github", return_value="example/fork"), mock.patch.object(stack, "gh") as gh:
            with self.assertRaisesRegex(Fail, "Couldn't fetch main from fork"):
                stack.move(self.store, task, "main")
            gh.assert_not_called()
            self.assertEqual(task, old)

    def test_git_fetch_and_push_urls_must_belong_to_the_same_github_repo(self):
        self.configure(pushRemote="fork", base="deploy")
        self.git(self.main, "remote", "set-url", "fork", "https://github.com/example/fork.git")
        self.git(self.main, "remote", "set-url", "--push", "fork", "git@github.com:Example/Fork.git")
        self.assertEqual(github.remote_github(str(self.main), "fork"), "example/fork")
        self.git(self.main, "remote", "set-url", "--push", "fork", "git@github.com:upstream/repo.git")
        self.assertIsNone(github.github(self.store))
        self.assertIn("same github.com repository", github.github_unreachable(self.store))
        self.git(self.main, "remote", "set-url", "--add", "--push", "fork", "git@github.com:example/fork.git")
        with self.assertRaisesRegex(Fail, "one push URL"):
            github.remote_github(str(self.main), "fork")


if __name__ == "__main__":
    unittest.main()
