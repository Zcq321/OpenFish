import json
import sqlite3
import sys
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from openfish import linux_tools, migrate, taskstore
from openfish.app import _process_tree_metrics
from openfish.store import connect, initialize


class LinuxWorkspace(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name) / "state"
        self.work = Path(self.tmp.name) / "workspace"
        self.env = patch.dict(os.environ, {"OPENFISH_WORKSPACE": str(self.work)})
        self.env.start()
        self.addCleanup(self.env.stop)
        initialize(self.root)

    def test_text_workspace_write_read_edit_search(self):
        written = linux_tools.file_write(self.root, "personal", linux_tools.WriteArgs(path="project/app.py", content="print('hello')\n"))
        self.assertTrue(written["written"])
        read = linux_tools.file_read(self.root, "personal", linux_tools.ReadArgs(path="project/app.py"))
        self.assertIn("print('hello')", read["content"])
        edit = linux_tools.file_edit(self.root, "personal", linux_tools.EditArgs(path="project/app.py", old="hello", new="fish"))
        self.assertEqual(edit["replacements"], 1)
        found = linux_tools.file_search(self.root, "personal", linux_tools.FindArgs(path="project", query="fish", mode="content"))
        self.assertEqual(Path(found["results"][0]["path"]).as_posix(), "project/app.py")

    def test_read_a_line_range_reported_by_search(self):
        body = "".join(f"line {n}\n" for n in range(1, 61))
        linux_tools.file_write(self.root, "personal", linux_tools.WriteArgs(path="project/app.py", content=body))
        found = linux_tools.file_search(self.root, "personal", linux_tools.FindArgs(path="project", query="line 42", mode="content"))
        self.assertEqual(found["results"][0]["line"], 42)
        read = linux_tools.file_read(self.root, "personal", linux_tools.ReadArgs(path="project/app.py", start_line=40, end_line=44))
        self.assertEqual(read["content"], "line 40\nline 41\nline 42\nline 43\nline 44\n")
        self.assertEqual((read["start_line"], read["end_line"], read["total_lines"], read["truncated"]), (40, 44, 60, True))
        whole = linux_tools.file_read(self.root, "personal", linux_tools.ReadArgs(path="project/app.py"))
        self.assertEqual((whole["offset"], whole["total_chars"], whole["truncated"]), (0, len(body), False))

    def test_path_escape_and_secret_environment_rejected(self):
        with self.assertRaises(ValueError):
            linux_tools.safe_path(self.root, "../outside")
        with self.assertRaises(ValueError):
            linux_tools.child_env(self.root, {"MODEL_API_KEY": "should-not-pass"})
        self.assertNotIn("OPENAI_API_KEY", linux_tools.child_env(self.root, {}))

    def test_sandbox_paths_resolve_inside_the_workspace(self):
        self.assertEqual(linux_tools.safe_path(self.root, "/workspace/project/app.py"),
                         linux_tools.safe_path(self.root, "project/app.py"))
        for value in ("/workspace/../outside", "/workspacefish/app.py", "/etc/hostname"):
            with self.assertRaises(ValueError):
                linux_tools.safe_path(self.root, value)

    def test_policy_defaults_match_linux_agent_limits(self):
        policy = taskstore.Policy()
        self.assertEqual((policy.iterations, policy.calls, policy.parallel), (50, 150, 4))
        self.assertEqual((policy.seconds, policy.tool_seconds, policy.retries), (1800, 120, 2))

    def test_recovery_marks_uncommitted_call_and_advances_cursor(self):
        tid = taskstore.create(self.root, "personal", "write a file", "chat")
        args = json.dumps({"path": "result.txt", "content": "done"})
        call = {"id": "call_recovery", "type": "function", "function": {"name": "file_write", "arguments": args}}
        signature = taskstore.hashlib.sha256(("file_write\x00" + json.dumps(json.loads(args), sort_keys=True, ensure_ascii=False, separators=(",", ":"))).encode()).hexdigest()
        with connect(self.root) as db:
            db.execute("UPDATE agent_task SET trace=?,batch=?,cursor=0 WHERE id=?", ("[]", json.dumps([call]), tid))
            db.execute("INSERT INTO task_attempt(task,seq,name,signature,status,elapsed_ms,outcome) VALUES(?,1,'file_write',?,'started',0,'')", (tid, signature))
        taskstore.recover(self.root)
        task = taskstore.fetch(self.root, "personal", tid)
        self.assertEqual((task["status"], task["cursor"]), ("interrupted", 1))
        self.assertIn("inspect", json.loads(task["trace"][-1]["content"])["error"])

    def test_cycle_check_permits_verification_after_workspace_edit(self):
        from fastapi import HTTPException
        tid = taskstore.create(self.root, "personal", "fix then rerun", "chat")
        with patch.dict(os.environ, {"OPENFISH_MODE": "linux-agent"}):
            seq = taskstore.start_attempt(self.root, tid, "shell", "run", False)
            taskstore.end_attempt(self.root, tid, seq, "error", 1)
            with self.assertRaises(HTTPException):
                taskstore.start_attempt(self.root, tid, "shell", "run", False)
            seq = taskstore.start_attempt(self.root, tid, "file_edit", "edit", False)
            taskstore.end_attempt(self.root, tid, seq, "ok", 1)
            self.assertEqual(taskstore.start_attempt(self.root, tid, "shell", "run", False), 3)

    def test_repeated_read_is_hinted_instead_of_stopping_the_task(self):
        from fastapi import HTTPException
        tid = taskstore.create(self.root, "personal", "make a small game", "chat")
        with patch.dict(os.environ, {"OPENFISH_MODE": "linux-agent"}):
            for _ in range(2):
                seq = taskstore.start_attempt(self.root, tid, "file_list", "list", False)
                taskstore.end_attempt(self.root, tid, seq, "ok", 1)
            for _ in range(2):
                with self.assertRaises(taskstore.RepeatedRead) as caught:
                    taskstore.start_attempt(self.root, tid, "file_list", "list", False)
                self.assertIn("Do not repeat it", caught.exception.detail)
            task = taskstore.fetch(self.root, "personal", tid)
            self.assertEqual(task["status"], "running")
            self.assertEqual(task["records"][-1]["status"], "error")
            self.assertIn("Do not repeat it", task["records"][-1]["outcome"])
            # A model that keeps looping is still stopped, just later.
            with self.assertRaises(HTTPException) as stopped:
                taskstore.start_attempt(self.root, tid, "file_list", "list", False)
            self.assertNotIsInstance(stopped.exception, taskstore.RepeatedRead)
            self.assertIn("cycle", stopped.exception.detail)

    def test_wrote_file_only_counts_successful_file_tools(self):
        tid = taskstore.create(self.root, "personal", "write a file", "chat")
        seq = taskstore.start_attempt(self.root, tid, "file_list", "list", False)
        taskstore.end_attempt(self.root, tid, seq, "ok", 1)
        seq = taskstore.start_attempt(self.root, tid, "file_write", "write", False)
        taskstore.end_attempt(self.root, tid, seq, "error", 1)
        self.assertFalse(taskstore.wrote_file(self.root, tid))
        seq = taskstore.start_attempt(self.root, tid, "file_send", "send", False)
        taskstore.end_attempt(self.root, tid, seq, "ok", 1)
        self.assertTrue(taskstore.wrote_file(self.root, tid))

    @unittest.skipUnless(sys.platform=="linux","Requires Linux Bubblewrap and procfs")
    def test_the_sandbox_proc_mount_actually_runs(self):
        import subprocess

        argv, cwd, env = linux_tools._sandbox(self.root, linux_tools.workspace(self.root),
                                               linux_tools.child_env(self.root, {}), "echo sandbox-ok")
        done = subprocess.run(argv, cwd=cwd, env=env, capture_output=True, text=True, timeout=60)
        self.assertEqual(done.returncode, 0, done.stderr)
        self.assertIn("sandbox-ok", done.stdout)

    @unittest.skipUnless(sys.platform=="linux","Requires Linux Bubblewrap and procfs")
    def test_the_bound_proc_fallback_also_runs(self):
        import subprocess

        with patch.object(linux_tools, "_PROC_ARGS", ["--ro-bind", "/proc", "/proc"]):
            argv, cwd, env = linux_tools._sandbox(self.root, linux_tools.workspace(self.root),
                                                   linux_tools.child_env(self.root, {}), "echo fallback-ok")
        self.assertIn(["--ro-bind", "/proc", "/proc"], [argv[i:i + 3] for i in range(len(argv) - 2)])
        done = subprocess.run(argv, cwd=cwd, env=env, capture_output=True, text=True, timeout=60)
        self.assertEqual(done.returncode, 0, done.stderr)
        self.assertIn("fallback-ok", done.stdout)

    def test_migration_preview_is_read_only(self):
        source = Path(self.tmp.name) / "openclaw"
        (source / "memory").mkdir(parents=True)
        persona = source / "SOUL.md"
        persona.write_text("A fish persona\n", encoding="utf-8")
        note = source / "memory" / "2026-12-13.md"
        note.write_text("A dated note\n", encoding="utf-8")
        nested = source / "state" / "agents" / "main" / "agent" / "openclaw-agent.sqlite"
        nested.parent.mkdir(parents=True)
        db = sqlite3.connect(nested)
        db.execute("CREATE TABLE messages(role TEXT, content TEXT, created_at TEXT)")
        db.execute("INSERT INTO messages VALUES('user','remember blue','2026-12-13T00:00:00Z')")
        db.commit()
        db.close()
        before = (persona.read_bytes(), note.read_bytes(), nested.read_bytes())
        report = migrate.preview(source)
        self.assertEqual(len(report["persona_files"]), 1)
        self.assertEqual(len(report["history_files"]), 1)
        self.assertEqual(report["databases"][0]["compatible_messages"], 1)
        self.assertEqual((persona.read_bytes(), note.read_bytes(), nested.read_bytes()), before)

    @unittest.skipIf(os.name == "nt", "Linux /proc process-tree measurement")
    def test_process_tree_rss_metrics(self):
        metrics = _process_tree_metrics(os.getpid())
        self.assertGreaterEqual(metrics["process_tree_count"], 1)
        self.assertGreaterEqual(metrics["process_tree_rss_kib"], metrics["core_rss_kib"])


if __name__ == "__main__":
    unittest.main()
