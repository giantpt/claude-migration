"""End-to-end tests with a fictitious export and a fictitious Claude Code project.
Run: python3 -I tests/test_migrate.py"""
import json, os, subprocess, sys, tempfile, unittest, zipfile
from pathlib import Path

SCRIPT = Path(__file__).resolve().parent.parent / "scripts" / "migrate.py"
P1, C1, C2, C3 = ("11111111-1111-1111-1111-111111111111", "22222222-2222-2222-2222-222222222222",
                  "33333333-3333-3333-3333-333333333333", "44444444-4444-4444-4444-444444444444")


def msg(sender, text, ts, extra=None):
    m = {"uuid": os.urandom(4).hex(), "sender": sender, "created_at": ts, "text": text,
         "content": [{"type": "text", "text": text}], "attachments": [], "files": []}
    m.update(extra or {})
    return m


def fake_export(folder, linked=True):
    convs = [
        {"uuid": C1, "name": "Garden sensor", "created_at": "2026-01-02T10:00:00Z", "updated_at": "2026-01-03T10:00:00Z",
         "project_uuid": P1 if linked else None, "chat_messages": [
             msg("human", "Make a sketch for the soil sensor", "2026-01-02T10:00:00Z",
                 {"attachments": [{"file_name": "notes.txt", "extracted_content": "pin A0"}]}),
             msg("assistant", "Here it is.", "2026-01-02T10:01:00Z", {"content": [
                 {"type": "text", "text": "Here it is."},
                 {"type": "tool_use", "name": "artifacts", "input": {"id": "s1", "command": "create", "title": "Soil sketch",
                                                                     "type": "application/vnd.ant.code", "language": "arduino",
                                                                     "content": "int x = 1;"}},
                 {"type": "tool_use", "name": "artifacts", "input": {"id": "s1", "command": "update",
                                                                     "old_str": "x = 1", "new_str": "x = 2"}},
                 {"type": "tool_use", "name": "create_file", "input": {"path": "/mnt/user-data/outputs/readme.md",
                                                                       "file_text": "hello"}},
                 {"type": "text", "text": "PDF at /mnt/user-data/outputs/wiring.pdf"}]})]},
        {"uuid": C2, "name": "Garden pump", "created_at": "2026-01-04T10:00:00Z", "updated_at": "2026-01-04T11:00:00Z",
         "project_uuid": P1 if linked else None, "chat_messages": [
             msg("human", "Pump relay?", "2026-01-04T10:00:00Z"), msg("assistant", "Use a MOSFET.", "2026-01-04T10:00:30Z")]},
        {"uuid": C3, "name": "", "created_at": "2026-01-05T10:00:00Z", "updated_at": "2026-01-05T10:00:00Z",
         "chat_messages": [msg("human", "", "2026-01-05T10:00:00Z")]},
    ]
    projects = [{"uuid": P1, "name": "Garden", "description": "Smart garden", "prompt_template": "Answer briefly.",
                 "created_at": "2026-01-01T00:00:00Z", "updated_at": "2026-01-04T00:00:00Z",
                 "docs": [{"uuid": "d1", "filename": "spec.md", "content": "# Spec"}]},
                {"uuid": "55555555-5555-5555-5555-555555555555", "name": "How to use Claude", "is_starter_project": True,
                 "docs": [], "prompt_template": ""}]
    folder.mkdir(parents=True)
    with zipfile.ZipFile(folder / "conversations-000.zip", "w") as z:
        z.writestr("conversations.json", json.dumps(convs))
    with zipfile.ZipFile(folder / "projects-000.zip", "w") as z:
        z.writestr(f"projects/{P1}.json", json.dumps(projects[0]))
        z.writestr("projects/starter.json", json.dumps(projects[1]))
    (folder / "manifest-x.json").write_text("{}")


def run(*args, env=None, ok=True):
    r = subprocess.run([sys.executable, "-I", str(SCRIPT), *args], capture_output=True, text=True, env=env)
    if ok and r.returncode != 0:
        raise AssertionError(r.stdout + r.stderr)
    return r


