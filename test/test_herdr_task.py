"""herdr-task: every module compiles, the add-on switch it reads, and (on CI only, where HOME is
a throwaway) its commands start. On a person's machine herdr-task never runs with another HOME."""
import home_guard  # noqa: F401  (first: every test on a throwaway home, never the real one)
import base64
import json
import os
import re
import subprocess
import sys
import tempfile
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
BIN = os.path.join(ROOT, "mods", "tasks", "bin")
CI = os.environ.get("CI") == "true"


class HerdrTask(unittest.TestCase):
    def test_compiles(self):
        files = [os.path.join(BIN, "herdr-task")] + [os.path.join(BIN, "herdr_task", f) for f in sorted(os.listdir(os.path.join(BIN, "herdr_task"))) if f.endswith(".py")]
        files += [os.path.join(ROOT, "mods", "artifacts", "bin", "herdr-artifact"), os.path.join(ROOT, "bin", "herdr-secret"),
                  os.path.join(ROOT, "bin", "sync-shared"), os.path.join(ROOT, "bin", "shepherdr")]
        for f in files:
            with open(f, "rb") as fh:
                compile(fh.read(), f, "exec")

    def test_addon_off(self):
        with tempfile.NamedTemporaryFile("w", suffix=".json", delete=False) as f:
            json.dump({"everywhere": {"off": ["browser"]}}, f)
        code = ("import sys; sys.dont_write_bytecode = True; sys.path.insert(0, sys.argv[1]);"
                "from herdr_task.base import addon_off; print(addon_off('browser'), addon_off('voice'))")
        env = {**os.environ, "HERDR_TASK_SETTINGS": f.name}
        out = subprocess.run([sys.executable, "-c", code, BIN], capture_output=True, text=True, env=env)
        os.unlink(f.name)
        self.assertEqual(out.stdout.split(), ["True", "False"], out.stderr)

    def test_tell_takes_a_chat_mention(self):
        """A chat's #-mention (core/mentions.js) names its Assistant for tell-assistant: whole, its target, or #name."""
        code = ("import sys, json; sys.dont_write_bytecode = True; sys.path.insert(0, sys.argv[1]);"
                "from herdr_task.machines import _find;"
                "rows = [{'target': 'vm-demo/t3', 'route': 'vm-demo', 'space': 'sp-shop', 'space_name': 'shop'},"
                "        {'target': 't1', 'route': None, 'space': 'sp-web', 'space_name': 'web'}];"
                "print(json.dumps([[a['target'] for a in _find(rows, t)] for t in sys.argv[2:]]))")
        forms = ["[#shop](space:vm-demo/sp-shop)", "space:vm-demo/sp-shop", "vm-demo/sp-shop", "sp-shop", "#shop", "[#web](space:sp-web)", "#nope"]
        out = subprocess.run([sys.executable, "-c", code, BIN, *forms], capture_output=True, text=True)
        self.assertEqual(json.loads(out.stdout), [["vm-demo/t3"]] * 5 + [["t1"], []], out.stderr)

    @unittest.skipUnless(CI, "runs only on CI: herdr-task never runs with a changed HOME on a person's machine")
    def test_commands_start(self):
        home = tempfile.mkdtemp()
        env = {**os.environ, "HOME": home, "HERDR_TASK_STORE": os.path.join(home, "tasks")}
        for args in (["--help"], ["--version"], ["list", "--help"], ["machines", "sync", "--help"]):
            p = subprocess.run([sys.executable, os.path.join(BIN, "herdr-task"), *args], capture_output=True, text=True, env=env)
            self.assertEqual(p.returncode, 0, f"herdr-task {' '.join(args)}: {p.stderr}")


class Autopilot(unittest.TestCase):
    """Autopilot's Everywhere and each space's own (herdr_task/autopilot.py), in a throwaway store,
    heartbeat folder and settings file: herdr-app and hc are never run (the window's spaces are given)."""

    def setUp(self):
        import contextlib
        import io
        from unittest import mock
        sys.path.insert(0, BIN)
        import herdr_task.autopilot as ap
        self.ap, self.io, self.redirect = ap, io, contextlib.redirect_stdout
        self.tmp = tempfile.mkdtemp()
        self.lists = []  # the task lists a wake looks at (waiting())
        self.folder = os.path.join(self.tmp, "tt-repo")
        os.makedirs(self.folder)
        store = os.path.join(self.tmp, "tasks")

        def never(*a, **k):
            raise AssertionError("ran a program")
        import herdr_task.settings as settings
        self.settings_file = os.path.join(self.tmp, "shepherdr.json")
        p = mock.patch.object(settings, "SETTINGS", self.settings_file)
        p.start()
        self.addCleanup(p.stop)
        for name, value in (("STORE", store), ("STATE", os.path.join(store, ".autopilot.json")),
                            ("HEARTBEATS", os.path.join(self.tmp, "beats")), ("run", never), ("hc_json", never),
                            ("space_info", lambda s: ("~", self.folder) if s == "sp1" else (None, None)),
                            ("window_spaces", lambda: None), ("ensure_scheduler", self.scheduler),
                            ("coordinator_in", lambda s: None), ("store_files", lambda: self.lists)):
            p = mock.patch.object(ap, name, value)
            p.start()
            self.addCleanup(p.stop)

    def scheduler(self, quiet=False):
        self.schedulers = getattr(self, "schedulers", 0) + 1
        return {}

    def cmd(self, sub, **kw):
        import argparse
        args = argparse.Namespace(autopilot=sub, json=True, space=None, everywhere=False, every=None, on=None, heartbeat=None,
                                  name=None, space_folder=None, here=False)
        for k, v in kw.items():
            setattr(args, k, v)
        out = self.io.StringIO()
        with self.redirect(out):
            self.ap.cmd_autopilot(args)
        return json.loads(out.getvalue())

    def test_the_rule_is_cores(self):
        """The cases core/autopilot.test.js checks pilotFor() on."""
        with open(os.path.join(ROOT, "core", "autopilot.cases.json")) as f:
            cases = json.load(f)["cases"]
        for c in cases:
            eff = self.ap.resolve(c["file"], c["file"]["spaces"].get(c["space"]), c["space"], c.get("settings", {}))
            got = {"on": eff["on"], "every": (eff["every"] or {}).get("text"), "events": eff["events"], "own": eff["own"]}
            self.assertEqual(got, c["expect"], c["name"])

    def test_a_spaces_old_settings_go(self):
        """Version 1's per-space schedule and events (and a switch on Everywhere) go on the next
        read; a space keeps its on/off and how its wakes went."""
        os.makedirs(self.ap.STORE)
        with open(self.ap.STATE, "w") as f:
            json.dump({"version": 1, "everywhere": {"on": True}, "spaces": {
                "on1": {"on": True, "every": self.ap.parse_every("every 30 minutes"), "events": ["ready"], "next_run": 5},
                "off1": {"on": False, "every": self.ap.parse_every("weekdays 9:00"), "events": []}}}, f)
        with self.ap.state():
            pass
        with open(self.ap.STATE) as f:
            d = json.load(f)
        self.assertEqual(d["version"], 2)
        self.assertNotIn("on", d["everywhere"])
        self.assertEqual(d["spaces"]["on1"]["on"], True)
        for a in d["spaces"].values():
            self.assertFalse({"every", "events"} & set(a))
        on1 = next(v for v in self.cmd("list")["spaces"] if v["space"] == "on1")
        self.assertEqual((on1["on"], on1["every"], on1["events"]), (True, "every 60 minutes", []))

    def test_everywhere_unless_a_space_sets_its_own(self):
        e = self.cmd("set", everywhere=True, every="every 30 minutes", on="ready")
        self.assertEqual((e["everywhere"], e["every"], e["events"]), (True, "every 30 minutes", ["ready"]))
        # kept in Shepherdr settings, with everything else there
        with open(self.settings_file) as f:
            self.assertEqual(json.load(f)["everywhere"]["autopilot"], {"every": "every 30 minutes", "events": ["ready"]})
        v = self.cmd("show", space="sp1")
        self.assertEqual((v["on"], v["every"], v["events"], v["own"]), (False, "every 30 minutes", ["ready"], []))
        # switched on in its header: Everywhere's schedule, a next wake
        v = self.cmd("on", space="sp1")
        self.assertEqual((v["on"], v["every"], v["heartbeat"]), (True, "every 30 minutes", self.ap.heartbeat_path()))
        self.assertTrue(v["next_run"])
        self.assertTrue(os.path.exists(self.ap.heartbeat_path()))
        # Everywhere's schedule changes reach it
        v0 = v["next_run"]
        self.cmd("set", everywhere=True, every="weekdays 9:07")
        v = self.cmd("show", space="sp1")
        self.assertEqual(v["every"], "weekdays 9:07")
        self.assertNotEqual(v["next_run"], v0)
        # its own schedule wins there (and gets its own next wake); its events still follow Everywhere's
        v = self.cmd("set", space="sp1", every="every 2 hours")
        self.assertEqual((v["every"], v["events"], v["own"]), ("every 2 hours", ["ready"], ["every"]))
        self.assertEqual(self.cmd("show", space="sp2")["every"], "weekdays 9:07")
        self.cmd("set", everywhere=True, every="every 60 minutes")
        self.assertEqual(self.cmd("show", space="sp1")["every"], "every 2 hours")
        # "default": back to Everywhere's
        v = self.cmd("set", space="sp1", every="default")
        self.assertEqual((v["every"], v["own"]), ("every 60 minutes", []))
        with open(self.settings_file) as f:
            self.assertNotIn("sp1", json.load(f).get("spaces", {}))
        # a schedule that isn't one is refused, and one written by hand is passed over
        with self.assertRaises(self.ap.Fail):
            self.cmd("set", space="sp1", every="whenever")
        self.assertEqual(self.ap.resolve({}, {}, "sp1", {"spaces": {"sp1": {"autopilot": {"every": "whenever"}}}})["every"]["text"], "every 60 minutes")
        # Everywhere can't switch spaces on or off
        for sub in ("on", "off", "run-now"):
            with self.assertRaises(self.ap.Fail):
                self.cmd(sub, everywhere=True)
        v = self.cmd("off", space="sp1")
        self.assertEqual((v["on"], v["next_run"]), (False, None))
        self.assertEqual([x["space"] for x in self.cmd("list")["spaces"]], ["sp1"])

    def test_heartbeats(self):
        """Everywhere's file from before, until Settings has one; a space's own wins there."""
        v = self.cmd("heartbeat")
        self.assertEqual((v["heartbeat"], v["heartbeat_from"], v["blank"]), (self.ap.heartbeat_path(), "file", False))
        with open(v["heartbeat"]) as f:
            self.assertEqual(f.read(), self.ap.STARTER)
        # the starter is a real heartbeat: a wake brings it as it is
        self.assertIn("Push the project forward", self.ap.message("sp1", {}, ["run now"]))
        with open(v["heartbeat"], "w") as f:
            f.write("Ship the docs.\n")
        self.assertIn("Ship the docs.", self.ap.message("sp1", {}, ["run now"]))
        self.cmd("set", everywhere=True, heartbeat="Keep the tests green.")
        self.cmd("set", space="sp1", heartbeat="Only the web app.")
        one, two = self.ap.message("sp1", {}, ["run now"]), self.ap.message("sp2", {}, ["run now"])
        self.assertIn("Only the web app.", one)
        self.assertIn("this space's own", one)
        self.assertIn("Keep the tests green.", two)
        self.assertNotIn("Ship the docs.", two)
        self.assertEqual(self.cmd("heartbeat", space="sp1")["heartbeat_from"], "space")
        self.assertEqual(self.cmd("show", space="sp1")["own"], ["heartbeat"])

    def test_old_starter_gets_the_new_one(self):
        """An earlier version's starter, never edited, stands for today's: the file is rewritten,
        Settings' words are read as it; an edited one is kept, an empty one stays blank."""
        path = self.ap.heartbeat_path()
        os.makedirs(os.path.dirname(path), exist_ok=True)
        old = self.ap.OLD_STARTERS[-1]  # the first starter, a form to fill in
        with open(path, "w") as f:
            f.write(old)
        self.cmd("list")
        with open(path) as f:
            self.assertEqual(f.read(), self.ap.STARTER)
        with open(path, "w") as f:
            f.write("  " + old.strip() + "\n\n")
        self.assertIn("Push the project forward", self.ap.message("sp1", {}, ["run now"]))
        # edited, even a little: kept as the person wrote it
        edited = old.replace("Priorities:\n-", "Priorities:\n- the docs")
        with open(path, "w") as f:
            f.write(edited)
        self.cmd("heartbeat")
        self.cmd("list")
        with open(path) as f:
            self.assertEqual(f.read(), edited)
        # in Settings, Everywhere's or a space's own: read as today's
        self.cmd("set", space="sp1", heartbeat=old)
        v = self.cmd("show", space="sp1")
        self.assertEqual((v["heartbeat_text"], v["blank"]), (self.ap.STARTER, False))
        self.assertIn("Push the project forward", self.ap.message("sp1", {}, ["run now"]))
        # empty: no heartbeat, and a wake says so
        self.cmd("set", space="sp1", heartbeat="")
        self.assertTrue(self.cmd("show", space="sp1")["blank"])
        self.assertIn("not written yet", self.ap.message("sp1", {}, ["run now"]))

    def test_the_last_starter_upgrades_with_a_backup(self):
        """A machine still on the starter that said "Don't invent work" gets today's, the old one kept
        as everywhere.md.bak; a file the person edited is left as it is, with no backup."""
        path = self.ap.heartbeat_path()
        os.makedirs(os.path.dirname(path), exist_ok=True)
        last = next(x for x in self.ap.OLD_STARTERS if "Don't invent work" in x)
        with open(path, "w") as f:
            f.write(last)
        self.cmd("list")
        with open(path) as f:
            self.assertEqual(f.read(), self.ap.STARTER)
        with open(path + ".bak") as f:
            self.assertEqual(f.read(), last)
        os.remove(path + ".bak")
        # today's starter: nothing to do, no backup
        self.cmd("list")
        self.assertFalse(os.path.exists(path + ".bak"))
        # edited: kept, no backup
        edited = last.replace("4. New tasks: only follow-ups I asked for", "4. New tasks: only what I ask for")
        with open(path, "w") as f:
            f.write(edited)
        self.cmd("list")
        with open(path) as f:
            self.assertEqual(f.read(), edited)
        self.assertFalse(os.path.exists(path + ".bak"))
        self.assertIn("4. New tasks: only what I ask for", self.ap.message("sp1", {}, ["run now"]))

    def test_the_asking_starter_upgrades_with_a_backup(self):
        """3.1.5's starter (which told it to ask) becomes today's deciding one, kept as everywhere.md.bak;
        an edited one stays as it is, with no backup."""
        path = self.ap.heartbeat_path()
        os.makedirs(os.path.dirname(path), exist_ok=True)
        last = next(x for x in self.ap.OLD_STARTERS if "ask me once, in one clear question" in x)
        with open(path, "w") as f:
            f.write(last)
        self.cmd("list")
        with open(path) as f:
            self.assertEqual(f.read(), self.ap.STARTER)
        with open(path + ".bak") as f:
            self.assertEqual(f.read(), last)
        os.remove(path + ".bak")
        edited = last.replace("At most 2 a wake", "At most 1 a wake")
        with open(path, "w") as f:
            f.write(edited)
        self.cmd("list")
        with open(path) as f:
            self.assertEqual(f.read(), edited)
        self.assertFalse(os.path.exists(path + ".bak"))

    def test_a_wake_decides_instead_of_asking(self):
        """The wake and the starter tell it to make the calls itself and never ask; only a take-over,
        for what's critical, goes to the person as an alert."""
        m = self.ap.message("sp1", {}, ["schedule"])
        for words in ("Never ask the person a question on a wake", "pick the best option", "Never ask me a question",
                      "Take over: the only time you stop for me", "herdr-task alert", "carry on with other work",
                      "answer it yourself"):
            self.assertIn(words, m)
        for words in ("ask me once", "Ask before anything", "Tell me in a line if it looks right"):
            self.assertNotIn(words, m)

    def test_a_wake_drives_the_project(self):
        """By default a wake asks for new tasks that push the project forward, toward the space's
        Direction when it has one (else the project's own), and a quiet reply only when there's
        truly nothing worth doing."""
        m = self.ap.message("sp1", {}, ["schedule"])
        for words in ("Push the project forward", "add and start the next most valuable", "Direction: none set",
                      "truly nothing worth doing", "Never merge, Accept"):
            self.assertIn(words, m)
        self.assertNotIn("Don't invent work", m)
        self.cmd("set", space="sp1", direction="  Launch the\n shop  ")
        v = self.cmd("show", space="sp1")
        self.assertEqual((v["direction"], v["own"]), ("Launch the shop", ["direction"]))
        self.assertIn("Direction (set by the person, Shepherdr settings > Autopilot): Launch the shop", self.ap.message("sp1", {}, ["schedule"]))
        self.assertIn("Direction: none set", self.ap.message("sp2", {}, ["schedule"]))
        self.cmd("set", space="sp1", direction="")
        self.assertEqual(self.cmd("show", space="sp1")["direction"], "")

    def test_check_and_pushed_copies(self):
        self.assertEqual(self.cmd("check", every="Weekdays 9:00")["every"], "Weekdays 9:00")
        self.assertEqual(self.cmd("check", every="off")["every"], None)
        with self.assertRaises(self.ap.Fail):
            self.cmd("check", every="whenever")
        # a copy the window pushed here: its machine holds the truth
        with open(self.settings_file, "w") as f:
            json.dump({"pushed_from": "herdr-app", "here": "vm"}, f)
        with self.assertRaises(self.ap.Fail):
            self.cmd("set", space="sp1", every="every 2 hours")

    def test_complete_turns_it_off(self):
        import argparse
        self.cmd("on", space="sp1")
        out = self.io.StringIO()
        with self.redirect(out):
            self.ap.cmd_complete(argparse.Namespace(space="sp1", evidence="All docs merged.", json=True))
        v = json.loads(out.getvalue())
        self.assertEqual((v["on"], v["completed"]["text"]), (False, "All docs merged."))

    def test_list_names_a_space_as_the_screens_do(self):
        self.cmd("on", space="sp1")
        args = __import__("argparse").Namespace(autopilot="list", json=False)
        out = self.io.StringIO()
        with self.redirect(out):
            self.ap.cmd_autopilot(args)
        lines = out.getvalue().splitlines()
        self.assertTrue(lines[0].startswith("Everywhere: Every hour"), lines)
        self.assertTrue(lines[1].startswith("tt-repo: Autopilot on"), lines)

    def test_on_starts_this_machines_scheduler(self):
        self.cmd("on", space="sp1")
        self.assertEqual(getattr(self, "schedulers", 0), 1)
        self.cmd("off", space="sp1")
        self.assertEqual(self.schedulers, 1)

    def test_a_folder_told_from_another_machines_window(self):
        # A VM has no window: the machine whose window lists the space says its name and folder.
        v = self.cmd("on", space="sp7", name="exedev", space_folder=self.folder)
        self.assertEqual((v["on"], v["name"], v["folder"]), (True, "exedev", self.folder))

    def remote(self, answers):
        """herdr-task on other machines, as cli.remote_run runs it: answers[machine](argv) -> its JSON out."""
        from unittest import mock
        import subprocess
        import herdr_task.cli as cli
        self.sent = []

        def run(machine, argv, timeout=None):
            self.sent.append((machine, argv))
            out = answers[machine](argv)
            return subprocess.CompletedProcess(argv, 0 if out is not None else 1, json.dumps(out) if out is not None else "", "" if out is not None else "hc: unreachable")
        p = mock.patch.object(cli, "remote_run", run)
        p.start()
        self.addCleanup(p.stop)

    def test_another_machines_space_is_switched_there(self):
        from unittest import mock
        win = [{"id": "sp1", "name": "~", "folder": self.folder},
               {"id": "vm/sp9", "machine": "vm", "name": "exedev", "folder": "/home/exedev"}]
        p = mock.patch.object(self.ap, "window_spaces", lambda: win)
        p.start()
        self.addCleanup(p.stop)
        self.remote({"vm": lambda argv: {"space": "sp9", "on": argv[1] == "on", "name": "exedev", "trigger": "Every hour"}})
        v = self.cmd("on", space="vm/sp9")
        self.assertEqual(self.sent, [("vm", ["autopilot", "on", "--space", "sp9", "--json", "--name", "exedev", "--space-folder", "/home/exedev"])])
        self.assertEqual((v["space"], v["machine"], v["on"]), ("vm/sp9", "vm", True))
        # Nothing here wakes it: no record of it on this machine, and this machine's scheduler isn't asked.
        self.assertFalse(os.path.exists(self.ap.STATE))
        self.assertEqual(getattr(self, "schedulers", 0), 0)
        self.cmd("run-now", space="vm/sp9")
        self.assertEqual(self.sent[-1][1][:4], ["autopilot", "run-now", "--space", "sp9"])

    def test_another_machines_refusal_is_said_here(self):
        self.remote({"vm": lambda argv: {"error": "Autopilot is off in this space: turn it on first."}})
        with self.assertRaises(self.ap.Fail) as e:
            self.cmd("run-now", space="vm/sp9")
        self.assertIn("turn it on first", str(e.exception))
        self.remote({"vm": lambda argv: None})
        with self.assertRaises(self.ap.Fail) as e:
            self.cmd("off", space="vm/sp9")
        self.assertIn("Couldn't reach vm", str(e.exception))

    def test_another_machines_space_is_set_here_by_its_full_id(self):
        self.remote({})
        v = self.cmd("set", space="vm/sp9", every="every 2 hours")
        with open(self.settings_file) as f:
            self.assertEqual(json.load(f)["spaces"]["vm/sp9"]["autopilot"], {"every": "every 2 hours"})
        self.assertEqual((v["space"], v["own"], self.sent), ("vm/sp9", ["every"], []))

    def test_list_holds_every_machines_spaces(self):
        from unittest import mock
        self.cmd("on", space="sp1")
        self.cmd("on", space="spgone")  # a space the window no longer lists
        win = [{"id": "sp1", "name": "~", "folder": self.folder}, {"id": "sp2", "name": "docs", "folder": "/tmp/docs"},
               {"id": "vm/sp9", "machine": "vm", "name": "exedev", "folder": "/home/exedev"},
               {"id": "vm/sp8", "machine": "vm", "name": "~", "folder": "/home/exedev/dev/game"},
               {"id": "mini/sp5", "machine": "mini", "name": "Home", "folder": "/Users/me"}]
        p = mock.patch.object(self.ap, "window_spaces", lambda: win)
        p.start()
        self.addCleanup(p.stop)
        self.remote({"vm": lambda argv: {"everywhere": {"trigger": "Every hour"},
                                         "spaces": [{"space": "sp9", "on": True, "trigger": "Every hour", "next_run": None, "own": []}]},
                     "mini": lambda argv: None})
        out = self.cmd("list")
        self.assertEqual(sorted(m for m, _ in self.sent), ["mini", "vm"])
        self.assertTrue(all(argv == ["autopilot", "list", "--here", "--json"] for _, argv in self.sent))
        got = {v["space"]: v for v in out["spaces"]}
        self.assertEqual(list(got), ["sp1", "sp2", "vm/sp9", "vm/sp8", "mini/sp5"])
        self.assertEqual([got[k]["on"] for k in ("sp1", "sp2", "vm/sp9", "vm/sp8")], [True, False, True, False])
        self.assertTrue(got["mini/sp5"].get("unreachable"))
        lines = [self.ap.line_of(v) for v in out["spaces"]]
        self.assertTrue(lines[2].startswith("exedev on vm: Autopilot on"), lines)
        self.assertTrue(lines[3].startswith("game on vm: Autopilot off"), lines)
        self.assertEqual(lines[4], "Home on mini: can't tell, mini didn't answer")
        # --here: this machine's only, nothing asked elsewhere
        self.sent = []
        self.assertEqual([v["space"] for v in self.cmd("list", here=True)["spaces"]], ["sp1", "sp2"])
        self.assertEqual(self.sent, [])

    def test_the_parking_starter_upgrades_with_a_backup(self):
        """SHEP-40: 3.1.7's starter (whose quiet wakes parked behind an Accept with a bare no-reply)
        becomes today's, kept as everywhere.md.bak; an edited one stays as it is."""
        path = self.ap.heartbeat_path()
        os.makedirs(os.path.dirname(path), exist_ok=True)
        last = self.ap.OLD_STARTERS[0]
        self.assertIn("Reply only <hc no-reply/> when there's truly nothing worth doing", last)
        self.assertIn("Never ask me a question on a wake", last)
        with open(path, "w") as f:
            f.write(last)
        self.cmd("list")
        with open(path) as f:
            self.assertEqual(f.read(), self.ap.STARTER)
        with open(path + ".bak") as f:
            self.assertEqual(f.read(), last)
        for words in ("Never park on a task waiting for my Accept", "never a limit of your own",
                      'end with <hc no-reply why="', "never a bare <hc no-reply/>"):
            self.assertIn(words, self.ap.STARTER)
        self.assertNotIn("Reply only <hc no-reply/>", self.ap.STARTER)
        # in Settings, as it was: read as today's
        self.cmd("set", space="sp1", heartbeat=last)
        self.assertEqual(self.cmd("show", space="sp1")["heartbeat_text"], self.ap.STARTER)
        # edited: kept, no backup
        os.remove(path + ".bak")
        edited = last.replace("At most 2 a wake", "At most 1 a wake")
        with open(path, "w") as f:
            f.write(edited)
        self.cmd("list")
        with open(path) as f:
            self.assertEqual(f.read(), edited)
        self.assertFalse(os.path.exists(path + ".bak"))

    def test_a_wake_never_parks_on_an_accept(self):
        """SHEP-40, tor-gameboy: TG-2 Ready, TG-3 queued after it and TG-4 after TG-3. The wake names
        what waits on the person, asks for work around it, a why on a quiet reply, and no self-made limits."""
        p = os.path.join(self.tmp, "tasks", "dev-tor-gameboy.json")
        os.makedirs(os.path.dirname(p), exist_ok=True)
        with open(p, "w") as f:
            json.dump({"folder": self.folder, "prefix": "TG", "tasks": [
                {"id": 1, "state": "done", "space": "sp1"},
                {"id": 2, "state": "ready", "space": "sp1"},
                {"id": 3, "state": "queued", "after": [2]},
                {"id": 4, "state": "queued", "after": [3]},
                {"id": 5, "state": "ready", "space": "sp1"},
                {"id": 6, "state": "ready", "space": "sp9"},
                {"id": 7, "state": "queued", "after": [6], "space": "sp9"}]}, f)
        self.lists = [p]
        a = {"folder": self.folder, "progress": {"text": "TG-3 queued behind it (Elias pace: one at a time).", "at": self.ap.now()}}
        self.assertEqual(self.ap.waiting("sp1", a), ["TG-2 is Ready, waiting on the person's Accept; TG-3 and TG-4 wait behind it"])
        self.assertEqual(self.ap.waiting("sp9", {}), ["TG-6 is Ready, waiting on the person's Accept; TG-7 waits behind it"])
        m = self.ap.message("sp1", a, ["schedule"])
        for words in ("Waiting on the person:\n- TG-2 is Ready, waiting on the person's Accept; TG-3 and TG-4 wait behind it",
                      "never parks you", "work that doesn't need it", "say in one line what waits on the person's Accept",
                      "never a limit or pace of your own", "doesn't apply", '<hc no-reply why="..."/>',
                      "never a bare <hc no-reply/>"):
            self.assertIn(words, m)
        # nothing waiting: no such section
        self.lists = []
        self.assertNotIn("Waiting on the person", self.ap.message("sp1", a, ["schedule"]))

    def wake(self, ago, turn=3):
        """sp1 on, with a wake delivered to t9 `ago` ms back (its turn then: `turn`)."""
        self.cmd("on", space="sp1")
        with self.ap.state() as d:
            a = d["spaces"]["sp1"]
            a.pop("pending", None)  # the first wake switching on queued: this one stands for it
            a["inflight"] = {"at": self.ap.now() - ago, "reason": "schedule", "to": "t9", "turn": turn}
            self.ap.log_wake(a, "schedule", "Delivered", a["inflight"]["at"])

    def settled(self, k):
        """settle() with the Assistant as `k` (hc get's): the wake left, if its turn ended."""
        from unittest import mock
        k = {"state": "live", "foreground": {"name": "claude"}, **k}
        with mock.patch.object(self.ap, "hc_json", lambda *a: k), self.ap.state() as d:
            self.ap.settle(d["spaces"]["sp1"])
            return d["spaces"]["sp1"]

    def test_a_wake_ends_with_its_turn(self):
        """SHEP-34: the header leaves "Waking" once the wake's turn ends, by its count or, should
        that miss it, the Assistant idle a while; else after the timeout."""
        done = {"turn": 4, "status": {"state": "done"}}
        self.wake(5000)
        self.assertIn("inflight", self.settled({"turn": 4, "status": {"state": "working"}}))
        a = self.settled(done)
        self.assertNotIn("inflight", a)
        self.assertEqual(a["last_wake"]["outcome"], "Turn ended, no progress saved")
        self.assertEqual(self.cmd("show", space="sp1")["inflight"], None)
        # its turn not counted: idle a while after the wake ends it, not at once
        self.wake(5000)
        self.assertIn("inflight", self.settled({"turn": 3, "status": {"state": "idle"}, "status_ms": self.ap.now() - 60000}))
        # SHEP-40: a one-second quiet turn the count missed: its status settled after the wake ends it at once
        self.wake(5000)
        a = self.settled({"turn": 3, "status": {"state": "done"}, "status_ms": self.ap.now() - 4000})
        self.assertNotIn("inflight", a)
        self.assertEqual(a["last_wake"]["outcome"], "Turn ended, no progress saved")
        self.assertEqual(self.cmd("show", space="sp1")["inflight"], None)
        # still working since the wake: not ended
        self.wake(5000)
        self.assertIn("inflight", self.settled({"turn": 3, "status": {"state": "working"}, "status_ms": self.ap.now() - 4000}))
        self.wake(self.ap.IDLE_AFTER_MS + 1000)
        self.assertNotIn("inflight", self.settled({"turn": 3, "status": {"state": "idle"}}))
        # asking the person something: still its wake, until the timeout
        self.wake(self.ap.IDLE_AFTER_MS + 1000)
        self.assertIn("inflight", self.settled({"turn": 3, "status": {"state": "blocked"}}))
        self.wake(self.ap.TURN_MAX_MS + 1000)
        self.assertEqual(self.settled({"turn": 3, "status": {"state": "working"}})["last_wake"]["outcome"],
                         "No turn end seen, no progress saved")
        # its agent quit (a shell left) or its terminal gone
        self.wake(5000)
        self.assertEqual(self.settled({"foreground": {"name": "bash"}, "turn": 3})["last_wake"]["outcome"],
                         "Assistant stopped, no progress saved")

    def test_switching_on_wakes_at_once(self):
        """SHEP-5: switched on, its first wake goes now (not one interval later); already on, no second one."""
        from unittest import mock
        v = self.cmd("on", space="sp1")
        # no Assistant running yet: queued, said so, and still a scheduled wake after it
        self.assertEqual(v["pending"]["reasons"], ["switched on"])
        self.assertTrue(v["next_run"])
        self.cmd("off", space="sp1")
        self.assertEqual(self.cmd("show", space="sp1")["pending"], None)
        k = {"state": "live", "foreground": {"name": "claude"}, "turn": 2, "status": {"state": "idle"}}
        sent = []
        with mock.patch.object(self.ap, "hc_json", lambda *a: k), mock.patch.object(self.ap, "coordinator_in", lambda s: "t9"), \
                mock.patch.object(self.ap, "typing", lambda *a: False), \
                mock.patch.object(self.ap, "news_send", lambda to, m, check=True: sent.append(m) or True):
            v = self.cmd("on", space="sp1")
            self.assertEqual((len(sent), v["inflight"]["reason"]), (1, "switched on"))
            self.assertIn('reason="switched on"', sent[0])
            self.cmd("on", space="sp1")
        self.assertEqual(len(sent), 1)

    def test_run_now_goes_after_a_wake_whose_turn_ended(self):
        """A wake the scheduler hasn't closed yet never holds Run now back."""
        from unittest import mock
        self.wake(5000)
        k = {"state": "live", "foreground": {"name": "claude"}, "turn": 4, "status": {"state": "done"}}
        sent = []
        with mock.patch.object(self.ap, "hc_json", lambda *a: k), mock.patch.object(self.ap, "coordinator_in", lambda s: "t9"), \
                mock.patch.object(self.ap, "typing", lambda *a: False), \
                mock.patch.object(self.ap, "news_send", lambda to, m, check=True: sent.append(to) or True):
            v = self.cmd("run-now", space="sp1")
        self.assertEqual(sent, ["t9"])
        self.assertEqual((v["inflight"]["reason"], v["inflight"]["turn"]), ("run now", 4))
        self.assertEqual([w["outcome"] for w in v["wakes"]], ["Turn ended, no progress saved", "Delivered"])


class RemoteInstall(unittest.TestCase):
    """herdr-task --on installs itself on the other machine first, never over a machine that holds its source."""

    def setUp(self):
        from unittest import mock
        import subprocess
        sys.path.insert(0, BIN)
        import herdr_task.cli as cli
        self.cli, self.store, self.ran, self.wrote = cli, tempfile.mkdtemp(), [], []
        self.source = False

        def run(argv, cwd=None, check=False):
            self.ran.append(argv)
            code = 0 if argv[:2] != ["hc", "exec"] or "test" not in argv else (0 if self.source else 1)
            return subprocess.CompletedProcess(argv, code, "{}" if "test" not in argv else "", "")

        def write(argv, **kw):
            self.wrote.append(argv)
            return subprocess.CompletedProcess(argv, 0, b"", b"")
        for name, value in (("run", run), ("STORE", self.store), ("sync_held", lambda: None), ("guard", lambda a: None),
                            ("install_secret", lambda m: None)):
            p = mock.patch.object(cli, name, value)
            p.start()
            self.addCleanup(p.stop)
        p = mock.patch.object(cli.subprocess, "run", write)
        p.start()
        self.addCleanup(p.stop)

    def test_a_machine_without_the_source_gets_this_copy(self):
        self.cli.remote_run("vm", ["autopilot", "list", "--json"])
        self.assertEqual(self.wrote[0][:5], ["hc", "file", "write", "--on", "vm"])

    def test_a_machine_holding_the_source_is_never_written_to(self):
        self.source = True
        self.cli.remote_run("mini", ["autopilot", "list", "--json"])
        self.cli.remote_run("mini", ["autopilot", "list", "--json"])
        self.assertEqual(self.wrote, [])
        self.assertEqual(sum(1 for a in self.ran if "test" in a), 1)  # asked once, then remembered
        self.assertEqual(self.ran[-1][-3:], ["autopilot", "list", "--json"])


class AutomationMachine(unittest.TestCase):
    """auto list/show --json say whose an automation is: none here, the machine through --on (SHEP-43)."""

    def setUp(self):
        from unittest import mock
        sys.path.insert(0, BIN)
        import herdr_task.cli as cli
        self.cli, self.answer = cli, ""
        p = mock.patch.object(cli, "remote_run", lambda m, argv: subprocess.CompletedProcess(argv, 0, self.answer, ""))
        p.start()
        self.addCleanup(p.stop)

    def remote(self, argv, answer):
        from unittest import mock
        import io
        self.answer = json.dumps(answer)
        with mock.patch.object(sys, "stdout", io.StringIO()) as out:
            self.cli.remote("vm-b", argv)
        return json.loads(out.getvalue())

    def test_a_list_from_another_machine_names_it(self):
        got = self.remote(["auto", "list", "--json", "--all"], [{"ref": "X-A1", "folder": "/w", "machine": None}])
        self.assertEqual(got[0]["machine"], "vm-b")

    def test_one_from_another_machine_names_it(self):
        got = self.remote(["auto", "show", "--json", "X-A1"], {"ref": "X-A1", "folder": "/w", "machine": None})
        self.assertEqual(got["machine"], "vm-b")

    def test_a_feed_is_left_as_it_is(self):
        got = self.remote(["auto", "feed", "--json"], {"folder": "/w", "prefix": "X", "tasks": []})
        self.assertNotIn("machine", got)

    def test_here_it_names_none(self):
        import herdr_task.automations as au
        s = type("S", (), {"loc": {"folder": "/w"}, "prefix": "X", "data": {}})()
        with __import__("unittest").mock.patch.object(au, "settings_for", lambda s, sp: {"automations": {}}):
            v = au.auto_view(s, {"id": 1, "title": "t"})
        self.assertIsNone(v["machine"])


class SchedulerRound(unittest.TestCase):
    """The scheduler's round (automations.one_pass) and the window's or service's tick share one lock,
    both every 15 s. SHEP-34: a round that found the tick holding it skipped, and in step with the
    tick it skipped every time, so no autopilot wake was ever closed (the header stuck on "Waking")."""

    def test_a_round_waits_for_the_tick_and_runs(self):
        import fcntl
        import threading
        from unittest import mock
        sys.path.insert(0, BIN)
        import herdr_task.automations as au
        import herdr_task.autopilot as ap
        import herdr_task.home as home
        store = tempfile.mkdtemp()
        ran = []
        patches = [mock.patch.object(au, "STORE", store), mock.patch.object(au, "SEEN", os.path.join(store, ".seen.json")),
                   mock.patch.object(au, "store_files", lambda *a: []), mock.patch.object(ap, "autopilot_pass", ran.append),
                   mock.patch.object(home, "home_pass", lambda r: None)]
        patches += [mock.patch.object(au, n, lambda *a, **k: None) for n in (
            "retry_pass", "archive_pass", "news_pass", "end_done_pass", "memory_guard", "backup_pass", "cli_check_pass", "machines_pass")]
        for p in patches:
            p.start()
            self.addCleanup(p.stop)
        # a tick holds the lock as the round starts, and lets go a moment later
        tick = open(os.path.join(store, ".tick.lock"), "a")
        fcntl.flock(tick, fcntl.LOCK_EX)
        threading.Timer(0.5, lambda: (fcntl.flock(tick, fcntl.LOCK_UN), tick.close())).start()
        au.one_pass({})
        self.assertEqual(len(ran), 1, "the round gave way to the tick and skipped autopilot")
        self.assertTrue(os.path.exists(os.path.join(store, ".seen.json")))
        # a lock held past the wait: this round skips, the scheduler tries again in 15 s
        with open(os.path.join(store, ".tick.lock"), "a") as held:
            fcntl.flock(held, fcntl.LOCK_EX)
            with mock.patch.object(au, "LOCK_WAIT_S", 0.3):
                au.one_pass({})
        self.assertEqual(len(ran), 1)


class MemoryGuardRepeat(unittest.TestCase):
    """#1047: memory hovering at 85-86% toasted every tick: each dip to 85% removed the guard file and with it
    the time of the last alert. Now one alert per 30 min while it stays near the limit."""

    def test_one_alert_while_memory_hovers(self):
        from unittest import mock
        sys.path.insert(0, BIN)
        import herdr_task.tick as tick
        import herdr_task.machine as machine
        store = tempfile.mkdtemp()
        mem, clock, labels = [86], [10_000_000], []
        ok = type("R", (), {"returncode": 0})()
        for obj, name, value in ((tick, "GUARD_FILE", os.path.join(store, ".memory-guard.json")),
                                 (machine, "sample", lambda: {"memory": mem[0]}), (tick, "now", lambda: clock[0]),
                                 (tick, "end_done_pass", lambda r, pressed=False: []),
                                 (tick, "hc_json", lambda *a: {"state": "live"} if a[0] == "get" else {"terminals": []}),
                                 (tick, "run", lambda argv: (labels.append(argv), ok)[1]), (tick, "machine_name", lambda: "vm")):
            p = mock.patch.object(obj, name, value)
            p.start()
            self.addCleanup(p.stop)
        for reading in [86, 85, 86, 85, 86, 86, 85, 86]:  # one tick every 15 s for two minutes
            mem[0] = reading
            tick.memory_guard({})
            clock[0] += 15_000
        self.assertEqual(len(labels), 1, "alerted again after a dip to the limit")
        clock[0] += tick.GUARD_ALERT_EVERY_MS
        mem[0] = 86
        tick.memory_guard({})
        self.assertEqual(len(labels), 2, "half an hour on, still high: told again")
        # well under: forgotten, so a new climb is told at once
        mem[0] = 60
        tick.memory_guard({})
        self.assertFalse(os.path.exists(tick.GUARD_FILE))
        clock[0] += 15_000
        mem[0] = 90
        tick.memory_guard({})
        self.assertEqual(len(labels), 3)


class AcceptWhenHcCantStart(unittest.TestCase):
    """#1057: Accept ended in a traceback at its first hc call (busy_again(t, [detail(k) for k in live_agents(...)])) when
    hc couldn't be started. A real herdr-task accept on a throwaway store, its hc one the system can't run."""

    def test_a_plain_refusal_never_a_traceback(self):
        tmp = tempfile.mkdtemp()
        store, repo, fakebin = (os.path.join(tmp, n) for n in ("store", "repo", "bin"))
        os.makedirs(fakebin)
        subprocess.run(["git", "init", "-q", repo], check=True)
        subprocess.run(["git", "-C", repo, "-c", "user.name=t", "-c", "user.email=t@example.com", "commit", "-q", "--allow-empty", "-m", "init"], check=True)
        hc = os.path.join(fakebin, "hc")
        with open(hc, "w") as f:
            f.write('#!/bin/sh\necho \'{"terminals": []}\'\n')
        os.chmod(hc, 0o755)
        # on this run's throwaway HOME herdr-task refuses hc (base.not_real): this hc is a fake, so let it
        b = ("import sys, runpy; sys.dont_write_bytecode = True; sys.path.insert(0, sys.argv[1]);"
             "import herdr_task.base as base; base.not_real = lambda: None;"
             "sys.argv = sys.argv[2:]; runpy.run_path(sys.argv[0], run_name='__main__')")
        env = {**os.environ, "HERDR_TASK_STORE": store, "PATH": fakebin + os.pathsep + "/usr/bin:/bin"}
        ht = lambda *a: subprocess.run([sys.executable, "-c", b, BIN, os.path.join(BIN, "herdr-task"), *a, "--folder", repo],
                                       capture_output=True, text=True, env=env, cwd=repo)
        self.assertEqual(ht("add", "Try accept", "--here").returncode, 0)
        [path] = [os.path.join(store, f) for f in os.listdir(store) if f.endswith(".json")]
        with open(path) as f:
            d = json.load(f)
        d["tasks"][0].update(state="ready", ready_at=1, ready_turns={})
        with open(path, "w") as f:
            json.dump(d, f)
        with open(hc, "w") as f:
            f.write("echo no first line, so the system can't start it\n")  # Exec format error
        p = ht("accept", "1")
        self.assertNotIn("Traceback", p.stderr)
        self.assertEqual(p.returncode, 1)
        self.assertIn("herdr-task: couldn't start hc", p.stderr)
        with open(path) as f:
            self.assertEqual(json.load(f)["tasks"][0]["state"], "ready")


def home_round(home, machines_mod, world, here, store, cfg=None, at=None, down=()):
    """One home round (home_pass) as machine `here` of a fake `world` runs it: {name: {core, window,
    links (names it reads), linked_by, space, assistant, news, health}}. hc, herdr-app and the
    other machines are never reached: their reports come from the world (`down`: not answering).
    Returns [(to, line)] it sent. Also used for #1029's before/after proof."""
    from unittest import mock
    me = world[here]
    sent = []

    def report(name, since, news_only):
        w = world[name]
        out = {"home": "/home/" + name, "at": 0, "space": w["space"], "assistant": w["assistant"], "core": w["core"],
               "core_name": name, "overview": w["window"], "links": sorted(world[n]["core"] for n in w["links"]),
               "linked_by": w["linked_by"]}
        if since is not None:
            out["news"] = [dict(x, at=since + 1) for x in w.get("news") or []]
        if not news_only:
            out.update(health=w["health"], top={}, stuck=[], worktrees=[])
        return out

    def remote(m, candidates, since, news_only, timeout=40):
        if m in down:
            raise home.Fail("timed out")
        return report(m, since, news_only)

    spaces = [{"id": (n + "/" if n != here else "") + world[n]["space"], "machine": None if n == here else n,
               "name": "~", "folder": "/home/" + n} for n in world]
    ls = mock.Mock(returncode=0, stdout=json.dumps({"spaces": spaces}))
    patches = [mock.patch.object(home, "HOME_STATE", os.path.join(store, ".home-" + here + ".json")),
               mock.patch.object(home, "main_here", lambda: me["window"]),
               mock.patch.object(home, "read_settings", lambda: cfg or {}),
               mock.patch.object(home, "run", lambda *a, **k: ls),
               mock.patch.object(home, "local_report", lambda c, since=None, news_only=False: report(here, since, news_only)),
               mock.patch.object(home, "remote_report", remote),
               mock.patch.object(home, "deliver", lambda to, lines, quiet=None, idle_only=False: sent.extend((to, l) for l in lines) or True),
               mock.patch.object(machines_mod, "connected_machines",
                                 lambda: [{"name": n, "id": world[n]["core"], "state": "connected"} for n in me["links"]])]
    if at is not None:
        patches.append(mock.patch.object(home, "now", lambda: at))
    for p in patches:
        p.start()
    try:
        home.home_pass({}, force=True)
    finally:
        for p in patches:
            p.stop()
    return sent


def home_world(mini_links_laptop=True):
    """Two Macs with a window each: the laptop links to the mini (the hub, which the VM links to as
    well); the mini links back unless told not to. Each has one task's news and a full disk."""
    disk = {"cpu": 5, "load": 0.1, "cores": 8, "memory": 20, "disk": 98, "disks": []}
    news = lambda task: [{"to": "t9", "space": "sp-shop", "folder": "~/shop",
                          "lines": [f'<herdr-news task="{task}" event="ready">{task} is ready</herdr-news>']}]
    return {"mini": {"core": "c-mini", "window": True, "links": ["laptop"] if mini_links_laptop else [], "linked_by": 2,
                     "space": "sp1", "assistant": "t1", "news": news("SHOP-1"), "health": disk},
            "laptop": {"core": "c-laptop", "window": True, "links": ["mini"], "linked_by": 1 if mini_links_laptop else 0,
                       "space": "sp2", "assistant": "t2", "news": news("SHOP-2"), "health": disk}}


class HomeLead(unittest.TestCase):
    """#1029: with windows on two machines, the hub (the one the others link to) keeps the overview;
    each window still tells its own home Assistant its own health. home_pass with a fake world."""

    CFG = {"machines": {"mini": {"home": True}, "laptop": {"home": True}}}

    def setUp(self):
        sys.path.insert(0, BIN)
        import herdr_task.home as home
        import herdr_task.machines as machines
        self.home, self.machines = home, machines
        self.store = tempfile.mkdtemp()

    def round(self, world, here, **kw):
        return home_round(self.home, self.machines, world, here, self.store, cfg=self.CFG, **kw)

    def overview(self, sent):
        return [(to, l) for to, l in sent if l.startswith("<herdr-overview")]

    def lead(self, name):
        with open(os.path.join(self.store, f".home-{name}.json")) as f:
            return json.load(f)["lead"]

    def test_the_hub_leads_and_each_window_tells_its_own_health(self):
        world = home_world()
        mini, laptop = self.round(world, "mini"), self.round(world, "laptop")
        # The mini (more machines link to it) leads: both machines' news and the laptop's health, once.
        ov = self.overview(mini)
        self.assertEqual({to for to, _ in ov}, {"t1"})
        self.assertEqual(sorted(l.split(">", 1)[1].split("<")[0] for _, l in ov),
                         ["Machine laptop: Disk crossed its alert limit (Disk 98%)", "laptop · ~/shop: SHOP-2 is ready", "~/shop: SHOP-1 is ready"])
        self.assertEqual(self.overview(laptop), [], "the laptop sent the overview too")
        # Health: each window tells its own home Assistant, never the other's.
        health = lambda sent: [to for to, l in sent if l.startswith("<herdr-health")]
        self.assertEqual(health(mini), ["t1"])
        self.assertEqual(health(laptop), ["t2"])
        self.assertEqual((self.lead("mini"), self.lead("laptop")), (None, "mini"))

    def test_a_hub_that_doesnt_link_back_gets_the_others_news(self):
        world = home_world(mini_links_laptop=False)
        mini, laptop = self.round(world, "mini"), self.round(world, "laptop")
        self.assertEqual([l.split(">", 1)[1].split("<")[0] for _, l in self.overview(mini)], ["~/shop: SHOP-1 is ready"])
        # The laptop's own news, and only its own, goes to the mini's home Assistant over its link.
        ov = self.overview(laptop)
        self.assertEqual({to for to, _ in ov}, {"mini/t1"})
        self.assertEqual(sorted(l.split(">", 1)[1].split("<")[0] for _, l in ov),
                         ["Machine laptop: Disk crossed its alert limit (Disk 98%)", "laptop · ~/shop: SHOP-2 is ready"])
        self.assertTrue(all('machine="laptop"' in l for _, l in ov))

    def test_a_lone_window_leads(self):
        world = {"mini": dict(home_world()["mini"], links=[], linked_by=0)}
        sent = self.round(world, "mini")
        self.assertEqual([l.split(">", 1)[1].split("<")[0] for _, l in self.overview(sent)], ["~/shop: SHOP-1 is ready"])
        self.assertEqual({to for to, _ in sent}, {"t1"})

    def test_two_way_ties_agree(self):
        """Both link to each other and as many machines link to each: the lower core id leads, seen from either."""
        world = home_world()
        world["mini"]["linked_by"] = world["laptop"]["linked_by"] = 1
        self.round(world, "mini"), self.round(world, "laptop")
        self.assertEqual((self.lead("mini"), self.lead("laptop")), ("laptop", None))

    def test_a_lead_gone_quiet_is_taken_over_later(self):
        world, t = home_world(), 10 ** 12
        self.round(world, "laptop", at=t)
        # one missed answer: the laptop still gives way (nothing doubled), and waits to tell the mini
        sent = self.round(world, "laptop", at=t + 60000, down=("mini",))
        self.assertEqual(self.overview(sent), [])
        # gone longer than LEAD_KEEP_MS: the laptop keeps the overview itself
        sent = self.round(world, "laptop", at=t + self.home.LEAD_KEEP_MS + 120000, down=("mini",))
        self.assertTrue(self.overview(sent))
        self.assertEqual({to for to, _ in self.overview(sent)}, {"t2"})

    def test_link_facts_counts_who_links_here(self):
        from unittest import mock
        core = tempfile.mkdtemp()
        for name, d in (("core.json", {"id": "c-mini", "name": "mini"}),
                        ("peers.json", {"c-laptop": {"name": "laptop", "calls_me": "mini"}, "c-vm": {"name": "vm", "calls_me": "mini"}})):
            with open(os.path.join(core, name), "w") as f:
                json.dump(d, f)
        with mock.patch.object(self.machines, "_core_dir", lambda: core), \
                mock.patch.object(self.machines, "connected_machines", lambda: [{"name": "laptop", "id": "c-laptop", "state": "connected"},
                                                                               {"name": "old", "id": "c-old", "state": "disconnected"}]), \
                mock.patch.object(self.home, "main_here", lambda: True), mock.patch.object(self.home, "read_settings", lambda: {}):
            f = self.home.link_facts()
        self.assertEqual(f, {"core": "c-mini", "core_name": "mini", "overview": True, "links": ["c-laptop"], "linked_by": 2})


class BackToWork(unittest.TestCase):
    """A Ready task that goes back to work is Working again (busy_again(), back_to_work()), and
    Accept retries a merge that failed once. In memory: hc, git and gh are never run."""

    def setUp(self):
        from unittest import mock
        sys.path.insert(0, BIN)
        import herdr_task.agents as agents
        import herdr_task.commands as commands
        import herdr_task.news as news
        import herdr_task.tick as tick
        self.agents, self.commands, self.news, self.tick, self.mock = agents, commands, news, tick, mock
        with open(os.path.join(ROOT, "core", "back-to-work.cases.json")) as f:
            self.cases = json.load(f)

        def never(*a, **k):
            raise AssertionError("ran a program")
        self.live = []  # the task's agents now (hc records)
        self.store = Store([])
        for mod, name, value in ((commands, "run", never), (commands, "git", never), (commands, "gh", never),
                                 (commands, "open_store", lambda args, write=True: self.store),
                                 (commands, "view", lambda s, t, live=None: dict(t)), (commands, "say", lambda *a: None),
                                 (commands, "live_agents", lambda key: self.live), (commands, "detail", lambda k: k),
                                 (commands, "refresh_sessions", lambda *a: None),
                                 (tick, "live_agents", lambda key: self.live), (tick, "detail", lambda k: k)):
            p = mock.patch.object(mod, name, value)
            p.start()
            self.addCleanup(p.stop)

    def agent(self, a):
        """A case's agent as hc gives it."""
        return {"address": a["address"], "status": {"state": a["status"]}, "turn": a["turn"], "labels": {"herdr.role": a["role"]}}

    def ready(self, **more):
        t = {"id": 7, "title": "Web client", "state": "ready", "ready_at": 1, "ready_turns": {"t1": 5}, "agents": [], **more}
        self.store.data["tasks"] = [t]
        return t

    def args(self, **kw):
        import argparse
        return argparse.Namespace(id="SHEP-7", json=True, folder=None, **kw)

    def test_the_rule_is_cores(self):
        """The cases core/tasks.test.js checks busyAgain() on."""
        with self.mock.patch.object(self.agents, "now", lambda: self.cases["now"]):
            for c in self.cases["cases"]:
                self.assertEqual(self.agents.busy_again(c["task"], [self.agent(a) for a in c["live"]]), c["expect"], c["name"])

    def test_its_status_is_working_again(self):
        t = self.ready()
        self.assertEqual(self.agents.task_status(t, [self.agent({"address": "t1", "status": "working", "turn": 5, "role": "worker"})]),
                         ("working", None, "Working again"))
        # still finishing the turn it said ready in: not Working again, but not Ready yet either (SHEP-148)
        self.assertEqual(self.agents.task_status(t, [self.agent({"address": "t1", "status": "working", "turn": 4, "role": "worker"})]),
                         ("working", None, None))
        self.assertEqual(self.agents.task_status(t, [self.agent({"address": "t1", "status": "idle", "turn": 5, "role": "worker"})])[0], "ready")

    def test_a_problem_its_agent_is_on_reads_working(self):
        """SHEP-8: the cases core/tasks.test.js checks place() on (core/on-it.cases.json)."""
        with open(os.path.join(ROOT, "core", "on-it.cases.json")) as f:
            on = json.load(f)
        with self.mock.patch.object(self.agents, "now", lambda: on["now"]):
            for c in on["cases"]:
                why = self.agents.REASONS["question"] if c["expect"]["why"] == "QUESTION" else c["expect"]["why"]
                got = self.agents.task_status(dict(c["task"], id=7), [self.agent(a) for a in c["live"]])
                self.assertEqual(got, (c["expect"]["status"], c["expect"]["needs"], why), c["name"])

    def test_failing_checks_need_you_only_once_its_agent_stops_on_them(self):
        """SHEP-8 end to end: the tick finds the check failing on a Ready task; its agent at work on it
        (back at work, then waiting on CI with its own status) reads Working; idle with the check still
        failing once its line is stale, Needs you; the fix pushed and the check gone, the problem too."""
        t = self.ready(space="sp1", mode="worktree", worktree="/w", branch="b", pr={"number": 3, "repo": "o/r", "checked": 0})
        red = {"state": "OPEN", "mergeable": "MERGEABLE", "headRefOid": "a",
               "statusCheckRollup": [{"name": "check", "conclusion": "FAILURE"}]}
        views = [red]
        clock = [10_000_000]
        for mod, name, value in ((self.tick, "pr_view", lambda t: views[0]), (self.tick, "pr_news", lambda *a: None),
                                 (self.tick, "now", lambda: clock[0]), (self.agents, "now", lambda: clock[0]),
                                 (self.commands, "now", lambda: clock[0])):
            p = self.mock.patch.object(mod, name, value)
            p.start()
            self.addCleanup(p.stop)
        status = lambda: self.agents.task_status(t, self.live)
        worker = lambda st, turn: [self.agent({"address": "t1", "status": st, "turn": turn, "role": "worker"})]
        # its agent is already at work when the failure is found: Working, not Needs you
        self.live = worker("working", 5)
        self.tick.facts(self.store, t, {"attention": []})
        self.assertEqual(t["attention"], "Checks failing: check.")
        self.assertEqual(status(), ("working", None, "Working again"))
        # the tick takes it back to work; it says what it does and waits on CI in the background
        self.tick.back_pass(self.store, t, {})
        self.assertEqual(t["state"], "running")
        clock[0] += 60_000
        self.commands.cmd_status(self.args(text="Re-running CI", done=95, left=None))
        self.live = worker("idle", 6)
        self.assertEqual(status(), ("working", None, None))
        # 40 minutes on, idle, the check still failing: nobody is on it
        clock[0] += 40 * 60_000
        t["pr"]["checked"] = 0
        self.tick.facts(self.store, t, {"attention": []})
        self.assertEqual(status(), ("needs", "attention", "Checks failing: check."))
        # its fix pushed, the failure gone: so is the problem
        views[0] = dict(red, statusCheckRollup=[{"name": "check", "status": "IN_PROGRESS"}])
        t["pr"]["checked"] = 0
        self.tick.facts(self.store, t, {"attention": []})
        self.assertNotIn("attention", t)

    def test_ready_again_when_its_own_turn_changed_nothing(self):
        """SHEP-133: a background job's notice (or a question in its chat) wakes a Ready task's agent;
        it answers and goes quiet with nothing new. Ready again, not Needs you."""
        wt = tempfile.mkdtemp()
        said = {"text": "Proof published", "at": 1, "set": 1}
        t = self.ready(mode="worktree", worktree=wt, branch="b", head="abc", progress=dict(said))
        repo = {"head": "abc", "dirty": ""}
        p = self.mock.patch.object(self.tick, "git", lambda cwd, *a: (True, repo["head"] if a[0] == "rev-parse" else repo["dirty"], ""))
        p.start()
        self.addCleanup(p.stop)
        worker = lambda st, turn: [dict(self.agent({"address": "t1", "status": st, "turn": turn, "role": "worker"}), agent="claude")]
        # woken: Working again (its Assistant hears it), Herdr's line
        self.live = worker("working", 5)
        self.tick.tick_store(self.store, {"started": []})
        self.assertEqual((t["state"], t["back"]["auto"], t["progress"]["by"]), ("running", True, "herdr"))
        # still at work: stays so
        self.tick.tick_store(self.store, {"started": []})
        self.assertEqual(t["state"], "running")
        # its turn over, nothing new: Ready again, its own line back, the next turn new work again
        self.live = worker("idle", 6)
        report = {"started": []}
        self.tick.tick_store(self.store, report)
        self.assertEqual((t["state"], t["ready_turns"], t["progress"], report["ready_again"]), ("ready", {"t1": 6}, said, ["SHEP-7"]))
        self.assertNotIn("back", t)
        self.assertEqual(self.agents.task_status(t, self.live)[0], "ready")
        # woken again, and this time it commits, or leaves changes, or asks: stays Working (Needs you after the grace)
        for change in ({"head": "def"}, {"dirty": " M a.py"}):
            t.update(state="ready", ready_turns={"t1": 6})
            repo.update({"head": "abc", "dirty": "", **change})
            self.live = worker("working", 6)
            self.tick.tick_store(self.store, {"started": []})
            self.live = worker("idle", 7)
            self.tick.tick_store(self.store, {"started": []})
            self.assertEqual(t["state"], "running", change)

    def test_a_fix_asked_for_is_never_undone(self):
        """herdr-task fix or resume took it back: Working until its agent says ready, idle or not."""
        t = self.ready(mode="worktree", worktree=tempfile.mkdtemp(), branch="b", head="abc")
        p = self.mock.patch.object(self.tick, "git", lambda cwd, *a: (True, "abc" if a[0] == "rev-parse" else "", ""))
        p.start()
        self.addCleanup(p.stop)
        self.commands.back_to_work(self.store, t, "the person asked for a fix")
        self.assertNotIn("auto", t["back"])
        self.live = [dict(self.agent({"address": "t1", "status": "idle", "turn": 6, "role": "worker"}), agent="claude")]
        self.tick.tick_store(self.store, {"started": []})
        self.assertEqual(t["state"], "running")

    def test_ready_keeps_each_agents_next_turn(self):
        turns = self.agents.ready_turns([{"address": "t1", "status": {"state": "working"}, "turn": 4},
                                         {"address": "t2", "status": "idle", "turn": 2}])
        self.assertEqual(turns, {"t1": 5, "t2": 2})

    def test_fix_takes_it_back_to_work(self):
        t = self.ready(mode="worktree", worktree="/w", branch="b", merge_requested=5)
        self.store.loc["folder"] = "/main"
        with self.mock.patch.object(self.commands, "tell", lambda s, t, msg, args: ("t1", False)):
            self.commands.cmd_fix(self.args(reason="Checks failing: test."))
        self.assertEqual(t["state"], "running")
        self.assertEqual(t["back"]["why"], "asked to fix: Checks failing: test.")
        self.assertEqual(t["progress"]["text"], "Fixing: Checks failing: test.")
        self.assertNotIn("ready_turns", t)
        self.assertNotIn("merge_requested", t)

    def test_resume_takes_it_back_to_work(self):
        t = self.ready(space="sp1")
        with self.mock.patch.object(self.commands, "start_again", lambda *a, **k: ({"address": "t2"}, True)):
            self.commands.cmd_resume(self.args(space=None, agent=None, argv=None, parent=None))
        self.assertEqual((t["state"], t["back"]["why"], t["progress"]["text"]), ("running", "resumed", "Working again"))

    def test_resume_nudges_the_resumed_agent(self):
        """SHEP-189: a resumed session comes back with no message; resume sends it a carry-on, so it
        doesn't sit idle until someone writes to it."""
        self.ready(space="sp1")
        got = {}

        def fake(s, t, space, *a, **k):
            got.update(k)
            return {"address": "t2"}, True
        with self.mock.patch.object(self.commands, "start_again", fake):
            self.commands.cmd_resume(self.args(space=None, agent=None, argv=None, parent=None))
        self.assertEqual(got.get("message"), self.commands.RESUME_NUDGE)
        self.assertIn("Carry on where you left off", got["message"])

    def test_accept_refuses_a_task_back_at_work(self):
        t = self.ready()
        self.live = [self.agent({"address": "t1", "status": "working", "turn": 5, "role": "worker"})]
        with self.assertRaises(self.commands.Fail) as no:
            self.commands.cmd_accept(self.args())
        self.assertIn("is working again", str(no.exception))
        self.assertEqual(t["state"], "running")
        self.assertNotIn("accepted_at", t)

    def test_the_tick_takes_it_back_and_the_news_says_so(self):
        t = self.ready(space="sp1")
        report = {}
        self.tick.back_pass(self.store, t, report)
        self.assertEqual(t["state"], "ready")  # nothing at work
        self.live = [self.agent({"address": "t1", "status": "working", "turn": 5, "role": "worker"})]
        self.tick.back_pass(self.store, t, report)
        self.assertEqual((t["state"], report["working_again"]), ("running", ["SHEP-7"]))
        self.assertEqual(self.news.news_line(self.store, t, {}, "working-again"),
                         '<herdr-news task="SHEP-7" event="working-again">SHEP-7 is working again: its agent is at work again (Web client)</herdr-news>')

    def test_a_dead_agents_shell_is_no_agent(self):
        """#1022: a Codex worker that died mid-turn left its plain shell, hc still saying "working" (as real hc does
        after kill -9): the task stayed Working, a Ready one went back to work. Its leftover is no agent now, a fish
        running its agent (#780) still is, and resume retires the leftover terminal."""
        dead = {"address": "t1", "status": {"app": "codex", "state": "working"}, "turn": 9, "labels": {"herdr.role": "worker"},
                "agent": "bash", "foreground": {"name": "bash", "argv": ["/bin/bash", "-i"]}}
        fish = dict(dead, agent="fish", foreground={"name": "fish", "argv": ["fish", "-ic", "claude go; exec fish -i"]})
        live = dict(dead, agent="codex", foreground={"name": "codex", "argv": ["codex"]})
        self.assertEqual([k["agent"] for k in self.agents.mid_turn_agents([dead, fish, live])], ["fish", "codex"])
        # hc ls alone (no foreground): only a shell in front makes it look closer
        bare = {k: v for k, v in dead.items() if k != "foreground"}
        with self.mock.patch.object(self.agents, "detail", lambda k: dead if k["agent"] == "bash" else k):
            self.assertEqual(self.agents.mid_turn_agents([bare, {**bare, "agent": "codex"}]), [{**bare, "agent": "codex"}])
        t = self.ready(space="sp1")
        self.live = [dead]
        report = {}
        self.tick.back_pass(self.store, t, report)
        self.assertEqual(t["state"], "ready")
        self.assertNotIn("working_again", report)
        self.assertFalse(self.tick.at_work(self.store, t))
        # resume: the new agent starts, the old terminal goes
        killed = []
        self.live = [dict(dead, status=None)]
        with self.mock.patch.object(self.commands, "start_again", lambda *a, **k: ({"address": "t2"}, True)), \
                self.mock.patch.object(self.commands, "agent_running", lambda k: False), \
                self.mock.patch.object(self.commands, "stop_note", lambda *a, **k: None), \
                self.mock.patch.object(self.commands, "run", lambda args, **k: killed.append(args)):
            self.commands.cmd_resume(self.args(space=None, agent=None, argv=None, parent=None))
        self.assertEqual(killed, [["hc", "kill", "t1"]])

    def test_a_question_asked_between_two_ticks_is_heard(self):
        """#1000: GitHub news woke a Ready worker, it asked "pick one" in its own terminal and went quiet before
        any tick saw it working: the task stayed Ready and nobody heard. Its finished turn is seen now."""
        t = self.ready(space="sp1")  # said ready in turn 5 (ready_turns: the first new one)
        asked = {}
        p = self.mock.patch.object(self.tick, "last_question", lambda task, address=None: asked.get(address))
        p.start()
        self.addCleanup(p.stop)
        report = {}
        self.live = [self.agent({"address": "t1", "status": "idle", "turn": 5, "role": "worker"})]
        self.tick.back_pass(self.store, t, report)
        self.assertEqual(t["state"], "ready")  # its ready turn ended: nothing new
        # a whole turn since, nothing asked nor changed (a background job's notice): Ready, its turns moved on
        self.live = [self.agent({"address": "t1", "status": "idle", "turn": 6, "role": "worker"})]
        self.tick.back_pass(self.store, t, report)
        self.assertEqual((t["state"], t["ready_turns"]), ("ready", {"t1": 6}))
        self.assertNotIn("working_again", report)
        # the next one asks: back to work (Needs you once it stays quiet), and its Assistant hears
        asked["t1"] = "Which fix: A or B?"
        self.live = [self.agent({"address": "t1", "status": "idle", "turn": 7, "role": "worker"})]
        self.tick.back_pass(self.store, t, report)
        self.assertEqual((t["state"], report["working_again"]), ("running", ["SHEP-7"]))
        self.assertEqual(self.news.news_line(self.store, t, {}, "working-again"),
                         '<herdr-news task="SHEP-7" event="working-again">SHEP-7 is working again: its agent asked something (Web client)</herdr-news>')
        # and the words: GitHub's news and the brief tell a woken Ready worker to ask with its question tool
        from herdr_task import ghnews, templates
        with open(os.path.join(ROOT, "templates", "worker.md")) as f:
            worker = f.read()
        for words in (templates.WORKER_MD, worker):
            self.assertIn(templates.ASK_RULE, words)
            self.assertNotIn(templates.ASK_OLD, words)
        self.assertIn(templates.WORKER_MD_BEFORE_ASK, templates.OLD_WORKERS)  # an unedited old one gets today's
        with open(ghnews.__file__) as f:
            self.assertIn("ask the person with your CLI's question tool", f.read())

    # A merge that failed once (t75: "GraphQL: Something went wrong") never blocks the next Accept, and a pull
    # request merged meanwhile (by hand) makes the task done.
    def merging(self, views, merges):
        """Accept with GitHub giving these pull request views and merge results in turn."""
        views, merges = list(views), list(merges)
        done = []
        patches = [(self.commands, "pr_view", lambda t: views.pop(0)),
                   (self.commands, "gh", lambda *a, **k: merges.pop(0)),
                   (self.commands, "watch_main", lambda *a: None), (self.commands, "update_main", lambda *a: None),
                   (self.commands, "drop_branch", lambda s, t: None),
                   (self.commands, "finish", lambda s, t, even_if_busy=False: (t.update(state="done"), done.append(t["id"])))]
        for mod, name, value in patches:
            p = self.mock.patch.object(mod, name, value)
            p.start()
            self.addCleanup(p.stop)
        return done

    def pr_task(self, **more):
        return self.ready(mode="worktree", worktree="/w", branch="b", pr={"number": 593, "repo": "o/r", "checked": 5}, **more)

    def test_accept_tries_a_failed_merge_again(self):
        t = self.pr_task()
        fine = {"state": "OPEN", "mergeable": "MERGEABLE", "statusCheckRollup": [], "headRefOid": "abc"}
        self.merging([fine, fine, fine, {"state": "MERGED", "mergeCommit": {"oid": "f00"}}],
                     [(False, "", "GraphQL: Something went wrong"), (True, "", "")])
        with self.assertRaises(SystemExit):
            self.commands.cmd_accept(self.args())
        self.assertEqual((t["state"], t["attention"]), ("ready", "GitHub didn't merge it: GraphQL: Something went wrong"))
        self.assertEqual(t["pr"]["checked"], 0)  # the next tick reads it at once
        self.commands.cmd_accept(self.args())
        self.assertEqual((t["state"], t.get("merged")), ("done", True))

    def test_accept_finds_it_merged_by_hand(self):
        t = self.pr_task()
        t["attention"] = "GitHub didn't merge it: GraphQL: Something went wrong"
        self.merging([{"state": "MERGED", "mergeCommit": {"oid": "f00"}}], [])
        self.commands.cmd_accept(self.args())
        self.assertEqual((t["state"], t.get("merged")), ("done", True))
        self.assertNotIn("attention", t)

    def test_a_merge_that_errs_but_went_through_is_done(self):
        t = self.pr_task()
        fine = {"state": "OPEN", "mergeable": "MERGEABLE", "statusCheckRollup": [], "headRefOid": "abc"}
        self.merging([fine, {"state": "MERGED", "mergeCommit": {"oid": "f00"}}], [(False, "", "GraphQL: Something went wrong")])
        self.commands.cmd_accept(self.args())
        self.assertEqual((t["state"], t.get("merged")), ("done", True))

    # GitHub's merge queue (#742, #801, #802, #1045): the pull request joins the queue and the task stays
    # Merging until GitHub merged it, then its branch there goes. gh is never asked to delete the branch:
    # when it doesn't know about the queue it deletes it right after queueing, which closes the pull request.
    FINE = {"state": "OPEN", "mergeable": "MERGEABLE", "statusCheckRollup": [{"name": "test", "status": "COMPLETED", "conclusion": "SUCCESS"}],
            "headRefOid": "abc"}

    def gh_merges(self, views, merges):
        """merging(), with each gh call kept."""
        calls, merges = [], list(merges)
        done = self.merging(views, [])
        p = self.mock.patch.object(self.commands, "gh", lambda *a, **k: (calls.append(a), merges.pop(0))[1])
        p.start()
        self.addCleanup(p.stop)
        dropped = []
        p = self.mock.patch.object(self.commands, "drop_branch", lambda s, t: dropped.append(t["id"]))
        p.start()
        self.addCleanup(p.stop)
        return calls, done, dropped

    def test_a_merge_queue_queues_it_and_it_is_not_done(self):
        t = self.pr_task()
        # gh that doesn't know the base has a queue (#1045): its merge call only queues it
        calls, done, dropped = self.gh_merges([self.FINE, self.FINE], [(True, "", "")])
        self.commands.cmd_accept(self.args())
        self.assertEqual(len(calls), 1)
        self.assertNotIn("--delete-branch", calls[0])
        self.assertEqual(calls[0][calls[0].index("--match-head-commit") + 1], "abc")
        self.assertEqual((t["state"], bool(t.get("merged")), done, dropped), ("ready", False, [], []))
        self.assertTrue(t["merge_queued"])
        self.assertNotIn("attention", t)
        self.assertEqual(self.agents.task_status(t, []), ("working", None, "In GitHub's merge queue"))

    def test_merge_again_while_queued_asks_github_nothing_more(self):
        t = self.pr_task()
        t["merge_queued"] = 1
        calls, done, _ = self.gh_merges([self.FINE], [])
        self.commands.cmd_merge(self.args())
        self.assertEqual((calls, done, t["state"]), ([], [], "ready"))

    def test_a_repo_without_a_queue_merges_then_drops_its_branch(self):
        t = self.pr_task()
        calls, done, dropped = self.gh_merges([self.FINE, {"state": "MERGED", "mergeCommit": {"oid": "f00"}}], [(True, "", "")])
        self.commands.cmd_accept(self.args())
        self.assertEqual(len(calls), 1)
        self.assertNotIn("--delete-branch", calls[0])
        self.assertEqual((t["state"], t.get("merged"), dropped), ("done", True, [7]))

    def queue_tick(self, v, entry=None, clock=10_000_000):
        """One tick pass over the task with GitHub saying v (and entry for its queue)."""
        got = {"done": [], "dropped": [], "asked": 0}

        def ask(t):
            got["asked"] += 1
            return entry
        for name, value in (("pr_view", lambda t: v), ("pr_news", lambda *a: None), ("now", lambda: clock),
                            ("queue_entry", ask), ("watch_main", lambda *a: None),
                            ("finish", lambda s, t, even_if_busy=False: (t.update(state="done"), got["done"].append(t["id"])))):
            p = self.mock.patch.object(self.tick, name, value)
            p.start()
            self.addCleanup(p.stop)
        t = self.store.data["tasks"][0]
        t["pr"]["checked"] = 0
        report = {"attention": [], "done": []}
        with self.mock.patch.object(self.tick, "drop_branch", lambda s, t: got["dropped"].append(t["id"]), create=True):
            self.tick.facts(self.store, t, report)
        return got, report

    def test_a_queued_pull_request_is_done_once_github_merged_it(self):
        t = self.pr_task()
        t["merge_queued"] = 10_000_000 - 1000
        got, _ = self.queue_tick(self.FINE, clock=10_000_000)
        self.assertEqual((t["state"], got["asked"]), ("ready", 0))  # just queued: not asked yet
        got, _ = self.queue_tick(self.FINE, {"in": True, "auto": False, "reason": None}, clock=20_000_000)
        self.assertEqual((t["state"], t.get("merge_queued"), got["asked"]), ("ready", 10_000_000 - 1000, 1))
        got, report = self.queue_tick({"state": "MERGED", "mergeCommit": {"oid": "f00"}})
        self.assertEqual((t["state"], t.get("merged"), got["dropped"], report["done"]), ("done", True, [], [7]))

    def test_an_external_merge_outside_the_owner_allowlist_stays_ready(self):
        t = self.pr_task(head="abc")
        got, report = self.queue_tick({**self.FINE, "state": "MERGED", "mergeCommit": {"oid": "f00"}})
        self.assertEqual((t["state"], got["dropped"], report["done"]), ("ready", [], []))

    def test_exact_green_merge_accepts_without_requesting_a_merge(self):
        t = self.pr_task(head="abc")
        merged = {**self.FINE, "state": "MERGED", "mergeCommit": {"oid": "f00"}}
        with self.mock.patch.object(self.tick, "ready_for_closeout", return_value=True), \
                self.mock.patch.object(self.tick, "worktree_head", return_value="abc"), \
                self.mock.patch.object(self.tick, "merge_now", side_effect=AssertionError("must not merge")), \
                self.mock.patch.object(self.tick, "queue_merge", side_effect=AssertionError("must not queue")):
            for v in (dict(merged, headRefOid="def"), dict(merged, checks_unknown=True),
                      dict(merged, statusCheckRollup=[]), dict(merged, mergeCommit=None),
                      dict(merged, statusCheckRollup=[{"name": "test", "conclusion": "FAILURE"}]),
                      dict(merged, statusCheckRollup=[*merged["statusCheckRollup"], {"status": "IN_PROGRESS"}]),
                      dict(merged, statusCheckRollup=[{"name": "test", "conclusion": "SKIPPED"}])):
                self.queue_tick(v)
                self.assertNotIn("accepted_at", t)
                self.assertEqual(t["state"], "ready")
            _, report = self.queue_tick(merged)
        self.assertEqual((t["state"], t["accepted_at"], report["done"]), ("done", 10_000_000, [7]))

    def test_here_closeout_waits_for_every_bound_head(self):
        from herdr_task import closeout
        merged = {**self.FINE, "state": "MERGED", "mergeCommit": {"oid": "f00"}}
        prs = [{"repo": "o/r", "number": 1, "head": "abc"}, {"repo": "o/another", "number": 2, "head": "def"}]
        t = self.ready(mode="here", closeout_prs=prs)
        self.store.loc["folder"] = "/personal"
        report = {"done": [], "started": []}
        views = {1: merged, 2: dict(merged, state="OPEN", headRefOid="def")}
        with self.mock.patch.object(closeout, "read_settings", return_value={"auto_accept_merged_repos": ["O/R", "o/another"]}), \
                self.mock.patch.object(closeout, "mid_turn", return_value=False), \
                self.mock.patch.object(self.tick, "pr_view", side_effect=lambda x: views[x["pr"]["number"]]), \
                self.mock.patch.object(self.tick, "merge_now", side_effect=AssertionError("must not merge")):
            self.tick.tick_store(self.store, report)
            self.assertEqual(t["state"], "ready")
            views[2] = dict(merged, headRefOid="def")
            t["closeout_checked"] = 0
            self.tick.tick_store(self.store, report)
            self.tick.tick_store(self.store, report)
        self.assertEqual((t["state"], report["done"]), ("done", [7]))
        self.assertNotIn("pr", t)  # manual Accept can never merge one of these URLs

    def test_the_queue_removing_it_needs_you(self):
        t = self.pr_task()
        t["merge_queued"] = 1
        _, report = self.queue_tick(self.FINE, {"in": False, "auto": False, "reason": "The merge commit's checks failed"})
        self.assertNotIn("merge_queued", t)
        self.assertEqual(t["attention"], "GitHub's merge queue removed it: The merge commit's checks failed.")
        self.assertEqual(report["attention"], [7])
        # the next pass leaves that alone (nothing GitHub says about the pull request itself is wrong)
        self.queue_tick(self.FINE, clock=20_000_000)
        self.assertEqual(t["attention"], "GitHub's merge queue removed it: The merge commit's checks failed.")

    # #743: a base that requires an approving review: no merge tried, no Needs you; it merges once approved.
    def test_merge_after_checks_waits_calmly_for_an_approval(self):
        t = self.pr_task()
        t["auto_merge"] = "checks"
        waiting = dict(self.FINE, reviewDecision="REVIEW_REQUIRED")
        self.queue_tick(waiting)
        self.assertFalse(t.get("_pr_fresh"))
        self.assertNotIn("attention", t)
        self.assertEqual(self.agents.task_status(t, []), ("working", None, "Merges once it's approved"))
        calls, done, _ = self.gh_merges([waiting], [])
        self.assertEqual(self.commands.merge_now(self.store, t), self.commands.WAITS_APPROVAL)
        self.assertEqual((calls, done), ([], []))
        self.assertNotIn("attention", t)
        # approved: fresh again, and it merges as before
        self.queue_tick(dict(self.FINE, reviewDecision="APPROVED"))
        self.assertTrue(t.get("_pr_fresh"))
        self.assertNotIn("needs_approval", t["pr"])

    # #1044, #1018: "merge after checks" never merges a pull request whose checks haven't started yet.
    def early_tick(self, v, clock, expect):
        """One tick pass at clock (ms) with its repo's workflows saying expect (expected_checks())."""
        import herdr_task.github as github
        merged = []
        for mod, name, value in ((github, "now", lambda: clock), (self.tick, "expected_checks", lambda s, t, sha: expect),
                                 (self.tick, "merge_now", lambda s, t: merged.append(t["id"]) or None)):
            p = self.mock.patch.object(mod, name, value, create=True)
            p.start()
            self.addCleanup(p.stop)
        self.queue_tick(v, clock=clock)
        t = self.store.data["tasks"][0]
        fresh = t.get("_pr_fresh")
        if t["state"] == "ready" and t.get("auto_merge") and t.get("pr") and not t.get("attention") and fresh:
            merged.append(t["id"])
        return fresh, merged

    NONE_YET = {"state": "OPEN", "mergeable": "MERGEABLE", "statusCheckRollup": [], "headRefOid": "abc", "mergeStateStatus": "CLEAN"}

    def test_no_checks_yet_with_a_workflow_never_merges(self):
        t = self.pr_task(auto_merge="checks", ready_at=1_000_000)
        # 40 s after ready, no check shown yet: before, "none for 30 s" read as "none set up" and it merged
        fresh, merged = self.early_tick(self.NONE_YET, 1_040_000, "yes")
        self.assertEqual((fresh, merged, t["pr"].get("wait")), (False, [], "Checks running"))
        self.assertEqual(self.agents.task_status(t, [])[0], "working")
        # its checks start and pass: it merges then
        ran = dict(self.NONE_YET, statusCheckRollup=[{"name": "test", "status": "COMPLETED", "conclusion": "SUCCESS"}])
        fresh, merged = self.early_tick(ran, 1_100_000, "yes")
        self.assertEqual((fresh, merged), (True, [7]))

    def test_a_repo_without_workflows_still_merges_after_a_moment(self):
        t = self.pr_task(auto_merge="checks", ready_at=1_000_000)
        self.assertEqual(self.early_tick(self.NONE_YET, 1_010_000, None), (False, []))
        self.assertEqual(self.early_tick(self.NONE_YET, 1_040_000, None), (True, [7]))
        self.assertNotIn("wait", t["pr"])

    def test_a_filtered_workflow_waits_longer_then_merges(self):
        self.pr_task(auto_merge="checks", ready_at=1_000_000)
        self.assertEqual(self.early_tick(self.NONE_YET, 1_000_000 + 4 * 60000, "maybe"), (False, []))
        self.assertEqual(self.early_tick(self.NONE_YET, 1_000_000 + 6 * 60000, "maybe"), (True, [7]))

    def test_a_required_check_github_blocks_on_waits_too(self):
        self.pr_task(auto_merge="checks", ready_at=1_000_000)
        self.assertEqual(self.early_tick(dict(self.NONE_YET, mergeStateStatus="BLOCKED"), 1_000_000 + 5 * 60000, None), (False, []))

    def test_checks_that_never_start_need_you_and_never_merge(self):
        t = self.pr_task(auto_merge="checks", ready_at=1_000_000)
        fresh, merged = self.early_tick(self.NONE_YET, 1_000_000 + 25 * 60000, "yes")
        self.assertEqual((fresh, merged, t.get("attention")), (False, [], self.tick.CHECKS_NEVER))
        # they start at last: the note goes
        ran = dict(self.NONE_YET, statusCheckRollup=[{"name": "test", "status": "IN_PROGRESS", "conclusion": ""}])
        self.early_tick(ran, 1_000_000 + 26 * 60000, "yes")
        self.assertNotIn("attention", t)

    def test_a_new_commit_after_ready_waits_for_its_own_checks(self):
        t = self.pr_task(auto_merge="checks", ready_at=1_000_000)
        old = dict(self.NONE_YET, statusCheckRollup=[{"name": "test", "status": "IN_PROGRESS", "conclusion": ""}])
        self.early_tick(old, 1_010_000, "yes")
        self.assertEqual(t["pr"]["head_sha"], "abc")
        # #1018: a push 10 minutes after ready; GitHub shows no checks for the new head yet
        fresh, merged = self.early_tick(dict(self.NONE_YET, headRefOid="def"), 1_600_000, "yes")
        self.assertEqual((fresh, merged, t["pr"]["head_at"]), (False, [], 1_600_000))

    def test_a_workflow_run_not_finished_is_checks_running(self):
        import herdr_task.github as github
        done = {"state": "OPEN", "statusCheckRollup": [{"name": "quick", "status": "COMPLETED", "conclusion": "SUCCESS"}]}
        self.assertFalse(github.pr_pending(done))
        # a job that waits on another's needs isn't a check yet, but its run isn't finished
        self.assertTrue(github.pr_pending(dict(done, runs_pending=True)))

    def test_accept_before_checks_start_merges_once_they_pass(self):
        import herdr_task.github as github
        t = self.pr_task(ready_at=1_000_000)
        calls, done, _ = self.gh_merges([self.NONE_YET], [])
        for mod, name, value in ((github, "now", lambda: 1_040_000), (self.commands, "expected_checks", lambda s, t, sha: "yes")):
            p = self.mock.patch.object(mod, name, value, create=True)
            p.start()
            self.addCleanup(p.stop)
        self.commands.cmd_accept(self.args())
        self.assertEqual((calls, done, t["state"], t.get("auto_merge")), ([], [], "ready", "checks"))

    def test_accept_waiting_for_an_approval_merges_once_approved(self):
        t = self.pr_task()
        t["auto_merge"] = None
        calls, done, _ = self.gh_merges([dict(self.FINE, reviewDecision="REVIEW_REQUIRED")], [])
        self.commands.cmd_accept(self.args())
        self.assertEqual((t["state"], t["auto_merge"], calls, done), ("ready", "checks", [], []))

    def test_a_branch_behind_under_an_up_to_date_rule_says_so(self):
        import herdr_task.github as github
        self.assertEqual(github.pr_problem(dict(self.FINE, mergeStateStatus="BEHIND")), github.BEHIND)
        t = self.pr_task()
        self.queue_tick(dict(self.FINE, mergeStateStatus="BEHIND"))
        self.assertEqual(t["attention"], github.BEHIND)
        self.queue_tick(dict(self.FINE, mergeStateStatus="CLEAN"), clock=20_000_000)
        self.assertNotIn("attention", t)

    # #781: a run that a newer run of the same check superseded (cancel-in-progress) never counts.
    def test_a_superseded_cancelled_run_is_not_failing(self):
        import herdr_task.github as github
        rollup = [{"__typename": "CheckRun", "name": "check", "workflowName": "Check", "status": "COMPLETED",
                   "conclusion": "CANCELLED", "startedAt": "2026-11-09T10:00:00Z"},
                  {"__typename": "CheckRun", "name": "check", "workflowName": "Check", "status": "COMPLETED",
                   "conclusion": "SUCCESS", "startedAt": "2026-11-09T10:00:05Z"},
                  {"__typename": "StatusContext", "context": "ci/other", "state": "SUCCESS", "startedAt": "2026-11-09T10:00:00Z"}]
        out = json.dumps(dict(self.FINE, statusCheckRollup=rollup))
        with self.mock.patch.object(github, "gh", lambda *a, **k: (True, out, "")):
            v = github.pr_view(self.pr_task())
        self.assertEqual([c.get("conclusion") or c.get("state") for c in v["statusCheckRollup"]], ["SUCCESS", "SUCCESS"])
        self.assertIsNone(github.pr_problem(v))
        # a cancelled run with no newer one still fails
        lone = [dict(rollup[0], name="lint")] + rollup[1:]
        self.assertEqual(github.pr_problem({"statusCheckRollup": github.latest_checks(lone)}), "Checks failing: lint.")

    # #802, #844: a merge GitHub reports never closes a task under its live agent, nor one reopened after it.
    def test_a_working_task_whose_pull_request_merged_stays_open_while_its_agent_is_there(self):
        t = self.pr_task()
        t["state"] = "running"
        self.live = [{"address": "t1", "status": {"state": "idle"}, "agent": "claude"}]
        merged = {"state": "MERGED", "mergeCommit": {"oid": "f00"}}
        self.queue_tick(merged)
        self.assertEqual((t["state"], t.get("merged")), ("running", None))
        self.live = []
        self.queue_tick(merged, clock=20_000_000)
        self.assertEqual((t["state"], t.get("merged")), ("running", None))

    def test_reopened_after_a_merge_it_stays_open_and_takes_status(self):
        t = self.pr_task()
        t.update(state="done", merged=True, started=1)
        self.commands.cmd_state(self.args(), "reopen")
        self.assertEqual((t["state"], t.get("kept_open")), ("running", True))
        self.queue_tick({"state": "MERGED", "mergeCommit": {"oid": "f00"}})
        self.assertEqual(t["state"], "running")
        self.commands.cmd_status(self.args(text="Releasing", done=50, left="10m"))
        self.assertEqual(t["progress"]["text"], "Releasing")

    # A pull request its agent opened itself (SHEP-13: "a pull request for branch ... already exists"):
    # ready and Accept adopt it, never fail on it.
    def github_has(self, prs):
        """GitHub with these open pull requests for the branch; opening another fails as gh does."""
        import herdr_task.github as github
        calls = []

        def fake(*a, **k):
            calls.append(a[:2])
            if a[:2] == ("pr", "list"):
                return True, json.dumps(prs), ""
            if a[:2] == ("pr", "create"):
                return False, "", "a pull request for branch \"b\" into branch \"main\" already exists"
            return True, "", ""
        for mod, name, value in ((github, "gh", fake), (github, "git", lambda *a: (True, "abc", ""))):
            p = self.mock.patch.object(mod, name, value)
            p.start()
            self.addCleanup(p.stop)
        return github, calls

    def test_ready_adopts_the_open_pull_request(self):
        github, calls = self.github_has([{"number": 599, "url": "https://github.com/o/r/pull/599", "isCrossRepository": False, "baseRefName": "main", "headRefOid": "abc"}])
        t = self.ready(mode="worktree", worktree="/w", branch="b")
        self.assertEqual(github.pr_open(self.store, t, "o/r", "Done.")["number"], 599)
        self.assertEqual(t["pr"], {"number": 599, "url": "https://github.com/o/r/pull/599", "repo": "o/r"})
        self.assertNotIn(("pr", "create"), calls)
        self.assertIn(("pr", "comment"), calls)  # the summary still reaches it

    def test_ready_again_edits_one_comment_never_a_second(self):
        """#1058: each ready posted the summary again; now one comment, edited when the summary changes."""
        import herdr_task.github as github
        calls = []

        def fake(*a, **k):
            calls.append(a)
            if a[:2] == ("pr", "view"):
                return True, "OPEN", ""
            if a[:2] == ("pr", "comment"):
                return True, "https://github.com/o/r/pull/599#issuecomment-4242", ""
            return True, "", ""
        with self.mock.patch.object(github, "gh", fake), self.mock.patch.object(github, "git", lambda *a: (True, "abc", "")):
            t = self.ready(mode="worktree", worktree="/w", branch="b", pr={"number": 599, "url": "u", "repo": "o/r"})
            for summary in ("Done.", "Done.", "Done.", "Done, and the findings fixed."):
                github.pr_open(self.store, t, "o/r", summary)
        posts = [c for c in calls if c[:2] == ("pr", "comment")]
        edits = [c for c in calls if c[:1] == ("api",)]
        self.assertEqual(len(posts), 1, "a second comment for the same pull request")
        self.assertEqual(len(edits), 1)
        self.assertIn("repos/o/r/issues/comments/4242", edits[0])
        self.assertIn("body=Done, and the findings fixed.", edits[0])
        self.assertEqual(t["pr_note"], {"number": 599, "id": 4242, "said": "Done, and the findings fixed."})

    def test_a_new_pull_request_says_it_in_its_body_only(self):
        import herdr_task.github as github
        calls = []

        def fake(*a, **k):
            calls.append(a)
            if a[:2] == ("pr", "list"):
                return True, "[]", ""
            if a[:2] == ("pr", "create"):
                return True, "https://github.com/o/r/pull/600", ""
            return True, "", ""
        with self.mock.patch.object(github, "gh", fake), self.mock.patch.object(github, "git", lambda *a: (True, "abc", "")):
            t = self.ready(mode="worktree", worktree="/w", branch="b")
            github.pr_open(self.store, t, "o/r", "Done.")
            calls.append(("pr", "view"))  # (now it's open)
            with self.mock.patch.object(github, "gh", lambda *a, **k: (calls.append(a), (True, "OPEN", ""))[1]):
                github.pr_open(self.store, t, "o/r", "Done.")
        self.assertNotIn(("pr", "comment"), [c[:2] for c in calls])

    def test_ready_never_adopts_a_forks_or_another_ones(self):
        mine = {"number": 599, "url": "https://github.com/o/r/pull/599", "isCrossRepository": False, "baseRefName": "main", "headRefOid": "abc"}
        for other in ({"isCrossRepository": True}, {"baseRefName": "dev"}, {"headRefOid": "f00"}):
            github, calls = self.github_has([{**mine, **other}])
            t = self.ready(mode="worktree", worktree="/w", branch="b")
            with self.assertRaises(self.commands.Fail):
                github.pr_open(self.store, t, "o/r")
            self.assertNotIn("pr", t, other)

    def test_ready_never_opens_a_second_one_after_a_merged_one(self):
        # SHEP-59: the branch's pull request merged (squash), then more commits: no second one.
        import herdr_task.github as github
        calls = []

        def fake(*a, **k):
            calls.append(a[:2])
            if a[:2] == ("pr", "list"):
                state = a[a.index("--state") + 1]
                return True, json.dumps([] if state == "open" else [{"number": 704, "url": "u", "isCrossRepository": False,
                                                                     "baseRefName": "main", "headRefOid": "old"}]), ""
            return True, "", ""
        with self.mock.patch.object(github, "gh", fake), self.mock.patch.object(github, "git", lambda *a: (True, "abc", "")):
            t = self.ready(mode="worktree", worktree="/w", branch="b")
            with self.assertRaises(self.commands.Fail) as e:
                github.pr_open(self.store, t, "o/r")
        self.assertIn("#704", str(e.exception))
        self.assertNotIn(("pr", "create"), calls)

    def test_a_failed_push_says_what_its_hook_said(self):
        """#963: a pre-push hook's own words (what failed, where its log is) went to stdout, and ready showed only
        git's "failed to push some refs". A real repo and remote, gh faked."""
        import herdr_task.github as github
        d = tempfile.mkdtemp()
        subprocess.run(["git", "init", "-q", "--bare", os.path.join(d, "remote.git")], check=True)
        wt = os.path.join(d, "wt")
        subprocess.run(["git", "init", "-q", "-b", "main", wt], check=True)
        for c in (["remote", "add", "origin", os.path.join(d, "remote.git")],
                  ["-c", "user.email=a@example.com", "-c", "user.name=a", "commit", "-q", "--allow-empty", "-m", "x"],
                  ["checkout", "-q", "-b", "b"]):
            subprocess.run(["git", "-C", wt, *c], check=True)
        hook = os.path.join(wt, ".git", "hooks", "pre-push")
        with open(hook, "w") as f:
            f.write('#!/bin/sh\necho "typecheck: 3 errors in src/app.ts"\necho "full log: /tmp/typecheck.log" >&2\nexit 1\n')
        os.chmod(hook, 0o755)
        t = self.ready(mode="worktree", worktree=wt, branch="b")
        with self.mock.patch.object(github, "gh", lambda *a, **k: (False, "", "")), \
                self.mock.patch.dict(self.store.loc, {"folder": wt}):
            with self.assertRaises(self.commands.Fail) as e:
                github.pr_open(self.store, t, "o/r")
        said = str(e.exception)
        self.assertIn("typecheck: 3 errors in src/app.ts", said)
        self.assertIn("full log: /tmp/typecheck.log", said)
        self.assertIn("failed to push some refs", said)
        self.assertEqual(github.push_error("\n".join(map(str, range(30))), ""), "\n".join(map(str, range(15, 30))))

    def test_ready_opens_one_when_there_is_none(self):
        github, calls = self.github_has([])
        t = self.ready(mode="worktree", worktree="/w", branch="b")
        with self.assertRaises(self.commands.Fail):
            github.pr_open(self.store, t, "o/r")
        self.assertIn(("pr", "create"), calls)

    def test_accept_adopts_the_open_pull_request(self):
        self.github_has([{"number": 599, "url": "https://github.com/o/r/pull/599", "isCrossRepository": False, "baseRefName": "main", "headRefOid": "abc"}])
        t = self.ready(mode="worktree", worktree="/w", branch="b",
                       attention="Couldn't open a pull request: a pull request for branch \"b\" already exists")
        self.merging([{"state": "MERGED", "mergeCommit": {"oid": "f00"}}], [])
        with self.mock.patch.object(self.commands, "github", lambda s: "o/r"):
            self.commands.cmd_accept(self.args())
        self.assertEqual((t["state"], t["pr"]["number"]), ("done", 599))
        self.assertNotIn("attention", t)

    def test_the_tick_clears_a_failed_merge(self):
        t = self.pr_task()
        t["attention"], t["pr"]["checked"] = "GitHub didn't merge it: GraphQL: Something went wrong", 0
        fine = {"state": "OPEN", "mergeable": "MERGEABLE", "statusCheckRollup": [], "headRefOid": "abc"}
        with self.mock.patch.object(self.tick, "pr_view", lambda t: fine), self.mock.patch.object(self.tick, "pr_news", lambda *a: None):
            self.tick.facts(self.store, t, {"attention": [], "done": []})
        self.assertNotIn("attention", t)  # Ready, its Accept back


class OwnBackgroundWork(unittest.TestCase):
    """SHEP-53: an agent quiet with its own work still running (a background shell, a Monitor,
    Codex's background terminal), or whose fresh status line says it waits on CI or a review, is
    Working, not Needs you; asking the person, or quiet with nothing running, Needs you. Real logs
    in a temp folder; hc is never run."""

    def setUp(self):
        from unittest import mock
        sys.path.insert(0, BIN)
        import herdr_task.agents as agents
        self.agents, self.mock = agents, mock
        self.clock = 1_800_000_000_000
        p = mock.patch.object(agents, "now", lambda: self.clock)
        p.start()
        self.addCleanup(p.stop)
        self.hc = {}  # what hc ls --label herdr.task=<key> and hc get answer: {"ls": [...], "get": {address: record}}
        h = mock.patch.object(agents, "hc_json", lambda *a: ({"terminals": self.hc.get("ls", [])} if a[0] == "ls"
                                                               else self.hc.get("get", {}).get(a[1])))
        h.start()
        self.addCleanup(h.stop)
        self.dir = tempfile.mkdtemp()
        self.log = os.path.join(self.dir, "s.jsonl")
        self.lines = []
        self.task = {"id": 7, "title": "Fix", "state": "running", "started": self.clock - 3600_000,
                     "agents": [{"address": "t1", "at": self.clock - 3600_000, "log": self.log}]}
        self.idle = [{"address": "t1", "status": {"state": "idle"}, "labels": {"herdr.role": "worker"}}]
        self.stamp(-600_000, {"type": "user", "message": {"role": "user", "content": "Fix the bug"}})

    def stamp(self, ago, d):
        import datetime
        at = datetime.datetime.fromtimestamp((self.clock + ago) / 1000, datetime.timezone.utc).isoformat().replace("+00:00", "Z")
        self.lines.append(json.dumps(dict(d, timestamp=at)))
        with open(self.log, "w") as f:
            f.write("\n".join(self.lines) + "\n")
        self.agents._bg_cache.clear()

    def say(self, ago, text):
        self.stamp(ago, {"type": "assistant", "message": {"role": "assistant", "content": [{"type": "text", "text": text}]}})

    def background(self, ago, job="b1"):
        self.stamp(ago, {"type": "assistant", "message": {"role": "assistant", "content": [
            {"type": "tool_use", "id": "toolu_1", "name": "Bash", "input": {"command": "gh run watch", "run_in_background": True}}]}})
        self.stamp(ago, {"type": "user", "toolUseResult": {"stdout": "", "backgroundTaskId": job}, "message": {"role": "user", "content": [
            {"tool_use_id": "toolu_1", "type": "tool_result", "content": f"Command running in background with ID: {job}. Output is being written to: /tmp/x"}]}})

    def finished(self, ago, job="b1"):
        self.stamp(ago, {"type": "queue-operation", "operation": "enqueue", "content":
                         f"<task-notification>\n<task-id>{job}</task-id>\n<status>completed</status>\n</task-notification>"})

    def status(self, live=None):
        return self.agents.task_status(self.task, self.idle if live is None else live)

    def test_idle_with_a_background_shell_is_working(self):
        self.background(-300_000)
        self.say(-200_000, "Review is running in the background; I'll pick it up when it ends.")
        self.assertEqual(self.status(), ("working", None, None))
        # a Monitor counts the same
        self.lines[:] = self.lines[:1]
        self.stamp(-300_000, {"type": "user", "toolUseResult": {"taskId": "m1", "timeoutMs": 900000, "persistent": False},
                              "message": {"role": "user", "content": [{"tool_use_id": "toolu_2", "type": "tool_result",
                                                                       "content": "Monitor started (task m1, expires in 15m)"}]}})
        self.assertEqual(self.status(), ("working", None, None))

    def test_a_plain_question_needs_you_once_nothing_runs(self):
        """SHEP-148: a plain question with its own work still running is no ask yet (asking for real
        is its question tool or a permission: blocked); once nothing runs, it is."""
        self.background(-300_000)
        self.say(-200_000, "Tests run in the background. Should I also update the docs?")
        self.assertEqual(self.status(), ("working", None, None))
        # asking with its question tool or a permission: blocked, Needs you at once
        self.assertEqual(self.status([dict(self.idle[0], status={"state": "blocked"})])[:2], ("needs", "asks"))
        # its shell ended: the question is the person's now
        self.finished(-100_000)
        self.assertEqual(self.status()[:2], ("needs", "reply"))

    def test_idle_with_nothing_running_needs_you(self):
        self.say(-200_000, "Done with the first part.")
        self.assertEqual(self.status()[:2], ("needs", "reply"))
        # its background job ended and it went quiet again: Needs you as before
        self.background(-300_000)
        self.finished(-100_000)
        self.assertEqual(self.status()[:2], ("needs", "reply"))
        # a job started hours ago and never told ended no longer counts
        self.lines[:] = self.lines[:1]
        self.background(-4 * 3600_000)
        self.assertEqual(self.status()[:2], ("needs", "reply"))

    def test_its_status_line_says_it_waits_on_ci_or_review(self):
        self.say(-200_000, "Pushed.")
        for text, want in (("Waiting on review round 1", "working"), ("Rebased, waiting on GitHub check", "working"),
                           ("Codex reviewing the change", "working"), ("Waiting for your go on the merge", "needs"),
                           ("Fixed the menu", "needs")):
            self.task["progress"] = {"text": text, "set": self.clock - 120_000, "at": self.clock - 120_000}
            self.assertEqual(self.status()[0], want, text)
        # stale (over 30 minutes), set before its turn began, or said by Herdr: no longer counts
        self.task["progress"] = {"text": "Waiting on the GitHub check", "set": self.clock - 40 * 60_000}
        self.assertEqual(self.status()[0], "needs")
        self.task["progress"] = {"text": "Waiting on the GitHub check", "set": self.clock - 700_000}
        self.assertEqual(self.status()[0], "needs")
        self.task["progress"] = {"text": "Waiting on the GitHub check", "set": self.clock - 120_000, "by": "herdr"}
        self.assertEqual(self.status()[0], "needs")
        # a background job of its ended after it said so: it's back, then quiet
        self.task["progress"] = {"text": "Waiting on the GitHub check", "set": self.clock - 120_000}
        self.background(-110_000)
        self.finished(-60_000)
        self.assertEqual(self.status()[0], "needs")

    def test_codex_background_terminal(self):
        self.stamp(-300_000, {"type": "response_item", "payload": {"type": "function_call", "call_id": "c1", "name": "exec_command",
                                                                   "arguments": json.dumps({"cmd": "gh run watch", "yield_time_ms": 1000})}})
        self.stamp(-300_000, {"type": "response_item", "payload": {"type": "function_call_output", "call_id": "c1",
                                                                   "output": "Process running with session ID 42"}})
        self.assertEqual(self.status(), ("working", None, None))
        self.stamp(-100_000, {"type": "response_item", "payload": {"type": "custom_tool_call_output", "call_id": "c2", "output": [
            {"type": "input_text", "text": json.dumps({"chunk_id": "a", "session_id": 42, "exit_code": 0, "output": ""})}]}})
        self.assertEqual(self.status()[:2], ("needs", "reply"))

    def test_the_tasks_panel_gets_it(self):
        """view() marks it (own_work), which news_pass keeps on the task for core/tasks.js place()."""
        import herdr_task.output as output
        self.background(-300_000)

        class S:
            write, loc, prefix = False, {"folder": "/f"}, "X"
            key = ref = lambda self, t: "X-7"
        with self.mock.patch.object(output, "waiting_for", lambda s, t: []), self.mock.patch.object(output, "waiting_ext", lambda t: []):
            v = output.view(S(), self.task, [dict(k, foreground={"name": "claude"}) for k in self.idle])
        self.assertEqual((v["status"], v["own_work"]), ("working", True))


class CodexCodeMode(unittest.TestCase):
    """SHEP-207: Codex 0.163+ code mode runs its commands from a script (one exec call with
    tools.exec_command and tools.write_stdin inside Promise.allSettled). A poll's result drops its
    session id once the command exited, so each result is matched to the session its call polled,
    and a Codex job counts only while its agent's process tree runs something besides the code-mode
    host. The items are a real run's (fixtures/codex-code-mode); the process tree is faked (ps)."""

    setUp = OwnBackgroundWork.setUp
    stamp, status = OwnBackgroundWork.stamp, OwnBackgroundWork.status

    def setUp_ps(self, ps=""):
        """The `ps` output codex_working() reads (the rest of the test's processes: none). Each line "pid ppid
        [+seconds] args", as ps writes it with its start time (lstart): the agent (ppid 1) at 10:00:00, the
        others a minute later unless +seconds says when."""
        from types import SimpleNamespace
        if not hasattr(self, "ps"):
            p = self.mock.patch.object(self.agents, "run", lambda args, **kw: SimpleNamespace(stdout=self.ps), create=True)
            p.start()
            self.addCleanup(p.stop)
        rows = []
        for line in ps.splitlines():
            pid, ppid, rest = line.split(None, 2)
            m = re.match(r"\+(\d+) (.*)", rest)
            after, args = (int(m.group(1)), m.group(2)) if m else (0 if ppid == "1" else 60, rest)
            rows.append(f"{pid} {ppid} Sun Nov 15 10:{after // 60:02d}:{after % 60:02d} 2026 {args}")
        self.ps = "\n".join(rows) + "\n"

    def replay(self, n=None):
        with open(os.path.join(ROOT, "test", "fixtures", "codex-code-mode", "rollout-items.jsonl")) as f:
            items = [json.loads(line) for line in f if line.strip()]
        for i, item in enumerate(items[:n]):
            self.stamp(-300_000 + i * 1000, item)

    def codex(self, ps_pid=100):
        return [{"address": "t1", "status": {"state": "idle"}, "labels": {"herdr.role": "worker"},
                 "foreground": {"pid": ps_pid, "name": "codex"}}]

    def test_each_poll_ends_its_own_session(self):
        self.setUp_ps()
        self.replay(2)  # both commands started: their results carry their session ids
        self.assertEqual(sorted(self.agents.background_jobs(self.log)[0]), ["codex:50495", "codex:69674"])
        self.replay(4)  # the script polls both in one call: "Script running with cell ID 2"
        self.assertEqual(sorted(self.agents.background_jobs(self.log)[0]), ["codex:50495", "codex:69674"])
        self.replay()  # wait on cell 2: alpha's result has no session id (exited), beta still runs
        jobs, ended = self.agents.background_jobs(self.log)
        self.assertEqual(list(jobs), ["codex:50495"])
        self.assertGreater(ended, 0)

    def test_a_result_without_its_id_ends_the_session_its_place_polled(self):
        self.setUp_ps()
        self.stamp(-300_000, {"type": "response_item", "payload": {"type": "custom_tool_call", "call_id": "p1", "name": "exec",
                              "input": "await Promise.allSettled([tools.write_stdin({session_id:7, chars:''}), tools.write_stdin({session_id:8, chars:''})])"}})
        self.stamp(-299_000, {"type": "response_item", "payload": {"type": "function_call_output", "call_id": "p1", "output": [
            {"type": "input_text", "text": "[{\"status\":\"fulfilled\",\"value\":{\"exit_code\":0,\"output\":\"\"}},"
                                         "{\"status\":\"fulfilled\",\"value\":{\"session_id\":8,\"output\":\"\"}}]"}]}})
        self.assertEqual(list(self.agents.background_jobs(self.log)[0]), ["codex:8"])

    def test_a_code_mode_job_with_no_process_is_over(self):
        """The bug: the log still counts beta, but its agent is idle and no command runs under it."""
        self.setUp_ps("100 1 codex --no-daemon\n101 100 /usr/local/lib/codex/codex-code-mode-host\n")
        self.replay(4)
        live = self.codex()
        self.assertEqual(self.status(live)[:2], ("needs", "reply"))
        self.assertFalse(self.agents.own_work(self.task, live, ready=True))

    def test_a_running_command_under_the_agent_is_still_work(self):
        self.setUp_ps("100 1 codex --no-daemon\n101 100 /usr/local/lib/codex/codex-code-mode-host\n"
                      "102 101 /bin/bash -lc sleep 60\n")
        self.replay(4)
        live = self.codex()
        self.assertEqual(self.status(live)[:2], ("working", None))
        self.assertTrue(self.agents.own_work(self.task, live, ready=True))

    def test_an_agent_without_a_pid_keeps_the_log_s_word(self):
        self.setUp_ps()
        self.replay(4)
        self.assertEqual(self.status()[:2], ("working", None))

    def test_the_old_write_stdin_format_still_ends(self):
        self.setUp_ps()
        self.stamp(-300_000, {"type": "response_item", "payload": {"type": "function_call", "call_id": "c1", "name": "exec_command",
                              "arguments": json.dumps({"cmd": "gh run watch"})}})
        self.stamp(-300_000, {"type": "response_item", "payload": {"type": "function_call_output", "call_id": "c1",
                              "output": "Process running with session ID 42"}})
        self.stamp(-200_000, {"type": "response_item", "payload": {"type": "function_call", "call_id": "c2", "name": "write_stdin",
                              "arguments": json.dumps({"session_id": 42, "chars": ""})}})
        self.stamp(-100_000, {"type": "response_item", "payload": {"type": "function_call_output", "call_id": "c2",
                              "output": "Process exited with code 0\nOutput:\nok"}})
        self.assertEqual(self.agents.background_jobs(self.log)[0], {})

    def test_real_grouped_polls_clear_finished_jobs(self):
        """SHEP-218: trimmed real log, including a variable loop and mixed exec/poll results."""
        fixture = os.path.join(ROOT, "test", "fixtures", "codex-code-mode", "grouped-polls.jsonl")
        with open(fixture) as f:
            for i, line in enumerate(f):
                self.stamp(-300_000 + i * 1000, json.loads(line))
        self.assertEqual(self.agents.background_jobs(self.log)[0], {})
        self.task["state"] = "ready"
        self.setUp_ps("100 1 codex\n101 100 codex-code-mode-host\n")
        self.assertEqual(self.status(self.codex())[0], "ready")

    def test_mixed_commands_do_not_end_the_wrong_poll(self):
        running = {"codex:7": 1, "codex:8": 1}
        call = "text(await tools.exec_command({cmd:'true'})); text(await tools.write_stdin({session_id:7}));"
        slots = self.agents._codex_polled(call)
        self.assertEqual(slots, [None, "7"])
        self.agents._codex_output([
            {"text": json.dumps({"exit_code": 0, "output": ""})},
            {"text": json.dumps({"session_id": 7, "exit_code": None, "output": ""})}
        ], slots, {}, running, 2)
        self.assertEqual(sorted(running), ["codex:7", "codex:8"])

    def test_stdout_examples_and_ambiguous_polls_are_not_completion(self):
        running = {"codex:7": 1}
        self.agents._codex_output([{"text": json.dumps({"exit_code": 0, "output":
            'Process running with session ID 99; {"session_id":7,"exit_code":0}'})}],
            [None], {}, running, 2)
        self.assertEqual(running, {"codex:7": 1})
        # Arbitrary expressions are not evaluated or guessed.
        slots = self.agents._codex_polled("text(await tools.write_stdin({session_id:load('id')}));")
        self.agents._codex_output([{"text": '{"exit_code":0}'}], slots, {}, running, 2)
        self.assertEqual(running, {"codex:7": 1})

    def test_partial_and_rejected_batch_keeps_running_jobs(self):
        running = {"codex:7": 1, "codex:8": 1}
        self.agents._codex_output([{"text": '[{"status":"rejected","reason":"timeout"},'
            '{"status":"fulfilled","value":{"exit_code":0}}]'}], ["7", "8"], {}, running, 2)
        self.assertEqual(running, {"codex:7": 1})
        self.agents._codex_output([{"text": '{"exit_code":0}'}], ["7", "8"], {}, running, 2)
        self.assertEqual(running, {"codex:7": 1})
        self.assertEqual(self.agents._codex_polled("tools.write_stdin({session_id:7+1})"), [None])

    def test_codex_working_reads_the_process_tree(self):
        codex = {"foreground": {"pid": 100}}
        self.setUp_ps("100 1 codex\n101 100 codex-code-mode-host\n")
        self.assertFalse(self.agents.codex_working(codex))
        self.setUp_ps("100 1 codex\n101 100 codex-code-mode-host\n102 101 sleep 9\n")
        self.assertTrue(self.agents.codex_working(codex))
        self.assertTrue(self.agents.codex_working({}))  # no pid: its log decides

    def test_its_tool_servers_are_no_job(self):
        """#946/#1022: a Codex worker's MCP servers (its children since it started, as real Codex 0.163 starts
        them) kept finished jobs counting: the task stayed Working after ready. A command it started later still
        counts, and so does one under its code-mode host; a helper an MCP server starts later is the server's."""
        codex = {"foreground": {"pid": 100}}
        self.setUp_ps("100 1 codex --no-daemon\n101 100 +1 python3 tiny_mcp.py\n102 100 +4 codex-code-mode-host\n"
                      "103 101 +300 chrome --headless\n")
        self.assertFalse(self.agents.codex_working(codex))
        self.setUp_ps("100 1 codex --no-daemon\n101 100 +1 python3 tiny_mcp.py\n104 100 +83 sleep 400\n")
        self.assertTrue(self.agents.codex_working(codex))
        self.setUp_ps("100 1 codex --no-daemon\n101 100 +1 python3 tiny_mcp.py\n102 100 +4 codex-code-mode-host\n"
                      "105 102 +90 /bin/bash -lc sleep 60\n")
        self.assertTrue(self.agents.codex_working(codex))
        # its log still says a session is open, but only its tool servers run: over, the task Ready
        self.setUp_ps("100 1 codex --no-daemon\n101 100 +1 python3 tiny_mcp.py\n102 100 +4 codex-code-mode-host\n")
        self.replay(4)
        live = self.codex()
        self.assertFalse(self.agents.own_work(self.task, live, ready=True))


class NoFalseNeedsYou(unittest.TestCase):
    """SHEP-133: no Needs you for a few seconds that moves on by itself. A quiet agent or a problem
    Herdr found needs the person only after a grace (GRACE_MS); asking needs them at once; Herdr's
    own "Working again" is never the reason; a background job started before megabytes of
    screenshots still counts. Real logs in a temp folder; hc is never run."""

    setUp = OwnBackgroundWork.setUp
    stamp, say, background, finished, status = (OwnBackgroundWork.stamp, OwnBackgroundWork.say, OwnBackgroundWork.background,
                                                OwnBackgroundWork.finished, OwnBackgroundWork.status)

    def test_the_rule_is_cores(self):
        """The cases core/tasks.test.js checks place() on (core/grace.cases.json)."""
        with open(os.path.join(ROOT, "core", "grace.cases.json")) as f:
            g = json.load(f)
        self.assertEqual(self.agents.GRACE_MS, 20_000)
        agent = lambda a: {"address": a["address"], "status": {"state": a["status"]}, "turn": a["turn"],
                           "labels": {"herdr.role": a["role"]}, **({"status_ms": a["since"]} if "since" in a else {})}
        held = {}  # #995: the card's request herdr-task reads, as the scheduler keeps it on the task (held_ask)
        with self.mock.patch.object(self.agents, "now", lambda: g["now"]), \
                self.mock.patch.object(self.agents, "held_ask", lambda address: held.get(address)):
            for i, c in enumerate(g["cases"]):
                task = dict(c["task"], id=7)
                held.clear()
                if task.get("held_ask"):
                    held[task["held_ask"]] = {"tool_name": "AskUserQuestion", "tool_input": {}}
                if "log" in c:
                    # SHEP-148: an agent's real state, its session log written as Claude Code writes it
                    log = os.path.join(self.dir, f"case{i}.jsonl")
                    with open(log, "w") as f:
                        f.write("".join(json.dumps(d, ensure_ascii=False, separators=(",", ":")) + "\n" for d in c["log"]))
                    task["agents"] = [dict(a, log=log) for a in task["agents"]]
                live = [agent(a) for a in c["live"]]
                got = self.agents.task_status(task, live)
                self.assertEqual(got[:2], (c["expect"]["status"], c["expect"]["needs"]), c["name"])
                # core reads task.own_work: what herdr-task's scheduler keeps from that same log
                if "own_work" in c["task"]:
                    self.assertEqual(self.agents.own_work(task, live, ready=task["state"] == "ready"), c["task"]["own_work"], c["name"])

    def test_a_question_on_the_card_needs_you_while_it_reads_working(self):
        """#995: a worker sat on its AskUserQuestion card, the task Working (needs None) and then stalled. The card's
        request (ask-hook.sh's file) makes it Needs you, with the question as its reason; one a killed hook left
        behind, older than the hook's 30 minutes, doesn't."""
        req = os.path.join(self.agents.HOME, ".config", "herdr-app", "data", "chat-asks", "req")
        os.makedirs(req, exist_ok=True)
        self.addCleanup(lambda: [os.remove(os.path.join(req, n)) for n in os.listdir(req)])
        p = os.path.join(req, "t1.1799999000.42.json")
        with open(p, "w") as f:
            json.dump({"tool_name": "AskUserQuestion", "tool_input": {"questions": [{"question": "Scope or green?"}]}}, f)
        working = [dict(self.idle[0], status={"state": "working"})]
        os.utime(p, (self.clock / 1000 - 60, self.clock / 1000 - 60))
        self.assertEqual(self.status(working)[:2], ("needs", "asks"))
        self.assertTrue(self.agents.asking(working[0]))
        self.assertEqual(self.agents.ask_reason(self.task, "t1", self.agents.held_ask("t1")), "Scope or green?")
        os.utime(p, (self.clock / 1000 - 32 * 60, self.clock / 1000 - 32 * 60))
        self.assertEqual(self.status(working), ("working", None, None))

    def test_a_quiet_agent_needs_you_once_the_grace_is_over(self):
        self.say(-3_000, "Done with the first part.")
        quiet = lambda ago, st="idle": [dict(self.idle[0], status={"state": st}, status_ms=self.clock - ago)]
        self.assertEqual(self.status(quiet(3_000)), ("working", None, None))
        self.assertEqual(self.status(quiet(19_000)), ("working", None, None))
        self.assertEqual(self.status(quiet(21_000))[:2], ("needs", "reply"))
        # a question or a permission: at once
        self.assertEqual(self.status(quiet(1_000, "blocked"))[:2], ("needs", "asks"))

    def test_herdrs_own_words_are_never_its_reason(self):
        """SHEP-126 read "Needs you · Working again": a background job's notice woke it while Ready
        (back_to_work() set Herdr's line), it said it was still ready and went quiet."""
        self.say(-60_000, "That was an old file search finishing. Nothing changes: the task is still ready.")
        self.task["progress"] = {"text": "Working again", "at": self.clock - 70_000, "set": self.clock - 70_000, "by": "herdr"}
        self.assertIsNone(self.agents.own_line(self.task))
        self.assertEqual(self.agents.last_words(self.task), "Nothing changes: the task is still…")
        # its own line said this turn still is the reason
        self.task["progress"] = {"text": "Waiting for your go on the menu", "at": self.clock - 50_000, "set": self.clock - 50_000}
        self.assertEqual(self.agents.own_line(self.task), "Waiting for your go on the menu")

    def test_a_job_before_megabytes_of_screenshots_still_counts(self):
        """HOME-1 read Needs you while its Monitor ran: 4.5 MB of image results after the Monitor's
        start pushed it out of the 1 MB the log's end was read for."""
        self.background(-300_000)
        image = {"type": "image", "source": {"type": "base64", "data": "A" * 700_000}}
        for i in range(4):
            self.stamp(-200_000 + i, {"type": "user", "message": {"role": "user", "content": [
                {"tool_use_id": f"toolu_r{i}", "type": "tool_result", "content": [image]}]}})
        self.say(-100_000, "Four look clean. Waiting for the rest.")
        self.assertGreater(os.path.getsize(self.log), 2_500_000)
        self.assertEqual(self.status(), ("working", None, None))
        # it ends: quiet with nothing left, Needs you
        self.finished(-50_000)
        self.assertEqual(self.status()[:2], ("needs", "reply"))

    def test_a_long_command_in_the_foreground_is_work(self):
        """HOME-1 read Needs you twice mid-turn: a 50 s and a 110 s Bash running in the foreground,
        Claude Code read idle meanwhile. Its log has the call open: Working. A permission for it
        held, Needs you; done, or open past FG_MAX_MS, quiet as before."""
        held = {}
        p = self.mock.patch.object(self.agents, "held_ask", lambda address: held.get(address))
        p.start()
        self.addCleanup(p.stop)
        self.say(-60_000, "Passes. Finishing all 10, then the gallery.")
        # Claude Code's own compact lines, as its log writes them
        self.lines.append('{"parentUuid":"a","isSidechain":false,"message":{"role":"assistant","content":[{"type":"tool_use",'
                          '"id":"toolu_9","name":"Bash","input":{"command":"./finish.sh"}}]},"type":"assistant","timestamp":"%s"}'
                          % self.iso(-50_000))
        self.write()
        self.assertEqual(self.status(), ("working", None, None))
        self.assertEqual(self.agents.open_tool(self.log)[0], "Bash")
        held["t1"] = {"tool_name": "Bash", "tool_input": {"command": "./finish.sh"}}
        self.assertEqual(self.status()[:2], ("needs", "asks"))  # #995: a permission held on the card asks
        held.clear()
        # its result in: quiet, Needs you
        self.lines.append('{"parentUuid":"b","isSidechain":false,"type":"user","message":{"role":"user","content":[{"tool_use_id":'
                          '"toolu_9","type":"tool_result","content":"done"}]},"timestamp":"%s"}' % self.iso(-10_000))
        self.write()
        self.assertEqual(self.status()[:2], ("needs", "reply"))
        # a subagent's call (its side chain) or a question tool is no work of its own; one open 15 minutes, none
        for line in ('{"isSidechain":true,"message":{"content":[{"type":"tool_use","id":"toolu_a","name":"Bash"}]},"type":"assistant","timestamp":"%s"}' % self.iso(-5_000),
                     '{"isSidechain":false,"message":{"content":[{"type":"tool_use","id":"toolu_b","name":"AskUserQuestion"}]},"type":"assistant","timestamp":"%s"}' % self.iso(-5_000),
                     '{"isSidechain":false,"message":{"content":[{"type":"tool_use","id":"toolu_c","name":"Bash"}]},"type":"assistant","timestamp":"%s"}' % self.iso(-16 * 60_000)):
            self.lines.append(line)
            self.write()
            self.assertEqual(self.status()[:2], ("needs", "reply"), line)
            self.lines.pop()

    def iso(self, ago):
        import datetime
        return datetime.datetime.fromtimestamp((self.clock + ago) / 1000, datetime.timezone.utc).isoformat().replace("+00:00", "Z")

    def write(self):
        with open(self.log, "w") as f:
            f.write("\n".join(self.lines) + "\n")
        self.agents._bg_cache.clear()

    def test_the_log_is_read_as_it_grows(self):
        self.background(-300_000)
        self.assertEqual(list(self.agents.background_jobs(self.log)[0]), ["b1"])
        line = json.dumps({"type": "queue-operation", "operation": "enqueue", "timestamp": "2027-01-15T08:00:00Z",
                           "content": "<task-notification>\n<task-id>b1</task-id>\n<status>completed</status>\n</task-notification>"})
        # half a line still being written: not read yet
        with open(self.log, "a") as f:
            f.write(line[:40])
        self.assertEqual(list(self.agents.background_jobs(self.log)[0]), ["b1"])
        with open(self.log, "a") as f:
            f.write(line[40:] + "\n")
        jobs, ended = self.agents.background_jobs(self.log)
        self.assertEqual((jobs, bool(ended)), ({}, True))
        # a new log in its place (same name): read afresh
        os.remove(self.log)
        with open(self.log, "w") as f:
            f.write("\n".join(self.lines) + "\n")
        self.assertEqual(list(self.agents.background_jobs(self.log)[0]), ["b1"])


class WorkersOwnHelpers(OwnBackgroundWork):
    """SHEP-54: a worker runs its review as an hc child (herdr.task, herdr.role=reviewer, its
    terminal the parent). Never one of the task's agents (no second worker, nothing it says counts as
    the task's status); while it works, its quiet worker is Working; the Tasks panel lists it."""

    def setUp(self):
        super().setUp()
        self.idle = [dict(self.idle[0], labels={"herdr.task": "x#7"})]
        # idle here (SHEP-53's cases, inherited, hold with it), working in each case below
        self.reviewer = {"address": "t2", "parent": "t1", "state": "live", "status": "idle", "agent": "codex",
                         "labels": {"herdr.task": "x#7", "herdr.role": "reviewer", "herdr.agent": "codex"}, "created_ms": 5}
        self.worker = {"address": "t1", "state": "live", "status": "idle", "labels": {"herdr.task": "x#7"}}
        self.hc = {"ls": [self.worker, self.reviewer], "get": {"t2": self.reviewer}}

    def test_never_one_of_the_tasks_agents(self):
        self.reviewer["status"] = "working"
        self.assertEqual([k["address"] for k in self.agents.live_agents("x#7")], ["t1"])
        self.assertEqual([k["address"] for k in self.agents.live_helpers("x#7")], ["t2"])
        # hc ls gives no labels: its parent, the task's own terminal, says so
        self.hc["ls"] = [self.worker, dict(self.reviewer, labels={})]
        self.assertEqual([k["address"] for k in self.agents.live_agents("x#7")], ["t1"])
        self.assertEqual([k["address"] for k in self.agents.live_helpers("x#7")], ["t2"])
        # another machine's: its parent named there
        self.hc["ls"] = [dict(self.worker, address="vm/t1"), dict(self.reviewer, address="vm/t2", labels={})]
        self.assertEqual([k["address"] for k in self.agents.live_helpers("x#7")], ["vm/t2"])
        # one with no parent (an old herdr-task reviewer) stays the task's
        self.hc["ls"] = [self.worker, dict(self.reviewer, parent=None)]
        self.assertEqual([k["address"] for k in self.agents.live_agents("x#7")], ["t1", "t2"])

    def test_its_quiet_worker_is_working_while_it_reviews(self):
        self.reviewer["status"] = "working"
        self.say(-200_000, "Codex reviews it now.")
        self.assertEqual(self.status(), ("working", None, None))
        # a plain question while its reviewer still works: no ask yet (SHEP-148), Working
        self.say(-100_000, "Should I also update the docs?")
        self.assertEqual(self.status(), ("working", None, None))
        # the review over: quiet again
        self.lines[:] = self.lines[:1]
        self.say(-100_000, "Done.")
        self.reviewer["status"] = "idle"
        self.assertEqual(self.status()[:2], ("needs", "reply"))
        # another worker's child doesn't count
        self.reviewer.update(status="working", parent="t9")
        self.assertEqual(self.status()[:2], ("needs", "reply"))

    def test_the_tasks_panel_lists_it(self):
        import herdr_task.output as output
        self.reviewer["status"] = "working"

        class S:
            write, loc, prefix = False, {"folder": "/f"}, "X"
            key = lambda self, t: "x#7"
            ref = lambda self, t: "X-7"
        with self.mock.patch.object(output, "waiting_for", lambda s, t: []), self.mock.patch.object(output, "waiting_ext", lambda t: []), \
                self.mock.patch.object(output, "detail", lambda k: self.hc["get"].get(k["address"], k)):
            v = output.view(S(), self.task, [dict(k, foreground={"name": "claude"}) for k in self.idle])
        self.assertEqual(v["status"], "working")
        self.assertEqual(v["subagents"], [{"address": "t2", "parent": "t1", "role": "reviewer", "agent": "codex", "name": None,
                                           "status": "working", "at": 5}])
        self.assertEqual([x["role"] for x in v["live"]], ["worker"])


class DoneWorktreesGo(unittest.TestCase):
    """SHEP-161: a Done task whose agent was still open when it finished keeps its worktree only until
    its agents are gone; leftovers from before go on the next pass. Never with uncommitted work, never
    a folder a terminal is live in. A throwaway git repo; hc is never run."""

    def setUp(self):
        from unittest import mock
        import shutil
        sys.path.insert(0, BIN)
        import herdr_task.github as github
        import herdr_task.tick as tick
        from herdr_task import worktree_cleanup as cleanup
        self.github, self.tick, self.cleanup = github, tick, cleanup
        self.root = os.path.realpath(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.root, True)
        self.main, wt = os.path.join(self.root, "repo"), os.path.join(self.root, "trees", "repo", "wt")
        self.git(self.root, "init", "-q", "-b", "main", self.main)
        for k, v in (("user.name", "T"), ("user.email", "t@example.com"), ("commit.gpgsign", "false")):
            self.git(self.main, "config", k, v)
        self.git(self.main, "commit", "-q", "--allow-empty", "-m", "base")
        self.git(self.main, "worktree", "add", "-q", "-b", "task/1", wt, "HEAD")
        self.git(wt, "commit", "-q", "--allow-empty", "-m", "reactions")
        self.git(self.main, "merge", "-q", "--ff-only", "task/1")
        origin = os.path.join(self.root, "origin.git")
        self.git(self.root, "init", "-q", "--bare", origin)
        self.git(self.main, "remote", "add", "origin", origin)
        self.git(self.main, "push", "-q", "origin", "main")
        self.clock = github.now() + 100
        self.live, self.others = [], []  # the task's live terminals; every live terminal (hc ls)
        self.store = Store([{"id": 1, "title": "Reactions", "state": "running", "mode": "worktree", "worktree": wt,
                             "branch": "task/1", "base": "main", "merged": True, "agents": [], "own": self.git(wt, "rev-parse", "HEAD")}])
        self.store.loc["folder"] = self.main
        self.task = self.store.data["tasks"][0]
        self.process_cwd = self.root
        real_run = subprocess.run

        def run(args, **kwargs):
            if args[0] == "lsof" and "+D" in args:
                # Open files in the tree: the real lsof, so a test can hold one open.
                return real_run(args, **kwargs)
            if args[0] == "lsof":
                return subprocess.CompletedProcess(args, 0, b"n" + os.fsencode(self.process_cwd) + b"\0", b"")
            return real_run(args, **kwargs)

        live = lambda key: list(self.live)
        for mod, name, value in ((cleanup, "WORKTREES", os.path.join(self.root, "trees")), (cleanup, "AUDIT_END_MS", 0),
                                 (cleanup.subprocess, "run", run), (cleanup, "now", lambda: self.clock),
                                 (github, "now", lambda: self.clock), (tick, "now", lambda: self.clock),
                                 (github, "live_agents", live), (github, "live_helpers", lambda key: []),
                                 (github, "detail", lambda k: k),
                                 (cleanup, "hc_json", lambda *a: {"terminals": self.live + self.others}),
                                 (tick, "live_agents", live), (tick, "detail", lambda k: k),
                                 (tick, "refresh_sessions", lambda *a: None), (tick, "quiet_hc", self.end),
                                 (tick, "reap_task", lambda s, t, why: []),   # SHEP-10's own tests: LaneServersStop
                                 (tick, "store_files", lambda folder=None: ["/f.json"]),
                                 (tick, "read_list", lambda p: {"folder": self.main, "tasks": self.store.data["tasks"]}),
                                 (tick, "locate", lambda f: self.store.loc), (tick, "Store", lambda loc: self.store),
                                 (tick.time, "sleep", lambda n: None)):
            p = mock.patch.object(mod, name, value, create=True)  # create: the test runs on the code before too
            p.start()
            self.addCleanup(p.stop)

    def git(self, cwd, *args):
        return subprocess.run(["git", "-C", cwd, *args], capture_output=True, text=True, check=True).stdout.strip()

    def end(self, verb, k):
        self.live = [x for x in self.live if x is not k]
        return subprocess.CompletedProcess([], 0)

    def agent_open(self):
        self.live = [{"address": "t1", "state": "live", "agent": "claude", "status": "idle", "cwd": self.task["worktree"],
                      "labels": {"herdr.role": "worker"}}]

    def later(self, ms):
        self.clock += ms

    def pass_(self):
        report = {}
        self.tick.end_done_pass(report)
        return report

    def test_its_worktree_goes_once_its_agent_ended(self):
        self.agent_open()
        self.github.finish(self.store, self.task)
        self.assertTrue(os.path.isdir(self.task["worktree"]))  # its agent still open: kept for now
        self.later(self.tick.DONE_GRACE_MS + 1000)
        self.pass_()                                             # the agent ends
        self.assertEqual(self.live, [])
        report = self.pass_()                                    # nothing left of it: its worktree goes
        self.assertFalse(os.path.isdir(self.task["worktree"]))
        self.assertEqual(self.git(self.main, "branch", "--list", "--format=%(refname:short)", "task/1"), "task/1")
        self.assertEqual(report["worktrees_removed"][0]["path"], self.task["worktree"])
        self.assertEqual(self.pass_(), {})                       # then never looked at again

    def test_a_leftover_from_before_goes_on_the_next_pass(self):
        self.task.update(state="done", done_at=self.clock-50, ended_at=self.clock-25)
        self.pass_()
        self.assertFalse(os.path.isdir(self.task["worktree"]))

    def test_uncommitted_work_keeps_it(self):
        self.task.update(state="done", done_at=self.clock-50, ended_at=self.clock-25)
        with open(os.path.join(self.task["worktree"], "a.txt"), "w") as f:
            f.write("x")
        self.git(self.task["worktree"], "add", "a.txt")
        self.pass_()
        self.assertTrue(os.path.isdir(self.task["worktree"]))
        self.assertIn("worktree_kept", self.task)
        self.git(self.task["worktree"], "reset", "-q", "--hard")
        self.pass_()                                             # not looked at again at once
        self.assertTrue(os.path.isdir(self.task["worktree"]))
        self.later(3600000)  # TIDY_AGAIN_MS
        self.pass_()                                             # clean since: it goes
        self.assertFalse(os.path.isdir(self.task["worktree"]))

    def test_cleanup_refusal_is_reported_and_keeps_untracked_files(self):
        self.task.update(state="done", done_at=self.clock-50, ended_at=self.clock-25)
        path = os.path.join(self.task["worktree"], "draft.txt")
        with open(path, "w") as draft:
            draft.write("unfinished")
        report = self.pass_()
        with open(path) as draft:
            self.assertEqual(draft.read(), "unfinished")
        self.assertIn("untracked", report["worktrees_kept"][0]["why"])

    def test_a_green_external_merge_accepts_but_guarded_tidy_keeps_its_draft(self):
        from unittest.mock import patch
        from herdr_task import closeout
        wt = self.task["worktree"]
        path = os.path.join(wt, "draft.txt")
        with open(path, "w") as draft:
            draft.write("unfinished")
        head = self.git(wt, "rev-parse", "HEAD")
        self.task.update(state="ready", head=head, merged=False, pr={"number": 7, "repo": "o/r"})
        merged = {"state": "MERGED", "mergeCommit": {"oid": head}, "headRefOid": head,
                  "statusCheckRollup": [{"name": "CI", "status": "COMPLETED", "conclusion": "SUCCESS"}]}
        report = {"done": []}
        with patch.object(closeout, "read_settings", return_value={"auto_accept_merged_repos": ["o/r"]}), \
                patch.object(self.tick, "pr_view", return_value=merged):
            self.tick.facts(self.store, self.task, report)
        self.assertEqual((self.task["state"], report["done"]), ("done", [1]))
        self.assertIn("untracked", self.task["worktree_kept_why"])
        self.assertEqual(self.git(self.main, "rev-parse", "refs/heads/task/1"), head)
        with open(path) as draft:
            self.assertEqual(draft.read(), "unfinished")

    def test_origin_tip_not_fetched_yet_still_proves_it_saved(self):
        # The task branch was merged and deleted on origin, and origin/main moved on since this
        # clone last fetched: ls-remote names a tip this repo doesn't have yet.
        other = os.path.join(self.root, "other")
        self.git(self.root, "clone", "-q", "-b", "main", os.path.join(self.root, "origin.git"), other)
        for k, v in (("user.name", "T"), ("user.email", "t@example.com"), ("commit.gpgsign", "false")):
            self.git(other, "config", k, v)
        self.git(other, "commit", "-q", "--allow-empty", "-m", "later work")
        self.git(other, "push", "-q", "origin", "HEAD:main")
        tip = self.git(other, "rev-parse", "HEAD")
        self.assertNotEqual(subprocess.run(["git", "-C", self.main, "cat-file", "-e", tip + "^{commit}"]).returncode, 0)
        self.task.update(state="done", done_at=self.clock-50, ended_at=self.clock-25)
        self.assertTrue(self.github.remove_worktree(self.store, self.task), self.task.get("worktree_kept_why"))
        self.assertFalse(os.path.isdir(self.task["worktree"]))
        # Fetched by id only: no remote-tracking ref moved.
        self.assertNotEqual(self.git(self.main, "rev-parse", "refs/remotes/origin/main"), tip)

    def test_preview_does_not_fetch_unfetched_tips(self):
        other = os.path.join(self.root, "other2")
        self.git(self.root, "clone", "-q", "-b", "main", os.path.join(self.root, "origin.git"), other)
        for k, v in (("user.name", "T"), ("user.email", "t@example.com"), ("commit.gpgsign", "false")):
            self.git(other, "config", k, v)
        self.git(other, "commit", "-q", "--allow-empty", "-m", "later work")
        self.git(other, "push", "-q", "origin", "HEAD:main")
        tip = self.git(other, "rev-parse", "HEAD")
        self.task.update(state="done", done_at=self.clock-50, ended_at=self.clock-25)
        row = self.cleanup.finished_worktree(self.store, self.task)
        self.assertEqual(row["decision"], "kept", row)
        self.assertIn("not fetched", row["why"])
        self.assertNotEqual(subprocess.run(["git", "-C", self.main, "cat-file", "-e", tip + "^{commit}"]).returncode, 0)

    def test_an_open_file_in_a_cache_keeps_it(self):
        from pathlib import Path
        self.task.update(state="done", done_at=self.clock-50, ended_at=self.clock-25)
        cache = Path(self.task["worktree"]) / "node_modules"
        cache.mkdir()
        (cache / "held").write_text("x")
        with open(cache / "held") as held:
            self.assertFalse(self.github.remove_worktree(self.store, self.task))
        self.assertTrue(os.path.isdir(self.task["worktree"]))
        self.assertIn("file open", self.task["worktree_kept_why"])

    def test_remote_lane_finish_still_tears_down_the_lane(self):
        from unittest import mock
        import herdr_task.lane as lane
        self.task.update(state="done", done_at=self.clock-50, ended_at=self.clock-25,
                         lane={"machine": "vm-a", "worktree": "/remote/wt"})
        calls = []

        def cleanup(t):
            calls.append(t.get("lane"))
            t.pop("lane", None)
            return True
        with mock.patch.object(lane, "cleanup", cleanup):
            self.assertTrue(self.github.remove_worktree(self.store, self.task), self.task.get("worktree_kept_why"))
        self.assertEqual(calls, [{"machine": "vm-a", "worktree": "/remote/wt"}])
        self.assertFalse(os.path.isdir(self.task["worktree"]))

    def test_remote_lane_teardown_failure_keeps_it(self):
        from unittest import mock
        import herdr_task.lane as lane
        self.task.update(state="done", done_at=self.clock-50, ended_at=self.clock-25,
                         lane={"machine": "vm-a", "worktree": "/remote/wt"})
        with mock.patch.object(lane, "cleanup", lambda t: False):
            self.assertFalse(self.github.remove_worktree(self.store, self.task))
        self.assertIn("remote cleanup", self.task["worktree_kept_why"])
        self.assertTrue(os.path.isdir(self.task["worktree"]))

    def test_unverified_origin_keeps_it(self):
        self.task.update(state="done", done_at=self.clock-50, ended_at=self.clock-25)
        self.git(self.main, "remote", "remove", "origin")
        self.assertFalse(self.github.remove_worktree(self.store, self.task))
        self.assertTrue(os.path.isdir(self.task["worktree"]))
        self.assertIn("git ls-remote", self.task["worktree_kept_why"])

    def test_preview_and_remove_allowed_caches_but_keep_branch(self):
        from pathlib import Path
        self.task.update(state="done", done_at=self.clock-50, ended_at=self.clock-25)
        tree = Path(self.task["worktree"])
        for name in ("target", "node_modules", ".venv", "dist", ".next", ".turbo"):
            (tree / name).mkdir()
            (tree / name / "cache").write_text("regenerable")
        row = self.cleanup.finished_worktree(self.store, self.task)
        self.assertEqual(row["decision"], "would remove", row)
        self.assertEqual(row["caches"], [".next", ".turbo", ".venv", "dist", "node_modules", "target"])
        self.assertTrue((tree / "node_modules/cache").exists())
        self.assertGreater(row["bytes"], 0)
        self.assertEqual(self.pass_()["worktrees_removed"][0]["caches"], row["caches"])
        self.assertFalse(tree.exists())
        self.assertEqual(self.git(self.main, "rev-parse", "refs/heads/task/1"), self.task["own"])

    def test_mount_appearing_during_preflight_keeps_worktree(self):
        from pathlib import Path
        from unittest.mock import patch
        self.task.update(state="done", done_at=self.clock-50, ended_at=self.clock-25)
        tree = Path(self.task["worktree"])
        (tree / "dist").mkdir()
        (tree / "dist" / "output").write_text("keep")
        with patch.object(self.cleanup, "mounted_below", side_effect=[False, True]):
            row = self.cleanup.finished_worktree(self.store, self.task, apply=True)
        self.assertIn("mount", row["why"])
        self.assertTrue((tree / "dist" / "output").exists())

    def test_linux_mount_table_detects_same_device_mount_with_spaces(self):
        from pathlib import Path
        from unittest.mock import mock_open, patch
        mount = r"98 60 8:1 /elsewhere /repo/build\040tree/dist rw - ext4 /dev/sda1 rw"
        with patch.object(self.cleanup.sys, "platform", "linux"), \
                patch.object(self.cleanup, "open", mock_open(read_data=mount), create=True):
            self.assertTrue(self.cleanup.mounted_below(Path("/repo/build tree")))
            self.assertFalse(self.cleanup.mounted_below(Path("/repo/build")))

    def test_protected_worktrees_and_lanes_are_never_removed(self):
        from unittest.mock import patch
        tree = self.task["worktree"]
        self.task.update(state="done", done_at=self.clock-50, ended_at=self.clock-25)
        for ref in ("VE-12", "lue-t-audit", "vox/t1qs", "vox/t1rq", "vox/t1rr", "vox/t1rt", "vox/t1s1"):
            with patch.object(self.store, "ref", return_value=ref):
                row = self.cleanup.finished_worktree(self.store, self.task, apply=True)
            self.assertEqual(row["decision"], "kept", row)
            self.assertIn("protected", row["why"])
        for state in ("running", "blocked"):
            self.task["state"] = state
            self.assertEqual(self.cleanup.finished_worktree(self.store, self.task, apply=True)["decision"], "kept")
        self.assertTrue(os.path.isdir(tree))

    def test_process_folder_or_task_label_keeps_tree(self):
        self.task.update(state="done", done_at=self.clock-50, ended_at=self.clock-25)
        self.process_cwd = self.task["worktree"]
        self.assertIn("live process", self.cleanup.finished_worktree(self.store, self.task)["why"])
        self.process_cwd = self.root
        self.others = [{"address": "t9", "state": "live", "cwd": self.main,
                        "labels": {"herdr.task": self.store.key(self.task)}}]
        self.assertIn("live terminal", self.cleanup.finished_worktree(self.store, self.task)["why"])

    def test_new_commits_after_the_merge_keep_it(self):
        self.task.update(state="done", done_at=self.clock-50, ended_at=self.clock-25)
        self.git(self.task["worktree"], "commit", "-q", "--allow-empty", "-m", "after the merge")
        self.pass_()
        self.assertTrue(os.path.isdir(self.task["worktree"]))
        self.assertEqual(self.git(self.main, "branch", "--list", "--format=%(refname:short)", "task/1"), "task/1")

    def test_a_terminal_in_it_keeps_it(self):
        self.task.update(state="done", done_at=self.clock-50, ended_at=self.clock-25)
        self.others = [{"address": "t9", "state": "live", "cwd": os.path.join(self.task["worktree"], "web")}]
        self.pass_()
        self.assertTrue(os.path.isdir(self.task["worktree"]))
        self.others = [{"address": "t9", "state": "live", "cwd": self.task["worktree"] + "-other"}]
        self.later(3600000)  # TIDY_AGAIN_MS
        self.pass_()
        self.assertFalse(os.path.isdir(self.task["worktree"]))

    def test_done_by_hand_unmerged_keeps_it(self):
        self.git(self.main, "reset", "-q", "--hard", "HEAD~1")  # its work never merged
        self.task.update(state="done", done_at=self.clock-50, ended_at=self.clock-25, merged=False)
        self.pass_()
        self.assertTrue(os.path.isdir(self.task["worktree"]))
        self.assertEqual(self.git(self.main, "branch", "--list", "--format=%(refname:short)", "task/1"), "task/1")

    def auto_merge(self, status):
        """The tick's auto-merge of a Ready task whose pull request GitHub merged: merge_now() with its
        agent at the given status (SHEP-188). Nothing but GitHub and git is stubbed."""
        from unittest import mock
        import herdr_task.commands as commands
        wt = self.task["worktree"]
        self.live = [{"address": "t1", "state": "live", "agent": "claude", "status": status, "cwd": wt,
                      "labels": {"herdr.role": "worker"}}]
        self.task.update(state="ready", merged=False, auto_merge="checks", pr={"number": 5, "repo": "o/r"})
        merged = {"state": "MERGED", "mergeCommit": {"oid": "f00"}}
        for name, value in (("pr_view", lambda t: merged), ("note_checks", lambda s, t, v: None),
                            ("watch_main", lambda *a: None), ("update_main", lambda *a: None)):
            p = mock.patch.object(commands, name, value)
            p.start()
            self.addCleanup(p.stop)
        self.assertIsNone(commands.merge_now(self.store, self.task))
        self.assertEqual(self.task["state"], "done")
        return os.path.isdir(wt)

    def test_an_auto_merge_keeps_the_folder_while_its_agent_is_mid_turn(self):
        self.assertTrue(self.auto_merge("working"))              # its turn after ready: not pulled out
        self.live = []                                           # its agent ended (end_done after the grace)
        self.later(self.tick.DONE_GRACE_MS + 1000)
        self.pass_()
        self.assertFalse(os.path.isdir(self.task["worktree"]))   # then its worktree goes

    def test_an_auto_merge_while_its_agent_asks_keeps_the_folder(self):
        self.assertTrue(self.auto_merge("blocked"))

    def test_an_auto_merge_keeps_the_folder_while_its_agent_is_idle_but_live(self):
        self.assertTrue(self.auto_merge("idle"))


class NewWorktrees(unittest.TestCase):
    """SHEP-74: a new task's worktree starts from its base fetched first (#574), on its own branch
    name or its folder's Branch names pattern (#570). Throwaway repos (a bare origin and a clone)
    and a throwaway settings file; hc and gh are never run."""

    def setUp(self):
        from unittest import mock
        import shutil
        sys.path.insert(0, BIN)
        import herdr_task.launch as launch
        import herdr_task.settings as settings
        from herdr_task.base import Fail
        self.launch, self.settings, self.Fail = launch, settings, Fail
        self.root = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.root, True)
        self.origin, self.main, self.other = (os.path.join(self.root, x) for x in ("origin.git", "repo", "other"))
        self.git(self.root, "init", "-q", "--bare", "-b", "main", self.origin)
        self.git(self.root, "clone", "-q", self.origin, self.main)
        self.commit(self.main, "first")
        self.git(self.main, "push", "-q", "origin", "main")
        self.git(self.root, "clone", "-q", self.origin, self.other)
        self.settings_file = os.path.join(self.root, "shepherdr.json")
        for mod, name, value in ((launch, "WORKTREES", os.path.join(self.root, "wt")), (settings, "SETTINGS", self.settings_file)):
            p = mock.patch.object(mod, name, value)
            p.start()
            self.addCleanup(p.stop)
        self.store = Store([])
        self.store.loc["folder"] = self.main

    def git(self, cwd, *args):
        return subprocess.run(["git", "-C", cwd, *args], capture_output=True, text=True, check=True).stdout.strip()

    def commit(self, cwd, words):
        self.git(cwd, "-c", "user.name=T", "-c", "user.email=t@example.com", "-c", "commit.gpgsign=false",
                 "commit", "-q", "--allow-empty", "-m", words)
        return self.git(cwd, "rev-parse", "HEAD")

    def task(self, title="Check base", **kw):
        t = {"id": len(self.store.data["tasks"]) + 1, "title": title, "mode": "worktree", "state": "todo", **kw}
        self.store.data["tasks"].append(t)
        return t

    def new_worktree(self, t=None):
        t = t or self.task()
        return t, self.launch.folder_for(self.store, t)

    def test_starts_from_the_remote_base_when_the_folder_is_behind(self):
        theirs = self.commit(self.other, "merged on GitHub")
        self.git(self.other, "push", "-q", "origin", "main")
        before = self.git(self.main, "rev-parse", "main")
        t, path = self.new_worktree()
        self.assertEqual(self.git(path, "rev-parse", "HEAD"), theirs)
        self.assertEqual(t["start"], theirs)
        self.assertEqual(t["base"], "main")
        self.assertEqual(self.git(self.main, "rev-parse", "main"), before)  # the folder's own checkout stays as it was
        # no upstream: the task's branch never tracks origin/main
        self.assertEqual(subprocess.run(["git", "-C", path, "rev-parse", "--abbrev-ref", "@{u}"], capture_output=True).returncode, 128)

    def test_keeps_the_local_base_when_it_has_work_of_its_own(self):
        mine = self.commit(self.main, "merged here, not pushed")
        _, path = self.new_worktree()
        self.assertEqual(self.git(path, "rev-parse", "HEAD"), mine)

    def test_offline_starts_from_the_local_base(self):
        self.git(self.main, "remote", "set-url", "origin", os.path.join(self.root, "gone.git"))
        here = self.git(self.main, "rev-parse", "main")
        _, path = self.new_worktree()
        self.assertEqual(self.git(path, "rev-parse", "HEAD"), here)

    def test_default_branch_name_stays(self):
        t, _ = self.new_worktree(self.task("Fix the login page"))
        self.assertEqual(t["branch"], "task/1-fix-the-login-page")

    def write_settings(self, d):
        with open(self.settings_file, "w") as f:
            json.dump(d, f)

    def test_the_folders_pattern(self):
        self.write_settings({"everywhere": {"tasks": {"branch": "feat/{key}-{slug}"}},
                             "spaces": {"sp1": {"folder": self.main, "tasks": {"branch": "{key}"}}}})
        t, path = self.new_worktree(self.task("Fix login"))
        self.assertEqual(t["branch"], "SHEP-1")
        self.assertEqual(self.git(path, "rev-parse", "--abbrev-ref", "HEAD"), "SHEP-1")
        self.write_settings({"everywhere": {"tasks": {"branch": "feat/{key}-{slug}"}}})
        self.assertEqual(self.new_worktree(self.task("Fix login"))[0]["branch"], "feat/SHEP-2-fix-login")
        # one that can't be used (no {n} or {key}: every task would share it) falls back to the default
        self.write_settings({"everywhere": {"tasks": {"branch": "feat/{slug}"}}})
        self.assertEqual(self.new_worktree(self.task("Fix login"))[0]["branch"], "task/3-fix-login")

    def test_pattern_problems(self):
        problem = self.settings.branch_pattern_problem
        for ok in ("", "task/{n}-{slug}", "{key}", "users/me/{key}-{slug}"):
            self.assertIsNone(problem(ok), ok)
        for bad in ("feat/{slug}", "x/{n}/{bad}", "{n} x", "-{n}", "a..{n}", "{key}.lock"):
            self.assertIsNotNone(problem(bad), bad)

    def test_an_exact_branch(self):
        t = self.task("Fix login")
        self.launch.set_branch(self.store, t, "ABC-2137")
        _, path = self.new_worktree(t)
        self.assertEqual(t["branch"], "ABC-2137")
        self.assertEqual(self.git(path, "rev-parse", "--abbrev-ref", "HEAD"), "ABC-2137")
        self.assertTrue(path.endswith("/ABC-2137"))
        self.launch.set_branch(self.store, t, "ABC-2137")  # the same again: nothing to do
        with self.assertRaisesRegex(self.Fail, "can't change now"):
            self.launch.set_branch(self.store, t, "ABC-1")

    def test_an_exact_branch_is_refused_when_taken_or_invalid(self):
        set_branch, t = self.launch.set_branch, self.task()
        for bad in ("two words", "a..b", "-x", "x.lock"):
            with self.assertRaisesRegex(self.Fail, "isn't a valid branch name"):
                set_branch(self.store, t, bad)
        self.git(self.main, "branch", "here-already")
        with self.assertRaisesRegex(self.Fail, "already here"):
            set_branch(self.store, t, "here-already")
        self.git(self.other, "push", "-q", "origin", "HEAD:refs/heads/ABC-1")  # pushed by someone else, never fetched here
        with self.assertRaisesRegex(self.Fail, "origin already has"):
            set_branch(self.store, t, "ABC-1")
        set_branch(self.store, self.task(), "ABC-2")
        with self.assertRaisesRegex(self.Fail, "SHEP-2 already uses it"):
            set_branch(self.store, t, "ABC-2")
        self.assertNotIn("branch", t)
        set_branch(self.store, t, "ABC-3")
        set_branch(self.store, t, "")  # back to the pattern
        self.assertNotIn("branch", t)
        with self.assertRaisesRegex(self.Fail, "in a worktree"):
            set_branch(self.store, self.task(mode="here"), "ABC-4")


class PiLanes(unittest.TestCase):
    """SHEP-2: Pi lanes on another machine. The placement rule, --set machine, the bundle another machine
    runs (kinds.json inside), the lane's calls (only its own verbs run here) and the branch's round trip
    there and back, with real throwaway repos; hc is never run."""

    def setUp(self):
        from unittest import mock
        import shutil
        sys.path.insert(0, BIN)
        import herdr_task.lane as lane
        import herdr_task.settings as settings
        from herdr_task.base import Fail
        self.lane, self.settings, self.Fail, self.mock = lane, settings, Fail, mock
        self.root = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.root, True)

    def test_placement(self):
        place = self.lane.placement
        on = ["dl360"]
        cases = [
            ((None, "", "pi", "worktree", on, "mac"), (None, None)),
            ((None, "dl360", "pi", "worktree", on, "mac"), ("dl360", None)),
            (("here", "dl360", "pi", "worktree", on, "mac"), (None, None)),
            (("local", "dl360", "pi", "worktree", on, "mac"), (None, None)),
            (("other", "dl360", "pi", "worktree", ["dl360", "other"], "mac"), ("other", None)),
            ((None, "dl360", "pii", "worktree", on, "mac"), (None, None)),
            ((None, "dl360", "claude", "worktree", on, "mac"), (None, None)),
            (("dl360", "", "claude", "worktree", on, "mac"), (None, "Only Pi lanes run on dl360: started on this machine.")),
            ((None, "dl360", "pi", "here", on, "mac"), (None, "Only a worktree task runs on dl360: started on this machine.")),
            ((None, "dl360", "pi", "worktree", [], "mac"), (None, "dl360 is unreachable: started on this machine.")),
            ((None, "mac", "pi", "worktree", ["mac"], "mac"), (None, None)),
        ]
        for args, want in cases:
            self.assertEqual(place(*args), want, args)

    def test_set_machine(self):
        t = {}
        self.settings.set_task(t, "machine", "here")
        self.assertEqual(t["set"], {"machine": "here"})
        self.settings.set_task(t, "machine", "lue-dl360-worker-01")
        self.assertEqual(t["set"], {"machine": "lue-dl360-worker-01"})
        with self.assertRaises(self.Fail):
            self.settings.set_task(t, "machine", "a b; rm")
        self.settings.set_task(t, "machine", "")
        self.assertNotIn("set", t)

    def test_remote_lane_settings_render_in_the_starting_brief(self):
        task = {"mode": "worktree", "lane": {"machine": "dl360"}}
        with self.mock.patch.object(self.settings, "SETTINGS", os.path.join(self.root, "settings.json")):
            block = self.settings.settings_block(Store([]), task, argv=["pi"], live=True)
        self.assertIn("- Review: off (reviewer sign-ins stay on the main machine)", block)
        self.assertIn("- Machine: dl360", block)

    def test_the_bundle_reads_its_kinds(self):
        from herdr_task.base import bundle
        path = os.path.join(self.root, "herdr-task")
        with open(path, "wb") as f:
            f.write(bundle())
        code = "import sys; sys.path.insert(0, sys.argv[1]); from herdr_task.kinds import kinds; print('pi' in kinds())"
        p = subprocess.run([sys.executable, "-c", code, path], capture_output=True, text=True)
        self.assertEqual(p.stdout.strip(), "True", p.stderr)
        p = subprocess.run([sys.executable, path, "--version"], capture_output=True, text=True)
        self.assertEqual(p.returncode, 0, p.stderr)

    def answered(self, argv):
        """serve() for one call whose request reads argv: (what it wrote back, the commands it ran here)."""
        ran, wrote = [], []
        nonce = "ab" * 16

        def sub_run(cmd, **kw):
            (wrote if cmd[:2] == ["hc", "exec"] else ran).append((cmd, kw))
            return subprocess.CompletedProcess(cmd, 0, "done\n", "")
        patches = [("hc_json", lambda *a: {"labels": {self.lane.CALL: nonce}}), ("STORE", self.root),
                   ("owner", lambda address: ({"folder": "/x", "prefix": "SHEP"}, {"id": 2})),
                   ("run", lambda cmd, **kw: subprocess.CompletedProcess(cmd, 0, json.dumps({"argv": argv}), ""))]
        for name, value in patches:
            p = self.mock.patch.object(self.lane, name, value)
            p.start()
            self.addCleanup(p.stop)
        with self.mock.patch.object(self.lane.subprocess, "run", sub_run):
            self.lane.serve("dl360/t4")
            self.assertFalse(self.lane.serve("dl360/t4"))  # once per call
        return json.loads(wrote[0][1]["input"]), ran

    def test_a_lane_runs_only_its_own_verbs_here(self):
        out, ran = self.answered(["add", "something"])
        self.assertEqual((out["code"], ran), (1, []))

    def test_a_lane_call_runs_here_as_its_terminal(self):
        out, ran = self.answered(["status", "SHEP-2", "--folder", "/x", "Working", "--left", "5m"])
        self.assertEqual(out, {"code": 0, "out": "done\n", "err": ""})
        cmd, kw = ran[0]
        self.assertEqual(cmd[2:], ["status", "SHEP-2", "Working", "--left", "5m", "--folder", "/x"])
        self.assertEqual(kw["env"]["HC_TERMINAL_ID"], "dl360/t4")
        self.assertNotIn("HERDR_TASK_LANE", kw["env"])

    def test_a_lane_cannot_target_another_task_or_folder(self):
        data, task = {"folder": "/x", "prefix": "SHEP"}, {"id": 2}
        for argv in (["ready", "SHEP-3"], ["show", "OTHER-2"],
                     ["status", "SHEP-2", "--folder=/client"],
                     ["status", "SHEP-2", "--folder", "/x", "--folder", "/client"]):
            with self.subTest(argv=argv), self.assertRaises(self.Fail):
                self.lane.scoped_argv(argv, data, task)
        self.assertEqual(self.lane.scoped_argv(["list", "--all"], data, task),
                         ["show", "2", "--folder", "/x"])
        self.assertEqual(self.lane.scoped_argv(["tell-assistant", "space", "hello"], data, task),
                         ["tell-assistant", "space", "hello"])

    def test_only_the_current_lane_terminal_owns_the_task(self):
        import herdr_task.store as store
        task = {"id": 2, "state": "running", "lane": {"machine": "dl360"},
                "agents": [{"address": "dl360/t3"}, {"address": "dl360/t4"}]}
        with self.mock.patch.object(store, "store_files", return_value=["x"]), \
                self.mock.patch.object(store, "read_list", return_value={"folder": "/x", "tasks": [task]}):
            self.assertEqual(self.lane.owner("dl360/t4")[1], task)
            with self.assertRaises(self.Fail):
                self.lane.owner("dl360/t3")

    def test_switching_agent_or_pinning_here_leaves_the_lane(self):
        import herdr_task.machines as machines
        for kind, machine in (("claude", None), ("codex", None), ("pi", "here")):
            task = {"lane": {"machine": "dl360"}, "set": {"machine": machine}}
            store = Store([])
            with self.subTest(kind=kind, machine=machine), \
                    self.mock.patch.object(self.lane, "place", return_value=(None, None)), \
                    self.mock.patch.object(machines, "connected_machines", return_value=[{"name": "dl360", "state": "connected"}]), \
                    self.mock.patch.object(self.lane, "pull") as pull:
                self.lane.reconcile(store, task, kind)
                pull.assert_called_once_with(store, task)
                self.assertNotIn("lane", task)

    def test_resuming_a_local_pi_session_does_not_move_it(self):
        import herdr_task.commands as commands
        task = {"agents": [{"agent": "pi", "argv": ["pi"], "at": 1,
                            "session": "/mac/session.jsonl"}]}
        store = Store([])
        with self.mock.patch.object(commands, "unarchive"), \
                self.mock.patch.object(commands, "parent_for", return_value="coordinator"), \
                self.mock.patch.object(commands, "folder_for", return_value="/mac/wt"), \
                self.mock.patch.object(commands, "launch", return_value={"address": "t4"}) as launch, \
                self.mock.patch.object(self.lane, "place", return_value=("dl360", None)) as place, \
                self.mock.patch.object(self.lane, "prepare") as prepare:
            _, resumed = commands.start_again(store, task, "space")
        self.assertTrue(resumed)
        place.assert_not_called()
        prepare.assert_not_called()
        self.assertNotIn("lane", task)
        self.assertEqual(launch.call_args.kwargs["resume"], ["pi", "--session", "/mac/session.jsonl"])

    def test_restarting_a_lane_keeps_its_machine_when_the_default_changes(self):
        import herdr_task.machines as machines
        task = {"lane": {"machine": "dl360"}}
        with self.mock.patch.object(self.lane, "place", return_value=("another", None)), \
                self.mock.patch.object(machines, "connected_machines", return_value=[{"name": "dl360", "state": "connected"}]), \
                self.mock.patch.object(self.lane, "prepare") as prepare, \
                self.mock.patch.object(self.lane, "pull") as pull:
            self.lane.reconcile(Store([]), task, "pi")
        self.assertEqual(task["lane"]["machine"], "dl360")
        prepare.assert_not_called()
        pull.assert_not_called()

    def test_leaving_a_lane_starts_a_handoff_not_a_remote_session_path(self):
        import herdr_task.commands as commands
        import herdr_task.machines as machines
        task = {"set": {"machine": "here"}, "lane": {"machine": "dl360"},
                "agents": [{"agent": "pi", "argv": ["pi"], "at": 1,
                            "address": "dl360/t3", "session": "/remote/session.jsonl"}]}
        with self.mock.patch.object(commands, "unarchive"), \
                self.mock.patch.object(commands, "parent_for", return_value="coordinator"), \
                self.mock.patch.object(commands, "handoff", return_value="Continue here"), \
                self.mock.patch.object(commands, "launch", return_value={"address": "t4"}) as launch, \
                self.mock.patch.object(self.lane, "place", return_value=(None, None)), \
                self.mock.patch.object(machines, "connected_machines", return_value=[{"name": "dl360", "state": "connected"}]), \
                self.mock.patch.object(self.lane, "pull"):
            _, resumed = commands.start_again(Store([]), task, "space")
        self.assertFalse(resumed)
        self.assertNotIn("resume", launch.call_args.kwargs)
        self.assertNotIn("lane", task)

    def test_a_failed_request_read_can_be_retried(self):
        nonce = "cd" * 16
        with self.mock.patch.object(self.lane, "STORE", self.root), \
                self.mock.patch.object(self.lane, "hc_json", return_value={"labels": {self.lane.CALL: nonce}}), \
                self.mock.patch.object(self.lane, "run", side_effect=[
                    subprocess.CompletedProcess([], 1, "", "link down"),
                    subprocess.CompletedProcess([], 0, '{"argv":["add"]}', "")]), \
                self.mock.patch.object(self.lane.subprocess, "run", return_value=subprocess.CompletedProcess([], 0)):
            self.assertFalse(self.lane.serve("dl360/t4"))
            self.assertTrue(self.lane.serve("dl360/t4"))
            self.assertFalse(self.lane.serve("dl360/t4"))

    def test_forward_locks_are_per_terminal(self):
        with self.mock.patch.object(self.lane, "CALLS", self.root), \
                self.mock.patch.object(self.lane, "_forward", return_value=0):
            for terminal in ("t3", "t4", "t3"):
                with self.mock.patch.dict(os.environ, {"HC_TERMINAL_ID": terminal}):
                    self.lane.forward(["show", "2"])
        self.assertEqual(len(os.listdir(self.root)), 2)

    def test_lane_browser_command_uses_the_remote_home(self):
        import herdr_task.browsers as browsers
        with self.mock.patch.object(browsers, "browser_path", return_value="/mac/bin/herdr-browser"):
            self.assertIn("/home/luke/.local/bin/herdr-browser", browsers.browser_line("/home/luke"))
            self.assertNotIn("/mac/", browsers.browser_line("/home/luke"))

    def test_offline_switch_keeps_remote_recovery_information(self):
        import herdr_task.machines as machines
        task = {"lane": {"machine": "dl360", "worktree": "/remote/wt", "synced": "abc"}}
        with self.mock.patch.object(self.lane, "place", return_value=(None, "offline")), \
                self.mock.patch.object(machines, "connected_machines", return_value=[]):
            self.lane.reconcile(Store([]), task, "pi")
        self.assertNotIn("lane", task)
        self.assertEqual(task["parked_lanes"][0]["synced"], "abc")
        self.assertIn("last sync", task["progress"]["text"])

    def test_ended_lane_calls_are_still_served(self):
        import herdr_task.tick as tick
        task = {"state": "running", "lane": {"machine": "dl360"},
                "agents": [{"address": "dl360/t4", "ended": 1}]}
        with self.mock.patch.object(tick, "store_files", return_value=["x"]), \
                self.mock.patch.object(tick, "read_list", return_value={"tasks": [task]}), \
                self.mock.patch.object(tick, "serve") as serve:
            tick.lane_pass()
            serve.assert_called_once_with("dl360/t4")

    def test_a_link_drop_does_not_end_the_remote_tracker(self):
        import herdr_task.automations as automations
        from types import SimpleNamespace
        store = Store([])
        task = {"agents": [{"address": "dl360/t4", "at": 1}]}
        store.find = lambda ref: task
        class OpenStore:
            def __enter__(self):
                return store
            def __exit__(self, *args):
                pass
        with self.mock.patch.object(automations, "Store", return_value=OpenStore()), \
                self.mock.patch.object(automations, "locate", return_value={}), \
                self.mock.patch.object(automations, "hc_json", side_effect=[None, {"state": "ended"}]), \
                self.mock.patch.object(automations.time, "sleep"):
            automations.cmd_track(SimpleNamespace(folder="/x", id="2", address="dl360/t4"))
        self.assertIn("ended", task["agents"][0])

    def test_lane_artifacts_publish_on_the_host_with_the_owner_identity(self):
        recipe = base64.b64encode(b'{"recipe":1,"blocks":[]}').decode()
        data, task = {"folder": "/x", "prefix": "SHEP"}, {"id": 2}
        import herdr_task.proof as proof
        calls = []
        def publish(command, **kwargs):
            calls.append(command)
            with open(os.path.join(command[2], "recipe.json")) as source:
                self.assertEqual(json.load(source), {"recipe": 1, "blocks": []})
            return subprocess.CompletedProcess(command, 0, "proof-id\n", "")
        with self.mock.patch.object(proof, "artifacts_of", return_value=[]), \
                self.mock.patch.object(self.lane.subprocess, "run", publish):
            result = self.lane.artifact_call(["publish", ".", "--title", "Proof"], {"recipe.json": recipe}, data, task, {})
            self.assertEqual(result["code"], 0)
            self.assertEqual(calls[0][-4:], ["--task", "SHEP-2", "--folder", "/x"])
            with self.assertRaises(self.Fail):
                self.lane.artifact_call(["publish", "."], {"recipe.json": recipe, "../outside": recipe}, data, task, {})
            for argv in (["update", "other-proof", "."], ["publish", ".", "--ta", "OTHER-1"], ["show", "other-proof"]):
                with self.subTest(argv=argv), self.assertRaises(self.Fail):
                    self.lane.artifact_call(argv, {"recipe.json": recipe}, data, task, {})

    def git(self, cwd, *args):
        return subprocess.run(["git", "-C", cwd, *args], capture_output=True, text=True, check=True).stdout.strip()

    def commit(self, cwd, words):
        self.git(cwd, "-c", "user.name=T", "-c", "user.email=t@example.com", "-c", "commit.gpgsign=false",
                 "commit", "-q", "--allow-empty", "-m", words)
        return self.git(cwd, "rev-parse", "HEAD")

    def test_a_lane_name_is_unique_on_its_machine(self):
        """hc run --on refuses a name live on that machine; a bare hc get only looks here."""
        import herdr_task.launch as launch
        asked = []
        live = {"dl360/slp-4-x": {"state": "live"}}
        s = Store([])
        s.ref = lambda t: "SLP-4"
        with self.mock.patch.object(launch, "hc_json", lambda *a: asked.append(a[1]) or live.get(a[1])):
            self.assertEqual(launch.agent_name(s, {"title": "x"}, machine="dl360"), "slp-4-x-2")
            self.assertEqual(launch.agent_name(s, {"title": "x"}), "slp-4-x")
        self.assertEqual(asked, ["dl360/slp-4-x", "dl360/slp-4-x-2", "slp-4-x"])

    def test_launch_uses_remote_worktree_but_keeps_coordinator_labels(self):
        import contextlib
        import herdr_task.launch as launch
        task = {"title": "x", "agents": [], "lane": {"machine": "dl360", "worktree": "/remote/wt"}}
        store = Store([])
        store.key = lambda task: "store#2"
        with contextlib.ExitStack() as stack:
            for name, value in (("folder_for", "/mac/wt"), ("own_argv", ["pi"]),
                                ("coordinator_tab", "tab"), ("agent_name", "lane"), ("track", None)):
                stack.enter_context(self.mock.patch.object(launch, name, return_value=value))
            stack.enter_context(self.mock.patch.object(self.lane, "remote_argv", side_effect=lambda lane, cmd, env: cmd))
            run = stack.enter_context(self.mock.patch.object(launch, "run", return_value=
                subprocess.CompletedProcess([], 0, '{"address":"dl360/t4"}', "")))
            agent = launch.launch(store, task, ["pi"], "space", parent="mac-coordinator")
        command = run.call_args.args[0]
        self.assertEqual(command[command.index("--on") + 1], "dl360")
        self.assertEqual(command[command.index("--cwd") + 1], "/remote/wt")
        self.assertIn("herdr.coordinator=tab", command)
        self.assertIn("herdr.task=store#2", command)
        self.assertNotIn("--parent", command)
        self.assertEqual(agent["parent"], "mac-coordinator")

    def test_a_lane_mirror_origin_is_https_for_github(self):
        """GitHub SSH remotes become HTTPS there; HTTPS stays; a local path gives no origin."""
        u = self.lane.origin_url
        self.assertEqual(u("git@github.com:acme/widgets.git"), "https://github.com/acme/widgets.git")
        self.assertEqual(u("ssh://git@github.com/acme/widgets"), "https://github.com/acme/widgets.git")
        self.assertEqual(u("https://github.com/acme/widgets.git"), "https://github.com/acme/widgets.git")
        self.assertIsNone(u("/Users/someone/repo"))
        self.assertIsNone(u(""))

    def test_the_branch_goes_there_and_its_commits_come_back(self):
        """prepare() gives the other machine (a throwaway home) the branch, ready's pull() brings its commits back."""
        import shutil
        there = os.path.join(self.root, "there")
        os.makedirs(there)
        main, wt = os.path.join(self.root, "repo"), os.path.join(self.root, "wt")
        self.git(self.root, "init", "-q", "-b", "main", main)
        self.git(main, "remote", "add", "origin", "git@github.com:acme/widgets.git")
        self.commit(main, "first")
        self.git(main, "worktree", "add", "-q", "-b", "task/1-x", wt)
        start = self.commit(wt, "started here")

        real = subprocess.run

        def remote(machine, script, payload, timeout=120):
            self.assertLess(len(json.dumps(payload)), 8 * 1024 * 1024)
            p = real([sys.executable, "-c", script], input=json.dumps(payload), capture_output=True, text=True,
                               env={**os.environ, "HOME": there}, check=True)
            self.assertLess(len(p.stdout), 8 * 1024 * 1024)
            return json.loads(p.stdout.strip().splitlines()[-1])

        def write_there(cmd, stdin=None, input=None, **kw):
            if cmd[:3] != ["hc", "file", "write"]:
                return real(cmd, stdin=stdin, input=input, **kw)
            if stdin is not None:
                self.assertLess(os.fstat(stdin.fileno()).st_size, 8 * 1024 * 1024)
            os.makedirs(os.path.dirname(os.path.join(there, cmd[-1])), exist_ok=True)
            with open(os.path.join(there, cmd[-1]), "wb") as f:
                f.write(input) if input is not None else shutil.copyfileobj(stdin, f)
            return subprocess.CompletedProcess(cmd, 0, b"", b"")
        for name, value in (("remote_python", remote), ("guard", lambda a: None)):
            p = self.mock.patch.object(self.lane, name, value)
            p.start()
            self.addCleanup(p.stop)
        s = Store([])
        s.loc["folder"] = main
        t = {"id": 1, "worktree": wt, "branch": "task/1-x"}
        with self.mock.patch.object(self.lane.subprocess, "run", write_there):
            with open(os.path.join(wt, "large.bin"), "wb") as stream:
                stream.write(os.urandom(9 * 1024 * 1024))
            self.git(wt, "add", "large.bin")
            start = self.commit(wt, "large repository")
            lane = self.lane.prepare(s, t, "dl360")
        self.assertEqual((lane["machine"], lane["synced"], lane["home"]), ("dl360", start, there))
        self.assertEqual(self.git(lane["worktree"], "rev-parse", "HEAD"), start)
        # The mirror there carries the folder's GitHub remote (as HTTPS), so the agent can push for itself.
        self.assertEqual(self.git(lane["worktree"], "remote", "get-url", "origin"), "https://github.com/acme/widgets.git")
        tool = self.lane.own_path(lane)
        self.assertTrue(os.access(tool, os.X_OK))
        self.assertEqual(subprocess.run([sys.executable, tool, "--version"], capture_output=True).returncode, 0)
        # A second task whose branch starts at a commit the machine already has (nothing to bundle).
        wt2 = os.path.join(self.root, "wt2")
        self.git(main, "worktree", "add", "-q", "-b", "task/2-y", wt2, start)
        with self.mock.patch.object(self.lane.subprocess, "run", write_there):
            lane2 = self.lane.prepare(s, {"id": 2, "worktree": wt2, "branch": "task/2-y"}, "dl360")
        self.assertEqual(self.git(lane2["worktree"], "rev-parse", "--abbrev-ref", "HEAD"), "task/2-y")
        older = self.git(main, "rev-parse", start + "^")
        wt3 = os.path.join(self.root, "wt3")
        self.git(main, "worktree", "add", "-q", "-b", "task/3-z", wt3, older)
        with self.mock.patch.object(self.lane.subprocess, "run", write_there):
            lane3 = self.lane.prepare(s, {"id": 3, "worktree": wt3, "branch": "task/3-z"}, "dl360")
        self.assertEqual(self.git(lane3["worktree"], "rev-parse", "HEAD"), older)
        third = {"lane": lane3, "worktree": wt3}
        self.assertFalse(self.lane.cleanup(third))  # no agent-cleanup on the fixture's remote host
        self.assertIn("lane", third)
        self.assertTrue(os.path.exists(lane3["worktree"]))
        with open(os.path.join(lane["worktree"], "large.bin"), "wb") as stream:
            stream.write(os.urandom(9 * 1024 * 1024))
        self.git(lane["worktree"], "add", "large.bin")
        theirs = self.commit(lane["worktree"], "large commit made there")
        self.lane.pull(s, t)
        self.assertEqual((self.git(wt, "rev-parse", "HEAD"), lane["synced"]), (theirs, theirs))
        # Rewritten there (amended): taken, as nothing changed here since.
        self.git(lane["worktree"], "-c", "user.name=T", "-c", "user.email=t@example.com", "-c", "commit.gpgsign=false",
                 "commit", "-q", "--amend", "--allow-empty", "-m", "again")
        self.lane.pull(s, t)
        self.assertEqual(self.git(wt, "rev-parse", "HEAD"), self.git(lane["worktree"], "rev-parse", "HEAD"))
        self.commit(lane["worktree"], "not pulled yet")
        self.assertFalse(self.lane.cleanup(t))
        self.lane.pull(s, t)
        # Uncommitted there: ready waits.
        with open(os.path.join(lane["worktree"], "f"), "w") as f:
            f.write("x")
        self.git(lane["worktree"], "add", "f")
        with self.assertRaises(self.Fail):
            self.lane.pull(s, t)
        self.assertFalse(self.lane.cleanup(t))


class MergedOnlyWithOwnWork(unittest.TestCase):
    """SHEP-23: a task counts as merged only when work of its own landed (its pull request merged, or
    commits made on its branch now in the base), never when its branch just caught up with main, and
    never while its agent is mid-turn. A throwaway git repo; hc and gh are never run."""

    def setUp(self):
        from unittest import mock
        import shutil
        sys.path.insert(0, BIN)
        import herdr_task.commands as commands
        import herdr_task.tick as tick
        self.commands, self.tick = commands, tick
        self.root = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.root, True)
        self.main, wt = os.path.join(self.root, "repo"), os.path.join(self.root, "wt")
        self.git(self.root, "init", "-q", "-b", "main", self.main)
        for k, v in (("user.name", "T"), ("user.email", "t@example.com"), ("commit.gpgsign", "false")):
            self.git(self.main, "config", k, v)
        self.commit(self.main, "base")
        self.git(self.main, "worktree", "add", "-q", "-b", "task/1", wt, "HEAD")
        self.live = []  # the task's agents now (hc records)
        self.store = Store([{"id": 1, "title": "Reactions", "state": "running", "mode": "worktree", "worktree": wt,
                             "branch": "task/1", "base": "main", "start": self.git(wt, "rev-parse", "HEAD"), "agents": []}])
        self.store.loc["folder"] = self.main
        self.task = self.store.data["tasks"][0]
        done = lambda s, t, even_if_busy=False: t.update(state="done")
        for mod, name, value in ((tick, "live_agents", lambda key: self.live), (tick, "detail", lambda k: k), (tick, "finish", done),
                                 (tick, "watch_main", lambda *a: None), (commands, "finish", done),
                                 (commands, "open_store", lambda args, write=True: self.store),
                                 (commands, "view", lambda s, t, live=None: dict(t)), (commands, "say", lambda *a: None),
                                 (commands, "live_agents", lambda key: self.live), (commands, "detail", lambda k: k)):
            p = mock.patch.object(mod, name, value)
            p.start()
            self.addCleanup(p.stop)

    def git(self, cwd, *args):
        return subprocess.run(["git", "-C", cwd, *args], capture_output=True, text=True, check=True).stdout.strip()

    def commit(self, cwd, words):
        self.git(cwd, "commit", "-q", "--allow-empty", "-m", words)
        return self.git(cwd, "rev-parse", "HEAD")

    def tick_once(self):
        self.tick.facts(self.store, self.task, {"attention": [], "done": []})
        return self.task["state"], bool(self.task.get("merged"))

    def working(self):
        self.live = [{"address": "t1", "status": {"state": "working"}}]

    def test_a_fresh_branch_is_not_merged(self):
        self.assertEqual(self.tick_once(), ("running", False))

    def test_the_accept_card_says_whether_accept_merges(self):
        """SHEP-225 (#1046): the evidence says `merges` exactly when Accept will merge (its branch has work of its
        own): the card's button then reads "Accept and merge", else plain "Accept"."""
        from unittest import mock
        import herdr_task.proof as proof
        with mock.patch.object(proof, "artifacts_of", lambda folder: []):
            merges = lambda: proof.evidence(self.store, self.task)["merges"]
            self.assertFalse(merges())  # nothing of its own yet: Accept only marks it done
            self.commit(self.task["worktree"], "its work")
            self.assertTrue(merges())
            self.git(self.main, "merge", "-q", "--ff-only", "task/1")  # merged by hand: nothing left to merge
            self.assertFalse(merges())
            self.task["pr"] = {"number": 7, "url": "https://example.com/pr/7"}  # an open pull request is merged
            with mock.patch.object(proof, "checks_of", lambda t: {"state": "none", "text": ""}):
                self.assertTrue(merges())
            self.task.pop("pr")
            self.task.update(mode="here")  # worked in the folder itself: never merges
            self.assertFalse(merges())

    def test_a_branch_caught_up_with_main_is_not_merged(self):
        self.commit(self.main, "another task merged")
        self.git(self.task["worktree"], "merge", "-q", "--ff-only", "main")  # SHEP-17's agent
        self.assertEqual(self.tick_once(), ("running", False))
        self.assertNotIn("own", self.task)
        # Accepted so: done, nothing to merge, never "merged".
        self.task["state"] = "ready"
        import argparse
        self.commands.cmd_accept(argparse.Namespace(id="SHEP-1", json=True, folder=None))
        self.assertEqual(self.task["state"], "done")
        self.assertFalse(self.task.get("merged"))

    def test_a_branch_caught_up_with_origin_main_is_not_merged(self):
        self.git(self.main, "update-ref", "refs/remotes/origin/main", self.commit(self.main, "on GitHub"))
        self.git(self.main, "reset", "-q", "--hard", "HEAD~1")  # local main behind its remote
        self.git(self.task["worktree"], "merge", "-q", "--ff-only", "origin/main")
        self.assertEqual(self.tick_once(), ("running", False))
        self.git(self.main, "merge", "-q", "--ff-only", "origin/main")  # main pulled
        self.assertEqual(self.tick_once(), ("running", False))

    def test_its_commits_merged_by_hand_make_it_done(self):
        own = self.commit(self.task["worktree"], "reactions on the left")
        self.assertEqual(self.tick_once(), ("running", False))
        self.assertEqual(self.task["own"], own)
        self.git(self.main, "merge", "-q", "--ff-only", "task/1")
        self.working()
        self.assertEqual(self.tick_once(), ("running", False))  # never under a working agent
        self.live = []
        self.assertEqual(self.tick_once(), ("done", True))

    def test_its_merged_pull_request_makes_it_done(self):
        from unittest import mock
        from herdr_task import closeout
        head = self.commit(self.task["worktree"], "reactions on the left")
        self.task.update(state="ready", head=head, pr={"number": 610, "repo": "o/r", "checked": 0})
        merged = {"state": "MERGED", "mergeCommit": {"oid": "f00"}, "headRefOid": head,
                  "statusCheckRollup": [{"name": "CI", "status": "COMPLETED", "conclusion": "SUCCESS"}]}
        with self.mock_pr(merged), mock.patch.object(closeout, "mid_turn", return_value=False), \
                mock.patch.object(closeout, "read_settings", return_value={"auto_accept_merged_repos": ["o/r"]}):
            self.working()
            self.assertEqual(self.tick_once(), ("ready", False))
            self.live, self.task["pr"]["checked"] = [], 0
            self.assertEqual(self.tick_once(), ("done", True))

    def mock_pr(self, v):
        from unittest import mock
        return mock.patch.object(self.tick, "pr_view", lambda t: v)

    # SHEP-59: a pull request squash-merged (its commits never in main), then ready: done, never a
    # second pull request; nor when its work is in main some other way (nothing left to merge).
    def change(self, cwd, words):
        with open(os.path.join(cwd, "reactions.txt"), "w") as f:
            f.write(words)
        self.git(cwd, "add", "reactions.txt")
        return self.commit(cwd, words)

    def squash_into_main(self):
        self.git(self.main, "merge", "-q", "--squash", "task/1")
        return self.commit(self.main, "SHEP-1 Reactions (#704)")

    def github(self, merged):
        """GitHub for o/r with these merged pull requests for the branch (none open); the gh calls."""
        from unittest import mock
        import herdr_task.github as github
        calls = []

        def fake(*a, **k):
            calls.append(a[:2])
            if a[:2] == ("pr", "list"):
                return True, json.dumps(merged if a[a.index("--state") + 1] == "merged" else []), ""
            if a[:2] == ("pr", "create"):
                return True, "https://github.com/o/r/pull/705", ""
            return True, "", ""
        for mod, name, value in ((github, "gh", fake), (github, "github", lambda s: "o/r"), (self.commands, "github", lambda s: "o/r"),
                                 (github, "watch_main", lambda *a: None), (self.commands, "watch_main", lambda *a: None),
                                 (self.tick, "github", lambda s: "o/r")):
            p = mock.patch.object(mod, name, value)
            p.start()
            self.addCleanup(p.stop)
        return calls

    def ready_now(self):
        import argparse
        from unittest import mock
        with mock.patch.object(self.commands, "review_refusal", lambda *a: None), \
                mock.patch.object(self.commands, "find_proof", lambda *a: None), \
                mock.patch.object(self.commands, "task_settings", lambda *a: []), \
                mock.patch.object(self.commands, "ready_turns", lambda *a: {}), \
                mock.patch.object(self.commands, "pr_open", lambda *a: (_ for _ in ()).throw(AssertionError("a pull request opened"))):
            self.commands.cmd_ready(argparse.Namespace(id="SHEP-1", json=True, folder=None, summary="Done.", details=None,
                                                       proof=None, agents_md=None))
        return self.task["state"], bool(self.task.get("merged"))

    def test_ready_after_its_pull_request_squash_merged_is_done(self):
        tip = self.change(self.task["worktree"], "reactions on the left")
        self.squash_into_main()
        self.commit(self.main, "another task merged after it")
        calls = self.github([{"number": 704, "url": "https://github.com/o/r/pull/704", "isCrossRepository": False,
                              "baseRefName": "main", "headRefOid": tip, "mergeCommit": {"oid": "f00"}}])
        self.assertEqual(self.ready_now(), ("ready", False))
        self.assertEqual(self.task["pr"]["number"], 704)
        self.assertNotIn(("pr", "create"), calls)

    def test_ready_with_nothing_left_to_merge_is_done(self):
        self.change(self.task["worktree"], "reactions on the left")
        self.squash_into_main()  # by hand, no pull request
        calls = self.github([])
        self.assertEqual(self.ready_now(), ("done", True))
        self.assertNotIn("pr", self.task)
        self.assertNotIn(("pr", "create"), calls)

    # SHEP-96: a task with no commits beyond its base (research, an artifact only) still waits in
    # Ready for the person's Accept, its words kept; Accept just marks it done and cleans up.
    def ready_said(self, summary="Found three options.", details="- Read five sources"):
        import argparse
        from unittest import mock
        with mock.patch.object(self.commands, "review_refusal", lambda *a: None), \
                mock.patch.object(self.commands, "find_proof", lambda *a: None), \
                mock.patch.object(self.commands, "task_settings", lambda *a: []), \
                mock.patch.object(self.commands, "ready_turns", lambda *a: {}), \
                mock.patch.object(self.commands, "merge_policy", lambda *a: "auto"), \
                mock.patch.object(self.commands, "tell", lambda *a: (_ for _ in ()).throw(AssertionError("asked to merge"))), \
                mock.patch.object(self.commands, "pr_open", lambda *a: (_ for _ in ()).throw(AssertionError("a pull request opened"))):
            self.commands.cmd_ready(argparse.Namespace(id="SHEP-1", json=True, folder=None, summary=summary, details=details,
                                                       proof=None, agents_md=None))
        return self.task["state"]

    def accept_now(self):
        import argparse
        from unittest import mock
        import herdr_task.github as github
        with mock.patch.object(self.commands, "finish", github.finish), \
                mock.patch.object(github, "live_agents", lambda key: self.live), \
                mock.patch.object(github, "live_helpers", lambda key: []):  # the real one: worktree and branch go
            self.commands.cmd_accept(argparse.Namespace(id="SHEP-1", json=True, folder=None))

    def test_ready_with_no_commits_waits_for_accept(self):
        calls = self.github([])
        self.assertEqual(self.ready_said(), "ready")
        self.assertEqual((self.task["summary"], self.task["details"]), ("Found three options.", "- Read five sources"))
        self.assertTrue(self.task["nothing_to_merge"])
        self.assertNotIn("auto_merge", self.task)
        self.assertNotIn("pr", self.task)
        self.assertNotIn(("pr", "create"), calls)
        self.assertTrue(os.path.isdir(self.task["worktree"]))
        # the tick leaves it for the person too
        self.assertEqual(self.tick_once(), ("ready", False))
        self.task["gh_checked"] = 0
        self.assertEqual(self.tick_once(), ("ready", False))
        # A local-only repo has no origin to verify. Accept leaves the branch and worktree.
        from unittest.mock import patch
        from herdr_task import worktree_cleanup
        with patch.object(worktree_cleanup, "finished_worktree", return_value={"decision": "kept", "why": "origin-unverified"}):
            self.accept_now()
        self.assertEqual(self.task["state"], "done")
        self.assertFalse(self.task.get("merged"))
        self.assertTrue(self.task["nothing_to_merge"])
        self.assertTrue(os.path.isdir(self.task["worktree"]))
        self.assertIn("origin-unverified", self.task["worktree_kept_why"])
        self.assertEqual(self.git(self.main, "branch", "--list", "--format=%(refname:short)", "task/1"), "task/1")

    def test_ready_with_no_commits_keeps_a_live_agents_worktree(self):
        self.github([])
        self.working()
        self.assertEqual(self.ready_said(), "ready")
        self.assertTrue(self.task["nothing_to_merge"])
        self.assertTrue(os.path.isdir(self.task["worktree"]))
        self.assertEqual(self.git(self.task["worktree"], "rev-parse", "--abbrev-ref", "HEAD"), "task/1")
        self.assertEqual(self.tick_once(), ("ready", False))
        self.assertTrue(os.path.isdir(self.task["worktree"]))

    def test_ready_only_caught_up_with_main_waits_for_accept(self):
        self.github([])
        self.commit(self.main, "another task merged")
        self.git(self.task["worktree"], "merge", "-q", "--ff-only", "main")
        self.assertEqual(self.ready_said(), "ready")
        self.assertTrue(self.task["nothing_to_merge"])
        self.accept_now()
        self.assertEqual(self.task["state"], "done")
        self.assertFalse(self.task.get("merged"))

    def test_ready_rebased_onto_origin_main_waits_for_accept(self):
        """#737: no commits of its own, its branch rebased onto origin/main while the local main is
        behind: nothing to merge and nothing to review, never an empty pull request."""
        from unittest import mock
        calls = self.github([])
        self.git(self.main, "update-ref", "refs/remotes/origin/main", self.commit(self.main, "on GitHub"))
        self.git(self.main, "reset", "-q", "--hard", "HEAD~1")  # local main behind its remote
        self.git(self.task["worktree"], "rebase", "-q", "origin/main")
        self.task["head"] = self.git(self.task["worktree"], "rev-parse", "HEAD")
        self.task["review_gate"] = True
        with mock.patch.object(self.commands, "review_limits", lambda *a: (True, 2)):
            self.assertIsNone(self.commands.review_refusal(self.store, self.task, self.task["worktree"]))
        self.assertEqual(self.ready_said(), "ready")
        self.assertTrue(self.task["nothing_to_merge"])
        self.assertNotIn(("pr", "create"), calls)

    # SHEP-117: a research task runs in the folder itself (--here), commits nothing and ends with an
    # artifact: ready waits for Accept with no branch or pull request, whatever the merge setting.
    def test_research_in_the_folder_itself_goes_ready_then_done(self):
        calls = self.github([])
        for k in ("worktree", "branch", "start"):
            self.task.pop(k)
        self.task["mode"] = "here"
        self.assertEqual(self.ready_said(), "ready")
        self.assertEqual(self.task["summary"], "Found three options.")
        self.assertNotIn("auto_merge", self.task)
        self.assertNotIn("pr", self.task)
        self.assertNotIn(("pr", "create"), calls)
        self.accept_now()
        self.assertEqual(self.task["state"], "done")
        self.assertFalse(self.task.get("merged"))
        self.assertEqual(self.git(self.main, "rev-list", "--count", "HEAD"), "1")

    def test_commits_after_a_no_commit_ready_go_the_usual_way(self):
        self.github([])
        self.assertEqual(self.ready_said(), "ready")
        self.task["state"] = "running"  # back at work
        self.change(self.task["worktree"], "reactions on the left")
        with self.assertRaises(AssertionError):
            self.ready_said()  # on to pr_open
        self.assertNotIn("nothing_to_merge", self.task)

    def test_ready_with_work_left_opens_its_pull_request(self):
        self.change(self.task["worktree"], "reactions on the left")
        self.github([])
        with self.assertRaises(AssertionError):
            self.ready_now()  # on to pr_open

    def test_the_tick_finds_a_squash_merged_pull_request(self):
        tip = self.change(self.task["worktree"], "reactions on the left")
        self.assertEqual(self.tick_once(), ("running", False))
        self.squash_into_main()
        self.github([{"number": 704, "url": "u", "isCrossRepository": False, "baseRefName": "main", "headRefOid": tip}])
        self.working()
        self.assertEqual(self.tick_once(), ("running", False))  # never under a working agent
        self.live, self.task["gh_checked"] = [], 0  # GitHub asked at most once a minute
        self.assertEqual(self.tick_once(), ("running", False))
        self.assertEqual(self.task["pr"]["number"], 704)

    def test_the_tick_finds_a_ready_task_already_in_main(self):
        self.change(self.task["worktree"], "reactions on the left")
        self.tick_once()
        self.task["state"] = "ready"
        self.github([])
        self.squash_into_main()
        self.task["gh_checked"] = 0
        self.assertEqual(self.tick_once(), ("done", True))


class TimeLeft(unittest.TestCase):
    """Every status gives the time left, a rough guess beats none (SHEP-13): the minutes show from
    the first one, one without --left asks for it, and every brief and template says so. In memory."""

    def setUp(self):
        from unittest import mock
        sys.path.insert(0, BIN)
        import herdr_task.commands as commands
        self.commands, self.said = commands, []
        self.store = Store([{"id": 7, "title": "Web client", "state": "running", "agents": []}])
        for name, value in (("open_store", lambda args, write=True: self.store), ("view", lambda s, t, live=None: {}),
                            ("live_agents", lambda key: []), ("say", lambda args, data, text: self.said.append(text))):
            p = mock.patch.object(commands, name, value)
            p.start()
            self.addCleanup(p.stop)

    def status(self, left=None, done=None):
        import argparse
        self.commands.cmd_status(argparse.Namespace(id="SHEP-7", json=False, folder=None, text="Starting", done=done, left=left))
        return self.said[-1]

    def test_the_first_status_shows_its_minutes(self):
        from herdr_task.output import report_of
        self.status("20m", 0)
        self.assertEqual(report_of(self.store.find(7), "working")["left"], 20)

    def test_a_status_without_left_asks_for_it(self):
        self.assertIn("Add --left", self.status())
        self.assertNotIn("Add --left", self.status("20m"))

    def test_every_brief_and_template_says_always(self):
        from herdr_task import templates
        launch = open(os.path.join(BIN, "herdr_task", "launch.py")).read()
        for words in (templates.WORKER_MD, open(os.path.join(ROOT, "templates", "worker.md")).read(), launch):
            self.assertNotIn("real estimate", words)
            self.assertIn("rough guess beats none", words)
        self.assertIn(templates.WORKER_MD_BEFORE_LEFT, templates.OLD_WORKERS)  # an unedited old one gets today's

    def test_a_status_at_least_every_5_minutes_its_time_left_revised_honestly(self):
        """SHEP-214: the system prompt and the brief's footer both ask for a status at least every 5
        minutes and an honest --left each time; an unedited earlier template gets today's words."""
        from herdr_task import templates
        with open(os.path.join(BIN, "herdr_task", "launch.py")) as f:
            launch = f.read()
        with open(os.path.join(ROOT, "templates", "worker.md")) as f:
            worker = f.read()
        for words in (templates.WORKER_MD, worker, launch):
            self.assertIn("at least every 5 minutes while you work", words)
            self.assertIn("revise it honestly", words)
            self.assertNotIn("update it at every step", words)
        with open(os.path.join(ROOT, "templates", "worker.md")) as f:
            line = [x for x in f.read().splitlines() if x.startswith("- Say how it's going")]
        self.assertEqual(line, [x for x in templates.WORKER_MD.splitlines() if x.startswith("- Say how it's going")])
        self.assertIn(templates.WORKER_MD_BEFORE_OFTEN, templates.OLD_WORKERS)
        self.assertNotEqual(templates.WORKER_MD_BEFORE_OFTEN, templates.WORKER_MD)


class ReviewAsAHelperAgent(unittest.TestCase):
    """SHEP-54: workers run their review as an interactive hc child people see, never headless; an
    unedited earlier worker or reviewer template gets today's words."""

    def test_the_words(self):
        sys.path.insert(0, BIN)
        from herdr_task import templates
        with open(os.path.join(ROOT, "templates", "worker.md")) as f:
            worker = f.read()
        for words in (templates.WORKER_MD, worker):
            self.assertIn("--label herdr.role=reviewer", words)
            self.assertIn("herdr.task=$HERDR_BROWSER_TASK", words)
            self.assertIn("codex --no-daemon --sandbox read-only", words)
            self.assertIn("claude --permission-mode plan", words)
            self.assertIn("exactly as the Reviewer line gives it", words)
            self.assertIn("hc wait <its name>", words)
            self.assertNotIn("< /dev/null", words)
        self.assertIn(templates.WORKER_MD_BEFORE_SUBAGENTS, templates.OLD_WORKERS)
        self.assertIn(templates.WORKER_MD_BEFORE_COMMAND, templates.OLD_WORKERS)
        with open(os.path.join(ROOT, "templates", "reviewer.md")) as f:
            self.assertIn(templates.REVIEWER_MD.strip(), f.read())

    def test_an_unedited_old_reviewer_gets_todays(self):
        sys.path.insert(0, BIN)
        from unittest import mock
        from herdr_task import templates
        d = tempfile.mkdtemp()
        with open(os.path.join(d, "reviewer.md"), "w") as f:
            f.write(templates.TEMPLATE_HEADS["reviewer"] + templates.REVIEWER_MD_BEFORE_SUBAGENT)
        with mock.patch.object(templates, "TEMPLATES", d):
            self.assertEqual(templates.instructions("reviewer"), templates.REVIEWER_MD.strip())
            with open(os.path.join(d, "reviewer.md"), "w") as f:
                f.write(templates.TEMPLATE_HEADS["reviewer"] + "My own words.")
            self.assertEqual(templates.instructions("reviewer"), "My own words.")

    def test_the_reviewer_says_which_checks_its_sandbox_cant_run(self):
        """#840: herdr-app check hangs and doctor can't reach the service in Codex's read-only sandbox."""
        sys.path.insert(0, BIN)
        from unittest import mock
        from herdr_task import templates
        with open(os.path.join(ROOT, "templates", "reviewer.md")) as f:
            words = f.read()
        for w in (words, templates.REVIEWER_MD):
            self.assertIn("`herdr-app check` hangs there", w)
            self.assertIn("Not run in my sandbox:", w)
        d = tempfile.mkdtemp()
        with open(os.path.join(d, "reviewer.md"), "w") as f:
            f.write(templates.TEMPLATE_HEADS["reviewer"] + templates.REVIEWER_MD_BEFORE_SANDBOX)
        with mock.patch.object(templates, "TEMPLATES", d):
            self.assertEqual(templates.instructions("reviewer"), templates.REVIEWER_MD.strip())



class ReviewerLine(unittest.TestCase):
    """#745: the brief's Reviewer line gives the reviewer's whole command (Codex's on its own app
    server, --no-daemon), and a CLI the sign-in check says is signed out here never reviews: the
    task's own CLI does, and the line says how to bring the other back."""

    def setUp(self):
        sys.path.insert(0, BIN)
        from unittest import mock
        from herdr_task import settings, takeover
        self.settings = settings
        d = tempfile.mkdtemp()
        self.checks = os.path.join(d, "cli-check.json")
        with open(os.path.join(d, "settings.json"), "w") as f:
            json.dump({"everywhere": {"tasks": {"review_rounds": 2}}}, f)
        for p in (mock.patch.object(settings, "SETTINGS", os.path.join(d, "settings.json")),
                  mock.patch.object(takeover, "CLI_CHECK", self.checks),
                  mock.patch.object(settings.shutil, "which", lambda name: f"/usr/bin/{name}")):
            p.start()
            self.addCleanup(p.stop)

    def line(self, codex):
        with open(self.checks, "w") as f:
            json.dump({"machines": {"": {"claude": "ready", "codex": codex}}}, f)
        t = {"id": 1, "title": "x", "mode": "worktree"}
        return next(x for x in self.settings.task_settings(Store([t]), t, argv=["claude"]) if x["label"] == "Reviewer")

    def test_codex_runs_on_its_own_server(self):
        r = self.line("ready")
        self.assertEqual(r["value"]["agent"], "codex")
        self.assertTrue(r["value"]["command"].startswith("codex --no-daemon --sandbox read-only --ask-for-approval never"))
        self.assertIn("(the other CLI); start it as `codex --no-daemon", r["text"])

    def test_signed_out_codex_never_reviews(self):
        r = self.line("signed-out")
        self.assertEqual(r["value"]["agent"], "claude")
        self.assertTrue(r["value"]["command"].startswith("claude --permission-mode plan"))
        self.assertIn("Codex isn't signed in here", r["text"])
        self.assertIn("`codex login`", r["text"])

    def test_an_unknown_check_keeps_codex(self):
        self.assertEqual(self.line(None)["value"]["agent"], "codex")

    def test_codex_asked_now_for_a_brief(self):
        """#947: an unreadable Codex auth file answers `codex login status` with an error, which the periodic check
        can't read (unknown), and the reviewer sat on Codex's sign-in screen. A brief asks Codex now: not signed in,
        the task's own CLI reviews and the line says what Codex said."""
        from unittest import mock
        with open(self.checks, "w") as f:
            json.dump({"machines": {"": {"claude": "ready", "codex": None}}}, f)
        t = {"id": 1, "title": "x", "mode": "worktree"}
        said = "Error: premature end of input at line 10 column 46"
        with mock.patch.object(self.settings, "codex_login_now", lambda: (False, said)):
            r = next(x for x in self.settings.task_settings(Store([t]), t, argv=["claude"], live=True) if x["label"] == "Reviewer")
            shown = next(x for x in self.settings.task_settings(Store([t]), t, argv=["claude"]) if x["label"] == "Reviewer")
        self.assertEqual(r["value"]["agent"], "claude")
        self.assertIn("Codex isn't signed in here", r["text"])
        self.assertIn(said, r["text"])
        self.assertEqual(shown["value"]["agent"], "codex", "show never runs Codex: only a brief asks it now")
        with mock.patch.object(self.settings, "codex_login_now", lambda: (True, "")):
            r = next(x for x in self.settings.task_settings(Store([t]), t, argv=["claude"], live=True) if x["label"] == "Reviewer")
        self.assertEqual(r["value"]["agent"], "codex")

    def test_codex_login_now_reads_its_answer(self):
        """codex login status's own words: logged in, not logged in, or an error (also not signed in)."""
        from unittest import mock
        d = tempfile.mkdtemp()
        codex = os.path.join(d, "codex")
        for out, want in (("Logged in using ChatGPT", True), ("Not logged in", False),
                          ("Error: premature end of input at line 10 column 46", False)):
            with open(codex, "w") as f:
                f.write(f"#!/bin/sh\necho '{out}' >&2\nexit 1\n" if want is False else f"#!/bin/sh\necho '{out}'\n")
            os.chmod(codex, 0o755)
            with mock.patch.dict(os.environ, {"PATH": d + ":" + os.environ["PATH"]}), \
                    mock.patch.object(self.settings.shutil, "which", lambda name: codex):
                ok, said = self.settings.codex_login_now()
            self.assertEqual(ok, want, out)
            self.assertEqual(said, "" if want else out)

    def models_cache(self, *ids):
        from unittest import mock
        d = tempfile.mkdtemp()
        with open(os.path.join(d, "models_cache.json"), "w") as f:
            json.dump({"models": [{"slug": i, "display_name": i} for i in ids]}, f)
        p = mock.patch.dict(os.environ, {"CODEX_HOME": d})
        p.start()
        self.addCleanup(p.stop)

    def test_a_model_codex_lacks_is_its_default(self):
        """#948: Codex refused gpt-6.1-sol on a ChatGPT account, every round. The brief gives Codex's own default
        instead, and says why."""
        self.models_cache("gpt-6-sol", "gpt-6-luna")
        with open(self.checks, "w") as f:
            json.dump({"machines": {"": {"claude": "ready", "codex": "ready"}}}, f)
        t = {"id": 1, "title": "x", "mode": "worktree", "reviewer": "codex", "reviewer_model": "gpt-6.1-sol"}
        r = next(x for x in self.settings.task_settings(Store([t]), t, argv=["claude"]) if x["label"] == "Reviewer")
        self.assertEqual(r["value"]["agent"], "codex")
        self.assertIsNone(r["value"]["model"])
        self.assertNotIn("-m gpt-6.1-sol", r["value"]["command"])
        self.assertIn("Codex here doesn't offer gpt-6.1-sol", r["text"])
        t["reviewer_model"] = "gpt-6-sol"
        r = next(x for x in self.settings.task_settings(Store([t]), t, argv=["claude"]) if x["label"] == "Reviewer")
        self.assertIn("-m gpt-6-sol", r["value"]["command"])

    def test_a_model_codex_lacks_is_refused_when_set(self):
        """#948: caught when it is picked (add/edit --reviewer-model or --set reviewer.model), with what Codex offers."""
        from types import SimpleNamespace
        self.models_cache("gpt-6-sol", "gpt-6-luna")
        args = lambda **k: SimpleNamespace(**{"agent": None, "model": None, "effort": None, "reviewer": None,
                                              "reviewer_model": None, "reviewer_effort": None, "set": None, **k})
        with self.assertRaises(self.settings.Fail) as e:
            self.settings.set_opts({}, args(reviewer_model="gpt-6.1-sol"))
        self.assertIn("gpt-6-sol, gpt-6-luna", str(e.exception))
        with self.assertRaises(self.settings.Fail):
            self.settings.set_opts({}, args(set=["reviewer.model=gpt-6.1-sol"]))
        t = {}
        self.settings.set_opts(t, args(reviewer_model="gpt-6-sol"))
        self.assertEqual(t["reviewer_model"], "gpt-6-sol")
        # a Claude model, or a Claude reviewer, isn't Codex's to judge
        self.settings.set_opts({}, args(reviewer_model="opus"))
        self.settings.set_opts({}, args(reviewer="claude", reviewer_model="some-model"))

    def test_codex_skips_its_trust_and_hooks_screens(self):
        """#798, #753: a reviewer in a task's worktree never stops on "Trust this folder?" (its repo's
        root and the worktree trusted for this run, as a table: the path has dots) or "Hooks need review"."""
        import shlex
        d = os.path.realpath(tempfile.mkdtemp())
        main, wt = os.path.join(d, "re.po"), os.path.join(d, ".local", "wt")
        subprocess.run(["git", "init", "-q", main], check=True)
        subprocess.run(["git", "-C", main, "-c", "user.email=t@example.com", "-c", "user.name=t", "commit", "-q",
                        "--allow-empty", "-m", "x"], check=True)
        subprocess.run(["git", "-C", main, "worktree", "add", "-q", wt, "-b", "t1"], check=True)
        cmd = shlex.split(self.settings.reviewer_command("codex", folder=wt))
        self.assertIn("--disable", cmd)
        self.assertEqual(cmd[cmd.index("--disable") + 1], "hooks")
        trust = cmd[cmd.index("-c") + 1]
        self.assertEqual(trust, "projects={%s={trust_level=\"trusted\"},%s={trust_level=\"trusted\"}}"
                         % (json.dumps(wt), json.dumps(main)))



class ReadOnlyStore(unittest.TestCase):
    """#841: in a read-only sandbox (a Codex reviewer's) show and list read the task list (write="try");
    a change is refused with a clear message, never a traceback."""

    def test_reads_without_a_writable_lock(self):
        import builtins
        import errno
        from unittest import mock
        sys.path.insert(0, BIN)
        from herdr_task import store
        d = tempfile.mkdtemp()
        folder = os.path.join(d, "proj")
        os.makedirs(folder)
        loc = {"folder": folder, "kind": "folder", "name": "proj", "common": None}
        with mock.patch.object(store, "STORE", os.path.join(d, "tasks")):
            with store.Store(loc) as s:
                s.data["tasks"].append({"id": 1, "title": "x", "state": "running"})
                s.dirty = True
            real = builtins.open

            def ro(path, mode="r", *a, **k):
                if any(c in mode for c in "wax+"):
                    raise OSError(errno.EROFS, "Read-only file system", path)
                return real(path, mode, *a, **k)
            with mock.patch.object(store, "open", ro, create=True):
                for write in ("try", False):
                    with store.Store(loc, write=write) as s:
                        self.assertEqual([t["id"] for t in s.data["tasks"]], [1])
                        s.dirty = True  # what show learns is kept only where it can be
                with self.assertRaises(store.Fail) as e:
                    with store.Store(loc):
                        pass
                self.assertIn("read-only", str(e.exception))


class ReadOnlyAutopilot(unittest.TestCase):
    """#900: autopilot list and show read the autopilot state in a read-only sandbox (a Codex
    reviewer's) without a writable lock; a change is refused with a clear message, never a traceback."""

    def test_reads_without_a_writable_lock(self):
        import builtins
        import errno
        from unittest import mock
        sys.path.insert(0, BIN)
        from herdr_task import autopilot, store
        d = tempfile.mkdtemp()
        stash = os.path.join(d, "tasks")
        os.makedirs(stash)
        state_file = os.path.join(stash, ".autopilot.json")
        with open(state_file, "w") as f:
            json.dump({"version": 2, "spaces": {"sp1": {"on": True}}}, f)
        real = builtins.open

        def ro(path, mode="r", *a, **k):
            if any(c in mode for c in "wax+"):
                raise OSError(errno.EROFS, "Read-only file system", path)
            return real(path, mode, *a, **k)
        with mock.patch.object(autopilot, "STORE", stash), mock.patch.object(autopilot, "STATE", state_file), \
                mock.patch.object(store, "STORE", stash), mock.patch.object(store, "open", ro, create=True), \
                mock.patch.object(autopilot, "open", ro, create=True):
            # No lock file yet (read-only, so it can't be made): a read still works.
            with autopilot.state(write=False) as st:
                self.assertTrue(st["spaces"]["sp1"]["on"])
            # With a lock file there, a read takes it shared.
            open(os.path.join(stash, ".autopilot.lock"), "w").close()
            with autopilot.state(write=False) as st:
                self.assertTrue(st["spaces"]["sp1"]["on"])
            with self.assertRaises(autopilot.Fail) as e:
                with autopilot.state(write=True):
                    pass
            self.assertIn("read-only", str(e.exception))


class PrLooks(unittest.TestCase):
    """A Ready task's pull request as the tick sees it. A fake gh (what HERDR_TASK_GH points herdr-task at:
    github.GH here, its store a throwaway) answers each look (gh_script())."""

    def gh_script(self):
        return ("#!/usr/bin/env python3\nimport json, sys\n"
                f"open({self.gh_log!r}, 'a').write(json.dumps(sys.argv[1:]) + '\\n')\n"
                "if sys.argv[1:3] == ['pr', 'view']:\n"
                f"    print(open({os.path.join(self.dir, 'view.json')!r}).read())\n"
                "elif sys.argv[1] == 'api':\n    print('[]')\n")

    def setUp(self):
        from unittest import mock
        sys.path.insert(0, BIN)
        import herdr_task.agents as agents
        import herdr_task.commands as commands
        import herdr_task.ghnews as ghnews
        import herdr_task.github as github
        import herdr_task.news as news
        import herdr_task.tick as tick
        self.agents, self.commands, self.ghnews, self.news, self.tick = agents, commands, ghnews, news, tick
        self.dir = tempfile.mkdtemp()
        self.gh_log = os.path.join(self.dir, "gh.log")
        gh = os.path.join(self.dir, "gh")
        with open(gh, "w") as f:
            f.write(self.gh_script())
        os.chmod(gh, 0o755)
        self.clock = [50_000_000]
        self.live = [{"address": "t1", "agent": "claude", "status": {"state": "idle"}, "turn": 6, "status_ms": 1,
                      "labels": {"herdr.role": "worker"}}]
        self.sent = []
        self.store = Store([])
        for mod, name, value in ((github, "GH", gh), (github, "STORE", self.dir),
                                 (tick, "now", lambda: self.clock[0]), (agents, "now", lambda: self.clock[0]),
                                 (github, "now", lambda: self.clock[0]), (ghnews, "now", lambda: self.clock[0]),
                                 (commands, "now", lambda: self.clock[0]),
                                 (commands, "live_agents", lambda key: self.live), (commands, "detail", lambda k: k),
                                 (tick, "live_agents", lambda key: self.live), (tick, "detail", lambda k: k),
                                 (ghnews, "news_send", lambda to, text: self.sent.append((to, text)) or True)):
            p = mock.patch.object(mod, name, value)
            p.start()
            self.addCleanup(p.stop)

    def said_ready(self, **more):
        """A task its agent just said ready for: its pull request opened (as finalize leaves it)."""
        t = {"id": 9, "title": "Login", "state": "running", "space": "sp1", "agents": [], "mode": "worktree",
             "worktree": self.dir, "branch": "b", "set": {"merge": "ask"}, **more}
        self.store.data["tasks"] = [t]
        opened = {"number": 41, "url": "https://github.com/o/r/pull/41", "repo": "o/r"}
        with unittest.mock.patch.object(self.commands, "github", lambda s: "o/r"), \
                unittest.mock.patch.object(self.commands, "pr_open", lambda s, t, repo, summary=None: t.setdefault("pr", dict(opened))):
            msg = self.commands.finalize(self.store, t)
        self.assertIn("shows Working until its checks pass", msg)
        return t

    def github_says(self, mergeable="MERGEABLE", checks=()):
        with open(os.path.join(self.dir, "view.json"), "w") as f:
            json.dump({"state": "OPEN", "mergeable": mergeable, "headRefOid": "abc", "statusCheckRollup": list(checks)}, f)

    def look(self, t, after=60_000):
        """A tick's look at the task, after this long; (status, needs, why) and the news event then."""
        self.clock[0] += after
        t["pr"]["checked"] = 0
        self.tick.facts(self.store, t, {"attention": []})
        v = {**dict(zip(("status", "needs", "why"), self.agents.task_status(t, self.live))), "own_work": False}
        with unittest.mock.patch.object(self.news, "view", lambda s, t, live=None: v):
            event = self.news.news_state(self.store, t, self.live)[1]
        return v["status"], v["why"], event



class ChecksBeforeReady(PrLooks):
    """SHEP-175: a task said ready in a GitHub repo is Working (never Ready nor Needs you, no ready
    news) until its pull request's checks are done and GitHub knows it can merge."""

    RUNNING = {"name": "check", "status": "IN_PROGRESS", "conclusion": ""}
    PASSED = {"name": "check", "status": "COMPLETED", "conclusion": "SUCCESS"}
    FAILED = {"name": "check", "status": "COMPLETED", "conclusion": "FAILURE", "detailsUrl": ""}

    def test_working_while_checks_run_then_ready(self):
        t = self.said_ready()
        self.assertEqual(self.agents.task_status(t, self.live), ("working", None, "Checks running"))
        self.github_says(checks=[self.RUNNING])
        self.assertEqual(self.look(t), ("working", "Checks running", None))
        self.github_says(checks=[self.PASSED])
        self.assertEqual(self.look(t), ("ready", None, "ready"))
        with open(self.gh_log) as f:
            self.assertTrue(any(a[:2] == ["pr", "view"] for a in map(json.loads, f)))

    def test_github_still_working_out_mergeable_is_working(self):
        t = self.said_ready()
        self.github_says(mergeable="UNKNOWN", checks=[self.PASSED])
        self.assertEqual(self.look(t), ("working", "Waiting for GitHub", None))

    def test_a_failing_check_goes_back_to_its_agent_never_ready_first(self):
        t = self.said_ready()
        self.github_says(checks=[self.FAILED])
        self.assertEqual(self.look(t, after=1000), ("working", "Back to its agent to fix", None))
        self.assertEqual(t["attention"], "Checks failing: check.")
        # handed to its resting agent at once (pr_news, pr_deliver): it is on it, still Working past the grace
        self.tick.pr_deliver(self.store, t, {})
        self.assertEqual(self.sent[-1][0], "t1")
        self.assertIn('Check \\"check\\" failed', json.dumps(self.sent[-1][1]))
        self.clock[0] += 30_000
        self.assertEqual(self.agents.task_status(t, self.live)[0], "working")
        # it never fixes it and stays quiet: Needs you, as only the person can act now
        self.clock[0] += 10 * 60_000
        self.assertEqual(self.agents.task_status(t, self.live), ("needs", "attention", "Checks failing: check."))

    def test_a_conflict_goes_back_to_its_agent(self):
        t = self.said_ready(base="main")
        self.github_says(mergeable="CONFLICTING", checks=[self.PASSED])
        self.assertEqual(self.look(t, after=1000), ("working", "Back to its agent to fix", None))
        self.tick.pr_deliver(self.store, t, {})
        self.assertIn("It conflicts with main: rebase onto main", self.sent[-1][1])
        self.assertEqual(self.agents.task_status(t, self.live)[0], "working")

    def test_no_checks_is_ready_once_github_had_time_to_start_them(self):
        t = self.said_ready()
        self.github_says(checks=[])
        self.assertEqual(self.look(t, after=5000), ("working", "Checks running", None))
        self.assertEqual(self.look(t, after=30_000), ("ready", None, "ready"))

    def test_merging_by_itself_is_working_then_done(self):
        t = self.said_ready()
        t["auto_merge"] = "checks"
        self.assertEqual(self.agents.task_status(t, self.live), ("working", None, "Merges once its checks pass"))
        t["merge_requested"] = 1
        self.assertEqual(self.agents.task_status(t, self.live), ("working", None, "Merging"))


class ChecksUnreadable(PrLooks):
    """SHEP-179: a GitHub token that reads the pull request but not its checks (the exe.dev GitHub integration's):
    gh pr view with statusCheckRollup fails with GitHub's own GraphQL error, and the REST check runs with a 403. The
    task is never stuck Working on checks nobody can see, and Accept merges (GitHub refuses what its checks block)."""

    ERR = ("GraphQL: Resource not accessible by personal access token (repository.pullRequest.statusCheckRollup.nodes.0"
           ".commit.statusCheckRollup.contexts.nodes.0), Resource not accessible by personal access token "
           "(repository.pullRequest.statusCheckRollup.nodes.0.commit.statusCheckRollup.contexts.nodes.1)")
    DENIED = ('{"message":"Resource not accessible by personal access token","status":"403"}'
              "gh: Resource not accessible by personal access token (HTTP 403)")

    def gh_script(self):
        d = self.dir
        return ("#!/usr/bin/env python3\nimport json, os, sys\n"
                f"a = sys.argv[1:]\nopen({self.gh_log!r}, 'a').write(json.dumps(a) + '\\n')\n"
                f"def file(n):\n    p = os.path.join({d!r}, n)\n    return open(p).read() if os.path.exists(p) else None\n"
                "if a[:2] == ['pr', 'view'] and 'statusCheckRollup' in a[-1]:\n"
                f"    sys.stderr.write({self.ERR!r}); sys.exit(1)\n"
                "elif a[:2] == ['pr', 'view']:\n    print(file('view.json'))\n"
                "elif a[:2] == ['pr', 'merge']:\n"
                f"    open(os.path.join({d!r}, 'view.json'), 'w').write(json.dumps({{'state': 'MERGED', 'mergeCommit': {{'oid': 'f00'}}}}))\n"
                "elif a[0] == 'api' and a[1].endswith('/status'):\n"
                "    print(file('status.json') or json.dumps({'state': 'pending', 'statuses': []}))\n"
                "elif a[0] == 'api' and '/check-runs' in a[1] and file('runs.json'):\n    print(file('runs.json'))\n"
                "elif a[0] == 'api':\n"
                f"    print({self.DENIED!r}); sys.stderr.write('gh: Resource not accessible by personal access token (HTTP 403)'); sys.exit(1)\n")

    def github_says(self, merge_state="CLEAN", mergeable="MERGEABLE", runs=None):
        with open(os.path.join(self.dir, "view.json"), "w") as f:
            json.dump({"state": "OPEN", "mergeable": mergeable, "headRefOid": "abc", "mergeStateStatus": merge_state,
                       "reviewDecision": ""}, f)
        if runs is not None:
            with open(os.path.join(self.dir, "runs.json"), "w") as f:
                json.dump({"check_runs": runs}, f)

    def test_the_view_reads_the_rest_and_says_checks_are_unknown(self):
        import herdr_task.github as github
        self.github_says()
        v = github.pr_view({"pr": {"number": 7, "repo": "o/r"}})
        self.assertEqual((v["state"], v["mergeable"], v["statusCheckRollup"], v["checks_unknown"]), ("OPEN", "MERGEABLE", [], True))
        with open(self.gh_log) as f:
            calls = [json.loads(x) for x in f]
        self.assertIn(["api", "repos/o/r/commits/abc/check-runs?per_page=100"], calls)

    def test_ready_with_a_note_when_github_says_clean(self):
        t = self.said_ready()
        self.github_says("CLEAN")
        self.assertEqual(self.look(t, after=5000)[:2], ("working", "Checks running"))  # GitHub may not have started them
        self.assertEqual(self.look(t, after=30_000), ("ready", None, "ready"))
        self.assertTrue(t["pr"]["checks_unknown"])
        self.assertEqual(self.store.data["github_checks"]["repo"], "o/r")
        import herdr_task.proof as proof
        self.assertEqual(proof.checks_of(t), {"state": "unknown", "text": "Can't read GitHub checks here: check them on GitHub."})

    def test_blocked_waits_a_while_then_is_ready_anyway(self):
        t = self.said_ready()
        self.github_says("BLOCKED")
        self.assertEqual(self.look(t, after=60_000)[:2], ("working", "Checks running"))
        self.assertEqual(self.look(t, after=10 * 60_000)[:2], ("working", "Checks running"))
        self.assertEqual(self.look(t, after=10 * 60_000), ("ready", None, "ready"))

    def test_rest_check_runs_still_count_when_graphql_refuses(self):
        t = self.said_ready()
        self.github_says("BLOCKED", runs=[{"name": "test", "status": "in_progress", "conclusion": None}])
        self.assertEqual(self.look(t)[:2], ("working", "Checks running"))
        self.github_says("CLEAN", runs=[{"name": "test", "status": "completed", "conclusion": "success"}])
        self.assertEqual(self.look(t), ("ready", None, "ready"))
        self.assertNotIn("checks_unknown", t["pr"])  # REST read them all: known
        self.assertNotIn("github_checks", self.store.data)
        self.github_says("BLOCKED", runs=[{"name": "test", "status": "completed", "conclusion": "failure"}])
        self.assertEqual(self.look(t, after=1000)[:2], ("working", "Back to its agent to fix"))
        self.assertEqual(t["attention"], "Checks failing: test.")

    def test_accept_merges_without_check_access(self):
        t = self.said_ready()
        t["state"], t["ready_at"] = "ready", 1  # past the moment GitHub gets to start checks (#1044)
        self.github_says("CLEAN")
        for name in ("watch_main", "update_main"):
            p = unittest.mock.patch.object(self.commands, name, lambda *a, **k: None)
            p.start()
            self.addCleanup(p.stop)
        p = unittest.mock.patch.object(self.commands, "finish", lambda s, t, even_if_busy=False: t.update(state="done"))
        p.start()
        self.addCleanup(p.stop)
        self.assertIsNone(self.commands.merge_now(self.store, t))
        self.assertEqual((t["state"], t.get("merged")), ("done", True))
        with open(self.gh_log) as f:
            self.assertTrue(any(a[:2] == ["pr", "merge"] for a in map(json.loads, f)))

    def test_a_network_blip_is_not_taken_for_a_permission(self):
        import herdr_task.github as github
        self.assertFalse(github.denied("error connecting to api.github.com"))
        self.assertTrue(github.denied(self.ERR))
        self.assertTrue(github.denied(self.DENIED))


class LaneServersStop(unittest.TestCase):
    """SHEP-10: a lane's background servers (nohup … &, own process group, reparented to pid 1) stop when the
    lane closes; another lane's in the same folder stays. Real processes listening on real ports; hc is faked
    (its live terminals), ps and the kernel are real."""

    SERVER = ("import os, signal, socket, subprocess, sys, time\n"
              "if sys.argv[2] == 'deaf': signal.signal(signal.SIGTERM, signal.SIG_IGN)\n"
              "if sys.argv[2] == 'parent':\n"
              "    env = dict(os.environ, HERDR_BROWSER_TASK=sys.argv[3])\n"
              "    subprocess.Popen([sys.executable, sys.argv[0], sys.argv[1] + '-child', 'plain'], env=env)\n"
              "s = socket.socket(); s.bind(('127.0.0.1', 0)); s.listen(5)\n"
              "open(sys.argv[1] + '.tmp', 'w').write('%d %d' % (os.getpid(), s.getsockname()[1]))\n"
              "os.rename(sys.argv[1] + '.tmp', sys.argv[1])\n"
              "time.sleep(120)\n")

    def setUp(self):
        from unittest import mock
        import shutil
        sys.path.insert(0, BIN)
        import herdr_task.reap as reap
        self.mock, self.reap = mock, reap
        self.root = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.root, True)
        self.wt = os.path.join(self.root, "wt")
        os.makedirs(os.path.join(self.wt, "web"))
        self.terms, self.notes, self.pids = [], [], []
        self.addCleanup(self.kill_all)
        for name, value in (("hc_json", lambda *a: {"terminals": self.terms}),
                            ("stop_note", lambda kind, **f: self.notes.append((kind, f)))):
            self.patched(reap, name, value)

    def patched(self, mod, name, value):
        p = self.mock.patch.object(mod, name, value)
        p.start()
        self.addCleanup(p.stop)

    def kill_all(self):
        import signal
        for pid in self.pids:
            try:
                os.kill(pid, signal.SIGKILL)
            except OSError:
                pass

    def wait_for(self, path):
        import time
        for _ in range(100):
            if os.path.exists(path):
                break
            time.sleep(0.05)
        with open(path) as f:
            pid, port = map(int, f.read().split())
        self.pids.append(pid)
        return pid, port

    def server(self, tag=None, terminal=None, cwd=None, deaf=False, child_tag=None):
        """`nohup server &` from a shell that then exits: the server is in its own process group, its parent
        pid 1. Returns (pid, port); with child_tag, ((pid, port), (child pid, child port)): a child in its group
        carrying that key."""
        out = os.path.join(self.root, "srv-%d" % len(self.pids))
        env = {k: v for k, v in os.environ.items() if k not in (self.reap.TAG, self.reap.TERMINAL)}
        env.update({k: v for k, v in ((self.reap.TAG, tag), (self.reap.TERMINAL, terminal)) if v})
        code = os.path.join(self.root, "server.py")
        with open(code, "w") as f:
            f.write(self.SERVER)
        mode = "parent %s" % child_tag if child_tag else "deaf" if deaf else "plain"
        cmd = "nohup %s %s %s %s >/dev/null 2>&1 &" % (sys.executable, code, out, mode)
        subprocess.run(["sh", "-c", cmd], cwd=cwd or self.wt, env=env, start_new_session=True, check=True)
        first = self.wait_for(out)
        return (first, self.wait_for(out + "-child")) if child_tag else first

    def alive(self, pid):
        try:
            os.kill(pid, 0)
        except OSError:
            return False
        # a zombie no one reaped yet counts as gone
        ps = subprocess.run(["ps", "-o", "stat=", "-p", str(pid)], capture_output=True, text=True).stdout.strip()
        return bool(ps) and not ps.startswith("Z")

    def listening(self, port):
        import socket
        try:
            socket.create_connection(("127.0.0.1", port), 1).close()
            return True
        except OSError:
            return False

    def ppid(self, pid):
        return int(subprocess.run(["ps", "-o", "ppid=", "-p", str(pid)], capture_output=True, text=True).stdout.strip() or 0)

    def hidden(self, *pids):
        """Their environment unreadable, as an Apple binary's (sh, /usr/bin/python3 on macOS) is."""
        real = self.reap.proc_args
        self.patched(self.reap, "proc_args", lambda pid: (real(pid)[0], None) if pid in pids else real(pid))

    def test_a_lanes_background_server_stops_and_another_lanes_in_the_same_folder_stays(self):
        ours, ours_port = self.server(tag="f#1")
        theirs, their_port = self.server(tag="f#2")                # same folder, no live terminal either
        self.assertNotEqual(os.getpgid(ours), os.getpgrp())        # its own process group, as nohup … & from an agent
        self.assertTrue(self.listening(ours_port) and self.listening(their_port))
        stopped = self.reap.reap("f#1", self.wt, "SHEP-1", "done")
        self.assertEqual([s["pid"] for s in stopped], [ours])
        self.assertFalse(self.alive(ours))
        self.assertFalse(self.listening(ours_port))
        self.assertTrue(self.alive(theirs))
        self.assertTrue(self.listening(their_port))
        self.assertEqual(self.notes[-1][0], "reap")
        self.assertEqual(self.notes[-1][1]["task"], "SHEP-1")

    def test_one_that_ignores_sigterm_is_killed(self):
        pid, port = self.server(tag="f#1", deaf=True)
        stopped = self.reap.reap("f#1", self.wt, grace=1)
        self.assertEqual([(s["pid"], s.get("killed")) for s in stopped], [(pid, True)])
        self.assertFalse(self.alive(pid))
        self.assertFalse(self.listening(port))

    def test_a_process_of_a_live_terminal_is_left(self):
        """Its own terminal still live (an agent at work): what runs from it is that terminal's, not a leftover."""
        self.terms = [{"address": "t1", "state": "live"}]
        pid, port = self.server(tag="f#1", terminal="t1")
        self.assertEqual(self.reap.reap("f#1", self.wt), [])
        self.assertTrue(self.alive(pid))

    def test_a_group_with_someone_elses_process_is_signalled_one_by_one(self):
        """Ours shares its process group with one carrying another key: only ours is signalled."""
        (other, other_port), (ours, ours_port) = self.server(tag="f#2", child_tag="f#1")
        self.assertEqual(os.getpgid(ours), os.getpgid(other))
        stopped = self.reap.reap("f#1", self.wt)
        self.assertEqual([s["pid"] for s in stopped], [ours])
        self.assertFalse(self.listening(ours_port))
        self.assertTrue(self.alive(other) and self.listening(other_port))

    def test_a_hidden_child_of_ours_goes_with_its_group(self):
        """npm run start's sh -c: its environment hidden, its parent the task's, so the group goes whole."""
        (parent, parent_port), (child, child_port) = self.server(tag="f#1", child_tag="f#1")
        self.hidden(child)
        stopped = self.reap.reap("f#1", None)
        self.assertEqual(sorted(s["pid"] for s in stopped), sorted([parent, child]))
        self.assertFalse(self.listening(parent_port) or self.listening(child_port))

    def test_a_pid_given_to_a_new_process_is_not_signalled(self):
        """Between the look and the signal the process ended and its pid went to another: its start time
        differs, so nothing is sent to it."""
        pid, port = self.server(tag="f#1")
        real, calls = self.reap._table, []

        def table():
            t = real()
            calls.append(1)
            if t and len(calls) > 1 and pid in t:
                t[pid] = t[pid][:3] + ("Thu Jan  1 00:00:00 2099",)
            return t
        self.patched(self.reap, "_table", table)
        self.reap.reap("f#1", self.wt, grace=0.5)
        self.assertTrue(self.alive(pid) and self.listening(port))

    def test_an_orphan_with_a_hidden_environment_goes_by_its_folder(self):
        """A server whose environment can't be read goes when it runs inside the task's own worktree and nobody
        else is its parent; one elsewhere stays, and so does one inside whose environment says it isn't ours."""
        inside, _ = self.server(cwd=os.path.join(self.wt, "web"))
        os.makedirs(os.path.join(self.root, "elsewhere"))
        outside, _ = self.server(cwd=os.path.join(self.root, "elsewhere"))
        readable, _ = self.server(cwd=os.path.join(self.wt, "web"))
        if self.ppid(inside) != 1:
            self.skipTest("orphans go to a subreaper here, not pid 1")
        self.hidden(inside, outside)
        stopped = self.reap.reap("f#1", self.wt)
        self.assertEqual([s["pid"] for s in stopped], [inside])
        self.assertFalse(self.alive(inside))
        self.assertTrue(self.alive(outside) and self.alive(readable))

    def test_nothing_without_a_worktree_for_untagged_ones(self):
        pid, _ = self.server()
        self.hidden(pid)
        self.assertEqual(self.reap.reap("f#1", None), [])
        self.assertTrue(self.alive(pid))

    def test_none_when_hc_cant_say_which_terminals_are_live(self):
        pid, _ = self.server(tag="f#1")
        self.patched(self.reap, "hc_json", lambda *a: None)
        self.assertIsNone(self.reap.reap("f#1", self.wt))
        self.assertTrue(self.alive(pid))

    def test_herdrs_own_processes_are_kept(self):
        kept = self.reap.kept
        for argv in (["/usr/bin/python3", "/home/x/.local/bin/herdr-task", "_track", "4", "t1"], ["hc", "server"],
                     ["/Applications/Herdr.app/Contents/MacOS/Herdr"], ["/home/x/.local/bin/herdr-core", "connect"],
                     ["/opt/chrome", "--user-data-dir=/home/x/.local/state/shepherdr/browser/f-1"], []):
            self.assertTrue(kept(argv), argv)
        for argv in (["node", "server.js"], ["php", "-S", "127.0.0.1:18028"], ["npm", "run", "start"]):
            self.assertFalse(kept(argv), argv)

    def test_a_remote_lane_goes_here_by_its_key_only(self):
        """Its helpers run here; its worktree is the other machine's path, never a cwd fallback here."""
        s = Store([{"id": 1, "title": "x", "state": "done", "mode": "worktree", "worktree": self.wt,
                    "lane": {"machine": "vm"}, "agents": []}])
        got = []
        self.patched(self.reap, "reap", lambda *a, **k: got.append(a) or [])
        self.reap.reap_task(s, s.data["tasks"][0], "done")
        self.assertEqual(got, [("f#1", None, "SHEP-1", "done")])

    def test_not_done_until_each_one_is_seen_to_have_ended(self):
        """A process still there after SIGKILL, or ps not answering while it waits: None (looked at again)."""
        pid, _ = self.server(tag="f#1")
        self.patched(self.reap.os, "kill", lambda *a: None)
        self.patched(self.reap.os, "killpg", lambda *a: None)
        self.patched(self.reap, "KILL_WAIT_S", 0.2)
        self.assertIsNone(self.reap.reap("f#1", self.wt, grace=0.2))
        self.assertTrue(self.alive(pid))
        real, calls = self.reap._table, []
        self.patched(self.reap, "_table", lambda: calls.append(1) or (real() if len(calls) < 3 else None))
        self.assertIsNone(self.reap.reap("f#1", self.wt, grace=0.2))

    def test_the_project_folder_itself_is_never_the_cwd_fallback(self):
        s = Store([{"id": 1, "title": "x", "state": "done", "mode": "here", "worktree": self.wt, "agents": []}])
        got = []
        self.patched(self.reap, "reap", lambda *a, **k: got.append(a) or [])
        self.reap.reap_task(s, s.data["tasks"][0], "done")
        self.assertEqual(got, [("f#1", None, "SHEP-1", "done")])

    def test_one_read_tells_which_tasks_may_have_left_something(self):
        """The tick reads what runs once for every task: a task whose key nothing carries, and with no hidden
        orphan in its worktree, is not looked at again."""
        ours, _ = self.server(tag="f#1")
        hidden, _ = self.server(cwd=os.path.join(self.wt, "web"))
        self.hidden(hidden)
        keys, cwds = self.reap.leftovers()
        self.assertIn("f#1", keys)
        if self.ppid(hidden) == 1:
            self.assertIn(os.path.realpath(os.path.join(self.wt, "web")), [os.path.realpath(c) for c in cwds])
        s = Store([{"id": 3, "title": "x", "state": "running", "mode": "worktree", "worktree": os.path.join(self.root, "other"),
                    "agents": []}])
        self.patched(self.reap, "reap", lambda *a, **k: self.fail("looked at a task nothing can be"))
        self.assertEqual(self.reap.reap_task(s, s.data["tasks"][0], "lane-closed", (keys, cwds)), [])

    # Through the real closeout paths: only hc is faked.

    def closeout(self):
        """Task SHEP-1 with its worktree, plus SHEP-2's server in the same folder; the tick's and rm's hc fakes."""
        import argparse
        import herdr_task.tick as tick
        import herdr_task.commands as commands
        store = Store([{"id": 1, "title": "Shop", "state": "running", "mode": "worktree", "worktree": self.wt,
                        "agents": [{"address": "t1", "at": 1000}]},
                       {"id": 2, "title": "Other", "state": "running", "mode": "worktree", "worktree": self.wt,
                        "agents": [{"address": "t2", "at": 1000}]}])
        for mod, name, value in ((tick, "store_files", lambda folder=None: ["list"]),
                                 (tick, "read_list", lambda p: {"folder": self.root, "slug": "f", "tasks": store.data["tasks"]}),
                                 (tick, "Store", lambda loc: store), (tick, "locate", lambda f: {}),
                                 (tick, "hc_json", lambda *a: {"terminals": [{"address": "t2", "state": "live"}] if "herdr.task=f#2" in a else []}),
                                 (tick, "live_agents", lambda key: []),
                                 (commands, "open_store", lambda args, write=True: store), (commands, "say", lambda *a: None),
                                 (commands, "live_agents", lambda key: []), (commands, "live_helpers", lambda key: []),
                                 (commands, "stop_note", lambda *a, **k: None)):
            self.patched(mod, name, value)
        ours, theirs = self.server(tag="f#1"), self.server(tag="f#2")
        self.terms = [{"address": "t2", "state": "live"}]
        return tick, commands, store, ours, theirs, argparse.Namespace(id="SHEP-1", json=True, folder=None)

    def assert_closed(self, ours, theirs):
        self.assertFalse(self.alive(ours[0]) or self.listening(ours[1]))
        self.assertTrue(self.alive(theirs[0]) and self.listening(theirs[1]))

    def test_closeout_through_its_terminals_ending(self):
        tick, _, store, ours, theirs, _ = self.closeout()
        report = {}
        tick.lane_close_pass(report)                               # hc ls of each task: no live terminal left
        self.assertEqual(report["reaped"][0], {"task": "SHEP-1", "processes": [ours[0]]})
        self.assert_closed(ours, theirs)
        self.assertEqual(store.data["tasks"][0]["reaped_at"], 1000)               # the start it was checked for

    def test_closeout_through_done(self):
        tick, _, store, ours, theirs, _ = self.closeout()
        store.data["tasks"][0].update(state="done", done_at=1)
        tick.end_done(store, store.data["tasks"][0], {})
        self.assert_closed(ours, theirs)
        self.assertIn("ended_at", store.data["tasks"][0])

    def test_closeout_through_rm(self):
        _, commands, store, ours, theirs, args = self.closeout()
        commands.cmd_rm(args)
        self.assert_closed(ours, theirs)
        self.assertEqual([t["id"] for t in store.data["tasks"]], [2])


class LaneCloses(unittest.TestCase):
    """SHEP-10: each way a lane closes asks reap_task() once: Done with its terminals ended and rm (after ending
    the task's own terminals, never the caller's), and the tick for a lane whose terminals all ended."""

    def setUp(self):
        from unittest import mock
        import types
        sys.path.insert(0, BIN)
        import herdr_task.commands as commands
        import herdr_task.tick as tick
        self.mock, self.commands, self.tick = mock, commands, tick
        self.store = Store([{"id": 1, "title": "Shop", "state": "running", "mode": "worktree", "worktree": "/wt/1",
                             "agents": [{"address": "t1", "at": 1000}]}])
        self.task = self.store.data["tasks"][0]
        self.reaped, self.ran, self.live, self.helpers, self.listed, self.failing = [], [], [], [], {"terminals": []}, set()
        self.answers, self.asked = [], []
        fake_reap = lambda s, t, why, found=None: self.reaped.append((s.ref(t), why)) or (self.answers.pop(0) if self.answers else [{"pid": 4242}])
        for mod, name, value in ((tick, "reap_task", fake_reap), (commands, "reap_task", fake_reap),
                                 (tick, "leftovers", lambda: ({"f#1"}, [])),
                                 (commands, "open_store", lambda args, write=True: self.store),
                                 (commands, "say", lambda *a: None),
                                 (commands, "run", lambda args, **k: self.ran.append(args) or types.SimpleNamespace(
                                     returncode=1 if args[-1] in self.failing else 0)),
                                 (commands, "stop_note", lambda *a, **k: None),
                                 (commands, "live_agents", lambda key: list(self.live)),
                                 (commands, "live_helpers", lambda key: list(self.helpers)),
                                 (tick, "live_agents", lambda key: list(self.live)), (tick, "detail", lambda k: k),
                                 (tick, "store_files", lambda folder=None: ["list"]),
                                 (tick, "read_list", lambda p: {"folder": "/", "slug": "f", "tasks": self.store.data["tasks"]}),
                                 (tick, "Store", lambda loc: self.store), (tick, "locate", lambda f: {}),
                                 (tick, "hc_json", lambda *a: self.asked.append(a) or self.listed)):
            p = mock.patch.object(mod, name, value)
            p.start()
            self.addCleanup(p.stop)

    def args(self, **kw):
        import argparse
        return argparse.Namespace(id="SHEP-1", json=True, folder=None, **kw)

    def test_done_reaps_once_its_terminals_are_gone(self):
        self.task.update(state="done", done_at=1)
        report = {}
        self.tick.end_done(self.store, self.task, report)
        self.assertEqual(self.reaped, [("SHEP-1", "done")])
        self.assertEqual(report["reaped"], [{"task": "SHEP-1", "processes": [4242]}])
        self.assertIn("ended_at", self.task)

    def test_done_waits_while_a_terminal_is_live(self):
        import herdr_task.base as base
        self.task.update(state="done", done_at=base.now())          # inside the grace: nothing ends yet
        self.live = [{"address": "t1", "state": "live"}]
        self.tick.end_done(self.store, self.task, {})
        self.assertEqual(self.reaped, [])

    def test_done_looks_again_while_hc_or_ps_cant_say(self):
        """hc down: the task stays to be ended (and its worktree kept), and the next tick reaps."""
        self.task.update(state="done", done_at=1)
        self.answers = [None]
        self.tick.end_done(self.store, self.task, {})
        self.assertNotIn("ended_at", self.task)
        self.tick.end_done(self.store, self.task, {})
        self.assertIn("ended_at", self.task)
        self.assertEqual(len(self.reaped), 2)

    def test_rm_ends_its_terminals_then_reaps_then_removes(self):
        self.live = [{"address": "t1"}, {"address": "t7"}]
        self.helpers = [{"address": "t2"}]
        seen = []
        self.commands.reap_task = lambda s, t, why: seen.append([x["id"] for x in s.data["tasks"]]) or []
        with self.mock.patch.dict(os.environ, {"HC_TERMINAL_ID": "t7"}):   # rm run from one of its own terminals
            self.commands.cmd_rm(self.args())
        self.assertEqual(self.ran, [["hc", "kill", "t1"], ["hc", "kill", "t2"]])
        self.assertEqual(seen, [[1]])                               # still listed while its lane closes
        self.assertEqual(self.store.data["tasks"], [])

    def test_rm_keeps_the_task_while_its_lane_may_still_run(self):
        """A terminal that did not end, or hc or ps not answering: the task stays (a later closeout goes by it)."""
        import herdr_task.base as base
        self.live, self.failing = [{"address": "t1"}, {"address": "t9"}], {"t9"}
        with self.assertRaisesRegex(base.Fail, "t9 did not end"):
            self.commands.cmd_rm(self.args())
        self.assertEqual(self.reaped, [])
        self.live, self.answers = [], [None]
        with self.assertRaisesRegex(base.Fail, "Try again"):
            self.commands.cmd_rm(self.args())
        self.assertEqual([t["id"] for t in self.store.data["tasks"]], [1])
        self.commands.cmd_rm(self.args())
        self.assertEqual(self.store.data["tasks"], [])

    def test_the_tick_reaps_a_lane_whose_terminals_all_ended_once(self):
        report = {}
        self.tick.lane_close_pass(report)
        self.tick.lane_close_pass(report)
        self.assertEqual(self.reaped, [("SHEP-1", "lane-closed")])
        self.assertEqual(report["reaped"], [{"task": "SHEP-1", "processes": [4242]}])
        self.task["agents"].append({"address": "t3", "at": self.task["reaped_at"] + 1})   # started again
        self.tick.lane_close_pass({})
        self.assertEqual(len(self.reaped), 2)

    def test_a_lane_started_again_during_the_pass_waits_for_the_next_tick(self):
        """hc's answer was for the lane as it was: a start since (before the list's lock) is not stamped clean."""
        def restarted():
            self.task["agents"].append({"address": "t5", "at": 2000})
            return ({"f#1"}, [])
        with self.mock.patch.object(self.tick, "leftovers", restarted):
            self.tick.lane_close_pass({})
        self.assertEqual(self.reaped, [])
        self.assertNotIn("reaped_at", self.task)

    def test_the_tick_waits_while_any_terminal_of_the_task_is_live(self):
        self.listed = {"terminals": [{"address": "t2", "state": "live"}]}     # its reviewer still works
        self.tick.lane_close_pass({})
        self.listed = None                                          # hc can't say
        self.tick.lane_close_pass({})
        self.listed, self.answers = {"terminals": []}, [None]       # ps can't say
        self.tick.lane_close_pass({})
        self.assertNotIn("reaped_at", self.task)
        self.tick.lane_close_pass({})
        self.assertIn("reaped_at", self.task)

    def test_the_tick_covers_done_and_remote_lanes_not_never_started_tasks(self):
        """Done: a reviewer that outlived end_done()'s reap. A lane on another machine: its helpers here."""
        self.store.data["tasks"] += [{"id": 2, "state": "done", "ended_at": 9, "reviewers": [{"address": "t4", "at": 5}]},
                                     {"id": 3, "state": "running", "lane": {"machine": "vm"}, "agents": [{"address": "vm/t5", "at": 5}]},
                                     {"id": 4, "state": "queued", "agents": []}]
        self.tick.lane_close_pass({})
        self.assertEqual(sorted(self.reaped), [("SHEP-1", "lane-closed"), ("SHEP-2", "lane-closed"), ("SHEP-3", "lane-closed")])

    def test_the_tick_asks_hc_by_label_only_about_lanes_something_may_be_left_from(self):
        """One hc ls passes over a lane whose worker is still live (SHEP-2); one whose known terminals ended and
        nothing running can be its (SHEP-3) is done with; SHEP-1's key is on a process, so hc is asked by label
        (a helper of its own is still live) and it waits."""
        self.store.data["tasks"] += [{"id": 2, "state": "running", "agents": [{"address": "t2", "at": 3000}]},
                                     {"id": 3, "state": "done", "agents": [{"address": "t3", "at": 2000}]}]
        self.listed = {"terminals": [{"address": "t2", "state": "live"}]}
        self.tick.lane_close_pass({})
        self.assertEqual(self.asked, [("ls",), ("ls", "--label", "herdr.task=f#1")])
        self.assertEqual(self.reaped, [("SHEP-3", "lane-closed")])
        self.assertEqual([t.get("reaped_at") is not None for t in self.store.data["tasks"]], [False, False, True])


class Store:
    """Enough of herdr_task.store.Store for the commands, in memory."""
    def __init__(self, tasks):
        self.data, self.loc, self.dirty, self.write = {"tasks": tasks}, {"folder": "/f", "kind": "repo", "name": "f"}, False, True
        self.prefix, self.slug = "SHEP", "f"

    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False

    def find(self, ref):
        return next(t for t in self.data["tasks"] if t["id"] == int(str(ref).split("-")[-1]))

    def ref(self, t):
        return f"SHEP-{t['id']}"

    def key(self, t):
        return f"f#{t['id']}"


class Kinds(unittest.TestCase):
    """The agent kinds table (lib/kinds.json), as herdr-task starts, resumes and names each CLI."""

    def run_py(self, code):
        pre = "import sys; sys.dont_write_bytecode = True; sys.path.insert(0, sys.argv[1]); "
        p = subprocess.run([sys.executable, "-c", pre + code, BIN], capture_output=True, text=True)
        self.assertEqual(p.returncode, 0, p.stderr)
        return p.stdout.strip()

    def test_table_is_the_source(self):
        with open(os.path.join(ROOT, "lib", "kinds.json")) as f:
            table = {k: v for k, v in json.load(f).items() if not k.startswith("_")}
        for key in ("claude", "codex", "pi", "pii", "grok", "hermes", "amp", "cursor"):
            self.assertIn(key, table)
        for key, k in table.items():
            self.assertTrue(k["run"] and k["name"], key)
            self.assertIsInstance(k["perms"], list, key)
            self.assertIsInstance(k["models"], list, key)
        with open(os.path.join(BIN, "herdr_task", "kinds.json")) as f:
            self.assertEqual({k: v for k, v in json.load(f).items() if not k.startswith("_")}, table, "run bin/sync-shared")
        with open(os.path.join(ROOT, "core", "kinds.js")) as f:
            js = f.read()
        self.assertEqual(json.loads(js.split("export const KINDS = ", 1)[1].rstrip().rstrip(";")), table, "run bin/sync-shared")

    def test_start_argv(self):
        out = self.run_py(
            "from herdr_task.settings import argv_for, argv_model, agent_key, AGENTS; import json;"
            "print(json.dumps(["
            "argv_for({'agent': 'pi', 'model': 'clawrouter/claude-opus-5-5-200k', 'effort': 'high'}),"
            "argv_for({'agent': 'pii', 'model': 'clawrouter/gpt-6-luna'}),"
            "argv_for({'agent': 'grok', 'model': 'grok-4', 'effort': 'high', 'perm': 'full'}),"
            "argv_for({'agent': 'hermes', 'model': 'anthropic/claude-sonnet-4.6', 'effort': 'xhigh', 'perm': 'full'}),"
            "argv_for({'agent': 'amp', 'model': 'ignored', 'effort': 'ultra'}),"
            "argv_for({'agent': 'cursor', 'model': 'claude-opus-4-8', 'effort': 'high', 'perm': 'plan'}),"
            "argv_for({'agent': 'claude', 'model': 'opus', 'effort': 'high'}),"
            "argv_model(['pi', '--model', 'clawrouter/x', '--thinking', 'low']),"
            "argv_model(['cursor-agent', '--model', 'm[effort=low]']),"
            "agent_key(['/usr/local/bin/cursor-agent']), agent_key(['pi']), sorted(AGENTS)]))")
        got = json.loads(out)
        self.assertEqual(got[0], ["pi", "--model", "clawrouter/claude-opus-5-5-200k", "--thinking", "high"])
        self.assertEqual(got[1], ["pii", "--model", "clawrouter/gpt-6-luna"])
        self.assertEqual(got[2], ["grok", "--model", "grok-4", "--reasoning-effort", "high", "--always-approve"])
        self.assertEqual(got[3], ["hermes", "-m", "anthropic/claude-sonnet-4.6", "--reasoning", "xhigh", "--yolo"])
        self.assertEqual(got[4], ["amp", "--mode", "ultra"])
        self.assertEqual(got[5], ["cursor-agent", "--model", "claude-opus-4-8[effort=high]", "--mode", "plan"])
        self.assertEqual(got[6][:5], ["claude", "--model", "opus", "--effort", "high"])
        self.assertEqual(got[7], ["clawrouter/x", "low"])
        self.assertEqual(got[8], ["m", "low"])
        self.assertEqual(got[9:11], ["cursor", "pi"])
        self.assertEqual(got[11], ["amp", "claude", "codex", "cursor", "grok", "hermes", "pi", "pii"])

    def test_bad_effort_refused(self):
        out = self.run_py("from herdr_task.settings import argv_for; from herdr_task.base import Fail\n"
                          "try: argv_for({'agent': 'pi', 'effort': 'ultra'}); print('no')\n"
                          "except Fail as e: print('fail', e)")
        self.assertTrue(out.startswith("fail Pi has no 'ultra'"), out)

    def test_non_codex_reviewer_models_skip_codex_validation(self):
        out = self.run_py(
            "from unittest import mock; from herdr_task import settings as S\n"
            "with mock.patch.object(S, 'codex_lacks', side_effect=AssertionError('queried Codex')):\n"
            " for k in ('pi', 'pii', 'grok', 'claude'):\n"
            "  S.check_reviewer_model({'reviewer': k, 'reviewer_model': 'clawrouter/x'})\n"
            "print('ok')")
        self.assertEqual(out, "ok")

    def test_low_priority_keeps_nice_without_taskpolicy(self):
        out = self.run_py(
            "from herdr_task import launch; import tempfile, os, subprocess\n"
            "with tempfile.TemporaryDirectory() as root:\n"
            " p = os.path.join(root, 'taskpolicy')\n"
            " with open(p, 'w') as f: f.write('#!/bin/sh\\nexit 97\\n')\n"
            " os.chmod(p, 0o755)\n"
            " env = {**os.environ, 'PATH': root + os.pathsep + os.environ['PATH']}\n"
            " low = launch.LOW.replace('/proc/self/oom_score_adj', os.path.join(root, 'none', 'oom'))\n"
            " r = subprocess.run(['sh', '-c', low, 'herdr-low', 'true'], env=env)\n"
            " assert r.returncode == 0, r.returncode\n"
            " assert 'exec nice -n 10' in low\n"
            "print('ok')")
        self.assertEqual(out, "ok")

    def test_pi_session_paths_preserve_hyphens(self):
        out = self.run_py(
            "from herdr_task import kinds as K; import json, os;"
            "paths = ['/repo-', '/-repo', '/a//b/../repo-', '/'];"
            "print(json.dumps([[os.path.basename(K.session_dir(k, p)) for p in paths] "
            "for k in ('pi', 'pii')]))")
        self.assertEqual(json.loads(out), [["--repo---", "---repo--", "--a-repo---", "----"]] * 2)

    def test_resume_and_sessions(self):
        out = self.run_py(
            "from herdr_task.launch import resume_argv; from herdr_task import kinds as K; import json;"
            "print(json.dumps(["
            "resume_argv(['pi', '--model', 'x'], 'abc'), resume_argv(['codex', '--no-daemon'], 'u'), resume_argv(['claude'], 'u'),"
            "resume_argv(['amp', '--mode', 'high'], 'T-1'), resume_argv(['grok'], 'g'), resume_argv(['hermes'], 'h'),"
            "resume_argv(['cursor-agent'], 'c'), resume_argv(['nvim'], 'x'),"
            "K.session_dir('pi', '/a/b c').split('/')[-1], K.session_dir('pii', '/a/b').split('/')[-1], K.session_dir('grok', '/a'),"
            "K.session_id('pi', '/d/2026-11-04T12-46-01-986Z_01a1a698-4f02-7475-a76f-678b2b1a1306.jsonl'),"
            "K.session_id('claude', '/d/01a1a698-4f02-7475-a76f-678b2b1a1306.jsonl')]))")
        got = json.loads(out)
        self.assertEqual(got[0], ["pi", "--model", "x", "--session", "abc"])
        self.assertEqual(got[1], ["codex", "resume", "--no-daemon", "u"])
        self.assertEqual(got[2], ["claude", "--permission-mode", "default", "--resume", "u"])
        self.assertEqual(got[3], ["amp", "threads", "continue", "T-1", "--mode", "high"])
        self.assertEqual(got[4:7], [["grok", "--resume", "g"], ["hermes", "--resume", "h"], ["cursor-agent", "--resume", "c"]])
        self.assertIsNone(got[7])
        self.assertEqual(got[8:11], ["--a-b c--", "--a-b--", None])
        self.assertEqual(got[11], "01a1a698-4f02-7475-a76f-678b2b1a1306")
        self.assertEqual(got[12], "01a1a698-4f02-7475-a76f-678b2b1a1306")


class Scheduled(unittest.TestCase):
    """APP-38: a task that starts by itself at a time (--at "fri 8:15", --in 6h). A real task list on
    disk in a throwaway store and a throwaway git repo; only starting an agent, hc and the clock are faked."""

    def setUp(self):
        import argparse
        import contextlib
        import io
        import shutil
        from unittest import mock
        sys.path.insert(0, BIN)
        import herdr_task.commands as commands
        import herdr_task.queues as queues
        import herdr_task.settings as settings
        import herdr_task.store as store
        import herdr_task.tick as tick
        from herdr_task.base import Fail
        self.commands, self.tick, self.store_mod, self.Fail = commands, tick, store, Fail
        self.argparse, self.io, self.redirect = argparse, io, contextlib.redirect_stdout
        self.tmp = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.folder = os.path.join(self.tmp, "app")
        os.makedirs(self.folder)
        subprocess.run(["git", "init", "-q", "-b", "main", self.folder], check=True)
        subprocess.run(["git", "-C", self.folder, "-c", "user.name=T", "-c", "user.email=t@example.com", "commit", "-q",
                        "--allow-empty", "-m", "base"], check=True)
        self.started, self.clock = [], None

        def begin(s, t, argv, space, parent=None):
            t["state"], t["started"] = "running", 1
            for k in ("queue", "queued_at", "held", "scheduled_for"):
                t.pop(k, None)
            s.dirty = True
            self.started.append((s.ref(t), argv, space, parent))
            return {"address": "t9", "agent": "claude"}

        later = lambda: self.clock if self.clock is not None else int(__import__("time").time() * 1000)
        patches = [mock.patch.object(store, "STORE", os.path.join(self.tmp, "tasks")),
                   mock.patch.object(settings, "SETTINGS", os.path.join(self.tmp, "settings.json")),
                   mock.patch.dict(os.environ, {"HC_TERMINAL_ID": ""}),
                   mock.patch.object(commands, "begin", begin), mock.patch.object(tick, "begin", begin),
                   mock.patch.object(commands, "ensure_scheduler", lambda quiet=False: {}),
                   mock.patch.object(commands, "default_space", lambda: "sp1"),
                   mock.patch.object(commands, "caller_space", lambda: None),
                   mock.patch.object(commands, "worker_argv", lambda s, t, space, key=None: ["claude"]),
                   mock.patch.object(tick, "worker_argv", lambda s, t, space, key=None: ["claude"]),
                   mock.patch.object(commands, "live_agents", lambda key: []),
                   mock.patch.object(queues, "live_agents", lambda key: []),
                   mock.patch.object(queues, "machine_hold", lambda: None),
                   mock.patch.object(tick, "machine_hold", lambda: None),
                   mock.patch.object(tick, "now", later)]
        for p in patches:
            p.start()
            self.addCleanup(p.stop)

    def run_cmd(self, fn, **kw):
        base = dict(folder=self.folder, json=True, id=None, title=None, prompt=None, prompt_file=None, here=False,
                    worktree=False, after=None, space=None, at=None, in_=None, agent=None, model=None, effort=None,
                    argv=None, parent=None, now=False, base=None, start_notes=None, finish_notes=None, set=None)
        args = self.argparse.Namespace(**{**base, **kw})
        out = self.io.StringIO()
        with self.redirect(out):
            fn(args)
        return json.loads(out.getvalue())

    def add(self, title, **kw):
        return self.run_cmd(self.commands.cmd_add, title=title, **kw)

    def tick_at(self, ms):
        """One tick at that moment, the list read fresh from disk (as after a restart)."""
        self.clock = ms
        report = {"started": [], "done": [], "attention": [], "fired": []}
        with self.store_mod.Store(self.store_mod.locate(self.folder)) as s:
            self.tick.tick_store(s, report)
        return [x["ref"] for x in report["started"]]

    def task(self, n):
        with self.store_mod.Store(self.store_mod.locate(self.folder), write=False) as s:
            return dict(s.find(n))

    def test_parsing_absolute_relative_and_refused(self):
        import datetime
        from herdr_task.when import parse_at, parse_in, when_from
        thu = int(datetime.datetime(2026, 11, 5, 10, 0).timestamp() * 1000)  # a Thursday, 10:00
        at = lambda words: datetime.datetime.fromtimestamp(parse_at(words, thu) / 1000).strftime("%a %Y-%m-%d %H:%M")
        self.assertEqual(at("2026-11-06 09:00"), "Fri 2026-11-06 09:00")
        self.assertEqual(at("tomorrow 9:00"), "Fri 2026-11-06 09:00")
        self.assertEqual(at("fri 8:15"), "Fri 2026-11-06 08:15")
        self.assertEqual(at("thu 9:00"), "Thu 2026-11-12 09:00")  # passed today: next week's
        self.assertEqual(at("today 18:00"), "Thu 2026-11-05 18:00")
        self.assertEqual(at("9:00"), "Fri 2026-11-06 09:00")  # a bare time: the next one
        self.assertEqual(at("next friday at 5:30 pm"), "Fri 2026-11-06 17:30")
        self.assertEqual([parse_in(x) // 60000 for x in ("6h", "90m", "2 days", "6 hours", "1h 30m", "in 6 hours")],
                         [360, 90, 2880, 360, 90, 360])
        for words in ("soon", "tomorrow", "blah 9:00", "25:00", "2026-02-30 9:00", "2026-11-06"):
            with self.assertRaises(self.Fail, msg=words) as e:
                parse_at(words, thu)
            self.assertRegex(str(e.exception), r"tomorrow 9:00|No such date|2026-11-06 09:00")
        for words in ("6", "soon", "6 parsecs", ""):
            with self.assertRaises(self.Fail, msg=words) as e:
                parse_in(words)
            self.assertTrue("6h" in str(e.exception) or "how long" in str(e.exception), str(e.exception))
        with self.assertRaises(self.Fail):
            when_from("2020-01-01 09:00", None)  # passed
        self.assertEqual(when_from("in 6 hours", None, thu), thu + 6 * 3600000)  # a span where a time goes: from now
        with self.assertRaises(self.Fail) as e:
            when_from("whenever", None, thu)
        self.assertIn('"tomorrow 9:00"', str(e.exception))
        with self.assertRaises(self.Fail):
            self.add("Both", at="18:00", in_="6h")  # one or the other (argparse refuses it too)

    def test_automations_once_takes_the_same_words(self):
        import datetime
        from herdr_task.automations import parse_every
        r = parse_every("once tomorrow 9:00")
        tomorrow = datetime.date.today() + datetime.timedelta(days=1)
        self.assertEqual(r, {"text": "once tomorrow 9:00", "kind": "once", "at": f"{tomorrow:%Y-%m-%d} 09:00"})
        self.assertEqual(parse_every("once 2026-11-05 9:00")["at"], "2026-11-05 09:00")
        with self.assertRaises(self.Fail):
            parse_every("once whenever")

    def test_it_starts_on_time_not_before(self):
        import time
        v = self.add("Nightly cleanup", in_="6h")
        self.assertEqual(v["status"], "scheduled")
        self.assertEqual(v["status_text"], "Scheduled")
        self.assertRegex(v["why"], r"^Starts (Today|Tomorrow) \d+:\d\d \(in (5h \d+m|6h)\)$")
        due = v["scheduled_for"]
        self.assertAlmostEqual(due, time.time() * 1000 + 6 * 3600000, delta=5000)
        self.assertEqual(self.tick_at(due - 60000), [])
        self.assertEqual(self.task(1)["state"], "scheduled")
        self.assertEqual(self.tick_at(due + 1000), ["APP-1"])
        self.assertEqual(self.started, [("APP-1", ["claude"], "sp1", None)])  # the space it was added in
        t = self.task(1)
        self.assertEqual(t["state"], "running")
        self.assertNotIn("scheduled_for", t)
        self.assertEqual(self.tick_at(due + 20000), [])  # once

    def test_a_time_passed_while_the_machine_was_off_starts_once(self):
        v = self.add("Report", at="2099-01-01 09:00")
        self.assertEqual(v["status"], "scheduled")
        # The machine was off on the day: the first tick after (a fresh read of the list) starts it.
        a_day_late = v["scheduled_for"] + 86400000
        self.assertEqual(self.tick_at(a_day_late), ["APP-1"])
        self.assertEqual(self.tick_at(a_day_late + 15000), [])
        self.assertEqual(len(self.started), 1)

    def test_no_room_then_it_queues(self):
        from unittest import mock
        import herdr_task.queues as queues
        self.add("Busy one")
        self.run_cmd(self.commands.cmd_start, id="1", now=True)
        v = self.add("Later", in_="1h")
        with mock.patch.object(self.store_mod.Store, "max_running", lambda s: 1), \
                mock.patch.object(queues, "working", lambda s, t: t["state"] == "running"):
            self.assertEqual(self.tick_at(v["scheduled_for"] + 1000), [])
            self.assertEqual(self.task(2)["state"], "queued")

    def test_after_and_a_time_start_when_both_hold(self):
        self.add("First")
        v = self.add("Second", in_="1h", after="1")
        due = v["scheduled_for"]
        self.assertEqual(v["status"], "scheduled")
        self.assertEqual(self.tick_at(due + 1000), [])  # its time came, SHEP-1 isn't done
        self.assertEqual(self.task(2)["state"], "queued")
        with self.store_mod.Store(self.store_mod.locate(self.folder)) as s:
            s.find(1)["state"] = "done"
            s.dirty = True
        self.assertEqual(self.tick_at(due + 20000), ["APP-2"])
        # the other way round: done first, then its time
        self.add("Third")
        v = self.add("Fourth", in_="2h", after="3")
        with self.store_mod.Store(self.store_mod.locate(self.folder)) as s:
            s.find(3)["state"] = "done"
            s.dirty = True
        self.assertEqual(self.tick_at(v["scheduled_for"] - 60000), [])
        self.assertEqual(self.tick_at(v["scheduled_for"] + 1000), ["APP-4"])

    def test_start_at_now_reschedule_and_unschedule(self):
        self.add("Deploy")
        v = self.run_cmd(self.commands.cmd_start, id="1", at="2099-01-01 09:00", agent=None)
        self.assertEqual((v["status"], v["queue"]["space"]), ("scheduled", "sp1"))
        v = self.run_cmd(self.commands.cmd_edit, id="1", in_="3h")
        self.assertEqual(v["status"], "scheduled")
        self.assertEqual(v["queue"]["argv"], ["claude"])  # what start would use, kept
        v = self.run_cmd(self.commands.cmd_edit, id="1", at="")
        self.assertEqual(v["status"], "todo")
        self.assertNotIn("scheduled_for", v)
        self.run_cmd(self.commands.cmd_edit, id="1", at="tomorrow 9:00")
        self.assertEqual(self.task(1)["state"], "scheduled")
        v = self.run_cmd(self.commands.cmd_start, id="1", now=True)
        self.assertEqual(v["state"], "running")
        self.assertEqual([x[0] for x in self.started], ["APP-1"])
        with self.assertRaises(self.Fail):
            self.run_cmd(self.commands.cmd_edit, id="1", in_="1h")  # started: too late
        with self.assertRaises(self.Fail):
            self.add("Typo", at="fry 9:00")


class FastOffIsSaid(unittest.TestCase):
    """SHEP-41: a worker with Fast off runs standard even when config.toml sets service_tier."""

    def test_codex_fast_on_and_off(self):
        sys.path.insert(0, BIN)
        from herdr_task.settings import argv_for
        off = argv_for({"agent": "codex", "model": "gpt-x", "fast": False})
        self.assertIn('service_tier="default"', off)
        self.assertNotIn('service_tier="fast"', off)
        self.assertIn('service_tier="fast"', argv_for({"agent": "codex", "fast": True}))
        self.assertIn('{"fastMode": false}', argv_for({"agent": "claude", "fast": False}))


class AcceptCardArtifacts(unittest.TestCase):
    """SHEP-96: the Accept card links the task's other artifacts (a research report) beside its proof."""

    def test_its_other_artifacts_since_it_started(self):
        from unittest import mock
        sys.path.insert(0, BIN)
        import herdr_task.proof as proof
        arts = [{"id": "report-0003", "title": "SHEP-1: Three options", "task": "SHEP-1", "at": 300},
                {"id": "proof-0002", "title": "SHEP-1: Reactions · Proof", "task": "SHEP-1", "at": 200, "files": ["recipe.json"]},
                {"id": "other-0004", "title": "SHEP-2: Elsewhere", "task": "SHEP-2", "at": 400},
                {"id": "old-0001", "title": "SHEP-1: Before it started", "task": "SHEP-1", "at": 50}]
        s = Store([{"id": 1, "title": "Reactions", "state": "ready", "started": 100, "agents": []}])
        t = s.data["tasks"][0]
        with mock.patch.object(proof, "artifacts_of", lambda folder: arts):
            self.assertEqual(proof.task_artifacts(s, t, {"id": "proof-0002"}), [{"id": "report-0003", "title": "SHEP-1: Three options"}])
            self.assertEqual([a["id"] for a in proof.task_artifacts(s, t)], ["report-0003", "proof-0002"])


class ReviewerFlags(unittest.TestCase):
    """#803: add/edit's --reviewer-model and --reviewer-effort set the task's reviewer, as --set does."""

    def test_the_flags_set_the_reviewer(self):
        import argparse
        sys.path.insert(0, BIN)
        from herdr_task.settings import set_opts
        t = {}
        set_opts(t, argparse.Namespace(reviewer="codex", reviewer_model="gpt-5", reviewer_effort="xhigh"))
        self.assertEqual((t["reviewer"], t["reviewer_model"], t["reviewer_effort"]), ("codex", "gpt-5", "xhigh"))
        set_opts(t, argparse.Namespace(set=["reviewer-effort=high", "reviewer_model=default"]))
        self.assertEqual(t["reviewer_effort"], "high")
        self.assertNotIn("reviewer_model", t)


class MachineHoldFollowsSettings(unittest.TestCase):
    """#768: limits a tick kept in machine-hold.json (--machine/--hold) never shadow Settings >
    Machines saved after them; a newer --hold wins again. Throwaway files; nothing is sampled."""

    def setUp(self):
        import shutil
        from unittest import mock
        sys.path.insert(0, BIN)
        import herdr_task.machine as machine
        import herdr_task.queues as queues
        import herdr_task.settings as settings
        self.queues, self.tmp = queues, tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.settings = os.path.join(self.tmp, "shepherdr.json")
        busy = {"memory": 40, "load": 0.1, "cores": 4, "cpu": 3, "disk": 96}
        for mod, name, value in ((settings, "SETTINGS", self.settings), (queues, "HOLD_FILE", os.path.join(self.tmp, "machine-hold.json")),
                                 (machine, "sample", lambda: busy), (queues, "_hold", {})):
            p = mock.patch.object(mod, name, value)
            p.start()
            self.addCleanup(p.stop)

    def hold(self):
        self.queues._hold.clear()
        return self.queues.machine_hold()

    def save_settings(self, disk, at):
        with open(self.settings, "w") as f:
            json.dump({"machines": {"vm-demo": {"machine": {"start_disk": disk}}}}, f)
        os.utime(self.settings, (at, at))

    # A tick sends machine_limits(): every limit, the free-space floor included.
    SENT = {"start_load": 1.0, "start_memory": 80, "start_disk": 90, "start_disk_free": 25}

    def test_settings_saved_after_the_hold_win(self):
        self.queues.set_hold("vm-demo", dict(self.SENT))
        os.utime(self.queues.HOLD_FILE, (1000, 1000))
        self.assertEqual(self.hold(), "vm-demo's disk is 96% full")
        self.save_settings(100, 2000)  # raised in Settings > Machines
        self.assertIsNone(self.hold())
        self.queues.set_hold("vm-demo", dict(self.SENT))  # a newer tick's
        self.assertEqual(self.hold(), "vm-demo's disk is 96% full")

    def test_no_settings_file_keeps_the_hold(self):
        self.queues.set_hold("vm-demo", {"start_disk": 90, "start_disk_free": 25})
        self.assertEqual(self.hold(), "vm-demo's disk is 96% full")

    def test_explicit_cap_without_free_floor_is_honored(self):
        # An explicit 90 is a choice, even in a hold written before start_disk_free existed.
        self.queues.set_hold("vm-demo", {"start_load": 1.0, "start_memory": 80, "start_disk": 90})
        self.assertEqual(self.hold(), "vm-demo's disk is 96% full")


class DiskWarningOnly(unittest.TestCase):
    def test_warning_at_threshold_is_debounced_and_does_not_hold_queued_tasks(self):
        from unittest import mock
        sys.path.insert(0, BIN)
        from herdr_task import disk_warning, machine, queues, tick

        health = {"memory": 40, "load": 0.1, "cores": 4, "disk": 85,
                  "disks": [{"path": "home", "pct": 85, "free_gb": 35}]}
        store = Store([{"id": 1, "state": "queued", "queue": {"space": "s1", "argv": ["pi"]}}])
        store.max_running = lambda: 1
        with tempfile.TemporaryDirectory() as directory, \
                mock.patch.object(disk_warning, "WARNING_FILE", os.path.join(directory, "warning.json")), \
                mock.patch.object(machine, "MAC", True), \
                mock.patch.object(machine, "_disks", return_value=health["disks"]) as disks, \
                mock.patch.object(machine, "sample", return_value=health), \
                mock.patch.object(machine, "which", return_value="/fake/herdr-notify"), \
                mock.patch.object(disk_warning.subprocess, "run", return_value=subprocess.CompletedProcess([], 0)) as notify, \
                mock.patch.object(queues, "_hold", {"limits": {"start_disk": 85}, "machine": "fixture"}), \
                mock.patch.object(tick, "running_count", return_value=0), \
                mock.patch.object(tick, "refresh_ext"), \
                mock.patch.object(tick, "begin", return_value={"address": "t1"}) as begin, \
                mock.patch.dict(os.environ, {"SHEPHERDR_DISK_WARNING_PERCENT": "85"}):
            preview = mock.Mock(return_value=[{"decision": "would remove"}])
            report = {"started": []}
            disk_warning.warning_pass(report, preview)
            self.assertIn("85% full", report["disk_warning"])
            disks.assert_called_with((machine.HOME, "/", "/System/Volumes/Data"), percent=int)
            self.assertEqual(notify.call_args.args[0][1:5], ["--owner", "Shepherd - Herdr", "--status", "warning"])
            second = {}
            disk_warning.warning_pass(second, preview)
            self.assertIn("disk_warning", second)
            notify.assert_called_once()
            preview.assert_called_once()
            self.assertIsNone(queues.machine_hold())
            tick.tick_store(store, report)
            begin.assert_called_once()
            self.assertEqual(report["started"][0]["id"], 1)
            self.assertNotIn("held", store.data["tasks"][0])
            with mock.patch.dict(os.environ, {"SHEPHERDR_DISK_WARNING_PERCENT": "86"}):
                self.assertIsNone(disk_warning.warning())


class InstalledDiskStartLimits(unittest.TestCase):
    def test_percent_cap_and_free_space_floor(self):
        sys.path.insert(0, BIN)
        from herdr_task.machine import hold_reason

        for disk, free, limits, expected in (
            (97, 35, None, None),
            # An explicit cap is honored, with or without the free floor beside it.
            (97, 35, {"start_disk": 90}, "disk is 97% full"),
            (91, 35, {"start_disk": 90, "start_disk_free": 25}, "disk is 91% full"),
            (91, 35, {"start_disk": 97, "start_disk_free": 25}, None),
            (91, 35, {"start_disk": 95}, None),
            (96, 35, {"start_disk": 95}, "disk is 96% full"),
            (98, 35, None, "disk is 98% full"),
            (84, 24, None, "disk has 24 GiB free"),
            (96, 25, None, None),
        ):
            with self.subTest(disk=disk, free=free, limits=limits):
                health = {"memory": 40, "load": 0.1, "cores": 4, "disk": disk,
                          "disks": [{"pct": disk, "free_gb": free}]}
                self.assertEqual(hold_reason(health, limits), expected)

    def test_free_floor_counts_home_only(self):
        sys.path.insert(0, BIN)
        from herdr_task.machine import hold_reason
        health = {"memory": 40, "load": 0.1, "cores": 4, "disk": 60,
                  "disks": [{"path": "home", "pct": 60, "free_gb": 200}, {"path": "/tmp", "pct": 60, "free_gb": 3}]}
        self.assertIsNone(hold_reason(health, {"start_disk": 97, "start_disk_free": 25}))
        health["disks"][0]["free_gb"] = 20
        self.assertEqual(hold_reason(health, {"start_disk": 97, "start_disk_free": 25}), "disk has 20 GiB free")
        # /tmp's % full still counts toward the cap.
        health["disks"] = [{"path": "home", "pct": 60, "free_gb": 200}, {"path": "/tmp", "pct": 98, "free_gb": 3}]
        health["disk"] = 98
        self.assertEqual(hold_reason(health, {"start_disk": 97, "start_disk_free": 25}), "disk is 98% full")


class MacMemoryIsWhatMacOSCallsFree(unittest.TestCase):
    """SHEP-199 / GitHub #922: on a Mac the memory hold reads macOS's own free share
    (kern.memorystatus_level, the figure memory_pressure prints), not a sum of vm_stat pages that
    leaves out the cache macOS counts as free. Only sysctl and vm_stat are faked; the numbers are
    the report's: vm_stat's sum says 81% used, macOS says 39% free (61% used)."""

    TOTAL = 16 * 2 ** 30  # 16 GB, 16 KB pages: 1048576 pages
    VM_STAT = """Mach Virtual Memory Statistics: (page size of 16384 bytes)
Pages free:                                 40000.
Pages active:                              300000.
Pages inactive:                            120000.
Pages speculative:                           9000.
Pages throttled:                                0.
Pages wired down:                          150000.
Pages purgeable:                            30000.
File-backed pages:                          90000.
Anonymous pages:                           250000.
Pages stored in compressor:                 80000.
Pages occupied by compressor:               40000.
"""

    def setUp(self):
        from unittest import mock
        sys.path.insert(0, BIN)
        import herdr_task.machine as machine
        self.machine = machine
        self.sysctl_level = "39\n"
        fake = {"sysctl -n hw.memsize": "%d\n" % self.TOTAL, "vm_stat": self.VM_STAT}

        def run(argv, timeout=10):
            key = " ".join(argv)
            if key == "sysctl -n kern.memorystatus_level":
                return self.sysctl_level
            return fake.get(key, "")
        for name, value in (("MAC", True), ("_run", run)):
            p = mock.patch.object(machine, name, value)
            p.start()
            self.addCleanup(p.stop)

    def test_uses_the_free_share_macos_reports(self):
        total, used = self.machine._memory()
        self.assertEqual(total, self.TOTAL)
        self.assertEqual(round(used * 100 / total), 61)  # 100 - 39, not vm_stat's 81
        self.assertEqual(self.machine.sample()["memory"], 61)

    def test_without_the_sysctl_counts_vm_stat_pages(self):
        self.sysctl_level = ""
        total, used = self.machine._memory()
        # free + inactive + speculative + purgeable = 199000 of 1048576 pages: 81% used
        self.assertEqual(round(used * 100 / total), 81)


class ReviewedNamesItsCommit(unittest.TestCase):
    """#797: `reviewed --commit <sha>` records a round on the commit it reviewed, fixes committed
    since; only a commit on the task's branch. A throwaway git repo; hc and gh are never run."""

    def setUp(self):
        import argparse
        import shutil
        from unittest import mock
        sys.path.insert(0, BIN)
        import herdr_task.commands as commands
        self.commands, self.argparse = commands, argparse
        self.root = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.root, True)
        main, self.wt = os.path.join(self.root, "repo"), os.path.join(self.root, "wt")
        self.git(self.root, "init", "-q", "-b", "main", main)
        for k, v in (("user.name", "T"), ("user.email", "t@example.com"), ("commit.gpgsign", "false")):
            self.git(main, "config", k, v)
        self.git(main, "commit", "-q", "--allow-empty", "-m", "base")
        self.git(main, "commit", "-q", "--allow-empty", "-m", "elsewhere")
        self.other = self.git(main, "rev-parse", "HEAD")
        self.git(main, "worktree", "add", "-q", "-b", "task/1", self.wt, "HEAD~1")
        self.store = Store([{"id": 1, "title": "Reactions", "state": "running", "mode": "worktree", "worktree": self.wt,
                             "branch": "task/1", "base": "main", "start": self.git(self.wt, "rev-parse", "HEAD"), "agents": [],
                             "review_gate": True}])
        self.store.loc["folder"] = main
        self.task = self.store.data["tasks"][0]
        for name, value in (("open_store", lambda args, write=True: self.store), ("view", lambda s, t, live=None: dict(t)),
                            ("say", lambda *a: None), ("review_limits", lambda *a: (True, 3))):
            p = mock.patch.object(commands, name, value)
            p.start()
            self.addCleanup(p.stop)

    def git(self, cwd, *args):
        return subprocess.run(["git", "-C", cwd, *args], capture_output=True, text=True, check=True).stdout.strip()

    def commit(self, words):
        self.git(self.wt, "commit", "-q", "--allow-empty", "-m", words)
        return self.git(self.wt, "rev-parse", "HEAD")

    def reviewed(self, commit=None):
        self.commands.cmd_reviewed(self.argparse.Namespace(id="SHEP-1", json=True, folder=None, report="one major, fixed",
                                                           commit=commit))
        return self.task["reviews"][-1]["head"]

    def test_a_round_on_the_commit_it_reviewed(self):
        a = self.commit("reactions on the left")
        b = self.commit("the round's fixes")
        self.assertEqual(self.reviewed(a[:9]), a)
        self.task["head"] = b
        refusal = self.commands.review_refusal(self.store, self.task, self.wt)
        self.assertIn(f"your final commit {b[:7]} (rounds are recorded on {a[:7]})", refusal)
        self.assertEqual(self.reviewed(), b)  # by default HEAD, as before
        self.assertIsNone(self.commands.review_refusal(self.store, self.task, self.wt))

    def test_uncommitted_fixes_still_record_the_named_commit(self):
        a = self.commit("reactions on the left")
        with open(os.path.join(self.wt, "fix.txt"), "w") as f:
            f.write("a fix")
        self.git(self.wt, "add", "fix.txt")
        with self.assertRaises(Exception):
            self.reviewed()
        self.assertEqual(self.reviewed(a), a)

    def test_only_a_commit_on_its_branch(self):
        self.commit("reactions on the left")
        for bad in (self.other, "nope"):
            with self.assertRaises(Exception):
                self.reviewed(bad)
        self.assertNotIn("reviews", self.task)


if __name__ == "__main__":
    unittest.main()


class CleanEnv(unittest.TestCase):
    """SHEP-86: herdr-core's holder hands every terminal the environment it was started with, so a holder started from
    inside Claude Code would hand each agent that session's markers (transcripts off, no folder-trust prompt). A task's
    agent launched through launch() runs without them; the person's own Claude Code config stays. Fake values only:
    hc is never run, the launch's own argv runs for real with `env` as its agent."""
    MARKERS = {"CLAUDECODE": "1", "CLAUDE_PID": "4242", "CLAUDE_CODE_CHILD_SESSION": "1", "CLAUDE_CODE_SESSION_ID": "fake-session",
               "CLAUDE_CODE_ENTRYPOINT": "cli", "CLAUDE_CODE_MESSAGING_SOCKET": "/tmp/fake.sock", "CLAUDE_CODE_MESSAGING_TOKEN": "fake-token"}
    KEPT = {"CLAUDE_CONFIG_DIR": "/tmp/fake-claude", "CLAUDE_CODE_USE_BEDROCK": "1", "CLAUDE_CODE_DISABLE_AUTOUPDATER": "1", "FAKE_OTHER": "x"}

    def agent_env(self, argv):
        """What the agent at the end of a launch argv sees, started from a parent environment with the markers."""
        out = subprocess.run(argv, env={"PATH": os.environ["PATH"], "HOME": os.environ["HOME"], **self.MARKERS, **self.KEPT}, capture_output=True, text=True, timeout=20)
        self.assertEqual(out.returncode, 0, out.stderr)
        return dict(l.split("=", 1) for l in out.stdout.splitlines() if "=" in l)

    def test_a_task_agent_starts_without_a_parent_claude_session(self):
        from types import SimpleNamespace
        from unittest import mock
        sys.path.insert(0, BIN)
        import herdr_task.launch as L
        ran = []

        def run(argv, *a, **k):
            ran.append(argv)
            return subprocess.CompletedProcess(argv, 0, json.dumps({"address": "t9"}), "")
        s = SimpleNamespace(key=lambda t: "dev#6", dirty=False)
        task = {"id": 6, "title": "fake", "agents": []}
        with mock.patch.object(L, "run", run), mock.patch.object(L, "folder_for", lambda s, t: "/tmp"), \
                mock.patch.object(L, "agent_name", lambda *a: "dev-6-fake"), mock.patch.object(L, "track", lambda *a: None), \
                mock.patch.object(L, "coordinator_tab", lambda a: None), mock.patch.object(L, "own_argv", lambda a, *_: a), \
                mock.patch.object(L, "in_shell", lambda a: a), mock.patch.object(L, "low_priority", lambda a, n: a):
            L.launch(s, task, ["env"], "sp1")
        hc = ran[0]
        self.assertEqual(hc[:2], ["hc", "run"])
        env = self.agent_env(hc[hc.index("--") + 1:])
        for k in self.MARKERS:
            self.assertNotIn(k, env)
        for k, v in self.KEPT.items():
            self.assertEqual(env.get(k), v)
        self.assertEqual(env.get("HERDR_BROWSER_TASK"), "dev#6")  # what the launch sets on purpose stays

    def test_the_same_line_everywhere(self):
        """herdr-task, the window and the service (core/clean-env.js) and restart.sh clear the same names."""
        sys.path.insert(0, BIN)
        import herdr_task.launch as L
        js = subprocess.run(["sh", "-c", 'grep -o "export const CLEAN_ENV = .*" "$1"', "x", os.path.join(ROOT, "core", "clean-env.js")],
                            capture_output=True, text=True).stdout.strip()
        self.assertEqual(js.split("`")[1].replace("\\\\", "\\"), L.CLEAN_ENV)
        restart = os.path.join(ROOT, "mods", "coordinator", "restart.sh")
        line = subprocess.run(["bash", "-c", 'eval "$(grep "^clean=" "$1")"; printf %s "$clean"', "x", restart], capture_output=True, text=True).stdout
        self.assertEqual(line, L.CLEAN_ENV)
        self.assertEqual(self.agent_env(["sh", "-c", line + ' exec env']).keys() & self.MARKERS.keys(), set())


class Revive(unittest.TestCase):
    """SHEP-30:an Assistant or a task's agent the core gave a plain shell (a crash, a power loss, a
    reboot) gets its agent typed back into that shell, on its own session. A fake core in memory:
    hc and the agents' session files are never touched."""

    def setUp(self):
        from unittest import mock
        sys.path.insert(0, BIN)
        import herdr_task.revive as revive
        self.r, self.mock = revive, mock
        self.dir = tempfile.mkdtemp()
        self.log = os.path.join(self.dir, "S1.jsonl")
        open(self.log, "w").close()
        self.terms = {}
        self.sent, self.sent_env, self.screens, self.sessions = [], [], {}, {}

        def hc(args, env=None):
            out, code = "", 0
            if args[:2] == ["hc", "label"]:
                k, v = args[3].split("=", 1)
                self.terms[args[2]].setdefault("labels", {})[k] = v
            elif args[:2] == ["hc", "send"]:
                # each line first clears a parent Claude Code session's markers (SHEP-86)
                self.assertTrue(args[3].startswith(revive.CLEAN_ENV + " "), args[3])
                self.sent.append((args[2], args[3][len(revive.CLEAN_ENV) + 1:]))
                self.sent_env.append(env)
            elif args[:2] == ["hc", "read"]:
                out = self.screens.get(args[2], "")
            else:
                raise AssertionError(f"ran {args}")
            return subprocess.CompletedProcess(args, code, out, "")

        def hc_json(*args):
            if args == ("ls",):
                return {"terminals": [{"address": a, "state": t["state"]} for a, t in self.terms.items()]}
            if args[0] == "get":
                return json.loads(json.dumps(self.terms[args[1]]))
            raise AssertionError(f"hc {args}")
        self.tasks = {"dev#6": {"id": 6, "state": "running", "agents": []}}
        for name, value in (("run", hc), ("hc_json", hc_json), ("session_of", lambda pid: self.sessions.get(pid, (None, None))),
                            ("task_of", lambda k: self.tasks.get((k.get("labels") or {}).get("herdr.task")))):
            p = mock.patch.object(revive, name, value)
            p.start()
            self.addCleanup(p.stop)

    def assistant(self, addr="t1", pid=100, agent_pid=101, status="done"):
        self.terms[addr] = {"address": addr, "state": "live", "pid": pid, "cwd": "/home/me", "template": "assistant",
                            "argv": ["claude", "--model", "opus", "You are the coordinator..."], "status": {"state": status},
                            "foreground": {"pid": agent_pid, "name": "claude", "argv": ["/opt/claude", "--model", "opus", "You are..."], "cwd": "/home/me/app"},
                            "labels": {"herdr.role": "coordinator", "herdr.chat": "p1"}}
        self.sessions[agent_pid] = ("S1", self.log)

    def crash(self, addr, pid=200):
        """What the core does with a kept terminal whose program was lost: a shell, labels kept."""
        t = self.terms[addr]
        t.update(pid=pid, argv=["/bin/bash"], template=None, status=None, foreground={"pid": pid, "name": "bash", "argv": ["/bin/bash"], "cwd": t["cwd"]})

    def tick(self):
        report = {}
        self.r.revive_pass(report)
        return report

    def test_the_assistant_resumes_its_own_session(self):
        self.assistant()
        self.tick()
        rec = json.loads(self.terms["t1"]["labels"]["herdr.resume"])
        self.assertEqual((rec["session"], rec["argv"], rec["pid"], rec["shell"]), ("S1", ["claude", "--model", "opus"], 100, False))
        self.assertEqual(self.sent, [])
        self.crash("t1")
        report = self.tick()
        self.assertEqual(report["revived"], [{"terminal": "t1", "how": "resume", "session": "S1"}])
        self.assertEqual(self.sent, [("t1", "cd /home/me/app && command claude --model opus --resume S1")])
        # Once: the next tick types nothing again, even while the agent starts.
        self.tick()
        self.assertEqual(len(self.sent), 1)

    def test_the_line_goes_into_the_shell_with_no_caller(self):
        """SHEP-202 (GitHub #925): the scheduler runs under an agent's HC_TERMINAL_ID, and hc then wraps the typed
        line in <hc from=…> when the shell reports its status, so bash or zsh can't run it. Sent with no caller."""
        with self.mock.patch.dict(os.environ, {"HC_TERMINAL_ID": "t2"}):
            self.assistant()
            self.tick()
            self.crash("t1")
            self.tick()
            # None would mean the inherited environment, which holds HC_TERMINAL_ID here
            env = self.sent_env[0] if self.sent_env and self.sent_env[0] is not None else dict(os.environ)
        self.assertEqual(len(self.sent), 1)
        self.assertIn("command claude --model opus --resume S1", self.sent[0][1])
        self.assertNotIn("HC_TERMINAL_ID", env)
        self.assertIn("PATH", env)

    def test_a_working_agent_carries_on(self):
        self.assistant(status="working")
        self.tick()
        self.crash("t1")
        self.tick()
        self.assertIn("--resume S1 'Herdr restarted", self.sent[0][1])

    def test_an_agent_that_quit_at_its_shell_stays_there(self):
        """The same process (no crash): a person who quit the agent keeps their shell."""
        self.assistant()
        self.tick()
        t = self.terms["t1"]
        t["foreground"] = {"pid": 100, "name": "bash", "argv": ["/bin/bash"]}
        self.tick()
        self.assertEqual(self.sent, [])

    def test_a_gone_session_starts_a_new_assistant_that_says_so(self):
        self.assistant()
        self.tick()
        os.unlink(self.log)
        self.crash("t1")
        with self.mock.patch.object(self.r, "template_of", lambda name="assistant": ("claude", "---\ncommand: claude\n---\nYou are the Assistant.")):
            self.tick()
        line = self.sent[0][1]
        self.assertTrue(line.startswith("cd /home/me/app && command claude --model opus '<restart>Your earlier session is gone"), line)
        self.assertIn("You are the Assistant.", line)
        self.assertNotIn("--resume", line)

    def test_a_resume_the_cli_refuses_starts_anew_once(self):
        self.assistant()
        self.tick()
        self.crash("t1")
        self.tick()
        self.screens["t1"] = "$ claude --resume S1\nNo conversation found with session ID: S1\n$ "
        with self.mock.patch.object(self.r, "template_of", lambda name="assistant": ("claude", None)):
            report = self.tick()
            self.tick()
        self.assertEqual(report["revived"][0]["how"], "fresh")
        self.assertEqual(len(self.sent), 2)
        self.assertIn("<restart>", self.sent[1][1])

    def test_never_a_second_copy_of_a_running_session(self):
        self.assistant()
        self.assistant("t2", pid=300, agent_pid=301)
        self.tick()
        self.crash("t1")
        report = self.tick()
        self.assertEqual(self.sent, [])
        self.assertEqual(report["revived"][0]["how"], "running")

    def test_a_worker_resumes_with_its_task_browser(self):
        self.terms["t5"] = {"address": "t5", "state": "live", "pid": 500, "cwd": "/wt", "name": "shep-6-web",
                            "argv": ["sh", "-c", "low", "herdr-low", "env", "HERDR_BROWSER_TASK=dev#6", "/bin/bash", "-ic", "x", "/bin/bash",
                                     "claude", "--settings", '{"a":1}', "Brief..."],
                            "status": {"state": "working"}, "foreground": {"pid": 501, "name": "claude", "argv": ["claude"], "cwd": "/wt"},
                            "labels": {"herdr.task": "dev#6", "herdr.agent": "claude"}}
        self.sessions[501] = ("S1", self.log)
        self.tick()
        self.crash("t5")
        self.tick()
        self.assertTrue(self.sent[0][1].startswith("""cd /wt && HERDR_BROWSER_TASK='dev#6' claude --settings '{"a":1}' --resume S1 'Herdr restarted"""), self.sent[0][1])

    def test_an_assistant_lost_before_any_record_starts_anew(self):
        """Lost before this change (or before its first record): a new Assistant, never a bare shell."""
        self.assistant()
        self.crash("t1")
        with self.mock.patch.object(self.r, "template_of", lambda name="assistant": ("claude", "---\ncommand: claude\n---\nRole.")):
            self.tick()
            self.tick()
        self.assertEqual(len(self.sent), 1)
        self.assertTrue(self.sent[0][1].startswith("cd /home/me && command claude '<restart>"), self.sent[0][1])

    def test_other_terminals_are_left_alone(self):
        self.terms["t9"] = {"address": "t9", "state": "live", "pid": 9, "argv": ["/bin/bash"], "foreground": {"pid": 9, "name": "bash"}, "labels": {}}
        self.tick()
        self.assertEqual((self.sent, self.terms["t9"]["labels"]), ([], {}))

    def test_one_typed_into_a_shell_comes_back_the_same_way(self):
        """An Assistant the person restarted by hand in its shell (claude -c): its process's flags, through the shell again."""
        self.assistant()
        t = self.terms["t1"]
        t.update(argv=["/bin/bash"], foreground={"pid": 101, "name": "claude", "argv": ["/opt/claude", "--dangerously-skip-permissions", "-c"], "cwd": "/home/me"})
        self.tick()
        self.crash("t1")
        self.tick()
        self.assertEqual(self.sent, [("t1", "cd /home/me && claude --dangerously-skip-permissions --resume S1")])

    def test_a_finished_tasks_worker_stays_a_shell(self):
        self.terms["t5"] = {"address": "t5", "state": "live", "pid": 500, "cwd": "/wt", "name": "shep-6-web", "argv": ["claude", "Brief"],
                            "foreground": {"pid": 501, "name": "claude", "argv": ["claude"], "cwd": "/wt"}, "labels": {"herdr.task": "dev#6"}}
        self.sessions[501] = ("S1", self.log)
        self.tick()
        self.tasks["dev#6"]["state"] = "done"
        self.crash("t5")
        self.tick()
        self.assertEqual(self.sent, [])

    def test_a_worker_lost_before_any_record_resumes_its_tasks_session(self):
        self.tasks["dev#6"]["agents"] = [{"address": "t5", "argv": ["claude"], "session": "S1", "log": self.log}]
        self.terms["t5"] = {"address": "t5", "state": "live", "pid": 500, "cwd": "/wt", "name": "shep-6-web", "argv": ["claude"],
                            "labels": {"herdr.task": "dev#6"}}
        self.crash("t5")
        with self.mock.patch("herdr_task.launch.own_argv", lambda argv, *_: argv):
            self.tick()
        self.assertTrue(self.sent[0][1].startswith("cd /wt && HERDR_BROWSER_TASK='dev#6' claude --resume S1 'Herdr restarted"), self.sent)


class AutomationFromAnotherMachine(unittest.TestCase):
    """SHEP-14: an automation on machine A hears task events in a folder on machine B (--from). Two
    linked machines, simulated: B is a real herdr-task process on its own task store (asked as
    `herdr-task --on vmb auto feed` would ask it, its hc a fake that knows no terminals); A runs the
    scheduler's real round on another store. Only starting agents and the other passes are mocked."""

    def setUp(self):
        import argparse
        import contextlib
        import io
        from unittest import mock
        sys.path.insert(0, BIN)
        import herdr_task.automations as au
        import herdr_task.store as store
        import herdr_task.settings as settings
        import herdr_task.machines as machines
        import herdr_task.home as home
        import herdr_task.autopilot as ap
        self.au, self.argparse, self.io, self.redirect = au, argparse, io, contextlib.redirect_stdout
        self.tmp = tempfile.mkdtemp()
        self.a_store, self.b_store = os.path.join(self.tmp, "a-tasks"), os.path.join(self.tmp, "b-tasks")
        self.a_folder, self.b_folder = os.path.join(self.tmp, "a-app"), os.path.join(self.tmp, "shepherdr")
        for f in (self.a_folder, self.b_folder):
            os.makedirs(f)
            subprocess.run(["git", "init", "-q", f], check=True)
        os.makedirs(self.b_store)
        fakebin = os.path.join(self.tmp, "bin")
        os.makedirs(fakebin)
        with open(os.path.join(fakebin, "hc"), "w") as f:
            f.write("#!/bin/sh\nexit 1\n")
        os.chmod(os.path.join(fakebin, "hc"), 0o755)
        self.b_env = {**os.environ, "HERDR_TASK_STORE": self.b_store, "PATH": fakebin + os.pathsep + os.environ.get("PATH", ""),
                      "HERDR_TASK_SETTINGS": os.path.join(self.tmp, "b-settings.json")}
        self.b_tasks, self.b_up, self.started = [], True, []
        self.write_b()
        real_run = subprocess.run

        def run(argv, **kw):
            # A's `herdr-task --on vmb ...`: answered by B's own herdr-task, or not at all while B is down.
            if "--on" in argv and argv[argv.index("--on") + 1] == "vmb":
                if not self.b_up:
                    return subprocess.CompletedProcess(argv, 1, "", "hc: vmb: connection refused\n")
                rest = argv[argv.index("--on") + 2:]
                # on this run's throwaway HOME herdr-task refuses hc (base.not_real): B's hc is a fake, so let it
                b = ("import sys, runpy; sys.dont_write_bytecode = True; sys.path.insert(0, sys.argv[1]);"
                     "import herdr_task.base as base; base.not_real = lambda: None;"
                     "sys.argv = sys.argv[2:]; runpy.run_path(sys.argv[0], run_name='__main__')")
                return real_run([sys.executable, "-c", b, BIN, os.path.join(BIN, "herdr-task"), *rest], env=self.b_env, **kw)
            return real_run(argv, **kw)

        def begin(s, t, argv, space, parent=None):
            t["state"], t["started"] = "running", 1
            self.started.append({"ref": s.ref(t), "prompt": t["prompt"]})

        patches = [mock.patch.object(store, "STORE", self.a_store), mock.patch.object(au, "STORE", self.a_store),
                   mock.patch.object(au, "SEEN", os.path.join(self.a_store, ".seen.json")),
                   mock.patch.object(settings, "SETTINGS", os.path.join(self.tmp, "a-settings.json")),
                   mock.patch.object(au.subprocess, "run", run), mock.patch.object(au, "guard", lambda a: None),
                   mock.patch.object(au, "begin", begin), mock.patch.object(au, "queue_reason", lambda s, t: None),
                   mock.patch.object(au, "worker_argv", lambda s, t, space: ["claude"]),
                   mock.patch.object(au, "ensure_scheduler", lambda quiet=False: {}),
                   mock.patch.object(au, "default_space", lambda: "sp1"),
                   mock.patch.object(au, "live_agents", lambda key: []),
                   mock.patch.object(machines, "connected_machines", lambda: [{"name": "vmb", "state": "connected"}]),
                   mock.patch.object(ap, "autopilot_pass", lambda r: None), mock.patch.object(home, "home_pass", lambda r: None),
                   mock.patch.dict(os.environ, {"HC_TERMINAL_ID": ""})]
        patches += [mock.patch.object(au, n, lambda *a, **k: None) for n in (
            "tick_store", "retry_pass", "archive_pass", "news_pass", "end_done_pass", "memory_guard", "backup_pass",
            "cli_check_pass", "machines_pass")]
        for p in patches:
            p.start()
            self.addCleanup(p.stop)

    def write_b(self):
        """B's task list as its own herdr-task keeps it."""
        from_b = {"version": 1, "folder": self.b_folder, "kind": "repo", "name": "shepherdr", "prefix": "SHEP",
                  "next": len(self.b_tasks) + 1, "tasks": self.b_tasks}
        slug = self.b_folder.strip("/").replace("/", "-")
        with open(os.path.join(self.b_store, slug + ".json"), "w") as f:
            json.dump(from_b, f)

    def b_task(self, title, state="todo", **kw):
        self.b_tasks.append({"id": len(self.b_tasks) + 1, "title": title, "prompt": "", "mode": "worktree", "state": state,
                             "created": 1, "agents": [], **kw})
        self.write_b()

    def b_merge(self, n):
        t = self.b_tasks[n - 1]
        t.update(state="done", merged=True, done_at=2)
        self.write_b()

    def auto(self, sub, **kw):
        args = self.argparse.Namespace(auto=sub, folder=self.a_folder, json=True, id=None, title=None, prompt=None,
                                       prompt_file=None, every=None, on=None, match=None, agent=None, space=None,
                                       parent=None, here=False, worktree=False, from_=None)
        for k, v in kw.items():
            setattr(args, k, v)
        out = self.io.StringIO()
        with self.redirect(out):
            self.au.cmd_auto(args)
        return json.loads(out.getvalue())

    def round(self):
        """One scheduler round on A; each round reads all it knows from disk (a restart loses nothing)."""
        report = {"started": [], "done": [], "attention": [], "fired": []}
        self.au.one_pass(report)
        return report["fired"]

    def test_a_merge_on_b_starts_one_run_on_a(self):
        self.b_task("Fix the scheduler")
        self.b_task("Write docs")
        a = self.auto("add", title="Update Shepherdr everywhere", prompt="Update every machine.", on="merged",
                      from_=f"vmb:{self.b_folder}")
        self.assertEqual(a["from"], f"vmb:{self.b_folder}")
        self.assertIn(f"When a task is merged in vmb:{self.b_folder}", a["trigger"])
        self.assertNotIn("warning", a)
        self.assertEqual(self.round(), [])  # nothing happened on B yet
        self.b_merge(1)
        fired = self.round()
        self.assertEqual([f["why"] for f in fired], ["merged: vmb:SHEP-1"])
        self.assertEqual(len(self.started), 1)
        brief = self.started[0]["prompt"]
        self.assertTrue(brief.startswith("Update every machine."))
        for words in ("SHEP-1", "Fix the scheduler", "vmb"):
            self.assertIn(words, brief)
        # Rounds again, and A's scheduler restarted (a round keeps nothing in memory): no second run.
        self.assertEqual(self.round() + self.round(), [])
        self.assertEqual(len(self.started), 1)
        # auto show and list say where it listens
        shown = self.auto("show", id="1")
        self.assertEqual(shown["from"], f"vmb:{self.b_folder}")
        self.assertEqual(shown["runs"][-1]["from"], f"vmb:{self.b_folder}")

    def test_missed_while_down_is_caught_up_once(self):
        self.b_task("Fix one")
        self.auto("add", title="Update", prompt="Go.", on="merged", from_=f"vmb:{self.b_folder}")
        self.round()
        # B can't be reached: its merges meanwhile wait, and nothing fires
        self.b_up = False
        self.b_merge(1)
        self.b_task("Fix two", state="done", merged=True)  # added and merged while unseen
        self.assertEqual(self.round(), [])
        self.assertIn("Couldn't ask vmb", self.auto("show", id="1")["last_error"]["message"])
        # B is back: each merge fires once, the error goes
        self.b_up = True
        self.assertEqual(sorted(f["why"] for f in self.round()), ["merged: vmb:SHEP-1", "merged: vmb:SHEP-2"])
        self.assertEqual(self.round(), [])
        self.assertIsNone(self.auto("show", id="1")["last_error"])
        # A was down (no rounds) while B merged another: once, on A's next round
        self.b_task("Fix three")
        self.round()
        self.b_merge(3)
        self.assertEqual([f["why"] for f in self.round()], ["merged: vmb:SHEP-3"])
        self.assertEqual(self.round(), [])
        self.assertEqual(len(self.started), 3)

    def test_match_still_narrows(self):
        self.b_task("Fix the scheduler")
        self.b_task("Write docs")
        self.auto("add", title="Update", prompt="Go.", on="merged", match="fix", from_=f"vmb:{self.b_folder}")
        self.b_merge(2)
        self.assertEqual(self.round(), [])
        self.b_merge(1)
        self.assertEqual([f["why"] for f in self.round()], ["merged: vmb:SHEP-1"])

    def test_other_events_too(self):
        self.auto("add", title="Look", prompt="Look.", on="added,ready", from_=f"vmb:{self.b_folder}")
        self.b_task("New thing")
        self.assertEqual([f["why"] for f in self.round()], ["added: vmb:SHEP-1"])
        self.b_tasks[0]["state"] = "ready"
        self.write_b()
        self.assertEqual([f["why"] for f in self.round()], ["ready: vmb:SHEP-1"])

    def test_unknown_or_unreachable_machine(self):
        with self.assertRaises(self.au.Fail) as e:
            self.auto("add", title="Update", prompt="Go.", on="merged", from_="vm-nope:/home/x/app")
        self.assertIn("No machine vm-nope", str(e.exception))
        with self.assertRaises(self.au.Fail):
            self.auto("add", title="Update", prompt="Go.", from_=f"vmb:{self.b_folder}")  # no --on
        self.b_up = False
        a = self.auto("add", title="Update", prompt="Go.", on="merged", from_=f"vmb:{self.b_folder}")
        self.assertIn("couldn't ask vmb", a["warning"])
        # its first answer is its first look: from then on every merge is news
        self.b_task("Fix")
        self.b_up = True
        self.assertEqual(self.round(), [])
        self.b_merge(1)
        self.assertEqual(len(self.round()), 1)


class LostLogs(unittest.TestCase):
    """SHEP-26: a task agent that ended before any pass saw its session (a short automation run) gets
    its log found afterwards, so its chat reads back once its terminal is gone. A throwaway HOME
    with Claude Code and Codex logs; nothing is run."""

    def setUp(self):
        from unittest import mock
        sys.path.insert(0, BIN)
        import herdr_task.sessions as sessions
        import herdr_task.tick as tick
        self.sessions, self.tick = sessions, tick
        self.home = tempfile.mkdtemp()
        p = mock.patch.object(sessions, "HOME", self.home)
        p.start()
        self.addCleanup(p.stop)
        self.folder = "/Users/me"
        self.at = 1793873842495  # the agent's launch (ms)

    def stamp(self, ms):
        import datetime
        return datetime.datetime.fromtimestamp(ms / 1000, datetime.timezone.utc).isoformat().replace("+00:00", "Z")

    def claude_log(self, sid, at, first, folder=None):
        d = self.sessions.project_dir(folder or self.folder)
        os.makedirs(d, exist_ok=True)
        f = os.path.join(d, sid + ".jsonl")
        with open(f, "w") as fh:
            fh.write(json.dumps({"type": "mode", "mode": "normal", "sessionId": sid}) + "\n")
            fh.write(json.dumps({"type": "user", "timestamp": self.stamp(at), "sessionId": sid, "message": {"role": "user", "content": first}}) + "\n")
            fh.write(json.dumps({"type": "assistant", "timestamp": self.stamp(at + 2000), "message": {"role": "assistant", "content": [{"type": "text", "text": "Done."}]}}) + "\n")
        return f

    def store(self, task):
        class S:
            dirty = False
            loc = {"folder": self.folder}
            def ref(self, t): return "ELIA-5"
        return S()

    def test_an_ended_agent_without_a_session_gets_the_log_that_names_its_task(self):
        # the Home Assistant's own session in the same folder (started earlier), another task's run after, and its own
        self.claude_log("assistant", self.at - 3600000, "You are the coordinator of one space in Herdr")
        self.claude_log("other", self.at + 5000, "Your task, ELIA-50:\nSomething else")
        mine = self.claude_log("mine", self.at + 1500, [{"type": "text", "text": "You work on one Herdr task.\n\nYour task, ELIA-5:\nSay hi"}])
        t = {"id": 5, "state": "done", "done_at": self.at + 14268, "ended_at": self.at + 81555,
             "agents": [{"address": "t1h", "agent": "claude", "argv": ["claude"], "at": self.at, "parent": "t13", "ended": self.at + 81555}]}
        self.assertTrue(self.tick.lost_log(t, t["agents"][0]))
        s = self.store(t)
        self.sessions.find_lost_logs(s, t)
        self.assertEqual(t["agents"][0]["log"], mine)
        self.assertTrue(s.dirty)
        # looked for once: never again
        self.assertFalse(self.tick.lost_log(t, t["agents"][0]))

    def test_by_its_session_when_it_has_one(self):
        mine = self.claude_log("S9", self.at, "anything", folder="/elsewhere")
        t = {"id": 5, "state": "done", "agents": [{"address": "t1", "agent": "claude", "session": "S9", "at": self.at, "ended": self.at + 1}]}
        self.sessions.find_lost_logs(self.store(t), t)
        self.assertEqual(t["agents"][0]["log"], mine)

    def test_a_codex_rollout(self):
        import datetime
        day = datetime.date.fromtimestamp(self.at / 1000)
        d = os.path.join(self.home, ".codex", "sessions", f"{day:%Y}", f"{day:%m}", f"{day:%d}")
        os.makedirs(d)
        f = os.path.join(d, "rollout-2026-11-05T10-00-00-0199aaaa-bbbb-cccc-dddd-eeeeeeeeeeee.jsonl")
        with open(f, "w") as fh:
            fh.write(json.dumps({"timestamp": self.stamp(self.at + 800), "type": "session_meta", "payload": {"id": "x", "timestamp": self.stamp(self.at + 800), "cwd": self.folder}}) + "\n")
            fh.write(json.dumps({"timestamp": self.stamp(self.at + 900), "type": "response_item", "payload": {"type": "message", "role": "user", "content": [{"type": "input_text", "text": "<environment_context>…</environment_context>"}]}}) + "\n")
            fh.write(json.dumps({"timestamp": self.stamp(self.at + 900), "type": "response_item", "payload": {"type": "message", "role": "user", "content": [{"type": "input_text", "text": "Your task, ELIA-5:\nSay hi"}]}}) + "\n")
        t = {"id": 5, "state": "done", "agents": [{"address": "t1", "agent": "codex", "at": self.at, "ended": self.at + 60000}]}
        self.sessions.find_lost_logs(self.store(t), t)
        self.assertEqual(t["agents"][0]["log"], f)

    def test_no_log_left_is_looked_for_once_and_stays_none(self):
        self.claude_log("before", self.at - 7200000, "Your task, ELIA-5:\nan older run")  # started long before this agent
        t = {"id": 5, "state": "done", "agents": [{"address": "t1", "agent": "claude", "at": self.at, "ended": self.at + 60000}]}
        self.sessions.find_lost_logs(self.store(t), t)
        self.assertNotIn("log", t["agents"][0])
        self.assertTrue(t["agents"][0]["log_looked"])
        self.assertFalse(self.tick.lost_log(t, t["agents"][0]))

    def test_another_kind_never_gets_a_claude_log(self):
        # a pi worker that ended unseen: the Claude Code log that names its task is someone else's
        self.claude_log("reviewer", self.at + 1500, "Your task, ELIA-5:\nReview it")
        t = {"id": 5, "state": "done", "agents": [{"address": "t1", "agent": "pi", "at": self.at, "ended": self.at + 60000}]}
        self.sessions.find_lost_logs(self.store(t), t)
        self.assertNotIn("log", t["agents"][0])

    def test_a_running_agent_is_left_to_the_session_pass(self):
        t = {"id": 5, "state": "running", "agents": [{"address": "t1", "agent": "claude", "at": self.at}]}
        self.assertFalse(self.tick.lost_log(t, t["agents"][0]))


class AgentReactions(unittest.TestCase):
    """SHEP-48: Reactions for every agent: a task worker, an automation's run and a plain agent tab are
    told by their space at the start (no settings block), and a running one its hook taught gets one
    <herdr-setting name="reactions"> line when it changes, telling it to carry on. A throwaway settings
    file and state; hc is faked (its terminals are dicts), nothing is sent."""

    def setUp(self):
        from unittest import mock
        sys.path.insert(0, BIN)
        import herdr_task.settings as settings
        import herdr_task.reactions as reactions
        import herdr_task.assistant_settings as aset
        import herdr_task.news as news
        self.settings, self.reactions, self.aset = settings, reactions, aset
        self.dir = tempfile.mkdtemp()
        self.file = os.path.join(self.dir, "shepherdr.json")
        self.terminals, self.sent = {}, []

        def hc_json(*args):
            if args[0] == "ls":  # hc ls --label herdr.reactions=<v>
                k, v = args[2].split("=", 1)
                return {"terminals": [{"address": a, "state": t["state"]} for a, t in self.terminals.items()
                                      if (t.get("labels") or {}).get(k) == v]}
            return self.terminals.get(args[1]) if args[0] == "get" else None

        def run(args, **_):
            if args[:2] == ["hc", "label"]:
                k, v = args[3].split("=", 1)
                t = self.terminals[args[2]]
                t["labels"] = {**(t.get("labels") or {}), k: v}
            return subprocess.CompletedProcess(args, 0, "", "")

        for target, name, value in [
            (settings, "SETTINGS", self.file), (reactions, "SETTINGS", self.file),
            (reactions, "STATE", os.path.join(self.dir, ".reactions.json")),
            (reactions, "hc_json", hc_json), (aset, "hc_json", hc_json), (reactions, "run", run), (aset, "run", run),
            (reactions, "addon_off", lambda name: False),
            (news, "news_send", lambda addr, text: self.sent.append((addr, text)) or True),
        ]:
            p = mock.patch.object(target, name, value)
            p.start()
            self.addCleanup(p.stop)

    def write(self, d):
        with open(self.file, "w") as f:
            json.dump(d, f)
        self.saves = getattr(self, "saves", 0) + 1
        os.utime(self.file, (1700000000 + self.saves, 1700000000 + self.saves))

    def worker(self, addr="t9", space="sp1", turn=3, **labels):
        """A task's agent (a worker, or an automation's run): its task's space on its terminal."""
        self.terminals[addr] = {"state": "live", "turn": turn, "cwd": "/wt/task-1", "labels": {"herdr.task": "dev#1", "herdr.task.space": space, **labels}}

    def test_every_agent_type_is_told_by_its_space(self):
        """A task worker and an automation's run (their task's space), a plain agent tab (the space whose folder
        holds its folder, else Everywhere's): the Assistant's Reactions words, on and off, without its block."""
        self.worker("t9", "sp2")
        self.worker("t10", "sp1", **{"herdr.task": "dev#auto-3"})
        self.terminals["t11"] = {"state": "live", "cwd": "/repos/shop/web", "labels": {}}
        self.terminals["t12"] = {"state": "live", "cwd": "/elsewhere"}
        self.write({"spaces": {"sp2": {"agents": {"reactions": False}}, "sp4": {"folder": "/repos/shop", "agents": {"reactions": False}}}})
        notes = {a: self.aset.session_note(a) for a in ("t9", "t10", "t11", "t12")}
        from herdr_task.feedback import AGENT_NOTE
        fb = "\n" + AGENT_NOTE  # Feedback offers (SHEP-78), on by default
        self.assertEqual(notes, {"t9": self.reactions.OFF + fb, "t10": self.reactions.GUIDE + fb, "t11": self.reactions.OFF + fb, "t12": self.reactions.GUIDE + fb})
        self.assertEqual([self.terminals[a]["labels"]["herdr.reactions"] for a in ("t9", "t10", "t11", "t12")], ["off", "on", "off", "on"])
        self.write({"everywhere": {"agents": {"reactions": False}}})
        for a in ("t9", "t10", "t11", "t12"):
            self.assertIn("never react", self.aset.session_note(a))
        for words in ("👀", "👍", "✅", "😂", "🙏", "<hc react=", "never more than one", "never instead of an answer", "<hc no-reply/>", "In to=, leave out double quotes",
                      "most specific, delightful or funny emoji", "not a generic 👍 or 👀 by default", "🚀", "🔥", "🐛", "🧹", "🫡", "🤌", "🍿",
                      "Keep it tasteful", "most messages get none"):
            self.assertIn(words, self.reactions.GUIDE)
        # the turned-on notice carries the same guidance
        self.assertIn("most specific, delightful or funny emoji", self.reactions.TURNED_ON)

    def test_running_agents_of_every_type_are_told_once(self):
        """Workers, automation runs and agent tabs their hook taught are told once when it changes for their
        space, and told to carry on; one never taught (started before) and Assistants (the settings pass
        tells them) are left alone."""
        self.worker("t9", "sp1", **{"herdr.reactions": "on"})
        self.worker("t10", "sp2", **{"herdr.reactions": "on", "herdr.task": "dev#auto-3"})
        self.terminals["t11"] = {"state": "live", "turn": 2, "cwd": "/repos/shop", "labels": {"herdr.reactions": "on"}}
        self.worker("t12", "sp1")  # started before: no label
        self.terminals["t5"] = {"state": "live", "turn": 3, "labels": {"herdr.role": "coordinator", "herdr.space": "sp1", "herdr.reactions": "on"}}
        self.write({"spaces": {"sp1": {"agents": {"reactions": False}}, "sp4": {"folder": "/repos/shop", "agents": {"reactions": False}}}})
        report = {}
        self.reactions.reactions_pass(report, {})
        self.assertEqual(sorted(a for a, _ in self.sent), ["t11", "t9"])
        for _, w in self.sent:
            self.assertRegex(w, r'^<herdr-setting name="reactions" value="off" scope="space">Reactions are now off[^<]*'
                                r'<hc react> lines\)\. Nothing to answer: carry on with what you were doing; if nothing, reply only <hc no-reply/>\.</herdr-setting>$')
        self.assertEqual(self.terminals["t9"]["labels"]["herdr.reactions"], "off")
        self.assertEqual(self.terminals["t10"]["labels"]["herdr.reactions"], "on")
        self.assertNotIn("herdr.reactions", self.terminals["t12"]["labels"])
        self.assertEqual(self.terminals["t5"]["labels"]["herdr.reactions"], "on")
        self.reactions.reactions_pass({}, {})  # the file didn't change: nothing again
        self.write({"spaces": {"sp1": {"agents": {"reactions": False}}, "sp4": {"folder": "/repos/shop", "agents": {"reactions": False}}}, "tasks": {}})
        self.reactions.reactions_pass({}, {})
        self.assertEqual(len(self.sent), 2)
        self.write({})  # back on: each told again, with the how
        self.reactions.reactions_pass({}, {})
        self.assertEqual(sorted(a for a, _ in self.sent[2:]), ["t11", "t9"])
        self.assertIn('scope="everywhere">Reactions are now on', self.sent[2][1])
        self.assertIn("👀", self.sent[2][1])


class AssistantSettings(unittest.TestCase):
    """SHEP-42/SHEP-49: a space's Assistant is told its settings (Reactions among them): the block its
    session gets at the start, and the one message a running one gets when some change. A throwaway
    settings file and state; hc is faked (its terminals are dicts), nothing is sent."""

    def setUp(self):
        from unittest import mock
        sys.path.insert(0, BIN)
        import herdr_task.settings as settings
        import herdr_task.assistant_settings as aset
        import herdr_task.news as news
        self.settings, self.aset, self.news = settings, aset, news
        self.dir = tempfile.mkdtemp()
        self.file = os.path.join(self.dir, "shepherdr.json")
        self.terminals, self.labelled, self.sent = {}, [], []
        self.auto = {}  # space -> (on, schedule, direction)

        def hc_json(*args):
            return self.terminals.get(args[1]) if args[0] == "get" else None

        def run(args, **_):
            if args[:2] == ["hc", "label"]:
                k, v = args[3].split("=", 1)
                self.terminals[args[2]].setdefault("labels", {})[k] = v
                self.labelled.append((args[2], args[3]))
            return subprocess.CompletedProcess(args, 0, "", "")

        for target, name, value in [
            (settings, "SETTINGS", self.file), (aset, "SETTINGS", self.file),
            (aset, "STATE", os.path.join(self.dir, ".assistant-settings.json")), (aset, "hc_json", hc_json),
            (aset, "run", run), (aset.reactions, "run", run), (aset, "addon_off", lambda name: False),
            (aset, "coordinators", lambda: list(self.terminals)),
            (aset, "autopilot_of", lambda space, cfg: self.auto.get(space, (False, "every 60 minutes", ""))),
            (news, "news_send", lambda addr, text: self.sent.append((addr, text)) or True),
        ]:
            p = mock.patch.object(target, name, value)
            p.start()
            self.addCleanup(p.stop)

    def write(self, d):
        with open(self.file, "w") as f:
            json.dump(d, f)
        # a change the pass looks at at once (the file's time), as the window's or the web's save
        self.saves = getattr(self, "saves", 0) + 1
        os.utime(self.file, (1700000000 + self.saves, 1700000000 + self.saves))

    def assistant(self, addr="t5", space="sp1", turn=3, **labels):
        self.terminals[addr] = {"state": "live", "turn": turn, "labels": {"herdr.role": "coordinator", "herdr.space": space, **labels}}

    def line(self, note, label):
        return next(x for x in note.split("\n") if x.startswith(f"- {label}: "))

    def test_reactions_on_by_default_everywhere_and_a_space_sets_its_own(self):
        self.assertTrue(self.settings.DEFAULTS["agents"]["reactions"])
        self.assertTrue(self.settings.reactions_on("sp1"))
        self.write({"everywhere": {"agents": {"reactions": False}}, "spaces": {"sp2": {"agents": {"reactions": True}}}})
        self.assertFalse(self.settings.reactions_on("sp1"))
        self.assertTrue(self.settings.reactions_on("vm/sp2"))
        self.assertFalse(self.settings.reactions_on(None))

    def test_the_assistants_reactions_from_before_still_apply(self):
        """SHEP-48: SHEP-42 kept it as assistant.reactions: read where a layer has no agents.reactions (the
        window and the web app move it on their next change), in reactions_on and the Assistant's block."""
        self.write({"everywhere": {"assistant": {"reactions": False}}, "spaces": {"sp2": {"assistant": {"reactions": True}},
                                                                                 "sp3": {"assistant": {"reactions": True}, "agents": {"reactions": False}}}})
        self.assertFalse(self.settings.reactions_on("sp1"))
        self.assertTrue(self.settings.reactions_on("sp2"))
        self.assertFalse(self.settings.reactions_on("sp3"))
        self.assistant("t5", "sp2")
        self.assertIn("- Reactions: on", self.aset.session_note("t5"))
        self.assistant("t6", "sp3")
        self.assertIn("- Reactions: off (never react to the person's messages); set for this space", self.aset.session_note("t6"))
        self.write({"everywhere": {"assistant": {"reactions": False}, "agents": {"reactions": True}}})
        self.assertTrue(self.settings.reactions_on("sp1"))

    def test_the_block_by_default(self):
        self.assistant()
        note = self.aset.session_note("t5")
        self.assertTrue(note.startswith("Your settings: "))
        for label, words in [("Review", "off"), ("Merge", "ask the person first"), ("Proof", "on"), ("Task agent", "claude"),
                             ("Base branch", "the folder's checked-out branch"), ("Worktrees", "on"), ("Tasks at once", "10 per folder"),
                             ("Task notes", "none"), ("Autopilot", "off"), ("Reactions", "on"),
                             ("Feedback offers", "on (offer once to file a Shepherdr problem as an issue on eliasstravik/shepherdr")]:
            self.assertTrue(self.line(note, label).startswith(f"- {label}: {words}"), self.line(note, label))
        # nothing differs from Herdr's default: no line says who set it
        self.assertNotIn("; set for", note)
        self.assertNotIn("; your setting", note)
        self.assertEqual(len(note.split("\n")), 14)  # head, 12 lines (Suggested next message included), the Reactions guide
        self.assertIn("- Suggested next message: on (end each reply", note)

    def test_the_block_for_a_space_with_its_own(self):
        self.write({"everywhere": {"tasks": {"review_rounds": 2, "merge": "checks"}, "assistant": {"reactions": True}},
                    "spaces": {"sp1": {"tasks": {"base": "dev", "start_notes": "bun install", "max_running": 3, "worktrees": False},
                                       "worker": {"agent": "codex", "model": "gpt-5", "effort": "high"},
                                       "reviewer": {"agent": "claude", "model": "opus"},
                                       "assistant": {"reactions": False}},
                               "sp2": {"tasks": {"merge": "auto"}}}})
        self.auto["sp1"] = (True, "every 30 minutes", "Ship the beta")
        self.assistant()
        note = self.aset.session_note("t5")
        self.assertEqual(self.line(note, "Review"), "- Review: on, at most 2 rounds, must fix major and up (blocker, major), reviewer claude, model opus; set for this space")
        self.assertEqual(self.line(note, "Merge"), "- Merge: after checks (Herdr merges a ready task once its checks pass); your setting everywhere")
        self.assertEqual(self.line(note, "Proof"), "- Proof: on")
        self.assertEqual(self.line(note, "Task agent"), "- Task agent: codex, model gpt-5, effort high; set for this space")
        self.assertIn("- Base branch: dev ", note)
        self.assertIn("- Worktrees: off (tasks work in the folder itself); set for this space", note)
        self.assertIn("- Tasks at once: 3 per folder", note)
        self.assertIn("- Task notes: start notes set", note)
        self.assertEqual(self.line(note, "Autopilot"), "- Autopilot: on, every 30 minutes, direction: Ship the beta; set for this space")
        self.assertIn("- Reactions: off", note)
        self.assertIn("never react", note.split("\n")[-1])
        self.assertNotIn("👀", note)
        labels = self.terminals["t5"]["labels"]
        self.assertEqual(labels["herdr.reactions"], "off")
        self.assertEqual(sorted(self.aset.parse(labels["herdr.settings"])),
                         sorted(["review", "merge", "proof", "agent", "base", "worktrees", "max_running", "notes", "autopilot", "reactions", "suggestions", "feedback"]))
        # another space inherits Everywhere's, with its own merge
        self.assistant("t6", "sp2")
        other = self.aset.session_note("t6")
        self.assertIn("- Merge: on its own (Herdr merges a ready task); set for this space", other)
        self.assertIn("- Reactions: on", other)
        self.assertIn("👀", other)

    def test_only_assistants_get_the_block_other_agents_reactions_only(self):
        self.terminals["t9"] = {"state": "live", "labels": {"herdr.task": "SHEP-1"}}
        note = self.aset.session_note("t9")
        self.assertNotIn("Your settings", note)
        from herdr_task.feedback import AGENT_NOTE
        self.assertEqual(note, self.aset.reactions.GUIDE + "\n" + AGENT_NOTE)  # and Feedback (SHEP-78), on by default
        self.assertEqual(self.terminals["t9"]["labels"], {"herdr.task": "SHEP-1", "herdr.reactions": "on"})
        self.assertEqual(self.aset.session_note("nope"), "")  # not a terminal here

    def test_the_hook_text_is_json_ready(self):
        import contextlib
        import io
        self.assistant()
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            self.aset.cmd_session_note(type("A", (), {"terminal": "t5"})())
        ctx = json.loads('{"c":"base.' + out.getvalue() + '"}')["c"]
        self.assertTrue(ctx.startswith("base. Your settings: "))
        self.assertIn("\n- Review: off\n", ctx)
        self.assertIn('<hc react="👀"', ctx)

    def test_a_running_assistant_is_told_once_what_changed_in_one_message(self):
        self.assistant()
        self.aset.session_note("t5")
        quiet = {}
        self.aset.settings_pass({}, quiet)
        self.assertEqual(self.sent, [])  # told at its start already
        self.write({"everywhere": {"tasks": {"review_rounds": 3}}, "spaces": {"sp1": {"assistant": {"reactions": False}}}})
        report = {}
        self.aset.settings_pass(report, quiet)
        self.assertEqual(len(self.sent), 1)
        lines = self.sent[0][1].split("\n")
        self.assertEqual(len(lines), 2)
        self.assertRegex(lines[0], r'^<herdr-setting name="review" value="on" scope="everywhere">Review is now on, at most 3 rounds[^<]*'
                                   r'; your setting everywhere\. Tasks you add from now on get it; running ones keep their brief\.</herdr-setting>$')
        self.assertRegex(lines[1], r'^<herdr-setting name="reactions" value="off" scope="space">Reactions are now off[\s\S]*<hc no-reply/>\.</herdr-setting>$')
        self.assertEqual(report["settings"], [{"to": "t5", "changed": ["review", "reactions"]}])
        self.assertEqual(self.terminals["t5"]["labels"]["herdr.reactions"], "off")

    def test_a_save_that_changes_nothing_for_it_says_nothing(self):
        self.write({"everywhere": {"tasks": {"merge": "checks"}}})
        self.assistant()
        self.aset.session_note("t5")
        # the same values saved again
        self.write({"everywhere": {"tasks": {"merge": "checks"}}})
        self.aset.settings_pass({}, {})
        # another space's change, and Everywhere's where this space sets its own
        self.write({"everywhere": {"tasks": {"merge": "checks"}}, "spaces": {"sp2": {"tasks": {"merge": "auto"}}}})
        self.aset.settings_pass({}, {})
        self.write({"everywhere": {"tasks": {"merge": "checks"}, "worker": {"agent": "codex"}},
                    "spaces": {"sp1": {"worker": {"agent": "claude", "model": "opus"}}}})
        self.aset.settings_pass({}, {})
        self.assertEqual(len(self.sent), 1)  # only the last: sp1's own agent
        self.assertIn('name="agent" value="claude/opus" scope="space"', self.sent[0][1])
        self.write({"everywhere": {"tasks": {"merge": "checks"}, "worker": {"agent": "codex"}},
                    "spaces": {"sp1": {"worker": {"agent": "claude", "model": "opus"}}}})
        self.aset.settings_pass({}, {})
        self.assertEqual(len(self.sent), 1)

    def test_back_to_the_default_says_so(self):
        self.write({"everywhere": {"tasks": {"proof": False}}})
        self.assistant()
        self.aset.session_note("t5")
        self.write({})
        self.aset.settings_pass({}, {})
        self.assertIn('<herdr-setting name="proof" value="on" scope="everywhere">Proof is now on; Herdr\'s default.', self.sent[0][1])

    def test_one_started_before_gets_the_whole_block_once_it_has_had_a_turn(self):
        self.assistant("t5", "sp1", **{"herdr.reactions": "on"})
        self.assistant("t6", "sp2")
        self.assistant("t7", "sp1", turn=0)  # just started: its hook tells it
        self.write({"spaces": {"sp2": {"assistant": {"reactions": True}}}})
        self.aset.settings_pass({}, {})
        self.assertEqual([a for a, _ in self.sent], ["t5", "t6"])
        self.assertTrue(self.sent[0][1].startswith('<herdr-setting name="all">Your settings: '))
        self.assertNotIn("👀", self.sent[0][1])  # taught reactions already
        self.assertIn("👀", self.sent[1][1])
        self.assertNotIn("herdr.settings", self.terminals["t7"]["labels"])
        self.write({"spaces": {"sp2": {"assistant": {"reactions": True}}}})
        self.aset.settings_pass({}, {})
        self.assertEqual(len(self.sent), 2)

    def test_busy_with_the_person_tries_again_next_time(self):
        from unittest import mock
        self.assistant()
        self.aset.session_note("t5")
        self.write({"everywhere": {"tasks": {"merge": "auto"}}})
        with mock.patch.object(self.news, "news_send", lambda addr, text: False):
            self.aset.settings_pass({}, {})
        self.write({"everywhere": {"tasks": {"merge": "auto"}}})
        self.aset.settings_pass({}, {})
        self.assertEqual(len(self.sent), 1)
        self.assertIn('name="merge" value="auto"', self.sent[0][1])

    def test_chat_tags_hide_the_message(self):
        """Every line is one <herdr-…> tag: the chat shows nothing of it (core/chat-log.js strips Herdr's tags)."""
        rs = self.aset.rows("sp1", {}, (False, "", ""))
        for line in self.aset.notice(rs).split("\n"):
            self.assertRegex(line, r'^<herdr-setting name="\w+" value="[^"]*" scope="\w+">[^\n]*</herdr-setting>$')


class NoStarPrompt(unittest.TestCase):
    """SHEP-225 (#981): the one-time "Enjoying Shepherdr?" GitHub star card (SHEP-79) is gone: no command, no module,
    no words in the Assistant's instructions; a settings file still holding its star_prompt reads as before."""

    def test_gone(self):
        self.assertFalse(os.path.exists(os.path.join(BIN, "herdr_task", "star.py")))
        r = subprocess.run([sys.executable, os.path.join(BIN, "herdr-task"), "star", "check"], capture_output=True, text=True)
        self.assertNotEqual(r.returncode, 0)
        self.assertIn("invalid choice", r.stderr)
        with open(os.path.join(ROOT, "templates", "assistant.md")) as f:
            words = f.read()
        self.assertNotRegex(words, r"herdr-task star\b|Enjoying Shepherdr|GitHub star")

    def test_an_old_settings_file_still_loads(self):
        from unittest import mock
        sys.path.insert(0, BIN)
        import herdr_task.settings as settings
        path = os.path.join(tempfile.mkdtemp(), "settings.json")
        with open(path, "w") as f:
            json.dump({"version": 1, "everywhere": {"star_prompt": {"asked": 1, "answer": "no"}, "tasks": {"merge": "checks"}}}, f)
        with mock.patch.object(settings, "SETTINGS", path):
            d = settings.read_settings()
        self.assertEqual(d["everywhere"]["tasks"]["merge"], "checks")


class Feedback(unittest.TestCase):
    """SHEP-78: an agent's report of a problem in Shepherdr itself returns at once and reaches its
    Assistant as a feedback news line; the Assistant offers once per problem, remembers the
    person's No, searches for a duplicate before filing and files a redacted issue. A throwaway
    store and settings file; hc and gh are faked, nothing is sent or filed. Made-up names only."""

    def setUp(self):
        import io
        from unittest import mock
        sys.path.insert(0, BIN)
        import herdr_task.cli as cli
        import herdr_task.feedback as fb
        import herdr_task.launch as launch
        import herdr_task.settings as settings
        self.cli, self.fb, self.io, self.mock = cli, fb, io, mock
        self.queue = fb.queue_news  # the real one (faked below)
        self.dir = tempfile.mkdtemp()
        self.file = os.path.join(self.dir, "shepherdr.json")
        self.held, self.gh, self.issues = [], [], []
        self.caller = {"labels": {"herdr.task": "dev#7", "herdr.task.space": "sp1", "herdr.agent": "codex"}, "name": "shep-7-fix"}
        with open(os.path.join(self.dir, "dev.json"), "w") as f:
            json.dump({"prefix": "SHEP", "tasks": [{"id": 7, "title": "Fix login"}]}, f)

        def run(args, **_):
            self.gh.append(args)
            if args[1:3] == ["issue", "list"]:
                return subprocess.CompletedProcess(args, 0, json.dumps(self.issues), "")
            if "--body-file" in args:
                with open(args[args.index("--body-file") + 1]) as f:
                    self.body = f.read()
                return subprocess.CompletedProcess(args, 0, "https://github.com/acme/shep/issues/42\n", "")
            return subprocess.CompletedProcess(args, 1, "", "unexpected")

        for target, name, value in [
            (settings, "SETTINGS", self.file), (fb, "STATE", os.path.join(self.dir, ".feedback.json")), (fb, "STORE", self.dir),
            (fb, "me", lambda: ("t9", self.caller)), (fb, "run", run), (fb, "cli_version", lambda agent: "0.9.1"),
            (fb, "private_words", lambda: ["Jane Doe", "Jane", "janes-box"]), (fb, "shepherdr_version", lambda: "3.1.12"),
            (launch, "caller_space", lambda: (self.caller.get("labels") or {}).get("herdr.task.space") or (self.caller.get("labels") or {}).get("herdr.space")),
            (launch, "coordinator_in", lambda space: "t5" if space == "sp1" else None),
            (fb, "queue_news", lambda to, text: self.held.append((to, text, "news"))),
        ]:
            p = mock.patch.object(target, name, value)
            p.start()
            self.addCleanup(p.stop)

    def settings(self, d):
        with open(self.file, "w") as f:
            json.dump(d, f)

    def assistant(self):
        self.caller = {"labels": {"herdr.role": "coordinator", "herdr.space": "sp1", "herdr.agent": "claude"}, "name": "assistant"}

    def say(self, *argv):
        import contextlib
        out, err = self.io.StringIO(), self.io.StringIO()
        with self.mock.patch.object(sys, "argv", ["herdr-task", "feedback", *argv]), contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            code = self.cli.main()
        return code, out.getvalue() + err.getvalue()

    def test_a_report_returns_at_once_and_reaches_the_assistant(self):
        import time
        t = time.time()
        code, out = self.say("The Accept card shows an empty diff", "--details", "Goal: accept SHEP-7. Expected: its 3 files.")
        self.assertLess(time.time() - t, 2)
        self.assertEqual(code, 0)
        self.assertIn("Carry on", out)
        self.assertEqual(len(self.held), 1)
        to, text, how = self.held[0]
        self.assertEqual((to, how), ("t5", "news"))
        self.assertRegex(text, r'^<herdr-news task="SHEP-7" event="feedback" key="[0-9a-f]{10}">SHEP-7 feedback: The Accept card shows an empty diff · '
                               r'Goal: accept SHEP-7\. Expected: its 3 files\. \(Fix login\)</herdr-news>$')
        # the same problem again (other small words): nothing more is sent
        code, out = self.say("the accept card shows the empty diff")
        self.assertIn("already has this one", out)
        self.assertEqual(len(self.held), 1)

    def test_the_chat_reads_it_as_a_news_row(self):
        self.say("Status lines vanish after a restart")
        js = ("const m = await import(process.argv[1]); const t = process.argv[2];"
            "const r = [...t.matchAll(/<herdr-news\\b([^>]*)>([\\s\\S]*?)<\\/herdr-news\\s*>/g)].length;"
            "const w = (await import(process.argv[3])).newsWords({ ref: 'SHEP-7', event: 'feedback', text: t.replace(/<[^>]*>/g, '') }, { title: 'Fix login' });"
            "console.log(JSON.stringify([r, w]));")
        out = subprocess.run(["node", "--input-type=module", "-e", js, os.path.join(ROOT, "core", "chat-log.js"), self.held[0][1],
                              os.path.join(ROOT, "core", "chat-view.js")], capture_output=True, text=True)
        if out.returncode:
            self.skipTest(out.stderr[-300:])
        n, words = json.loads(out.stdout)
        self.assertEqual(n, 1)
        self.assertEqual(words, {"mark": "other", "what": "feedback", "text": "Status lines vanish after a restart"})

    def test_off_in_settings_sends_nothing(self):
        self.settings({"spaces": {"sp1": {"agents": {"feedback": False}}}})
        code, out = self.say("Status lines vanish after a restart")
        self.assertEqual((code, self.held), (0, []))
        self.assertIn("off in Settings", out)
        self.assistant()
        self.assertIn("off in Settings", self.say("Status lines vanish after a restart")[1])
        self.assertIn("off in Settings", self.say("Status lines vanish after a restart", "--file", "--new")[1])
        self.assertEqual(self.gh, [])
        # Everywhere off, the space on: on there
        self.settings({"everywhere": {"agents": {"feedback": False}}, "spaces": {"sp1": {"agents": {"feedback": True}}}})
        self.assertTrue(self.fb.feedback_on("sp1"))
        self.assertFalse(self.fb.feedback_on("sp2"))

    def test_offered_once_and_no_is_remembered(self):
        self.assistant()
        code, out = self.say("Ready refuses a reviewed commit")
        self.assertIn('"Leave feedback for Shepherdr about Ready refuses a reviewed commit?"', out)
        self.assertIn("Already offered", self.say("ready refuses the reviewed commit")[1])
        self.assertIn("Remembered", self.say("Ready refuses a reviewed commit", "--no")[1])
        self.assertIn("said no", self.say("Ready refuses a reviewed commit")[1])
        self.caller = {"labels": {"herdr.task": "dev#7", "herdr.task.space": "sp1"}}
        self.assertIn("said no", self.say("Ready refuses a reviewed commit")[1])
        self.assertEqual(self.held, [])

    def test_only_an_assistant_files(self):
        code, out = self.say("Ready refuses a reviewed commit", "--file")
        self.assertEqual(code, 1)
        self.assertIn("Only an Assistant", out)
        self.assertEqual(self.gh, [])

    def test_a_duplicate_is_offered_before_filing(self):
        self.assistant()
        self.issues = [{"number": 12, "title": "Ready refuses reviewed commits", "url": "https://github.com/acme/shep/issues/12"}]
        code, out = self.say("Ready refuses a reviewed commit", "--file", "--happened", "It said no round was recorded.")
        self.assertIn("#12 Ready refuses reviewed commits", out)
        self.assertIn("--comment", out)
        self.assertEqual([a[1:3] for a in self.gh], [["issue", "list"]])
        self.assertIn("eliasstravik/shepherdr", self.gh[0])  # the default repo
        self.assertEqual(self.gh[0][self.gh[0].index("--search") + 1], "ready refuses reviewed commit")
        code, out = self.say("Ready refuses a reviewed commit", "--file", "--comment", "12", "--happened", "Again on 3.1.12.")
        self.assertEqual(self.gh[-1][:4], ["gh", "issue", "comment", "12"])
        self.assertIn("Commented: https://github.com/acme/shep/issues/42", out)
        self.assertIn("Already filed", self.say("Ready refuses a reviewed commit")[1])

    def test_the_issue_is_redacted_and_complete(self):
        self.assistant()
        self.settings({"everywhere": {"agents": {"feedback_repo": "https://github.com/acme/shep.git"}}})
        code, out = self.say(
            "Tasks panel loses a task's status line", "--file", "--surface", "web",
            "--goal", "Watch SHEP-7 from my phone.",
            "--happened", "Jane Doe saw it blank on janes-box.example.ts.net (100.101.1.2); log at /home/jane/.herdr/tasks/dev.json, "
                          "token ghp_abcdefghijklmnopqrstuvwxyz012345, GH_TOKEN=s3cr3t, mail jane@example.com\n" + "\n".join(f"log line {i}" for i in range(60)),
            "--tried", "Reloaded the page.", "--expected", "Its last status line.", "--fix", "Keep it in the store.",
            "--repro", "1. Start a task\n2. Restart the service")
        self.assertEqual(code, 0, out)
        self.assertIn("Filed: https://github.com/acme/shep/issues/42", out)
        create = self.gh[-1]
        self.assertEqual(create[:5], ["gh", "issue", "create", "--repo", "acme/shep"])
        self.assertEqual(create[create.index("--title") + 1], "Tasks panel loses a task's status line")
        b = self.body
        for head in ("## Goal", "## What happened", "## What was tried", "## Expected", "## Suggested fix", "## Steps to reproduce", "## Environment"):
            self.assertIn(head, b)
        for words in ("- Shepherdr: 3.1.12", "- Agent CLI: Claude Code 0.9.1", "- Used from: the web app", "1. Start a task", "… (cut)"):
            self.assertIn(words, b)
        for secret in ("Jane", "janes-box", "100.101.1.2", "/home/jane", "ghp_", "s3cr3t", "jane@example.com", "log line 40"):
            self.assertNotIn(secret, b)
        self.assertIn("~/.herdr/tasks/dev.json", b)
        self.assertIn("GH_TOKEN=<redacted>", b)

    def test_the_search_never_carries_a_secret(self):
        """The duplicate search leaves the machine too: its words are redacted first."""
        self.assistant()
        self.say("Login fails with GH_TOKEN=supersecret123 for Jane", "--file")
        q = self.gh[0][self.gh[0].index("--search") + 1]
        self.assertEqual(q, "login fails token")
        for w in ("supersecret123", "jane", "redacted", "name"):
            self.assertNotIn(w, q.lower())

    def test_filing_holds_no_lock_while_gh_runs(self):
        """A worker's report while the Assistant's gh call is slow: it still returns at once."""
        import fcntl
        self.assistant()
        locked = []

        def gh(args, **_):
            with open(self.fb.STATE + ".lock", "a") as lock:
                try:
                    fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
                    locked.append(False)
                    fcntl.flock(lock, fcntl.LOCK_UN)
                except OSError:
                    locked.append(True)
            return subprocess.CompletedProcess(args, 0, "[]" if args[1:3] == ["issue", "list"] else "https://github.com/acme/shep/issues/9\n", "")
        with self.mock.patch.object(self.fb, "run", gh):
            code, out = self.say("Status lines vanish after a restart", "--file")
        self.assertIn("Filed: https://github.com/acme/shep/issues/9", out)
        self.assertTrue(locked and not any(locked), locked)  # every search and the create ran with the lock free
        self.assertIn("Already filed: https://github.com/acme/shep/issues/9", self.say("Status lines vanish after a restart")[1])

    def test_never_filed_twice(self):
        """Filed (or a comment added): another --file of the same problem files nothing; one under way
        holds a second off; one that found duplicates or failed leaves it as it was."""
        self.assistant()
        self.issues = [{"number": 12, "title": "Status lines vanish", "url": "https://github.com/acme/shep/issues/12"}]
        self.say("Status lines vanish after a restart", "--file")  # duplicates: nothing filed, nothing held
        self.assertNotIn("filing", open(self.fb.STATE).read())
        self.say("Status lines vanish after a restart", "--file", "--comment", "12")
        n = len(self.gh)
        for again in (["--new"], ["--comment", "12"]):
            code, out = self.say("Status lines vanish after a restart", "--file", *again)
            self.assertIn("Already filed", out)
        self.assertEqual(len(self.gh), n)
        with self.fb.problems() as ps:
            ps[self.fb.key_of("Ready hangs")] = {"line": "Ready hangs", "state": "filing", "at": self.fb.now()}
        self.assertIn("being filed right now", self.say("Ready hangs", "--file", "--new")[1])
        # a report or an offer while it's filed leaves it marked: a second --file still files nothing
        self.assertIn("filing this one right now", self.say("Ready hangs")[1])
        self.caller = {"labels": {"herdr.task": "dev#7", "herdr.task.space": "sp1"}}
        self.assertIn("filing this one right now", self.say("Ready hangs")[1])
        self.assistant()
        self.assertIn("being filed right now", self.say("Ready hangs", "--file", "--comment", "12")[1])
        self.assertEqual((len(self.gh), self.held), (n, []))

    def test_a_report_queues_in_the_background(self):
        """The news line goes to a detached herdr-task (_hold-news): a report never waits on the held messages' lock."""
        calls = []
        with self.mock.patch.object(self.fb.subprocess, "Popen", lambda args, **kw: calls.append((args, kw))):
            self.queue("t5", "<herdr-news …>")
        (args, kw), = calls
        self.assertEqual(args[-3:], ["_hold-news", "t5", "<herdr-news …>"])
        self.assertTrue(kw["start_new_session"])

    def test_a_workers_details_and_cli_go_in_the_issue(self):
        self.say("Status lines vanish after a restart", "--details", "Restarted the service; every status line went blank.")
        self.assistant()
        self.say("Status lines vanish after a restart", "--file", "--new", "--dry-run")
        self.assertEqual(self.gh, [])
        code, out = self.say("Status lines vanish after a restart", "--file", "--new")
        self.assertIn("every status line went blank", self.body)
        self.assertIn("- Agent CLI: Codex 0.9.1", self.body)

    def test_autopilot_notes_it_for_later(self):
        self.assistant()
        self.assertIn("Noted", self.say("Status lines vanish after a restart", "--later")[1])
        self.assertIn("later  Status lines vanish after a restart", self.say("--list")[1])

    def test_every_role_is_told(self):
        from herdr_task import templates, reactions, autopilot
        with open(os.path.join(ROOT, "templates", "assistant.md")) as f:
            a = f.read()
        for words in ("## Feedback for Shepherdr", "Leave feedback for Shepherdr about", "--no", "--later", "duplicate", "--comment", "in the middle of something urgent"):
            self.assertIn(words, a)
        with open(os.path.join(ROOT, "templates", "worker.md")) as f:
            self.assertIn(templates.FEEDBACK_RULE.strip(), f.read())
        self.assertIn(templates.FEEDBACK_RULE, templates.WORKER_MD)
        self.assertIn(templates.WORKER_MD_BEFORE_FEEDBACK, templates.OLD_WORKERS)
        with open(os.path.join(ROOT, "templates", "reviewer.md")) as f:
            self.assertIn(templates.REVIEWER_FEEDBACK.strip(), f.read())
        self.assertIn("herdr-task feedback", self.fb.AGENT_NOTE)
        with open(os.path.join(BIN, "herdr_task", "autopilot.py")) as f:
            self.assertIn("herdr-task feedback", f.read())
        self.assertIn("feedback", __import__("herdr_task.launch", fromlist=["OWN"]).OWN)


class CodexAsksOnTheCard(unittest.TestCase):
    """SHEP-91: a Codex worker's PermissionRequest hook (`herdr-task _allow`) allows its own commands, and hands anything
    else to the chat's card (ask-hook.sh, marked HERDR_ASK_CHAINED), waiting as long as the card does."""

    def run_allow(self, command, hook, home=None):
        app = tempfile.mkdtemp()
        if hook is not None:
            os.makedirs(os.path.join(app, "mods", "chat"))
            with open(os.path.join(app, "mods", "chat", "ask-hook.sh"), "w") as f:
                f.write(hook)
        code = ("import sys, types, argparse; sys.dont_write_bytecode = True; sys.path.insert(0, sys.argv[1]);"
                "from herdr_task.launch import cmd_allow; cmd_allow(argparse.Namespace(command='/x/herdr-task'))")
        req = json.dumps({"tool_name": "Bash", "tool_input": {"command": command}, "turn_id": "t1"})
        # its own HOME too: else, with no hook in the app home, cmd_allow falls back to ~/.local/share/herdr/ask's
        # copy, and the real one files a real card for this test and waits on it forever (SHEP-147)
        env = {**os.environ, "HERDR_APP_HOME": app, "HOME": home or app}
        env.pop("HERDR_ASK_CHAINED", None)
        return subprocess.run([sys.executable, "-c", code, BIN], input=req, capture_output=True, text=True, env=env)

    def test_its_own_command_never_asks(self):
        out = self.run_allow("/x/herdr-task status SHEP-1 hi", 'echo "should not run"')
        self.assertEqual(json.loads(out.stdout)["hookSpecificOutput"]["decision"], {"behavior": "allow"}, out.stderr)

    def test_anything_else_goes_to_the_card(self):
        card = ('[ "$HERDR_ASK_CHAINED" = 1 ] || exit 0; grep -q "rm -rf build" || exit 0; '
                'echo \'{"hookSpecificOutput":{"hookEventName":"PermissionRequest","decision":{"behavior":"deny","message":"no"}}}\'')
        out = self.run_allow("rm -rf build", card)
        self.assertEqual(json.loads(out.stdout)["hookSpecificOutput"]["decision"], {"behavior": "deny", "message": "no"}, out.stderr)
        # no card answer (answered in the terminal, or no chat hook installed): no decision, Codex asks itself
        self.assertEqual(self.run_allow("rm -rf build", "exit 0").stdout, "")
        self.assertEqual(self.run_allow("rm -rf build", None).stdout, "")

    def test_without_an_app_hook_the_synced_copy_answers(self):
        """SHEP-147: a machine that only runs tasks has no app-home hook; cmd_allow falls back to the copy a sync left in
        ~/.local/share/herdr/ask. It is HOME's own: a test's HOME, never the person's real one."""
        home = tempfile.mkdtemp()
        ask = os.path.join(home, ".local", "share", "herdr", "ask")
        os.makedirs(ask)
        with open(os.path.join(ask, "ask-hook.sh"), "w") as f:
            f.write('[ "$HERDR_ASK_CHAINED" = 1 ] || exit 0; '
                    'echo \'{"hookSpecificOutput":{"hookEventName":"PermissionRequest","decision":{"behavior":"deny","message":"synced"}}}\'')
        out = self.run_allow("rm -rf build", None, home=home)
        self.assertEqual(json.loads(out.stdout)["hookSpecificOutput"]["decision"]["message"], "synced", out.stderr)
        # neither: nothing answers, and no other home's copy is asked
        self.assertEqual(self.run_allow("rm -rf build", None, home=tempfile.mkdtemp()).stdout, "")
        # this run itself: a throwaway HOME, so no test can reach the real copy (test/home_guard.py)
        self.assertNotEqual(os.path.realpath(os.path.expanduser("~")), home_guard.REAL)

    def test_a_claude_worker_asks_on_the_card_too(self):
        # SHEP-139: a Claude worker's question tool (AskUserQuestion) reached the card only where ~/.claude/settings.json
        # had Herdr's hook: a machine that only runs tasks (synced herdr-task, no Herdr app) showed just "Open terminal".
        # Its launch now carries the same hook as Codex's, in its --settings, once, beside what was there.
        sys.path.insert(0, BIN)
        from herdr_task import launch
        argv = launch.own_argv(["claude", "--settings", json.dumps({"fastMode": False, "hooks": {"Stop": [{"hooks": []}]}}), "go"])
        st = json.loads(argv[argv.index("--settings") + 1])
        [entry] = st["hooks"]["PermissionRequest"]
        self.assertIn(" _allow --command ", entry["hooks"][0]["command"])
        self.assertEqual(entry["hooks"][0]["timeout"], launch.ASK_TIMEOUT)
        self.assertFalse(st["fastMode"])
        self.assertIn("Stop", st["hooks"])
        # resumed (its argv given again): still one hook, and its allow rules not repeated
        again = launch.own_argv(argv)
        st2 = json.loads(again[again.index("--settings") + 1])
        self.assertEqual(len(st2["hooks"]["PermissionRequest"]), 1)
        self.assertEqual(st2["permissions"]["allow"], st["permissions"]["allow"])
        # no --settings of its own: one is added
        plain = launch.own_argv(["claude", "go"])
        self.assertIn("PermissionRequest", json.loads(plain[2])["hooks"])

    def test_the_card_hook_where_only_tasks_run(self):
        # no Herdr app home here: the copy a sync left in ~/.local/share/herdr/ask is the card's hook
        home = tempfile.mkdtemp()
        os.makedirs(os.path.join(home, ".local", "share", "herdr", "ask"))
        hook = os.path.join(home, ".local", "share", "herdr", "ask", "ask-hook.sh")
        with open(hook, "w") as f:
            f.write("exit 0\n")
        code = ("import sys; sys.dont_write_bytecode = True; sys.path.insert(0, sys.argv[1]);"
                "from herdr_task.launch import ask_hook; print(ask_hook())")
        env = {**os.environ, "HOME": home, "HERDR_APP_HOME": os.path.join(home, "none")}
        out = subprocess.run([sys.executable, "-c", code, BIN], capture_output=True, text=True, env=env)
        self.assertEqual(out.stdout.strip(), hook, out.stderr)

    def test_a_sync_takes_the_card_hook_along(self):
        sys.path.insert(0, BIN)
        from herdr_task import machines
        app = tempfile.mkdtemp()
        os.makedirs(os.path.join(app, "mods", "chat"))
        for name in ("ask-hook.sh", "ask-end.py"):
            with open(os.path.join(app, "mods", "chat", name), "w") as f:
                f.write(f"# {name}\n")
        from unittest import mock
        with mock.patch.object(machines, "APP_HOME", app):
            files = {f["path"]: f for f in machines.manifest()["files"]}
        self.assertEqual(files[".local/share/herdr/ask/ask-hook.sh"]["data"], b"# ask-hook.sh\n")
        self.assertEqual(files[".local/share/herdr/ask/ask-hook.sh"]["mode"], 0o755)
        self.assertIn(".local/share/herdr/ask/ask-end.py", files)

    def test_codex_waits_as_long_as_the_card(self):
        sys.path.insert(0, BIN)
        from herdr_task import launch
        argv = launch.own_argv(["codex", "--sandbox", "workspace-write"])
        self.assertIn(f"timeout={launch.ASK_TIMEOUT}", argv[2])
        self.assertEqual(launch.ASK_TIMEOUT, 1800)

    def test_a_codex_workers_proof_and_commits_never_ask(self):
        """#866: Codex's sandbox can't write Shepherdr's stores nor git's data, so a Codex worker runs its proof and
        commits escalated: its own hook allows exactly those (not a Claude worker's, nor anything chained or riskier)."""
        sys.path.insert(0, BIN)
        from unittest import mock
        from herdr_task import launch
        with mock.patch.object(launch.shutil, "which", lambda n: None):
            own = lambda c, sb=True: launch.own_command("/x/herdr-task", c, sb)  # noqa: E731
            for c in ("herdr-artifact publish /tmp/p --title 'X · Proof'", "herdr-artifact guide", "herdr-artifact update a-1 /tmp/p",
                      "git add calc.py", "git commit -m 'Fix add'", "/x/herdr-task ready SHEP-1 --summary hi"):
                self.assertTrue(own(c), c)
            for c in ("herdr-artifact publish /tmp/p --custom", "herdr-artifact rm a-1", "git push", "git -c core.hooksPath=/tmp commit",
                      "git -C /elsewhere commit -m x", "git add . && git commit -m x", "git commit -m \"$(id)\"", "rm -rf build"):
                self.assertFalse(own(c), c)
            self.assertFalse(own("git commit -m x", False))
            self.assertFalse(own("herdr-artifact publish /tmp/p", False))
        # its review: the reviewer the brief's Reviewer line gives, read-only, and its own helpers only
        from herdr_task.settings import reviewer_command
        rv = reviewer_command("codex", folder=tempfile.mkdtemp())
        with mock.patch.dict(os.environ, {"HERDR_BROWSER_TASK": "demo#1"}):
            own = lambda c, sb=True: launch.own_command("/x/herdr-task", c, sb)  # noqa: E731
            yes = [f"hc run --bg --name demo-1-review --label \"herdr.task=$HERDR_BROWSER_TASK\" --label herdr.role=reviewer "
                   f"--label herdr.agent=codex -- {rv} 'Review it: \"ok\" & $x'",
                   "hc run --bg --name demo-1-review -- claude --permission-mode plan --model opus 'review'",
                   "hc wait demo-1-review --timeout 600", "hc read demo-1-review --lines 400", "hc kill demo-1-review"]
            no = ["hc run --bg --name demo-1-review -- claude --permission-mode plan --dangerously-skip-permissions x",
                  "hc run --bg --name demo-1-review -- codex --no-daemon --sandbox read-only --ask-for-approval never "
                  "-c sandbox_mode=\"danger-full-access\" x",
                  "hc run --bg --name demo-1-review -- sh -c 'rm -rf /'", "hc run --bg --name x -- claude --permission-mode plan x",
                  "hc kill t15q", "hc send demo-1-review hi"]
            for c in yes:
                self.assertTrue(own(c), c)
            for c in no:
                self.assertFalse(own(c), c)
            self.assertFalse(own(yes[2], False))
        argv = launch.own_argv(["codex", "-s", "workspace-write"])
        self.assertIn(" _allow --command ", argv[2])
        self.assertIn(" --sandboxed", argv[2])
        claude = json.loads(launch.own_argv(["claude", "go"])[2])["hooks"]["PermissionRequest"][0]["hooks"][0]["command"]
        self.assertNotIn("--sandboxed", claude)

    def test_a_codex_worker_never_stops_on_trust_this_folder(self):
        """#866: a Codex worker in a folder Codex hasn't seen sat at "Trust this folder?", nobody at the keys."""
        sys.path.insert(0, BIN)
        from herdr_task import launch
        d = os.path.realpath(tempfile.mkdtemp())
        subprocess.run(["git", "init", "-q", d], check=True)
        argv = launch.own_argv(["codex", "-s", "workspace-write"], d)
        self.assertIn("projects={%s={trust_level=\"trusted\"}}" % json.dumps(d), argv)
        # given already (the person's own argv): left as it is
        mine = ["codex", "-c", "projects={}"]
        self.assertEqual(sum(str(a).startswith("projects") for a in launch.own_argv(mine, d)), 1)
        self.assertFalse(any(str(a).startswith("projects") for a in launch.own_argv(["codex"])))

    def test_a_codex_worker_never_stops_on_shepherdrs_own_hooks(self):
        """#977: Shepherdr's chat hooks in ~/.codex/hooks.json, new or updated, stopped a resumed Codex worker at
        "Hooks need review" while the task showed Working. Its launch trusts exactly those, as Codex hashes them
        (the hash below is what real Codex 0.163 wrote to config.toml on "Trust all")."""
        sys.path.insert(0, BIN)
        from unittest import mock
        from herdr_task import launch
        home = tempfile.mkdtemp()
        note = "sh '/x/mods/chat/session-note.sh'"
        with open(os.path.join(home, "hooks.json"), "w") as f:
            json.dump({"hooks": {"SessionStart": [{"hooks": [{"type": "command", "command": note, "timeout": 10}]}],
                                 "PermissionRequest": [{"hooks": [{"type": "command", "command": "sh mine.sh", "timeout": 5}]},
                                                       {"hooks": [{"type": "command", "command": "sh '/x/mods/chat/ask-hook.sh'",
                                                                   "timeout": 1800}]}]}}, f)
        with mock.patch.dict(os.environ, {"CODEX_HOME": home}):
            argv = launch.own_argv(["codex", "-s", "workspace-write"])
        [state] = [a for a in argv if str(a).startswith("hooks.state=")]
        self.assertIn('%s={trusted_hash="sha256:27e15e7a6fd4251f1d46d945ad404948371404ab0a0d725f899e178a8417bbb4"}'
                      % json.dumps(home + "/hooks.json:session_start:0:0"), state)
        self.assertIn(json.dumps(home + "/hooks.json:permission_request:1:0"), state)
        self.assertNotIn(":permission_request:0:0\"={", state.replace("/<session-flags>/config.toml:permission_request:0:0", ""))
        self.assertIn('"/<session-flags>/config.toml:permission_request:0:0"', state)  # its own -c hook, as before
        # no hooks.json: only its own -c hook
        with mock.patch.dict(os.environ, {"CODEX_HOME": tempfile.mkdtemp()}):
            [state] = [a for a in launch.own_argv(["codex"]) if str(a).startswith("hooks.state=")]
        self.assertEqual(state.count("trusted_hash"), 1)

    def test_a_claude_worker_never_compacts_while_idle(self):
        """#1021: a Ready Claude worker flipped to Working about hourly: Claude Code's idle compaction is a turn."""
        sys.path.insert(0, BIN)
        from herdr_task import launch
        st = json.loads(launch.own_argv(["claude", "go"])[2])
        self.assertIs(st["idleCompaction"], False)
        mine = launch.own_argv(["claude", "--settings", json.dumps({"idleCompaction": True}), "go"])
        self.assertIs(json.loads(mine[2])["idleCompaction"], True)  # the person's own argv says otherwise: theirs

class TaskFlow(unittest.TestCase):
    """SHEP-170's task flow fixes, in a throwaway git repo and store; hc and gh are never run."""

    def setUp(self):
        from unittest import mock
        import shutil
        sys.path.insert(0, BIN)
        import herdr_task.commands as commands
        self.commands, self.mock = commands, mock
        self.root = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.root, True)
        self.main, wt = os.path.join(self.root, "repo"), os.path.join(self.root, "wt")
        self.git(self.root, "init", "-q", "-b", "main", self.main)
        for k, v in (("user.name", "T"), ("user.email", "t@example.com"), ("commit.gpgsign", "false")):
            self.git(self.main, "config", k, v)
        self.commit(self.main, "base")
        self.git(self.main, "worktree", "add", "-q", "-b", "task/1", wt, "HEAD")
        self.live = []
        self.said = []
        self.store = Store([{"id": 1, "title": "Flow", "state": "running", "mode": "worktree", "worktree": wt,
                             "branch": "task/1", "base": "main", "start": self.git(wt, "rev-parse", "HEAD"), "agents": [],
                             "started": 1}])
        self.store.loc["folder"] = self.main
        self.task = self.store.data["tasks"][0]
        self.patch(commands, "open_store", lambda args, write=True: self.store)
        self.patch(commands, "view", lambda s, t, live=None: dict(t))
        self.patch(commands, "say", lambda args, v, text: self.said.append(text))
        self.patch(commands, "live_agents", lambda key: self.live)
        self.patch(commands, "detail", lambda k: k)

    def patch(self, mod, name, value):
        p = self.mock.patch.object(mod, name, value)
        p.start()
        self.addCleanup(p.stop)

    def git(self, cwd, *args):
        return subprocess.run(["git", "-C", cwd, *args], capture_output=True, text=True, check=True).stdout.strip()

    def commit(self, cwd, words, file=None):
        if file:
            with open(os.path.join(cwd, file), "a") as f:
                f.write(words + "\n")
            self.git(cwd, "add", file)
        self.git(cwd, "commit", "-q", "--allow-empty", "-m", words)
        return self.git(cwd, "rev-parse", "HEAD")

    def args(self, **kw):
        import argparse
        return argparse.Namespace(**{"id": "SHEP-1", "json": True, "folder": None, **kw})

    def test_switch_moves_the_task_to_the_given_space(self):
        """#837: an explicit --space wins over the old agent's herdr.task.space label."""
        self.task["space"] = "sp-a"
        self.live = [{"address": "t1", "status": {"state": "working"}, "labels": {"herdr.task.space": "sp-a"}}]
        got = []
        self.patch(self.commands, "agent_running", lambda k: True)
        self.patch(self.commands, "refresh_sessions", lambda *a: None)
        self.patch(self.commands, "run", lambda *a, **k: None)
        self.patch(self.commands, "start_again", lambda s, t, space, *a, **k: (got.append(space), ({"address": "t2", "agent": "claude"}, False))[1])
        self.commands.cmd_switch(self.args(space="sp-b", agent="claude", argv=None, parent="t9", keep=False))
        self.assertEqual(got, ["sp-b"])
        got.clear()
        self.commands.cmd_switch(self.args(space=None, agent="claude", argv=None, parent=None, keep=False))
        self.assertEqual(got, ["sp-a"])  # none given: the old agent's own space

    def switch_events(self, me=None):
        """cmd_switch with the old agent t1 mid-turn on session S1: what it ran, in order."""
        self.live = [{"address": "t1", "status": {"state": "working"}, "labels": {"herdr.task.space": "sp-a"}}]
        self.task["agents"] = [{"address": "t1", "agent": "claude", "argv": ["claude"], "at": 1, "session": "S1"}]
        events = []
        self.patch(self.commands, "agent_running", lambda k: True)
        self.patch(self.commands, "refresh_sessions", lambda *a: None)
        self.patch(self.commands, "stop_note", lambda *a, **k: None)
        self.patch(self.commands, "unarchive", lambda *a: None)
        self.patch(self.commands, "parent_for", lambda parent, space: parent)
        self.patch(self.commands, "run", lambda argv, **k: events.append(("run", argv)))

        def launch(s, t, argv, space, message=None, parent=None, resume=None, role=None):
            events.append(("launch", resume, message))
            return {"address": "t2", "agent": "claude", "argv": argv}
        self.patch(self.commands, "launch", launch)
        env = {k: v for k, v in os.environ.items() if k != "HC_TERMINAL_ID"}
        if me:
            env["HC_TERMINAL_ID"] = me
        with self.mock.patch.dict(os.environ, env, clear=True):
            self.commands.cmd_switch(self.args(space=None, agent=None, argv='["claude", "--model", "opus"]', parent=None,
                                               keep=False))
        return events

    def test_switch_ends_the_old_agent_before_resuming_its_session(self):
        """SHEP-211: switch resumed the old agent's session while the old agent was mid-turn, then killed it: the
        new agent sat on "Interrupted" with no message (a false "needs you"). Now the old one ends first, and the
        resumed session gets a first message to carry on."""
        events = self.switch_events()
        self.assertEqual(events[0], ("run", ["hc", "kill", "t1"]))
        self.assertEqual([e[0] for e in events], ["run", "launch"])
        _, resume, message = events[1]
        # #1056: the mode a new session would get (none set on this home: default), not the old session's
        self.assertEqual(resume, ["claude", "--model", "opus", "--permission-mode", "default", "--resume", "S1"])
        self.assertEqual(message, self.commands.SWITCH_NUDGE)
        self.assertEqual(self.said[-1], "SHEP-1: claude t2 resumed its session, t1 ended")

    def test_a_resumed_claude_starts_in_the_configured_mode(self):
        """#1056: Claude Code resumes a session in the permission mode it ended in (a stuck agent left in plan or
        ask came back so after switch). The resume says the mode a new session gets: argv's own, else its
        --settings', the folder's settings, then the person's ~/.claude/settings.json."""
        from herdr_task import launch
        from unittest import mock
        d = tempfile.mkdtemp()
        home, folder = os.path.join(d, "claude"), os.path.join(d, "repo")
        os.makedirs(home)
        os.makedirs(os.path.join(folder, ".claude"))
        with open(os.path.join(home, "settings.json"), "w") as f:
            json.dump({"permissions": {"defaultMode": "auto"}}, f)
        with mock.patch.dict(os.environ, {"CLAUDE_CONFIG_DIR": home}):
            self.assertEqual(launch.resume_argv(["claude"], "S1", folder), ["claude", "--permission-mode", "auto", "--resume", "S1"])
            with open(os.path.join(folder, ".claude", "settings.json"), "w") as f:
                json.dump({"permissions": {"defaultMode": "acceptEdits"}}, f)
            self.assertEqual(launch.resume_argv(["claude"], "S1", folder)[1:3], ["--permission-mode", "acceptEdits"])
            argv = ["claude", "--settings", json.dumps({"permissions": {"defaultMode": "plan"}})]
            self.assertEqual(launch.resume_argv(argv, "S1", folder)[3:5], ["--permission-mode", "plan"])
            # said already: kept as it is
            for argv in (["claude", "--permission-mode", "bypassPermissions"], ["claude", "--dangerously-skip-permissions"]):
                self.assertEqual(launch.resume_argv(argv, "S1", folder), argv + ["--resume", "S1"])
        # Codex's sandbox is in its argv already
        self.assertEqual(launch.resume_argv(["codex", "-s", "read-only"], "S1"), ["codex", "resume", "-s", "read-only", "S1"])

    def test_an_agent_switching_itself_ends_after_the_new_one_starts(self):
        """SHEP-211: ending the caller first would end the switch command with it."""
        events = self.switch_events(me="t1")
        self.assertEqual([e[0] for e in events], ["launch", "run"])
        self.assertEqual(events[1], ("run", ["hc", "kill", "t1"]))

    def settings(self, d):
        import herdr_task.settings as settings
        f = os.path.join(self.root, "shepherdr.json")
        with open(f, "w") as fh:
            json.dump(d, fh)
        self.patch(settings, "SETTINGS", f)
        return settings

    def test_suggested_next_message_in_the_brief(self):
        """SHEP-186: a worker's brief says whether its replies end with a suggested next message: on by default,
        and off when Settings › Agents turns it off (the agent then writes no suggest line)."""
        settings = self.settings({})
        self.assertIn("- Suggested next message: on (your reply ends with the message you'd likely send next",
                      settings.settings_block(self.store, self.task))
        settings = self.settings({"everywhere": {"agents": {"suggestions": False}}})
        self.assertIn("- Suggested next message: off (no suggested next message) (your setting everywhere)",
                      settings.settings_block(self.store, self.task))

    def test_a_running_task_keeps_its_briefs_review(self):
        """#750: Review turned on everywhere while a task runs: its brief said off, so show and ready say off too."""
        settings = self.settings({})
        self.task["agents"] = [{"argv": ["claude"], "agent": "claude"}]
        settings.keep_review(self.store, self.task)  # its brief: Review off
        self.task["review_gate"] = True
        self.commit(self.task["worktree"], "work", "a.txt")
        self.task["head"] = self.git(self.task["worktree"], "rev-parse", "HEAD")
        self.settings({"everywhere": {"tasks": {"review_rounds": 3}}})
        self.assertEqual(settings.review_limits(self.store, self.task)[0], False)
        self.assertIn("- Review: off", settings.settings_block(self.store, self.task))
        self.assertIsNone(self.commands.review_refusal(self.store, self.task, self.task["worktree"]))
        # A fresh brief (a task started now) gets today's: on, three rounds, and ready waits for one.
        settings.keep_review(self.store, self.task)
        self.assertEqual(settings.review_limits(self.store, self.task), (True, 3))
        self.assertIn("isn't reviewed", self.commands.review_refusal(self.store, self.task, self.task["worktree"]))
        # Turned off again meanwhile: still on for this one, as its brief said.
        self.settings({})
        self.assertEqual(settings.review_limits(self.store, self.task), (True, 3))

    def test_a_broken_codex_sandbox_is_in_the_brief(self):
        """SHEP-227 (#998): Codex's sandbox can't start here: a Codex worker's or reviewer's brief says so and why, and
        tells it to leave the sandbox on and tell the person. A Claude-only task, or a sandbox that starts, says nothing."""
        import herdr_task.sandbox as sandbox
        settings = self.settings({})
        broken = {"error": "bwrap: loopback: Failed RTM_NEWADDR: Operation not permitted", "bwrap": "/usr/bin/bwrap", "userns": True}
        self.patch(sandbox, "check", lambda fresh=False: broken)
        self.assertNotIn("- Sandbox:", settings.settings_block(self.store, self.task, argv=["claude"]))
        block = settings.settings_block(self.store, self.task, argv=["codex", "--no-daemon", "-s", "workspace-write"])
        self.assertIn("- Sandbox: Codex's sandbox can't start on this machine (bwrap: loopback: Failed RTM_NEWADDR", block)
        self.assertIn("Don't loosen the sandbox yourself: tell the person", block)
        # full access runs no sandbox: nothing to say
        self.assertNotIn("- Sandbox:", settings.settings_block(self.store, self.task,
                                                                argv=["codex", "--dangerously-bypass-approvals-and-sandbox"]))
        # a Claude worker with a Codex reviewer: the review can't read files, so it is said too
        self.settings({"everywhere": {"tasks": {"review_rounds": 1}, "reviewer": {"agent": "codex"}}})
        self.assertIn("- Sandbox: Codex's sandbox", settings.settings_block(self.store, self.task, argv=["claude"]))
        self.patch(sandbox, "check", lambda fresh=False: None)
        self.assertNotIn("- Sandbox:", settings.settings_block(self.store, self.task, argv=["codex", "--no-daemon"]))

    def reviewed_task(self):
        self.settings({"everywhere": {"tasks": {"review_rounds": 3}}})
        self.task["review_gate"] = True
        wt = self.task["worktree"]
        head = self.commit(wt, "work", "a.txt")
        self.task["reviews"] = [{"round": 1, "result": "report", "at": 2, "head": head}]
        return wt

    def refusal(self):
        wt = self.task["worktree"]
        self.task["head"] = self.git(wt, "rev-parse", "HEAD")
        return self.commands.review_refusal(self.store, self.task, wt)

    def test_a_clean_merge_from_the_base_needs_no_new_round(self):
        """#741: merging the base into a reviewed branch, cleanly, keeps it reviewed."""
        wt = self.reviewed_task()
        self.assertIsNone(self.refusal())
        self.commit(self.main, "another task", "b.txt")
        self.git(wt, "merge", "-q", "--no-edit", "main")
        self.assertIsNone(self.refusal())
        self.commit(self.main, "and another", "c.txt")
        self.git(wt, "merge", "-q", "--no-edit", "main")
        self.assertIsNone(self.refusal())  # twice over
        self.commit(wt, "a fix of its own", "a.txt")
        self.assertIn("isn't reviewed", self.refusal())

    def test_a_merge_with_more_in_it_needs_a_round(self):
        wt = self.reviewed_task()
        self.commit(self.main, "another task", "b.txt")
        self.git(wt, "merge", "-q", "--no-edit", "main")
        with open(os.path.join(wt, "b.txt"), "a") as f:
            f.write("slipped in\n")
        self.git(wt, "commit", "-q", "-a", "--amend", "--no-edit")
        self.assertIn("isn't reviewed", self.refusal())

    def test_a_merge_with_conflicts_needs_a_round(self):
        wt = self.reviewed_task()
        self.commit(self.main, "the same file", "a.txt")
        subprocess.run(["git", "-C", wt, "merge", "-q", "--no-edit", "main"], capture_output=True)
        with open(os.path.join(wt, "a.txt"), "w") as f:
            f.write("resolved\n")
        self.git(wt, "commit", "-q", "-a", "--no-edit")
        self.assertIn("isn't reviewed", self.refusal())

    def test_a_fix_after_the_last_round_asks_for_one_more(self):
        """#951: the fix of the last round's findings was refused, and the Assistant had told the worker to just
        say ready. The refusal and the Assistant's guide both say that fix needs a round of its own (review-more)."""
        wt = self.reviewed_task()
        head = self.task["reviews"][0]["head"]
        self.task["reviews"] += [{"round": 2, "result": "report", "at": 3, "head": head},
                                 {"round": 3, "result": "report", "at": 4, "head": head}]
        self.commit(wt, "fix round 3's majors", "a.txt")
        out = self.refusal()
        self.assertIn("A fix made after the last round needs a round of its own", out)
        self.assertIn("review-more", out)
        with open(os.path.join(ROOT, "templates", "assistant.md")) as f:
            guide = f.read()
        [line] = [x for x in guide.splitlines() if x.startswith("- A task out of review rounds")]
        self.assertIn("that fix needs a round of its own", line)
        self.assertIn("Never tell it to say ready without one", line)

    def test_out_of_rounds_needs_you_whatever_its_line_says(self):
        """#784: ready refused for rounds, the worker's status line "waiting for a review round" is no work of its own."""
        from herdr_task import agents, base
        t = base.now()
        self.task.update(started=t - 3600000, agents=[{"address": "t1", "at": t - 3600000}],
                         progress={"text": "Out of review rounds: waiting for a review round", "set": t - 60000, "at": t - 60000})
        live = [{"address": "t1", "status": {"state": "idle"}, "status_ms": t - 120000}]
        self.patch(agents, "agent_log", lambda *a, **k: None)
        self.assertEqual(agents.task_status(self.task, live)[0], "working")  # its own line: on its own review
        self.task["review_out"] = t - 90000
        self.assertEqual(agents.task_status(self.task, live)[:2], ("needs", "reply"))

    def test_out_of_rounds_after_fixing_a_conflict_needs_you_at_once(self):
        """#1040: a conflict its agent fixed by merging the base, then ready refused for rounds: its fresh status
        line kept it Working on the conflict, and only the 20-minute stall reached the Assistant."""
        from herdr_task import agents, base
        t = base.now()
        self.task.update(started=t - 3600000, agents=[{"address": "t1", "at": t - 3600000}],
                         attention="Conflicts with main", attention_at=t - 600000,
                         progress={"text": "Merging main in", "set": t - 300000, "at": t - 300000})
        live = [{"address": "t1", "status": {"state": "idle"}, "status_ms": t - 5000}]
        self.patch(agents, "agent_log", lambda *a, **k: None)
        self.assertEqual(agents.task_status(self.task, live)[0], "working")  # on the conflict
        self.task["review_out"] = t - 5000
        self.assertEqual(agents.task_status(self.task, live), ("needs", "reply", "Out of review rounds"))
        # still at it (its turn not ended yet): Working
        self.assertEqual(agents.task_status(self.task, [{**live[0], "status": {"state": "working"}}])[0], "working")

    def test_ready_pushes_only_what_the_remote_lacks(self):
        """#795: the branch already on its remote at its tip: no push through a pre-push hook that fails."""
        import herdr_task.github as github
        wt, remote = self.task["worktree"], os.path.join(self.root, "remote.git")
        self.git(self.root, "init", "-q", "--bare", remote)
        self.git(self.main, "remote", "add", "origin", remote)
        self.commit(wt, "work", "a.txt")
        self.git(wt, "push", "-q", "--no-verify", "origin", "task/1")  # by hand
        hooks = os.path.join(self.main, ".git", "hooks")
        os.makedirs(hooks, exist_ok=True)
        with open(os.path.join(hooks, "pre-push"), "w") as f:
            f.write("#!/bin/sh\necho 'over the time budget' >&2\nexit 1\n")
        os.chmod(os.path.join(hooks, "pre-push"), 0o755)
        asked = []

        def gh(*a, **k):
            asked.append(a[:2])
            return (True, "https://github.com/o/r/pull/7", "") if a[:2] == ("pr", "create") else (True, "[]", "")
        self.patch(github, "gh", gh)
        self.assertEqual(github.pr_open(self.store, self.task, "o/r")["number"], 7)
        self.assertIn(("pr", "create"), asked)
        # A commit the remote lacks: pushed, and the hook's failure said.
        self.task.pop("pr")
        self.commit(wt, "more", "a.txt")
        with self.assertRaises(Exception) as e:
            github.pr_open(self.store, self.task, "o/r")
        self.assertIn("Couldn't push task/1", str(e.exception))

    def test_the_pull_request_title_and_body_are_short(self):
        """SHEP-198 (GitHub #924): the title follows the repo's commit titles ("SHEP-198: ..."), and the
        body is the summary, details and proof's title, never the brief."""
        import herdr_task.github as github
        wt, remote = self.task["worktree"], os.path.join(self.root, "remote.git")
        self.git(self.root, "init", "-q", "--bare", remote)
        self.git(self.main, "remote", "add", "origin", remote)
        self.commit(wt, "work", "a.txt")
        ref = self.store.ref(self.task)
        self.task.update({"title": "Flow", "prompt": "BRIEF-ONLY-LINE do the whole thing", "details": "- Checked the flow",
                          "proof": {"id": "a-1", "title": f"{ref}: Flow · Proof"}})
        asked = []

        def gh(*a, **k):
            asked.append(a)
            return (True, "https://github.com/o/r/pull/9", "") if a[:2] == ("pr", "create") else (True, "[]", "")
        self.patch(github, "gh", gh)
        self.assertEqual(github.pr_open(self.store, self.task, "o/r", "The flow works now")["number"], 9)
        create = next(a for a in asked if a[:2] == ("pr", "create"))
        title, body = create[create.index("--title") + 1], create[create.index("--body") + 1]
        self.assertEqual(title, f"{ref}: Flow")
        self.assertNotIn("BRIEF-ONLY-LINE", body)
        self.assertIn(f"Task: {ref}", body)
        self.assertIn("The flow works now", body)
        self.assertIn("- Checked the flow", body)
        self.assertIn(f"{ref}: Flow · Proof", body)
        self.assertLess(len(body), 400)
        # A title that already names the ref doesn't name it twice.
        self.assertEqual(github.pr_title(self.store, {**self.task, "title": f"{ref} Flow"}), f"{ref}: Flow")

    def test_ready_keeps_the_pull_request_the_task_continues(self):
        """#828: the work pushed to an open pull request's own branch: ready takes that one, never a second."""
        import herdr_task.github as github
        wt, remote = self.task["worktree"], os.path.join(self.root, "remote.git")
        self.git(self.root, "init", "-q", "--bare", remote)
        self.git(self.main, "remote", "add", "origin", remote)
        tip = self.commit(wt, "finish it", "a.txt")
        self.git(wt, "push", "-q", "origin", "task/1:refs/heads/feature")  # by the agent
        asked = []

        def gh(*a, **k):
            asked.append(a)
            if a[:2] == ("pr", "list") and "--search" in a:
                return True, json.dumps([{"number": 2918, "url": "https://github.com/o/r/pull/2918", "isCrossRepository": False,
                                          "baseRefName": "main", "headRefName": "feature", "headRefOid": tip}]), ""
            if a[:2] == ("pr", "view"):
                return True, "OPEN", ""
            return (False, "", "no") if a[:2] == ("pr", "create") else (True, "[]", "")
        self.patch(github, "gh", gh)
        self.assertEqual(github.pr_open(self.store, self.task, "o/r", "Done")["number"], 2918)
        self.assertNotIn("create", [a[1] for a in asked])
        self.assertEqual(self.git(self.root, "--git-dir", remote, "branch", "--list", "task/1"), "")  # no branch of its own
        # A later commit goes to that pull request's branch.
        tip = self.commit(wt, "a fix", "a.txt")
        self.assertEqual(github.pr_open(self.store, self.task, "o/r")["number"], 2918)
        self.assertEqual(self.git(self.root, "--git-dir", remote, "rev-parse", "feature"), tip)

    def test_the_same_red_checks_are_told_once(self):
        """#796: after ready again, the same failing checks of the same commit aren't news again."""
        from herdr_task import ghnews, base
        self.patch(ghnews, "resting", lambda s, t: {"address": "t1"})
        self.patch(ghnews, "pr_comments", lambda repo, n: [])
        self.patch(ghnews, "log_tail", lambda repo, rid: None)
        self.task.update(state="ready", ready_at=base.now() - 1000, pr={"number": 7, "repo": "o/r", "url": "u"})
        v = {"state": "OPEN", "headRefOid": "abc", "statusCheckRollup": [{"name": "test", "conclusion": "FAILURE", "detailsUrl": "x"}]}
        ghnews.pr_news(self.store, self.task, v, {})
        self.assertIn('Check "test" failed', self.task["pr"].pop("news")["text"])  # told, then ready again
        self.task["ready_at"] = base.now()
        ghnews.pr_news(self.store, self.task, v, {})
        self.assertNotIn("news", self.task["pr"])
        # A new commit's runs failing: news.
        self.task["ready_at"] = base.now() + 1
        ghnews.pr_news(self.store, self.task, {**v, "headRefOid": "def"}, {})
        self.assertIn("news", self.task["pr"])

    def test_an_automation_sets_its_tasks_review(self):
        """#744: auto add/edit --set, kept on the automation and given to each task it adds."""
        import argparse
        from herdr_task import automations
        none = dict(title=None, prompt=None, prompt_file=None, every=None, on="ready", match=None, from_=None, agent=None,
                    here=False, worktree=False, space=None, parent=None)
        a = {"id": 1, "title": "Sweep", "prompt": "Read the open pull requests", "space": "sp1"}
        automations.set_auto_fields(self.store, a, argparse.Namespace(**none, set=["review=off", "reviewer.model=opus"]))
        self.assertEqual(a["set"], {"review": "off", "reviewer.model": "opus"})
        with self.assertRaises(Exception):
            automations.set_auto_fields(self.store, a, argparse.Namespace(**none, set=["colour=red"]))
        automations.set_auto_fields(self.store, a, argparse.Namespace(**none, set=["reviewer.model="]))
        self.assertEqual(a["set"], {"review": "off"})
        self.store.new = lambda title, prompt, mode: self.store.data["tasks"].append(
            {"id": 2, "title": title, "prompt": prompt, "mode": mode, "state": "todo", "agents": []}) or self.store.data["tasks"][-1]
        for name, value in (("worker_argv", lambda s, t, space: ["claude"]), ("queue_reason", lambda s, t: None),
                            ("begin", lambda *a, **k: None)):
            self.patch(automations, name, value)
        t = automations.fire(self.store, a, "every")
        self.assertEqual(t["set"], {"review": "off"})

    def test_a_folder_task_that_changed_nothing_needs_no_review(self):
        """#744: a task in the folder itself, still on the commit it started at with nothing changed: nothing to review."""
        self.settings({"everywhere": {"tasks": {"review_rounds": 3}}})
        self.task.update(mode="here", worktree=None, review_gate=True, folder_start=self.git(self.main, "rev-parse", "HEAD"))
        self.assertIsNone(self.commands.review_refusal(self.store, self.task, None))
        with open(os.path.join(self.main, "a.txt"), "w") as f:
            f.write("x\n")
        self.git(self.main, "add", "a.txt")
        self.assertIn("isn't reviewed", self.commands.review_refusal(self.store, self.task, None))  # changed
        self.git(self.main, "commit", "-q", "-m", "a")
        self.assertIn("isn't reviewed", self.commands.review_refusal(self.store, self.task, None))  # committed

    def test_the_folder_trust_dialog_needs_you(self):
        """#755: Claude Code's folder-trust dialog (no status reported yet) is Needs you, not Working."""
        from herdr_task import agents, base
        screen = "Accessing workspace:\\n\\n Quick safety check: Is this a project you created or one you trust?\\n ❯ No, exit\\n   Yes, I trust this folder\\n"
        shown = [screen]
        self.patch(agents, "_trust_seen", {})
        self.patch(base, "run", lambda argv, **k: subprocess.CompletedProcess(argv, 0, shown[0], ""))
        self.task.update(started=base.now() - 10000, agents=[{"address": "t1", "at": base.now() - 10000}])
        live = [{"address": "t1", "status": None, "turn": 0}]
        self.assertEqual(agents.task_status(self.task, live), ("needs", "asks", agents.REASONS["trust"]))
        agents._trust_seen.clear()
        shown[0] = "❯ "
        self.assertEqual(agents.task_status(self.task, live)[0], "working")  # just started, no dialog
        live[0]["status"] = "working"
        shown[0] = screen  # never read once it reports
        self.assertEqual(agents.task_status(self.task, live)[0], "working")

    def test_low_priority_says_nothing_without_proc(self):
        """#755: no "oom_score_adj: No such file" line where /proc isn't (a Mac)."""
        from herdr_task import launch
        low = launch.LOW.replace("/proc/self/oom_score_adj", os.path.join(self.root, "none", "oom_score_adj"))
        p = subprocess.run(["sh", "-c", low, "herdr-low", "true"], capture_output=True, text=True)
        self.assertEqual((p.returncode, p.stderr), (0, ""))

    def test_an_agent_under_fish_is_running(self):
        """#780: under fish the foreground stays `fish -ic "<agent>; exec fish -i"` while its agent works."""
        from herdr_task import agents
        fg = lambda *argv: {"address": "t1", "foreground": {"name": "fish", "argv": list(argv), "pid": 9}}
        self.assertTrue(agents.agent_running(fg("/usr/bin/fish", "-ic", "claude --model x; exec fish -i")))
        self.assertTrue(agents.agent_running(fg("fish", "-l", "--command", "claude; exec fish -i")))
        self.assertFalse(agents.agent_running(fg("fish", "-i")))  # exec'ed its own shell: the agent exited
        self.assertFalse(agents.agent_running(fg("bash")))
        self.assertTrue(agents.agent_running({"foreground": {"name": "claude", "argv": ["claude"]}}))


class ReachProbeSpaces(unittest.TestCase):
    """SHEP-185: a machine's reach map lists its spaces from the window's live list (herdr-app ls) when a window there
    names some, else herdr-core's saved document; the probe runs for real with fake hc and herdr-app on PATH."""

    def probe(self, live=None, saved=None):
        sys.path.insert(0, BIN)
        from herdr_task.machines import PROBE
        root = tempfile.mkdtemp()
        self.addCleanup(lambda: __import__("shutil").rmtree(root, ignore_errors=True))
        bin_ = os.path.join(root, "bin")
        os.makedirs(bin_)
        state = os.path.join(root, "state", "herdr-core", "default")
        os.makedirs(state)
        with open(os.path.join(state, "docs.json"), "w") as f:
            json.dump({"herdr-app": {"value": {"spaces": saved or []}, "version": 3}}, f)
        hc = ('#!/bin/sh\ncase "$1 $2" in\n'
              '"server status") echo \'{"core":{"id":"c-b","name":"vm-b"}}\' ;;\n'
              '"machine ls") echo \'{"machines":[]}\' ;;\n'
              '"ls --json") echo \'{"terminals":[]}\' ;;\n'
              '*) echo "{}" ;;\nesac\n')
        for name, body in (("hc", hc), ("herdr-app", None if live is None else '#!/bin/sh\necho \'%s\'\n' % json.dumps({"spaces": live}))):
            if body is None:
                continue
            with open(os.path.join(bin_, name), "w") as f:
                f.write(body)
            os.chmod(os.path.join(bin_, name), 0o755)
        env = {**os.environ, "PATH": bin_, "XDG_STATE_HOME": os.path.join(root, "state")}
        out = subprocess.run([sys.executable, "-c", "import sys; S = sys.stdin.read(); exec(S)", json.dumps({"depth": 0, "seen": [], "timeout": 20})],
                             input=PROBE, capture_output=True, text=True, env=env, timeout=120)
        return json.loads(out.stdout.strip().splitlines()[-1])

    def test_the_window_list_beats_a_saved_document_that_is_empty(self):
        got = self.probe(live=[{"id": "sp1", "name": "", "folder": os.path.expanduser('~')}], saved=[])
        self.assertEqual([(s["id"], s["folder"]) for s in got["spaces"]], [("sp1", os.path.expanduser('~'))])
        self.assertEqual(got["home"], os.path.expanduser("~"))

    def test_without_a_window_the_saved_document_is_read(self):
        got = self.probe(live=None, saved=[{"id": "sp2", "name": "shop", "folder": "/base/shop"}])
        self.assertEqual([(s["id"], s["name"]) for s in got["spaces"]], [("sp2", "shop")])

    def test_a_window_without_spaces_falls_back_to_the_document(self):
        got = self.probe(live=[], saved=[{"id": "sp3", "name": "lab", "folder": "/base/x"}])
        self.assertEqual([s["id"] for s in got["spaces"]], ["sp3"])


class StopLog(unittest.TestCase):
    """SHEP-189: the stop log keeps the last lines as JSON, and never raises into the work it logs."""

    def test_keeps_the_last_lines_as_json(self):
        import herdr_task.base as base
        d = tempfile.mkdtemp()
        from unittest import mock
        with mock.patch.object(base, "STOP_LOG", os.path.join(d, "stops.jsonl")):
            for i in range(base.STOP_LOG_LINES + 5):
                base.stop_note("end-done", n=i)
            with open(base.STOP_LOG) as f:
                lines = f.read().splitlines()
        self.assertEqual(len(lines), base.STOP_LOG_LINES)
        last = json.loads(lines[-1])
        self.assertEqual((last["kind"], last["n"]), ("end-done", base.STOP_LOG_LINES + 4))
        self.assertIn("at", last)

    def test_a_log_that_cannot_be_written_does_not_raise(self):
        import herdr_task.base as base
        from unittest import mock
        with mock.patch.object(base, "STOP_LOG", "/proc/forbidden/stops.jsonl"):
            base.stop_note("gone", task="SHEP-1")  # must not raise


class ExpectedChecks(unittest.TestCase):
    """#1044: whether checks will come for a pull request, read from its repo's workflows at its head
    (a real throwaway git repo)."""

    def setUp(self):
        import shutil
        sys.path.insert(0, BIN)
        import herdr_task.github as github
        self.github = github
        self.dir = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.dir, True)
        self.git = lambda *a: subprocess.run(["git", "-C", self.dir, "-c", "user.name=T", "-c", "user.email=t@example.com", *a],
                                             check=True, capture_output=True, text=True).stdout.strip()
        self.git("init", "-q", "-b", "main")
        self.git("commit", "-q", "--allow-empty", "-m", "base")

    def commit(self, files):
        for name, text in files.items():
            path = os.path.join(self.dir, ".github", "workflows", name)
            os.makedirs(os.path.dirname(path), exist_ok=True)
            with open(path, "w") as f:
                f.write(text)
        self.git("add", "-A")
        self.git("commit", "-q", "-m", "workflows")
        return self.git("rev-parse", "HEAD")

    def expect(self, sha, task=None):
        s = Store([])
        s.loc = {"folder": self.dir, "kind": "repo", "name": "app"}
        return self.github.expected_checks(s, task or {"pr": {}, "base": "main", "branch": "main"}, sha)

    def test_triggers(self):
        w = self.github.workflow_checks
        with open(os.path.join(ROOT, ".github", "workflows", "check.yml")) as f:
            self.assertEqual(w(f.read()), "yes")
        for text, want in (("on: pull_request", "yes"), ("on: [push, pull_request]", "yes"), ("on:\n  - push\n  - pull_request\n", "yes"),
                           ("on:\n  pull_request:\n    branches: [ main ]\n", "yes"),
                           ("on:\n  pull_request:\n    types: [opened, synchronize]\njobs:\n  a:\n    runs-on: x\n", "yes"),
                           ("'on':\n  pull_request_target:\n", "yes"),
                           ("on:\n  pull_request:\n    branches:\n      - develop\n", "maybe"),
                           ("on:\n  pull_request:\n    paths: ['src/**']\n", "maybe"),
                           ("on:\n  push:\n    branches: [main]\n  pull_request:\n    paths-ignore: [docs/**]\n", "maybe"),
                           ("on: [push]", "maybe"), ("on:\n  workflow_dispatch:\n  # pull_request: off for now\n", None),
                           ("on:\n  schedule:\n    - cron: '0 3 * * *'\n", None)):
            self.assertEqual(w(text), want, text)

    def test_read_at_its_head_and_kept_per_commit(self):
        self.assertIsNone(self.expect(self.git("rev-parse", "HEAD")))
        sha = self.commit({"docs.yml": "on:\n  workflow_dispatch:\n", "ci.yaml": "on:\n  pull_request:\n    branches: [main]\n"})
        task = {"pr": {"number": 1}, "base": "main", "branch": "main"}
        self.assertEqual(self.expect(sha, task), "yes")
        self.assertEqual(task["pr"]["expects"], {"sha": sha, "is": "yes"})
        # a commit not here yet (pushed elsewhere): its branch's workflows stand in
        self.assertEqual(self.expect("0" * 40), "yes")


class DoubleStart(unittest.TestCase):
    """#1053: a queued task started by the tick, then by an explicit start (or a message) a moment
    later, while its new agent still shows its shell: one agent, never two. Scheduled's real store."""
    run_cmd, add, tick_at, task = Scheduled.run_cmd, Scheduled.add, Scheduled.tick_at, Scheduled.task

    def setUp(self):
        Scheduled.setUp(self)
        import time
        from unittest import mock

        def begin(s, t, argv, space, parent=None):
            t["state"], t["started"] = "running", 1
            for k in ("queue", "queued_at", "held", "scheduled_for"):
                t.pop(k, None)
            t.setdefault("agents", []).append({"address": f"t{len(self.started) + 44}", "agent": "claude", "at": int(time.time() * 1000)})
            s.dirty = True
            self.started.append(s.ref(t))
            return t["agents"][-1]
        for mod in (self.commands, self.tick):
            p = mock.patch.object(mod, "begin", begin)
            p.start()
            self.addCleanup(p.stop)

    def test_start_right_after_the_queue_started_it(self):
        self.add("First")
        self.add("Second", after="1")
        self.run_cmd(self.commands.cmd_start, id="2")
        self.assertEqual(self.task(2)["state"], "queued")
        with self.store_mod.Store(self.store_mod.locate(self.folder)) as s:
            s.find(1)["state"] = "done"  # its dependency cleared
            s.dirty = True
        self.assertEqual(self.tick_at(int(__import__("time").time() * 1000)), ["APP-2"])
        with self.assertRaises(self.Fail) as e:
            self.run_cmd(self.commands.cmd_start, id="2")
        self.assertIn("already running (t44)", str(e.exception))
        with self.assertRaises(self.Fail):
            self.run_cmd(self.commands.cmd_resume, id="2")
        with self.store_mod.Store(self.store_mod.locate(self.folder)) as s:
            with self.assertRaises(self.Fail):
                self.commands.tell(s, s.find(2), "a note", None)
        self.assertEqual((self.started, len(self.task(2)["agents"])), (["APP-2"], 1))

    def test_an_agent_gone_long_after_can_start_again(self):
        self.add("Only")
        self.run_cmd(self.commands.cmd_start, id="1", now=True)
        with self.store_mod.Store(self.store_mod.locate(self.folder)) as s:
            s.find(1)["agents"][-1]["at"] -= self.commands.STARTING_MS + 1000
            s.dirty = True
        self.run_cmd(self.commands.cmd_start, id="1", now=True)
        self.assertEqual(len(self.task(1)["agents"]), 2)


class ReadyMergeGit(unittest.TestCase):
    """SHEP-231: ready, merge and git fixes (#1007, #1004, #988, #989, #1041, #1052, #1023), in TaskFlow's
    throwaway repo and store; hc and gh are never run."""
    setUp, patch, git, commit, args = TaskFlow.setUp, TaskFlow.patch, TaskFlow.git, TaskFlow.commit, TaskFlow.args

    def patch_new(self, mod, name, value):
        """A name the fix adds (create: so the same test runs against the code before it)."""
        p = self.mock.patch.object(mod, name, value, create=True)
        p.start()
        self.addCleanup(p.stop)

    def remote(self):
        remote = os.path.join(self.root, "remote.git")
        self.git(self.root, "init", "-q", "--bare", remote)
        self.git(self.main, "remote", "add", "origin", remote)
        return remote

    def test_ready_uses_the_only_enabled_fork_without_changing_origin(self):
        import herdr_task.github as github
        remote = self.remote()
        self.git(self.main, "remote", "rename", "origin", "fork")
        self.git(self.main, "remote", "add", "origin", "https://github.com/upstream/project.git")
        self.git(self.main, "config", "remote.origin.pushurl", "DISABLED")
        tip = self.commit(self.task["worktree"], "worker work")
        github.pr_push(self.store, self.task, "owner/project")
        self.assertEqual(self.git(remote, "rev-parse", "refs/heads/task/1"), tip)
        self.assertEqual(self.git(self.main, "remote", "get-url", "--push", "origin"), "DISABLED")
        self.assertEqual(github.remote_of(self.main), "fork")

    def test_push_default_selects_the_fork_and_invalidates_the_github_cache(self):
        import herdr_task.github as github
        self.remote()
        self.git(self.main, "remote", "add", "fork", "https://github.com/owner/project.git")
        self.git(self.main, "config", "remote.pushDefault", "fork")
        self.store.loc["kind"] = "repo"
        self.store.data["github"] = {"repo": "upstream/project", "at": github.now()}
        self.patch(github.shutil, "which", lambda name: "/usr/bin/gh")
        calls = []
        self.patch(github, "gh", lambda *args, **kw: (calls.append(args) or True, "owner/project", ""))
        self.assertEqual(github.github(self.store), "owner/project")
        self.assertIn("https://github.com/owner/project.git", calls[0])
        self.assertEqual(github.remote_of(self.main), "fork")

    def test_disabled_push_default_is_not_silently_replaced(self):
        import herdr_task.github as github
        self.remote()
        self.git(self.main, "remote", "add", "fork", "https://github.com/owner/project.git")
        self.git(self.main, "config", "remote.pushDefault", "fork")
        self.git(self.main, "config", "remote.fork.pushurl", "DISABLED")
        with self.assertRaisesRegex(github.Fail, "remote.pushDefault"):
            github.delivery_remote(self.main)

    def test_disabled_origin_with_multiple_forks_requires_a_choice(self):
        import herdr_task.github as github
        self.remote()
        self.git(self.main, "config", "remote.origin.pushurl", "DISABLED")
        for name in ("first", "second"):
            self.git(self.main, "remote", "add", name, f"https://github.com/{name}/project.git")
        with self.assertRaisesRegex(github.Fail, "remote.pushDefault"):
            github.delivery_remote(self.main)

    def test_origin_remains_the_default_when_enabled(self):
        import herdr_task.github as github
        self.remote()
        self.git(self.main, "remote", "add", "fork", "https://github.com/owner/project.git")
        self.assertEqual(github.remote_of(self.main), "origin")

    def test_ambiguous_delivery_does_not_stop_other_stores_ticking(self):
        import herdr_task.github as github
        import herdr_task.tick as tick
        for name in ("fork", "upstream"):
            self.git(self.main, "remote", "add", name, f"https://github.com/{name}/project.git")
        self.task["own"] = self.commit(self.task["worktree"], "worker work")
        self.patch(tick, "at_work", lambda *args: False)
        self.patch(tick, "holds_open", lambda *args: False)
        self.patch(github.shutil, "which", lambda name: "/usr/bin/gh")
        advanced = []
        self.patch(tick, "due_pass", lambda store, report: advanced.append(store.loc["folder"]))
        other = Store([])
        report = {"started": [], "done": [], "attention": []}
        for store in (self.store, other):
            tick.tick_store(store, report)
        self.assertEqual(advanced, [self.main, "/f"])
        self.assertEqual(self.task["state"], "running")
        self.assertIn("remote.pushDefault", github.github_unreachable(self.store))

    def test_invalid_delivery_choice_reports_attention_without_local_merge(self):
        import herdr_task.github as github
        self.git(self.main, "remote", "add", "origin", "https://github.com/owner/project.git")
        self.git(self.main, "config", "remote.pushDefault", "missing")
        self.commit(self.task["worktree"], "worker work")
        self.patch(github.shutil, "which", lambda name: "/usr/bin/gh")
        self.commands.finalize(self.store, self.task)
        self.assertIn("remote.pushDefault", self.task["attention"])
        self.assertEqual(self.task["state"], "ready")
        self.assertNotIn("merged", self.task)
        self.assertEqual(github.remote_of(self.main), "origin")

    def test_local_repos_with_unclear_delivery_can_be_accepted(self):
        self.remote()
        self.git(self.main, "remote", "rename", "origin", "first")
        second = os.path.join(self.root, "second.git")
        self.git(self.root, "init", "-q", "--bare", second)
        self.git(self.main, "remote", "add", "second", second)
        self.accept_local_work()

    def test_local_repo_with_disabled_origin_can_be_accepted(self):
        self.remote()
        self.git(self.main, "config", "remote.origin.pushurl", "DISABLED")
        self.accept_local_work()
        self.assertEqual(self.git(self.main, "remote", "get-url", "--push", "origin"), "DISABLED")

    def accept_local_work(self):
        import herdr_task.github as github
        tip = self.own_commit()
        self.patch(github.shutil, "which", lambda name: "/usr/bin/gh")
        self.patch(github, "gh", lambda *args, **kw: (False, "", "none of the git remotes"))
        self.patch(self.commands, "merge_policy", lambda *args: "ask")
        self.patch(self.commands, "finish", lambda store, task, **kw: task.update(state="done"))
        self.commands.finalize(self.store, self.task)
        self.assertNotIn("attention", self.task)
        self.assertIsNone(github.github_unreachable(self.store))
        self.commands.cmd_accept(self.args())
        self.assertEqual(self.task["state"], "done")
        self.assertEqual(self.git(self.main, "rev-parse", "main"), tip)

    def test_ready_does_not_overwrite_a_diverged_remote_branch(self):
        import herdr_task.github as github
        remote = self.remote()
        self.commit(self.task["worktree"], "worker work")
        remote_tip = self.commit(self.main, "someone else's work")
        self.git(self.main, "push", "origin", "HEAD:refs/heads/task/1")
        with self.assertRaises(github.Fail):
            github.pr_push(self.store, self.task, "owner/project")
        self.assertEqual(self.git(remote, "rev-parse", "refs/heads/task/1"), remote_tip)

    def test_ready_checks_the_push_url_not_the_upstream_fetch_url(self):
        import herdr_task.github as github
        upstream = self.remote()
        fork = os.path.join(self.root, "fork.git")
        self.git(self.root, "init", "-q", "--bare", fork)
        tip = self.commit(self.task["worktree"], "worker work")
        self.git(self.task["worktree"], "push", "origin", "task/1")
        self.git(self.main, "config", "remote.origin.pushurl", fork)
        github.pr_push(self.store, self.task, "owner/project")
        self.assertEqual(self.git(fork, "rev-parse", "refs/heads/task/1"), tip)
        self.assertEqual(self.git(upstream, "rev-parse", "refs/heads/task/1"), tip)

    def test_ready_checks_every_push_url_before_skipping_delivery(self):
        import herdr_task.github as github
        first = self.remote()
        second = os.path.join(self.root, "second.git")
        self.git(self.root, "init", "-q", "--bare", second)
        tip = self.commit(self.task["worktree"], "worker work")
        self.git(self.task["worktree"], "push", "origin", "task/1")
        self.git(self.main, "config", "--add", "remote.origin.pushurl", first)
        self.git(self.main, "config", "--add", "remote.origin.pushurl", second)
        github.pr_push(self.store, self.task, "owner/project")
        self.assertEqual(self.git(second, "rev-parse", "refs/heads/task/1"), tip)

    def test_ready_pushes_without_holding_the_task_list(self):
        """#1007: while ready's push runs the repo's pre-push hook, the task list's lock is free, and what another
        command saved meanwhile (a status line) is kept."""
        import herdr_task.github as github
        import herdr_task.store as store
        tasks = os.path.join(self.root, "tasks")
        self.patch(store, "STORE", tasks)
        self.remote()
        self.commit(self.task["worktree"], "work", "a.txt")
        seen = os.path.join(self.root, "seen")
        hook = os.path.join(self.root, "hook.py")
        with open(hook, "w") as f:
            f.write("import fcntl, glob, json, os, sys\n"
                    "tasks, seen = sys.argv[1], sys.argv[2]\n"
                    "lock = open(glob.glob(os.path.join(tasks, '.*.lock'))[0], 'a')\n"
                    "try:\n"
                    "    fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)\n"
                    "except OSError:\n"
                    "    open(seen, 'w').write('held')\n"
                    "    sys.exit(0)\n"
                    "p = [x for x in glob.glob(os.path.join(tasks, '*.json'))][0]\n"
                    "d = json.load(open(p))\n"
                    "d['tasks'][0]['progress'] = {'text': 'said by another command'}\n"
                    "json.dump(d, open(p, 'w'))\n"
                    "open(seen, 'w').write('free')\n")
        hooks = os.path.join(self.main, ".git", "hooks")
        os.makedirs(hooks, exist_ok=True)
        with open(os.path.join(hooks, "pre-push"), "w") as f:
            f.write(f"#!/bin/sh\n{sys.executable} {hook} {tasks} {seen}\nexit 0\n")
        os.chmod(os.path.join(hooks, "pre-push"), 0o755)
        self.patch(github, "gh", lambda *a, **k: (True, "https://github.com/o/r/pull/7", "") if a[:2] == ("pr", "create") else (True, "[]", ""))
        loc = {"folder": self.main, "kind": "repo", "name": "repo", "common": os.path.join(self.main, ".git")}
        with store.Store(loc) as s:
            s.data["tasks"] = [dict(self.task, id=1)]
            s.data["next"] = 2
            s.dirty = True
        with store.Store(loc) as s:
            t = s.find("1")
            self.assertEqual(github.pr_open(s, t, "o/r")["number"], 7)
        with open(seen) as f:
            self.assertEqual(f.read(), "free")
        with store.Store(loc, write=False) as s:
            t = s.find("1")
            self.assertEqual((t["pr"]["number"], t["progress"]["text"]), (7, "said by another command"))

    def test_a_second_ready_updates_the_pull_request_description(self):
        """#1004: the open pull request Herdr opened gets this ready's details; one a person wrote is left alone."""
        import herdr_task.github as github
        self.remote()
        self.commit(self.task["worktree"], "work", "a.txt")
        self.task.update(pr={"number": 7, "url": "u", "repo": "o/r"}, details="- The second round's fix")
        body = ["Task: SHEP-1\n\n## Details\n\n- The first round"]
        asked = []

        def gh(*a, **k):
            asked.append(a)
            if a[:2] == ("pr", "view") and "body" in a:
                return True, body[0], ""
            return (True, "OPEN", "") if a[:2] == ("pr", "view") else (True, "[]", "")
        self.patch(github, "gh", gh)
        github.pr_open(self.store, self.task, "o/r", "Fixed after review")
        edit = [a for a in asked if a[:2] == ("pr", "edit")]
        self.assertEqual(len(edit), 1)
        self.assertIn("- The second round's fix", edit[0][edit[0].index("--body") + 1])
        self.assertIn("Fixed after review", edit[0][edit[0].index("--body") + 1])
        asked.clear()
        body[0] = "My own words on this change"
        github.pr_open(self.store, self.task, "o/r", "Fixed after review")
        self.assertEqual([a for a in asked if a[:2] == ("pr", "edit")], [])

    def own_commit(self):
        from herdr_task import github
        self.patch(github, "live_agents", lambda key: [])
        self.patch(github, "live_helpers", lambda key: [])
        tip = self.commit(self.task["worktree"], "work", "a.txt")
        self.task.update(state="ready", head=tip)
        github.own_work(self.store, self.task)  # as ready records it
        return tip

    def test_accept_merges_the_open_pull_request_not_here(self):
        """#988: no pull request on record, its agent opened one: Accept merges that one on GitHub, the base here untouched."""
        import herdr_task.github as github
        tip = self.own_commit()
        base = self.git(self.main, "rev-parse", "main")
        self.patch(self.commands, "github", lambda s: "o/r")
        self.patch(github, "gh", lambda *a, **k: (True, json.dumps([{"number": 12, "url": "https://github.com/o/r/pull/12",
                                                                        "isCrossRepository": False, "baseRefName": "main",
                                                                        "headRefOid": tip}]), "") if a[:2] == ("pr", "list") else (True, "", ""))
        merged = []
        self.patch(self.commands, "merge_now", lambda s, t: merged.append(t["pr"]["number"]))
        self.commands.cmd_accept(self.args())
        self.assertEqual(merged, [12])
        self.assertEqual(self.git(self.main, "rev-parse", "main"), base)

    def test_accept_never_merges_here_when_github_cant_be_asked(self):
        """#988: a repo on GitHub that gh couldn't reach just now: nothing merged here; a pull request behind the tip: refused too."""
        import herdr_task.github as github
        self.own_commit()
        base = self.git(self.main, "rev-parse", "main")
        self.patch(self.commands, "github", lambda s: None)
        self.patch_new(self.commands, "github_unreachable", lambda s: "HTTP 502")
        with self.assertRaises(self.commands.Fail) as e:
            self.commands.cmd_accept(self.args())
        self.assertIn("HTTP 502", str(e.exception))
        self.patch(self.commands, "github", lambda s: "o/r")
        self.patch(github, "gh", lambda *a, **k: (True, json.dumps([{"number": 12, "url": "u", "isCrossRepository": False,
                                                                        "baseRefName": "main", "headRefOid": "0" * 40}]), ""))
        with self.assertRaises(self.commands.Fail) as e:
            self.commands.cmd_accept(self.args())
        self.assertIn("#12", str(e.exception))
        self.assertEqual(self.git(self.main, "rev-parse", "main"), base)
        self.assertNotIn("pr", self.task)

    def test_github_down_is_not_remembered_as_no_github(self):
        """#988: gh failing on a repo whose remote is on GitHub isn't kept for an hour as "merge locally"."""
        import herdr_task.github as github
        self.git(self.main, "remote", "add", "origin", "git@github.com:o/r.git")
        self.store.data = {"tasks": [self.task]}
        self.store.loc["kind"] = "repo"
        self.patch(github.shutil, "which", lambda x: "/usr/bin/gh")
        self.patch(github, "gh", lambda *a, **k: (False, "", "error connecting to api.github.com"))
        self.assertIsNone(github.github(self.store))
        self.assertNotIn("github", self.store.data)
        self.assertIn("api.github.com", github.github_unreachable(self.store))
        # ready then says it couldn't open its pull request, never Ready as if merged here.
        self.store.data["tasks"] = [self.task]
        self.patch(self.commands, "github", github.github)
        self.patch(self.commands, "merge_policy", lambda s, t: "ask")
        msg = self.commands.finalize(self.store, self.task)
        self.assertIn("Couldn't reach GitHub", msg)
        self.assertIn("Couldn't reach GitHub", self.task["attention"])
        # gh never signed in here: no GitHub for tasks (they merge locally), as before.
        self.patch(github, "gh", lambda *a, **k: (False, "", "To get started with GitHub CLI, please run:  gh auth login"))
        self.assertIsNone(github.github(self.store))
        self.assertEqual(self.store.data["github"]["repo"], None)

    def test_a_reopened_task_merged_here_stays_open(self):
        """#989: reopened after its work merged here: the tick doesn't mark it done again under its fix."""
        from herdr_task import tick
        self.own_commit()
        self.git(self.main, "merge", "-q", "--ff-only", "task/1")
        self.task["state"] = "done"
        self.task["merged"] = True
        self.patch(self.commands, "unarchive", lambda *a: None)
        self.commands.cmd_state(self.args(), "reopen")
        self.assertEqual(self.task["state"], "running")
        self.patch(tick, "live_agents", lambda key: [])
        done = []
        self.patch(tick, "finish", lambda s, t, *a, **k: done.append(t["id"]))
        tick.facts(self.store, self.task, {"done": [], "attention": []})
        self.assertEqual(done, [])
        self.task.pop("kept_open")  # as before #989: done at once
        tick.facts(self.store, self.task, {"done": [], "attention": []})
        self.assertEqual(done, [1])

    def test_a_merge_queue_timeout_is_queued_again_once(self):
        """#1041: removed from the merge queue for checks_timed_out: queued again once by itself; a second time at
        the same commit needs the person; queued again by hand, its attention goes."""
        from herdr_task import tick, base
        self.task.update(state="ready", pr={"number": 7, "url": "u", "repo": "o/r"}, merge_queued=base.now() - 10 * 60000)
        q = {"in": False, "auto": False, "reason": "CHECKS_TIMED_OUT", "state": "OPEN"}
        self.patch(tick, "queue_entry", lambda t: dict(q))
        merged = []
        self.patch_new(tick, "queue_merge", lambda t, head: (merged.append(head), (True, ""))[1])
        v = {"state": "OPEN", "headRefOid": "abc", "mergeable": "MERGEABLE", "statusCheckRollup": []}
        report = {"attention": []}
        tick.queue_pass(self.store, self.task, v, report)
        self.assertEqual((merged, self.task.get("attention"), bool(self.task.get("merge_queued"))), (["abc"], None, True))
        self.task["merge_queued"] = base.now() - 10 * 60000
        tick.queue_pass(self.store, self.task, v, report)
        self.assertEqual(merged, ["abc"])
        self.assertEqual(self.task["attention"], "GitHub's merge queue removed it: CHECKS_TIMED_OUT.")
        q["in"] = True  # the person queued it again
        tick.back_in_queue(self.store, self.task, report)
        self.assertNotIn("attention", self.task)
        self.assertTrue(self.task.get("merge_queued"))
        # A failed check there is never queued again.
        self.task.update(merge_queued=base.now() - 10 * 60000, requeued=None)
        q.update({"in": False, "reason": "FAILED_CHECKS"})
        tick.queue_pass(self.store, self.task, v, report)
        self.assertEqual(merged, ["abc"])
        self.assertTrue(self.task["attention"].endswith("FAILED_CHECKS."))

    def test_add_refuses_a_repo_set_to_bare_by_mistake(self):
        """#1052: core.bare = true in a checked-out repo: add says so instead of quietly working in the folder."""
        from herdr_task import store
        self.git(self.main, "config", "core.bare", "true")
        self.store.loc.update(folder=self.main, kind="folder")
        args = self.args(title="Next", prompt="x", prompt_file=None, here=False, worktree=False, space=None, base=None,
                         branch=None, after=None, at=None, **{"in": None})
        self.patch(self.commands, "scheduled_at", lambda a: None)
        self.store.new = lambda title, prompt, mode: (_ for _ in ()).throw(AssertionError(f"added, in mode {mode!r}"))
        with self.assertRaises(self.commands.Fail) as e:
            self.commands.cmd_add(args)
        self.assertIn("core.bare", str(e.exception))
        self.assertEqual(len(self.store.data["tasks"]), 1)
        self.git(self.main, "config", "core.bare", "false")
        self.assertIsNone(store.bare_by_mistake(self.main))
        real = os.path.join(self.root, "real.git")
        self.git(self.root, "init", "-q", "--bare", real)
        self.assertIsNone(store.bare_by_mistake(real))  # a real bare repo isn't a mistake

    def test_a_start_reuses_its_registered_worktree(self):
        """#1023: the task lost its worktree fields while its worktree stayed, switched by its agent to another branch:
        it starts there again, on that branch, never "already exists"."""
        from herdr_task import launch
        wts = os.path.join(self.root, "worktrees")
        self.patch(launch, "settings_for", lambda s, space=None: {"tasks": {"worktree_root": wts}})
        path = os.path.join(wts, "repo", "task-1-flow")
        self.git(self.main, "worktree", "add", "-q", "-b", "task/1-flow", path, "main")
        self.commit(path, "work", "a.txt")
        self.git(path, "switch", "-q", "-c", "task/1-flow-reland")
        t = {"id": 1, "title": "Flow", "state": "running", "mode": "worktree", "agents": []}
        self.store.data["tasks"] = [t]
        self.assertEqual(launch.folder_for(self.store, t), path)
        self.assertEqual((t["worktree"], t["branch"], t["base"]), (path, "task/1-flow-reland", "main"))
        self.assertEqual(t["start"], self.git(self.main, "rev-parse", "main"))


class ProcessTable(unittest.TestCase):
    """GitHub #1013: finding an agent's session walked its process tree with a `pgrep -P` per process (each one
    reading every process), per agent, per task, from every tracker and list. One read of the process table now
    serves a pass: no process started on Linux, one `ps` on macOS."""

    def setUp(self):
        from unittest import mock
        sys.path.insert(0, BIN)
        import herdr_task.sessions as sessions
        self.sessions, self.mock = sessions, mock
        sessions._table["at"] = None
        self.addCleanup(lambda: sessions._table.update(at=None, children={}))

    def test_a_real_tree_from_one_read(self):
        import signal
        tree = subprocess.Popen(["sh", "-c", "sh -c 'sleep 30 & wait' & sleep 30 & wait"], start_new_session=True)
        self.addCleanup(lambda: (os.killpg(tree.pid, signal.SIGKILL), tree.wait()))
        import time
        time.sleep(0.3)
        ran, reads = [], []
        real = self.sessions._read_table
        with self.mock.patch.object(self.sessions, "run", lambda args, **kw: ran.append(args)), \
                self.mock.patch.object(self.sessions, "_read_table", lambda: reads.append(1) or real()):
            under = self.sessions.kids(tree.pid)
            for _ in range(20):   # a pass's other agents and session lookups share the same read
                self.sessions.kids(tree.pid)
                self.sessions.session_of(tree.pid)
        self.assertEqual(len(under), 3, under)   # the inner sh and both sleeps
        if os.path.isdir("/proc/self"):
            self.assertEqual(ran, [])   # nothing started: no pgrep, no ps
        self.assertEqual(len(reads), 1)
        # the next pass (TABLE_FOR later) reads it again, so new processes show
        self.sessions._table["at"] -= self.sessions.TABLE_FOR + 1
        with self.mock.patch.object(self.sessions, "_read_table", lambda: reads.append(1) or real()):
            self.sessions.kids(tree.pid)
        self.assertEqual(len(reads), 2)

    def test_macos_reads_one_ps(self):
        from types import SimpleNamespace
        ps = "  1     0\n 13     1\n 10     1\n 11    10\n 12    11\n 99    98\n"
        ran = []
        real_isdir = os.path.isdir
        with self.mock.patch.object(self.sessions.os.path, "isdir", lambda p: False if p == "/proc/self" else real_isdir(p)), \
                self.mock.patch.object(self.sessions, "run", lambda args, **kw: ran.append(args) or SimpleNamespace(stdout=ps)):
            self.assertEqual(self.sessions.kids(10), ["11", "12"])
            # as the pgrep walk gave them: a child, all under it, then its next sibling by pid
            self.assertEqual(self.sessions.kids(1), ["10", "11", "12", "13"])
            self.assertEqual(self.sessions.kids(99), [])
        self.assertEqual(ran, [["ps", "-axo", "pid=,ppid="]])

    def test_a_name_with_brackets_and_spaces(self):
        """/proc/<pid>/stat's name can hold ") " itself: the parent is read after its last bracket."""
        with tempfile.TemporaryDirectory() as d:
            exe = os.path.join(d, "a) b (c")
            os.symlink("/bin/sleep", exe)
            p = subprocess.Popen([exe, "30"])
            self.addCleanup(lambda: (p.kill(), p.wait()))
            import time
            time.sleep(0.2)
            if not os.path.isdir("/proc/self"):
                self.skipTest("no /proc")
            self.assertIn(str(p.pid), self.sessions.kids(os.getpid()))
class CodexSandbox(unittest.TestCase):
    """SHEP-227 (#998, #1024): Codex's bwrap sandbox refused on this host (Ubuntu's AppArmor user-namespace limit) is
    found once, by a real `codex sandbox -- true` (here a fake codex), said with the fix for this host, never loosened."""

    def setUp(self):
        sys.dont_write_bytecode = True
        sys.path.insert(0, BIN)
        import herdr_task.sandbox as sandbox
        self.sandbox = sandbox
        self.dir = tempfile.mkdtemp()
        self.calls = os.path.join(self.dir, "calls")
        self.codex = os.path.join(self.dir, "codex")
        self.userns = os.path.join(self.dir, "userns")
        with open(self.userns, "w") as f:
            f.write("1\n")
        self.fake("echo 'bwrap: loopback: Failed RTM_NEWADDR: Operation not permitted' >&2; exit 1")
        self.saved = {k: getattr(sandbox, k) for k in ("CACHE", "USERNS_SYSCTL", "APPARMOR_D")}
        sandbox.CACHE = os.path.join(self.dir, "state", "codex-sandbox.json")
        sandbox.USERNS_SYSCTL = self.userns
        sandbox.APPARMOR_D = os.path.join(self.dir, "apparmor.d")
        self.path = os.environ.get("PATH", "")
        os.environ["PATH"] = self.dir + os.pathsep + self.path

    def tearDown(self):
        for k, v in self.saved.items():
            setattr(self.sandbox, k, v)
        os.environ["PATH"] = self.path
        sys.path.remove(BIN)

    def fake(self, body):
        with open(self.codex, "w") as f:
            f.write(f"#!/bin/sh\necho \"$*\" >> {self.calls}\n{body}\n")
        os.chmod(self.codex, 0o755)

    def probes(self):
        try:
            with open(self.calls) as f:
                return f.read().splitlines()
        except OSError:
            return []

    @unittest.skipUnless(sys.platform.startswith("linux"), "bwrap is Linux's")
    def test_found_once_and_said_with_the_fix(self):
        b = self.sandbox.check()
        self.assertEqual(b["error"], "bwrap: loopback: Failed RTM_NEWADDR: Operation not permitted")
        self.assertTrue(b["userns"])
        self.assertEqual(self.probes(), ["sandbox -- true"])
        # asked once: kept until something it depends on changes
        self.assertEqual(self.sandbox.check(), b)
        self.assertEqual(len(self.probes()), 1)
        text = self.sandbox.notice(b)
        self.assertIn("AppArmor blocks it", text)
        self.assertIn("flags=(unconfined)", text)
        self.assertIn("apparmor_parser -r", text)
        self.assertIn("The sandbox stays on and nothing was changed", text)
        # the person adds the profile: asked again, and it starts now
        os.makedirs(self.sandbox.APPARMOR_D)
        with open(os.path.join(self.sandbox.APPARMOR_D, self.sandbox.PROFILE), "w") as f:
            f.write("profile x {}\n")
        self.fake("exit 0")
        self.assertIsNone(self.sandbox.check())
        self.assertEqual(len(self.probes()), 2)

    @unittest.skipUnless(sys.platform.startswith("linux"), "bwrap is Linux's")
    def test_without_apparmor_its_own_words(self):
        with open(self.userns, "w") as f:
            f.write("0\n")
        b = self.sandbox.check()
        self.assertFalse(b["userns"])
        self.assertNotIn("apparmor_parser", self.sandbox.notice(b))
        self.assertIn("user namespace", self.sandbox.notice(b))

    @unittest.skipUnless(sys.platform.startswith("linux"), "bwrap is Linux's")
    def test_other_failures_say_nothing(self):
        """Only bwrap's own refusal counts: an older Codex without `sandbox`, or a slow one, is no word."""
        self.fake("echo \"error: unrecognized subcommand 'sandbox'\" >&2; exit 2")
        self.assertIsNone(self.sandbox.check(fresh=True))

    def test_which_commands_run_in_the_sandbox(self):
        sb = self.sandbox.sandboxed
        self.assertTrue(sb(["codex", "--no-daemon", "-s", "workspace-write", "-a", "on-request"]))
        self.assertTrue(sb(["codex", "--no-daemon", "--sandbox", "read-only"]))
        self.assertFalse(sb(["codex", "--dangerously-bypass-approvals-and-sandbox"]))
        self.assertFalse(sb(["codex", "-s", "danger-full-access"]))
        self.assertFalse(sb(["claude", "--model", "opus"]))
        self.assertFalse(sb(None))


class LinkActions(unittest.TestCase):
    """SHEP-227 (#1055, #1016): the person's action on another machine runs there as its own hc terminal (a dropped
    link doesn't end it) and its result is read back across a reconnect; still running, it's "pending" with a job to
    follow; a link that never comes back gets words that say what may have happened. hc is faked: a script of answers."""

    LOST = '{"error":{"kind":"unavailable","message":"lost the line to vmb during the call"}}'
    DOWN = '{"error":{"kind":"unavailable","message":"vmb is unreachable: cannot reach it"}}'

    def setUp(self):
        sys.dont_write_bytecode = True
        sys.path.insert(0, BIN)
        import herdr_task.link as link
        self.link = link
        self.calls = []
        self.saved = (link.run, link.time.sleep)
        link.time.sleep = lambda s: None
        os.environ["HERDR_TASK_ACTION_WAIT"] = "5"

    def tearDown(self):
        self.link.run, self.link.time.sleep = self.saved
        os.environ.pop("HERDR_TASK_ACTION_WAIT", None)
        sys.path.remove(BIN)

    def hc(self, starts, polls):
        """Fake hc: `hc run` answers from starts, `hc exec` (the poll) from polls; each (code, stdout, stderr)."""
        def run(argv, **k):
            self.calls.append(argv[1])
            seq = starts if argv[1] == "run" else polls
            code, out, err = seq.pop(0) if len(seq) > 1 else seq[0]
            return subprocess.CompletedProcess(argv, code, out, err)
        self.link.run = run

    def test_a_drop_mid_action_is_waited_out(self):
        result = json.dumps({"rc": 0, "out": '{"id": 1, "state": "done"}\n', "err": ""})
        self.hc([(0, '{"address":"vmb/t3"}', "")], [(0, "running\n", ""), (5, "", self.LOST), (5, "", self.LOST),
                                                     (0, "running\n", ""), (0, "done\n" + result, "")])
        r = self.link.action("vmb", ["accept", "1", "--json"])
        self.assertEqual((r.returncode, json.loads(r.stdout)), (0, {"id": 1, "state": "done"}))
        self.assertEqual(self.calls.count("run"), 1)   # started once, never again

    def test_its_own_failure_is_its_own(self):
        result = json.dumps({"rc": 1, "out": '{"error": "SHEP-1 is done. Reopen it first."}\n', "err": ""})
        self.hc([(0, "{}", "")], [(0, "done\n" + result, "")])
        r = self.link.action("vmb", ["start", "1", "--json"])
        self.assertEqual(r.returncode, 1)
        self.assertIn("Reopen it first", r.stdout)

    def test_still_running_is_pending_with_its_job(self):
        self.hc([(0, "{}", "")], [(0, "running\n", "")])
        os.environ["HERDR_TASK_ACTION_WAIT"] = "0.05"
        r = self.link.action("vmb", ["accept", "1", "--json"])
        out = json.loads(r.stdout)
        self.assertEqual((r.returncode, out["machine"]), (self.link.PENDING, "vmb"))
        self.assertIn(f"_job {out['pending']}", out["error"])
        self.assertIn("slow to answer", out["error"])

    def test_a_start_cut_off_starts_once_the_machine_says_it_never_began(self):
        result = json.dumps({"rc": 0, "out": "{}", "err": ""})
        self.hc([(5, "", self.LOST), (0, "{}", "")], [(5, "", self.LOST), (0, "none\n", ""), (0, "none\n", ""),
                                                      (0, "running\n", ""), (0, "done\n" + result, "")])
        r = self.link.action("vmb", ["edit", "1", "--title", "x", "--json"])
        self.assertEqual(r.returncode, 0)
        self.assertEqual(self.calls.count("run"), 2)

    def test_a_start_cut_off_that_had_begun_runs_once(self):
        result = json.dumps({"rc": 0, "out": "{}", "err": ""})
        self.hc([(5, "", self.LOST)], [(0, "running\n", ""), (0, "done\n" + result, "")])
        self.assertEqual(self.link.action("vmb", ["merge", "1", "--json"]).returncode, 0)
        self.assertEqual(self.calls.count("run"), 1)

    def test_a_link_that_never_comes_back_says_what_may_have_happened(self):
        os.environ["HERDR_TASK_ACTION_WAIT"] = "0.05"
        self.hc([(5, "", self.DOWN)], [(5, "", self.DOWN)])
        r = self.link.action("vmb", ["accept", "1"])
        self.assertEqual(r.returncode, 1)
        self.assertIn("Can't reach vmb", r.stderr)
        self.assertIn("nothing was run there", r.stderr)
        self.hc([(5, "", self.LOST)], [(5, "", self.DOWN)])
        r = self.link.action("vmb", ["accept", "1", "--json"])
        self.assertIn("it may have run there", json.loads(r.stdout)["error"])
        # started, then the link went: it keeps running there, followed later with its job
        self.hc([(0, "{}", "")], [(5, "", self.LOST)])
        r = self.link.action("vmb", ["accept", "1", "--json"])
        self.assertEqual(r.returncode, self.link.PENDING)
        self.assertIn("its link dropped", json.loads(r.stdout)["error"])

    def test_hc_refusing_is_said_as_it_was(self):
        self.hc([(4, "", '{"error":{"kind":"machine_unknown","message":"unknown machine \\"vmb\\""}}')], [(0, "", "")])
        r = self.link.action("vmb", ["accept", "1"])
        self.assertEqual(r.returncode, 4)
        self.assertEqual(self.calls, ["run"])

    def test_reads_run_again_once_the_link_is_back(self):
        answers = [(5, "", self.LOST), (5, "", self.DOWN), (0, "[]", "")]
        r = self.link.again("vmb", ["list"], lambda: subprocess.CompletedProcess([], *answers.pop(0)))
        self.assertEqual((r.returncode, r.stdout), (0, "[]"))
        self.assertFalse(self.link.lost(subprocess.CompletedProcess([], 1, "", "herdr-task: no such task")))


class Suspend(unittest.TestCase):
    """SHEP-9: a task's agent that has waited on the person past suspend_after hours ends, its MCP servers and
    whatever else it started with it; the task keeps its session and question, and the person's answer starts
    that same session again with the answer first. Scheduled's real store; real processes stand in for the agent."""
    run_cmd, add, task = Scheduled.run_cmd, Scheduled.add, Scheduled.task

    AGENT = (
        "import os, signal, subprocess, sys, time\n"
        "plain = subprocess.Popen(['sleep', '600'])\n"
        "deaf = subprocess.Popen([sys.executable, '-c', 'import signal, time; signal.signal(signal.SIGTERM, signal.SIG_IGN); time.sleep(600)'])\n"
        "signal.signal(signal.SIGTERM, signal.SIG_IGN if sys.argv[1] == 'stubborn' else (lambda *a: os._exit(0)))\n"
        "open(sys.argv[2] + '.tmp', 'w').write(f'{plain.pid} {deaf.pid}')\n"
        "os.rename(sys.argv[2] + '.tmp', sys.argv[2])\n"
        "while True: time.sleep(1)\n")

    def setUp(self):
        if BIN not in sys.path:
            sys.path.insert(0, BIN)
        import herdr_task.commands
        self.real_begin = herdr_task.commands.begin  # Scheduled fakes it
        Scheduled.setUp(self)
        import time
        from unittest import mock
        import herdr_task.agents as agents
        import herdr_task.launch as launch
        import herdr_task.suspend as suspend
        self.suspend, self.launch_mod, self.mock = suspend, launch, mock
        self.now = int(time.time() * 1000)
        self.hc, self.pid, self.status, self.sid, self.own, self.fresh = [], None, "idle", "0198f2c4-5a5e-7c3a-9e51-2f3b4c5d6e7f", False, True
        self.add("Pick the database")
        with self.store_mod.Store(self.store_mod.locate(self.folder)) as s:
            t = s.find(1)
            t.update(state="running", started=self.now - 6 * 3600000)
            t["agents"] = [{"address": "t5", "agent": "pi", "argv": ["pi", "--model", "anthropic/claude-opus-4-5"], "at": self.now - 6 * 3600000}]
            s.dirty = True
            self.key = s.key(t)

        def detail(k):
            return {"address": "t5", "state": "live", "status": {"app": "pi", "state": self.status}, "status_ms": self.now - 5 * 3600000,
                    "foreground": {"pid": self.pid, "name": "node", "cwd": self.folder}, "labels": {"herdr.task": self.key}}

        def sessions(s, t, live):
            for a in t["agents"]:
                if self.sid and a["address"] == "t5":
                    a["session"] = self.sid

        def quiet(verb, k):
            self.hc.append((verb, k["address"]))
            return subprocess.CompletedProcess([], 0, "", "")
        for p in [mock.patch.object(suspend, "live_agents", lambda key: [{"address": "t5"}]),
                  mock.patch.object(suspend, "detail", detail),
                  mock.patch.object(suspend, "hc_json", lambda verb, address: self.fresh and detail({"address": address}), create=True),
                  mock.patch.object(suspend, "typing", lambda address, k=None: None),
                  mock.patch.object(suspend, "refresh_sessions", sessions),
                  mock.patch.object(suspend, "view", lambda s, t, live: {"why": "Which database: Postgres or SQLite?"}),
                  mock.patch.object(suspend, "LEFT_WAIT_S", 2),
                  mock.patch.object(agents, "own_work", lambda task, live, ready=False: False),
                  mock.patch.object(suspend, "own_work", lambda task, live, ready=False: self.own, create=True),
                  mock.patch.object(self.tick, "quiet_hc", quiet)]:
            p.start()
            self.addCleanup(p.stop)

    def start_agent(self, how="polite"):
        """The agent: not this test's child (its shell reaps it, as hc's does), with an MCP server that ends on
        SIGTERM and one that ignores it. Returns every pid."""
        import time
        script, pids = os.path.join(self.tmp, "agent.py"), os.path.join(self.tmp, f"pids-{how}")
        with open(script, "w") as f:
            f.write(self.AGENT)
        out = subprocess.run(["sh", "-c", f'"{sys.executable}" "{script}" {how} "{pids}" >/dev/null 2>&1 & echo $!'],
                             stdout=subprocess.PIPE, universal_newlines=True, check=True)
        self.pid = int(out.stdout.strip())
        for _ in range(100):
            if os.path.exists(pids):
                break
            time.sleep(0.05)
        with open(pids) as f:
            every = [self.pid, *map(int, f.read().split())]
        self.addCleanup(lambda: [self.suspend.signal_all(every, __import__("signal").SIGKILL)])
        return every

    def sweep(self):
        report = {}
        done = self.suspend.suspend_pass(report, self.folder)
        return done, report

    def test_waiting_past_its_hours_ends_the_agent_and_every_process_it_started(self):
        every = self.start_agent()
        self.assertTrue(all(self.suspend.alive(p) for p in every))
        done, report = self.sweep()
        self.assertEqual(done, ["APP-1"], report)
        self.assertEqual([p for p in every if self.suspend.alive(p)], [])
        self.assertEqual(self.hc, [("kill", "t5"), ("rm", "t5")])
        t = self.task(1)
        self.assertEqual(t["state"], "running")
        self.assertEqual(t["suspended"]["session"], self.sid)
        self.assertEqual(t["suspended"]["why"], "Which database: Postgres or SQLite?")
        self.assertEqual(t["agents"][-1]["session"], self.sid)
        from herdr_task.agents import task_status
        self.assertEqual(task_status(t, []), ("needs", "reply", "Suspended · Which database: Postgres or SQLite?"))
        # Once is enough: the next pass leaves it be.
        self.assertEqual(self.sweep()[0], [])

    def test_an_agent_that_will_not_exit_is_killed(self):
        every = self.start_agent("stubborn")
        with self.mock.patch.object(self.suspend, "TERM_WAIT_S", 1):
            self.assertEqual(self.sweep()[0], ["APP-1"])
        self.assertEqual([p for p in every if self.suspend.alive(p)], [])

    def test_never_a_working_agent_one_too_recent_or_one_without_its_session(self):
        every = self.start_agent()
        self.status = "working"
        self.assertEqual(self.sweep()[0], [])
        self.status = "idle"
        self.write_settings({"everywhere": {"machine": {"suspend_after": 8}}})
        self.assertEqual(self.sweep()[0], [])
        self.write_settings({"everywhere": {"machine": {"suspend_after": 0}}})
        self.assertEqual(self.sweep()[0], [])
        self.write_settings({})
        self.sid = None
        done, report = self.sweep()
        self.assertEqual(done, [])
        self.assertEqual(report["suspend_skipped"][0]["why"], "no session to resume")
        self.assertTrue(all(self.suspend.alive(p) for p in every))
        self.assertNotIn("suspended", self.task(1))
        self.assertEqual(self.hc, [])

    def write_settings(self, d):
        import herdr_task.settings as settings
        with open(settings.SETTINGS, "w") as f:
            json.dump(d, f)

    def test_never_one_asking_on_its_own_work_or_busy_again_just_before_it_ends(self):
        every = self.start_agent()
        # Blocked on a question or permission card: mid-turn, its tool call and the card's hook would be lost.
        self.status = "blocked"
        self.assertEqual(self.sweep()[0], [])
        self.status = "idle"
        # A background job, Monitor or helper of its own still at work.
        self.own = True
        self.assertEqual(self.sweep()[0], [])
        self.own = False
        # It took up work while the pass looked up its session: looked at again just before it ends.
        sessions = self.suspend.refresh_sessions

        def busy(s, t, live):
            sessions(s, t, live)
            self.status = "working"
        with self.mock.patch.object(self.suspend, "refresh_sessions", busy):
            self.assertEqual(self.sweep()[0], [])
        self.status = "idle"
        # No fresh read of it (hc get failed): the old record says nothing about now.
        self.fresh = False
        self.assertEqual(self.sweep()[0], [])
        self.fresh = True
        self.assertTrue(all(self.suspend.alive(p) for p in every))
        self.assertNotIn("suspended", self.task(1))
        self.assertEqual(self.hc, [])

    def test_the_wait_counts_from_its_problem_and_its_last_turn_and_only_its_own_processes_are_signalled(self):
        every = self.start_agent()
        # Idle for hours on its checks, which failed an hour ago: it has needed the person for an hour only.
        with self.store_mod.Store(self.store_mod.locate(self.folder)) as s:
            s.find(1).update(state="ready", attention="Checks failing", attention_at=self.now - 3600000)
            s.dirty = True
        self.assertEqual(self.sweep()[0], [])
        with self.store_mod.Store(self.store_mod.locate(self.folder)) as s:
            s.find(1).update(state="running", attention=None, attention_at=None)
            s.dirty = True
        # A short turn taken while the pass looked up its session, ending on a new question: the fresh read says so.
        recent = lambda verb, address: {**self.suspend.detail({"address": address}), "status_ms": self.now - 60000}
        with self.mock.patch.object(self.suspend, "hc_json", recent):
            self.assertEqual(self.sweep()[0], [])
        self.assertTrue(all(self.suspend.alive(p) for p in every))
        self.assertNotIn("suspended", self.task(1))
        # A pid saved before the wait that names another process by then (reused) is never signalled.
        seen = []
        real = self.suspend.started

        def started(pids):
            seen.append(1)
            return {p: f"{v} (then)" if len(seen) > 1 else v for p, v in (real(pids) or {}).items()}
        with self.mock.patch.object(self.suspend, "started", started), self.mock.patch.object(self.suspend, "TERM_WAIT_S", 1):
            self.assertEqual(self.suspend.end_tree(self.pid, sleep=lambda s: None), [])
        self.assertTrue(all(self.suspend.alive(p) for p in every))

    def test_a_problem_herdr_found_still_reads_suspended(self):
        self.start_agent()
        self.assertEqual(self.sweep()[0], ["APP-1"])
        from herdr_task.agents import task_status
        t = {**self.task(1), "attention": "Checks failing", "attention_at": self.now - 3600000}
        self.assertEqual(task_status(t, []), ("needs", "attention", "Suspended · Checks failing"))

    def launches(self):
        ran = []

        def run(argv, **kw):
            ran.append(argv)
            return subprocess.CompletedProcess(argv, 0, json.dumps({"address": "t8"}), "")
        for p in [self.mock.patch.object(self.launch_mod, "run", run),
                  self.mock.patch.object(self.launch_mod, "track", lambda s, t, address: None),
                  self.mock.patch.object(self.launch_mod, "hc_json", lambda *a: None),
                  self.mock.patch.object(self.commands, "parent_for", lambda parent, space: None),
                  self.mock.patch.object(self.commands, "live_agents", lambda key: [])]:
            p.start()
            self.addCleanup(p.stop)
        # Worktrees go under the run's one home, by the folder's name: the next test would find this one there.
        self.addCleanup(lambda: __import__("shutil").rmtree(self.task(1).get("worktree") or os.path.join(self.tmp, "none"), ignore_errors=True))
        return ran

    def test_starting_a_suspended_task_brings_its_session_back(self):
        self.start_agent()
        self.assertEqual(self.sweep()[0], ["APP-1"])
        ran = self.launches()
        self.mock.patch.object(self.commands, "begin", self.real_begin).start()
        out = self.run_cmd(self.commands.cmd_start, id="1", now=True)
        self.assertEqual(out["terminal"], "t8")
        hc_run = next(a for a in ran if a[:2] == ["hc", "run"])
        cmd = hc_run[hc_run.index("pi"):]
        self.assertEqual(cmd[:6], ["pi", "--model", "anthropic/claude-opus-4-5", "--session", self.sid, self.commands.SUSPENDED_NUDGE])
        self.assertNotIn("suspended", self.task(1))

    def test_a_suspended_task_that_fails_to_start_from_its_queue_stays_queued(self):
        self.start_agent()
        self.assertEqual(self.sweep()[0], ["APP-1"])
        plan = {"argv": ["pi"], "space": "sp1", "parent": None}

        def fails(*a, **kw):
            raise self.commands.Fail("hc run failed")
        with self.mock.patch.object(self.commands, "start_again", fails), \
                self.store_mod.Store(self.store_mod.locate(self.folder)) as s:
            t = s.find(1)
            t.update(state="queued", queue=plan, queued_at=self.now)
            with self.assertRaises(self.commands.Fail):
                self.real_begin(s, t, ["pi"], "sp1")
            self.assertEqual((t["state"], t["queue"]), ("queued", plan))
            self.assertIn("suspended", t)
            # As the tick records the failure; the next tick's start that works clears it.
            t["attention"] = "Couldn't start: hc run failed"
            s.dirty = True
        with self.mock.patch.object(self.commands, "start_again", lambda *a, **kw: ({"address": "t8"}, True)), \
                self.store_mod.Store(self.store_mod.locate(self.folder)) as s:
            t = s.find(1)
            self.assertEqual((t["state"], t["attention"]), ("queued", "Couldn't start: hc run failed"))
            self.assertEqual(self.real_begin(s, t, ["pi"], "sp1"), {"address": "t8"})
            self.assertEqual(t["state"], "running")
            self.assertFalse({"queue", "queued_at", "attention"} & set(t))

    def test_the_answer_resumes_the_same_session_with_the_answer_first(self):
        self.start_agent()
        self.assertEqual(self.sweep()[0], ["APP-1"])
        ran = self.launches()
        out = self.run_cmd(self.commands.cmd_resume, id="1", message="SQLite, it's a single-user tool.")
        self.assertEqual((out["terminal"], out["resumed"]), ("t8", True))
        hc_run = next(a for a in ran if a[:2] == ["hc", "run"])
        t = self.task(1)
        self.assertEqual(hc_run[hc_run.index("--cwd") + 1], t["worktree"])
        self.assertIn(f"HERDR_BROWSER_TASK={self.key}", hc_run)
        cmd = hc_run[hc_run.index("pi"):]
        self.assertEqual(cmd[:6], ["pi", "--model", "anthropic/claude-opus-4-5", "--session", self.sid, "SQLite, it's a single-user tool."])
        self.assertNotIn("suspended", t)
        self.assertEqual(t["agents"][-1]["address"], "t8")

    def test_resume_without_an_answer_asks_its_question_again(self):
        self.start_agent()
        self.sweep()
        sent = []
        self.mock.patch.object(self.commands, "start_again", lambda s, t, space, key, argv, parent=None, message=None: (
            sent.append(message) or ({"address": "t8"}, True))).start()
        self.addCleanup(self.mock.patch.stopall)
        self.run_cmd(self.commands.cmd_resume, id="1")
        self.assertEqual(sent, [self.commands.SUSPENDED_NUDGE])