class ClaudeAiToCode(unittest.TestCase):
    def setUp(self):
        self.t = Path(tempfile.mkdtemp())
        self.exp = self.t / "export"
        fake_export(self.exp)
        self.root = self.t / "projects"
        self.dest = self.root / "Garden"
        self.dest.mkdir(parents=True)
        (self.root / "Garden" / "wiring.pdf").write_bytes(b"%PDF fake")

    def test_full_flow(self):
        out = json.loads(run("list", "--export", str(self.exp), "--root", str(self.root), "--json").stdout)
        self.assertEqual(out["projects_in_export"], 1)
        self.assertEqual(out["rows"][0]["status"], "Folder with same name exists")
        run("extract", "--export", str(self.exp), "--dest", str(self.dest), "--project", P1,
            "--root", str(self.root), "--user-name", "Alex")
        mig = self.dest / ".claude" / "claude.ai migration"
        self.assertEqual((mig / "artifacts" / "Soil sketch.ino").read_text(), "int x = 2;")
        self.assertTrue((mig / "knowledge" / "spec.md").exists())
        self.assertTrue((mig / "attachments (extracted text)" / "notes.txt").exists())
        r = run("verify", "--dest", str(self.dest), ok=False)
        self.assertNotEqual(r.returncode, 0)
        self.assertIn("CLAUDE.md is missing", r.stdout)
        (self.dest / "CLAUDE.md").write_text("# Garden\n")
        run("find-generated", "--dest", str(self.dest), "--root", str(self.root))
        r = run("verify", "--dest", str(self.dest))
        self.assertIn("VERIFIED", r.stdout)
        self.assertIn("safe to delete on claude.ai", r.stdout)
        # tampering is caught
        conv = next((self.dest / ".claude").glob("claude.ai conversation - Garden pump.md"))
        conv.write_text(conv.read_text().replace("### Claude", "### X"))
        bad = run("verify", "--dest", str(self.dest), ok=False)
        self.assertNotEqual(bad.returncode, 0)
        self.assertNotIn("safe to delete", bad.stdout)
        r = run("report", "--dests", str(self.dest), "--out", str(self.t / "bad.pdf"))
        self.assertIn("NOTHING IS SAFE TO DELETE YET", r.stdout)
        # status after migration
        conv.write_text(conv.read_text().replace("### X", "### Claude"))
        out = json.loads(run("list", "--export", str(self.exp), "--root", str(self.root), "--json").stdout)
        self.assertEqual(out["rows"][0]["status"], "Migrated")
        r = run("report", "--dests", str(self.dest), "--out", str(self.t / "r.pdf"))
        self.assertIn("Safe to delete", (self.t / "r.html").read_text())
        self.assertIn("Before deleting", (self.t / "r.html").read_text())
        self.assertIn("ALL DONE", r.stdout)
        self.assertIn("safely delete on claude.ai", r.stdout)
        self.assertIn("not in the claude.ai export", r.stdout)

    def test_groups_without_links(self):
        exp2 = self.t / "export2"
        fake_export(exp2, linked=False)
        g = self.t / "groups.json"
        g.write_text(json.dumps({"Garden": [C1, C2]}))
        out = json.loads(run("list", "--export", str(exp2), "--root", str(self.root), "--groups", str(g), "--json").stdout)
        self.assertEqual([r["group"] for r in out["rows"]], ["Garden", "Garden"])
        self.assertEqual(out["empty_conversations"], 1)
        run("extract", "--export", str(exp2), "--dest", str(self.dest), "--conversations", f"{C1},{C2}",
            "--name", "Garden", "--group", "Garden", "--root", str(self.root))
        self.assertEqual(len(list((self.dest / ".claude").glob("claude.ai conversation - *.md"))), 2)

    def test_never_overwrites(self):
        (self.dest / ".claude").mkdir()
        (self.dest / ".claude" / "claude.ai conversation - Garden pump.md").write_text("mine")
        run("extract", "--export", str(self.exp), "--dest", str(self.dest), "--project", P1, "--root", str(self.t / "elsewhere"))
        self.assertEqual((self.dest / ".claude" / "claude.ai conversation - Garden pump.md").read_text(), "mine")
        self.assertTrue((self.dest / ".claude" / "claude.ai conversation - Garden pump (2).md").exists())


class CodeToClaudeAi(unittest.TestCase):
    def test_pack(self):
        t = Path(tempfile.mkdtemp())
        proj = t / "Robot"
        (proj / "docs").mkdir(parents=True)
        (proj / "node_modules").mkdir()
        (proj / "CLAUDE.md").write_text("# Robot\nRules.")
        (proj / "docs" / "plan.md").write_text("plan")
        (proj / "node_modules" / "x.js").write_text("x")
        (proj / ".env").write_text("KEY=1")
        (proj / "api_token.txt").write_text("secret")
        home = t / "home"
        sess = home / ".claude" / "projects" / "-Robot"
        sess.mkdir(parents=True)
        lines = [{"type": "custom-title", "customTitle": "Robot arm"},
                 {"type": "user", "cwd": str(proj), "timestamp": "2026-02-01T10:00:00Z",
                  "message": {"role": "user", "content": "<system-reminder>x</system-reminder>How fast?"}},
                 {"type": "assistant", "cwd": str(proj), "timestamp": "2026-02-01T10:00:05Z",
                  "message": {"role": "assistant", "content": [{"type": "text", "text": "About 2 rpm."},
                                                                {"type": "tool_use", "name": "Bash", "input": {}}]}},
                 {"type": "assistant", "isSidechain": True, "cwd": str(proj), "message": {"content": "sub"}}]
        (sess / "abcd1234-0000-0000-0000-000000000000.jsonl").write_text("\n".join(json.dumps(l) for l in lines))
        env = dict(os.environ, HOME=str(home))
        self.assertIn("Robot arm", run("sessions", "--project-dir", str(proj), env=env).stdout)
        out = t / "pack"
        run("pack", "--project-dir", str(proj), "--out", str(out), env=env)
        names = {str(p.relative_to(out)) for p in out.rglob("*") if p.is_file()}
        self.assertIn("1 - project instructions.md", names)
        self.assertIn("2 - knowledge files/docs ∕ plan.md", names)
        self.assertFalse(any("x.js" in n or ".env" in n or "token" in n for n in names))
        conv = next((out / "3 - Claude Code conversations").glob("*.md")).read_text()
        self.assertIn("How fast?", conv)
        self.assertNotIn("system-reminder", conv)
        self.assertNotIn("sub", conv.split("## Conversation")[1])
        r = run("verify-pack", "--pack", str(out))
        self.assertIn("safe to delete", r.stdout)
        self.assertIn("left out of the pack", r.stdout)
        self.assertNotEqual(run("pack", "--project-dir", str(proj), "--out", str(out), env=env, ok=False).returncode, 0)


if __name__ == "__main__":
    unittest.main(verbosity=2)
