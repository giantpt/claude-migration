#!/usr/bin/env python3
"""claude-migration: move projects between claude.ai and Claude Code, verified.

claude.ai -> Claude Code (reads the official data export, zip or folder of zips):
  list            Projects (or sidebar groups) in the export and their migration status.
  conversations   Conversations in the export (to map them to projects by hand).
  extract         Write one project's conversations, instructions, knowledge files and
                  rebuilt artifacts into a folder, with a checksum manifest.
  find-generated  Match files the conversations generated with files already on disk.
  register        Add a file fetched separately (artifact, Doc, Sheet) to the manifest,
                  or mark an external reference as not needed.
  verify          Check a migrated folder against its manifest.
  report          HTML + PDF report with the list of what is safe to delete on claude.ai.

Claude Code -> claude.ai (builds an upload pack; claude.ai has no import API):
  sessions        Claude Code sessions recorded for a folder.
  pack            Build a pack: project instructions, knowledge files, session
                  transcripts as Markdown, an upload guide and a manifest.
  verify-pack     Check a pack against its manifest.

Read-only towards the sources. It never deletes anything, here or on claude.ai.
Only the Python standard library is used.
"""
import argparse, hashlib, html, json, os, re, shutil, subprocess, sys, time, zipfile
from datetime import datetime, timezone
from pathlib import Path

VERSION = "1.1.0"

SAFE_CAVEATS = [
    "Only what the export contains is on disk: anything written on claude.ai after the export was requested is not. Keep those chats, or export again.",
    "Images and other attached files are not in the claude.ai export (the report lists them as warnings). Save any you still need before deleting.",
    "Delete only what the checklist lists. Deleting is your decision: this tool never deletes anything.",
]
MIG_DIR = ".claude/claude.ai migration"
CONFIG = Path.home() / ".claude" / "claude-migration.json"
UUID_RE = re.compile(r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}")
EXT = {"text/html": ".html", "text/markdown": ".md", "image/svg+xml": ".svg",
       "application/vnd.ant.react": ".jsx", "application/vnd.ant.mermaid": ".mmd", "text/plain": ".txt"}
LANG_EXT = {"python": ".py", "javascript": ".js", "typescript": ".ts", "cpp": ".cpp", "c": ".c",
            "arduino": ".ino", "html": ".html", "css": ".css", "json": ".json", "bash": ".sh",
            "shell": ".sh", "swift": ".swift", "lua": ".lua", "markdown": ".md", "yaml": ".yaml",
            "csv": ".csv", "sql": ".sql", "java": ".java", "kotlin": ".kt", "rust": ".rs", "go": ".go"}
GENERATED_EXT = "pdf|png|jpg|jpeg|gif|svg|zip|xlsx|docx|pptx|stl|step|3mf|gcode|bin|hex|mp3|wav|mp4"
SECRET_RE = re.compile(r"(^\.env|\.pem$|\.key$|id_rsa|id_ed25519|credentials|secret|\.p12$|\.keystore$|token)", re.I)
SKIP_DIRS = {".git", "node_modules", "build", "dist", "DerivedData", "__pycache__", ".venv", "venv",
             ".build", "Pods", "target", ".next", ".cache"}
TEXT_EXT = {".md", ".txt", ".py", ".js", ".ts", ".tsx", ".jsx", ".c", ".h", ".cpp", ".hpp", ".ino",
            ".swift", ".rs", ".go", ".java", ".kt", ".json", ".yaml", ".yml", ".toml", ".csv", ".html",
            ".css", ".sh", ".lua", ".sql", ".xml", ".ini", ".cfg"}
DOC_EXT = {".pdf", ".docx", ".xlsx", ".pptx"}


# ------------------------------------------------------------------ utilities
def load_config():
    if CONFIG.exists():
        try:
            return json.loads(CONFIG.read_text(encoding="utf-8"))
        except Exception:
            pass
    return {}


CFG = load_config()


def md5(path):
    h = hashlib.md5()
    with open(path, "rb") as f:
        for block in iter(lambda: f.read(1 << 20), b""):
            h.update(block)
    return h.hexdigest()


def when(iso, date_only=False):
    if not iso:
        return "?"
    try:
        d = datetime.fromisoformat(str(iso).replace("Z", "+00:00"))
        if d.tzinfo is None:
            d = d.replace(tzinfo=timezone.utc)
        d = d.astimezone()  # local time zone of this computer
        return d.strftime("%Y-%m-%d" if date_only else "%Y-%m-%d %H:%M")
    except Exception:
        return str(iso)[:16]


def today():
    return datetime.now().astimezone().strftime("%Y-%m-%d")


def safe_name(name, limit=120):
    name = re.sub(r'[\/:*?"<>|\x00-\x1f]', "-", (name or "").strip()) or "untitled"
    return name[:limit].rstrip(" .")


def write_new(path, text, warnings):
    """Write without ever replacing an existing file."""
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    if path.exists():
        n = 2
        while (path.parent / f"{path.stem} ({n}){path.suffix}").exists():
            n += 1
        new = path.parent / f"{path.stem} ({n}){path.suffix}"
        warnings.append(f"'{path.name}' already existed: saved as '{new.name}'.")
        path = new
    path.write_text(text, encoding="utf-8")
    return path


def timer(start, done, total):
    el = time.time() - start
    left = (el / done) * (total - done) if done else 0
    f = lambda s: f"{int(s // 60)}m{int(s % 60):02d}s"
    return f"elapsed {f(el)}, about {f(left)} left"


def find_chrome():
    cands = [os.environ.get("CHROME", ""),
             "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome",
             "/Applications/Chromium.app/Contents/MacOS/Chromium",
             "/Applications/Microsoft Edge.app/Contents/MacOS/Microsoft Edge",
             r"C:\Program Files\Google\Chrome\Application\chrome.exe",
             r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe"]
    for c in cands:
        if c and Path(c).exists():
            return c
    for name in ("google-chrome", "chromium", "chromium-browser", "microsoft-edge"):
        p = shutil.which(name)
        if p:
            return p
    return None


def to_pdf(html_path, pdf_path):
    chrome = find_chrome()
    if not chrome:
        return False
    subprocess.run([chrome, "--headless", "--disable-gpu", "--no-pdf-header-footer",
                    f"--print-to-pdf={pdf_path}", Path(html_path).resolve().as_uri()],
                   capture_output=True, timeout=180)
    return Path(pdf_path).exists()


# ------------------------------------------------------------------ export
class Export:
    def __init__(self, path):
        self.path = Path(path).expanduser()
        self.conversations, self.projects, self.artifacts = [], [], []
        self._load()
        self.by_uuid = {c.get("uuid"): c for c in self.conversations}

    @staticmethod
    def _from_zip(path):
        with zipfile.ZipFile(path) as z:
            for n in z.namelist():
                if n.lower().endswith(".json") and not n.startswith("__MACOSX"):
                    yield n, z.read(n)

    def _json_files(self):
        # Old format: one zip. Newer format (late 2026): a folder with several zips
        # (conversations-000.zip, projects-000.zip, frames-000.zip...) and a manifest.
        if self.path.is_dir():
            for p in sorted(self.path.rglob("*")):
                if p.suffix.lower() == ".json" and not p.name.startswith("manifest-"):
                    yield str(p.relative_to(self.path)), p.read_bytes()
                elif p.suffix.lower() == ".zip" and zipfile.is_zipfile(p):
                    yield from self._from_zip(p)
        elif zipfile.is_zipfile(self.path):
            yield from self._from_zip(self.path)
        else:
            sys.exit(f"Export not found at {self.path} (zip, or folder of zips).")

    def _load(self):
        for name, data in self._json_files():
            try:
                obj = json.loads(data)
            except Exception:
                continue
            if isinstance(obj, dict) and isinstance(obj.get("artifacts"), list):
                self.artifacts += [x for x in obj["artifacts"] if isinstance(x, dict)]
                continue
            name = Path(name).parent.name + "/" + Path(name).name
            for it in (obj if isinstance(obj, list) else [obj]):
                if not isinstance(it, dict):
                    continue
                if "chat_messages" in it:
                    self.conversations.append(it)
                elif ("prompt_template" in it or "docs" in it or "project" in name) and "uuid" in it and "name" in it:
                    self.projects.append(it)
        if not self.conversations and not self.projects:
            sys.exit("The export has no recognisable conversations or projects.")

    @staticmethod
    def project_of(c):
        for k in ("project_uuid", "projectUuid"):
            if c.get(k):
                return c[k]
        p = c.get("project")
        if isinstance(p, dict):
            return p.get("uuid")
        return p if isinstance(p, str) else None

    def linked(self):
        return any(self.project_of(c) for c in self.conversations)

    def of_project(self, uuid):
        return [c for c in self.conversations if self.project_of(c) == uuid]

    def real_projects(self):
        return [p for p in self.projects if not p.get("is_starter_project")]


# ------------------------------------------------------------------ already migrated
SAVED = {}  # conversation uuid -> (markdown file, message count saved)


def migrated(root):
    conv, proj, folders = {}, {}, {}
    root = Path(root).expanduser()
    if not root.exists():
        return conv, proj, folders
    for md in root.rglob(".claude/*claude.ai*.md"):
        try:
            head = md.read_text(encoding="utf-8", errors="ignore")[:3000]
        except Exception:
            continue
        n = re.search(r"\((\d+) (?:messages|mensagens)\)", head)
        for u in re.findall(r"claude\.ai/chat/(" + UUID_RE.pattern + ")", head):
            conv[u] = str(md.parent.parent)
            SAVED[u] = (str(md), int(n.group(1)) if n else None)
    for man in root.rglob("manifest.json"):
        if man.parent.name not in ("claude.ai migration", "migracao claude.ai"):
            continue
        try:
            m = json.loads(man.read_text(encoding="utf-8"))
            uid = (m.get("project") or m.get("projeto") or {}).get("uuid")
            if uid:
                proj[uid] = str(man.parent.parent.parent)
        except Exception:
            pass
    for d in root.iterdir():
        if d.is_dir() and not d.name.startswith("."):
            folders[d.name.lower()] = str(d)
            for s in d.iterdir():
                if s.is_dir() and not s.name.startswith("."):
                    folders.setdefault(s.name.lower(), str(s))
    return conv, proj, folders


# ------------------------------------------------------------------ messages
def blocks(msg):
    c = msg.get("content")
    if isinstance(c, list) and c:
        return c
    return [{"type": "text", "text": msg.get("text") or ""}]


def msg_text(msg):
    parts = [b.get("text", "") for b in blocks(msg) if b.get("type") == "text" and b.get("text")]
    return "\n\n".join(p.strip() for p in parts if p.strip())


def conv_status(c, conv_mig):
    msgs = c.get("chat_messages") or []
    if msgs and not any(msg_text(m) for m in msgs):
        return "Empty (deleted on claude.ai?)"
    if c["uuid"] in conv_mig:
        _, n = SAVED.get(c["uuid"], (None, None))
        if n is not None and n < len(msgs):
            return f"Outdated ({n} of {len(msgs)} messages)"
        return "Migrated"
    return "To migrate"


# ------------------------------------------------------------------ list
def cmd_list(a):
    exp = Export(a.export)
    conv_mig, proj_mig, folders = migrated(a.root)
    rows = []
    if a.groups:
        groups = json.loads(Path(a.groups).expanduser().read_text(encoding="utf-8"))
        groups = {k: v for k, v in groups.items() if not k.startswith("_")}
        seen = set()
        for g, uuids in list(groups.items()) + [("(no group)", None)]:
            if uuids is None:
                uuids = [c["uuid"] for c in exp.conversations if c["uuid"] not in seen
                         and not conv_status(c, conv_mig).startswith("Empty")]
            for u in uuids:
                seen.add(u)
                c = exp.by_uuid.get(u)
                rows.append({"group": g, "uuid": u, "name": (c or {}).get("name") or "(untitled)",
                             "messages": len((c or {}).get("chat_messages") or []),
                             "updated": when((c or {}).get("updated_at"), True),
                             "status": conv_status(c, conv_mig) if c else "Not in export",
                             "folder": conv_mig.get(u, ""), "link": f"https://claude.ai/chat/{u}"})
        empty = sum(1 for c in exp.conversations if c["uuid"] not in seen)
    else:
        link = exp.linked()
        for p in sorted(exp.real_projects(), key=lambda p: p.get("updated_at") or "", reverse=True):
            convs = exp.of_project(p["uuid"]) if link else []
            st, where = "To migrate", ""
            if p["uuid"] in proj_mig:
                st, where = "Migrated", proj_mig[p["uuid"]]
            elif convs and all(c["uuid"] in conv_mig for c in convs):
                st, where = "Migrated", conv_mig[convs[0]["uuid"]]
            elif any(c["uuid"] in conv_mig for c in convs):
                st = "Partly migrated"
            elif p.get("name", "").lower() in folders:
                st, where = "Folder with same name exists", folders[p["name"].lower()]
            rows.append({"group": "(project)", "uuid": p["uuid"], "name": p.get("name"),
                         "conversations": len(convs) if link else None,
                         "messages": sum(len(c.get("chat_messages") or []) for c in convs) if link else None,
                         "knowledge_files": len(p.get("docs") or []),
                         "instructions": bool((p.get("prompt_template") or "").strip()),
                         "updated": when(p.get("updated_at"), True), "status": st, "folder": where,
                         "link": f"https://claude.ai/project/{p['uuid']}"})
        empty = None
    out = {"export": str(exp.path), "projects_in_export": len(exp.real_projects()),
           "starter_projects_skipped": len(exp.projects) - len(exp.real_projects()),
           "conversations": len(exp.conversations), "conversation_project_links": exp.linked(),
           "artifacts_listed": len(exp.artifacts), "rows": rows, "empty_conversations": empty}
    if a.json:
        print(json.dumps(out, ensure_ascii=False, indent=1))
        return
    print(f"Export: {exp.path}")
    print(f"{out['projects_in_export']} projects, {len(exp.conversations)} conversations, "
          f"{len(exp.artifacts)} artifacts listed.")
    if not a.groups and not exp.linked():
        print("NOTE: this export does not say which project each conversation belongs to. "
              "Map them (see SKILL.md) and pass --groups, or use 'conversations'.")
    print()
    if a.groups:
        print("| # | Group | Conversation | Msgs | Updated | Status | Folder |")
        print("|---|---|---|---|---|---|---|")
        for i, r in enumerate(rows, 1):
            print(f"| {i} | {r['group']} | {r['name']} | {r['messages']} | {r['updated']} | {r['status']} | {r['folder']} |")
        print(f"\nEmpty conversations (no text, usually deleted): {empty}")
    else:
        print("| # | Project | Convs | Msgs | Knowledge | Instructions | Updated | Status | Folder |")
        print("|---|---|---|---|---|---|---|---|---|")
        for i, r in enumerate(rows, 1):
            q = lambda v: "?" if v is None else v
            print(f"| {i} | {r['name']} | {q(r['conversations'])} | {q(r['messages'])} | {r['knowledge_files']} | "
                  f"{'yes' if r['instructions'] else 'no'} | {r['updated']} | {r['status']} | {r['folder']} |")


def cmd_conversations(a):
    exp = Export(a.export)
    conv_mig, _, _ = migrated(a.root)
    lst = exp.of_project(a.project) if a.project else exp.conversations
    if a.search:
        t = a.search.lower()
        lst = [c for c in lst if t in (c.get("name") or "").lower() or t in (c.get("summary") or "").lower()]
    if a.no_project:
        lst = [c for c in lst if not exp.project_of(c)]
    print("| uuid | Conversation | Project | Msgs | Period | Status | Saved in |")
    print("|---|---|---|---|---|---|---|")
    for c in sorted(lst, key=lambda c: c.get("updated_at") or "", reverse=True):
        print(f"| {c.get('uuid')} | {c.get('name') or '(untitled)'} | {exp.project_of(c) or '-'} | "
              f"{len(c.get('chat_messages') or [])} | {when(c.get('created_at'), True)} to "
              f"{when(c.get('updated_at'), True)} | {conv_status(c, conv_mig)} | {conv_mig.get(c.get('uuid'), '')} |")


# ------------------------------------------------------------------ extract
def conv_md(c, project, user, stamp):
    msgs = c.get("chat_messages") or []
    l = [f"# claude.ai conversation: {c.get('name') or '(untitled)'}", "",
         f"- Period: {when(c.get('created_at'), True)} to {when(c.get('updated_at'), True)} ({len(msgs)} messages)",
         f"- Source: https://claude.ai/chat/{c.get('uuid')}"]
    if project:
        l.append(f"- claude.ai project: {project.get('name')} (https://claude.ai/project/{project['uuid']})")
    l.append(f"- Read-only copy made on {stamp}: text only (no tool calls).")
    if (c.get("summary") or "").strip():
        l += ["", "## claude.ai summary", "", c["summary"].strip()]
    l += ["", "## Conversation", ""]
    for m in msgs:
        who = user if m.get("sender") == "human" else "Claude"
        l += [f"### {who} · {when(m.get('created_at'))}", ""]
        att = [x.get("file_name") for x in (m.get("attachments") or []) + (m.get("files") or []) if x.get("file_name")]
        if att:
            l += ["*Attachments: " + ", ".join(dict.fromkeys(att)) + "*", ""]
        t = msg_text(m)
        l += [t if t else "*(no text)*", ""]
    return "\n".join(l).rstrip() + "\n"


def rebuild_files(convs, warnings):
    """Old-style artifacts ('artifacts' tool) and files created in claude.ai's sandbox
    (create_file / str_replace), with edits applied in order."""
    arts, files = {}, {}
    for c in convs:
        for m in c.get("chat_messages") or []:
            for b in blocks(m):
                if b.get("type") != "tool_use":
                    continue
                name, inp = b.get("name") or "", b.get("input") or {}
                if not isinstance(inp, dict):
                    continue
                if name == "artifacts":
                    aid, cmd = inp.get("id") or "no-id", inp.get("command")
                    if cmd in ("create", "rewrite") or aid not in arts:
                        x = arts.setdefault(aid, {"title": aid, "type": "", "lang": "", "content": ""})
                        x["title"] = inp.get("title") or x["title"]
                        x["type"] = inp.get("type") or x["type"]
                        x["lang"] = inp.get("language") or x["lang"]
                        if inp.get("content") is not None:
                            x["content"] = inp["content"]
                    elif cmd == "update":
                        x = arts[aid]
                        old, new = inp.get("old_str", ""), inp.get("new_str", "")
                        if old and old in x["content"]:
                            x["content"] = x["content"].replace(old, new, 1)
                        else:
                            warnings.append(f"Artifact '{x['title']}': an edit could not be applied; "
                                            "the saved version may not be the final one.")
                    arts[aid]["conversation"] = c.get("name")
                elif name == "create_file" and inp.get("path"):
                    files[inp["path"]] = {"content": inp.get("file_text", ""), "conversation": c.get("name")}
                elif name == "str_replace" and inp.get("path"):
                    f, old = files.get(inp["path"]), inp.get("old_str", "")
                    if f and old and old in f["content"]:
                        f["content"] = f["content"].replace(old, inp.get("new_str", ""), 1)
                    elif f:
                        warnings.append(f"File '{inp['path']}': an edit could not be applied.")
    out = []
    for x in arts.values():
        ext = LANG_EXT.get((x["lang"] or "").lower()) or EXT.get(x["type"], ".txt")
        out.append(("artifacts", safe_name(x["title"]) + ext, x["content"], x.get("conversation")))
    for p, f in files.items():
        out.append(("files created in claude.ai", safe_name(Path(p).name), f["content"], f["conversation"]))
    return out


def external_refs(convs):
    """Things that live outside the export: published artifacts, Docs/Sheets, binary outputs."""
    tools, refs = {}, {}
    for c in convs:
        for m in c.get("chat_messages") or []:
            for b in blocks(m):
                t = b.get("text") if b.get("type") == "text" else None
                if b.get("type") == "tool_use":
                    name = b.get("name") or "?"
                    tools[name] = tools.get(name, 0) + 1
                    inp = b.get("input") or {}
                    t = json.dumps(inp, ensure_ascii=False)
                    if isinstance(inp, dict):
                        if isinstance(inp.get("slug"), str) and not name.endswith("create_from_type"):
                            refs.setdefault(("artifact", inp["slug"]), {"tool": name, "conversation": c.get("name")})
                        for key in ("container", "ref"):
                            v = inp.get(key)
                            if isinstance(v, dict) and v.get("id") and (key == "container" or v.get("object") == "project"):
                                refs.setdefault(("doc", v["id"]), {"tool": name, "conversation": c.get("name")})
                if t:
                    for u in re.findall(r"claude\.ai/(?:public/)?artifacts?/([A-Za-z0-9-]{16,})", t):
                        refs.setdefault(("artifact", u), {"tool": "link", "conversation": c.get("name")})
                    for f in re.findall(r"/mnt/user-data/outputs/([^\s\"'`)*]+\.(?:" + GENERATED_EXT + "))", t):
                        refs.setdefault(("generated file", f), {"tool": "outputs", "conversation": c.get("name")})
    return tools, [{"type": k[0], "id": k[1], **v} for k, v in refs.items()]


def cmd_extract(a):
    start = time.time()
    exp = Export(a.export)
    proj = next((p for p in exp.projects if p["uuid"] == a.project), None) if a.project else None
    if a.project and not proj:
        sys.exit(f"Project {a.project} is not in the export.")
    if a.conversations:
        ids = [u.strip() for u in a.conversations.split(",") if u.strip()]
        missing = [u for u in ids if u not in exp.by_uuid]
        if missing:
            sys.exit("Conversations not in the export: " + ", ".join(missing))
        convs = [exp.by_uuid[u] for u in ids]
    elif proj:
        convs = exp.of_project(proj["uuid"])
    else:
        sys.exit("Give --project and/or --conversations.")
    dest = Path(a.dest).expanduser()
    mig = dest / MIG_DIR
    stamp, warnings, files = today(), [], []
    user = a.user_name or CFG.get("user_name") or "User"
    total = len(convs) + 3
    migrated(a.root)  # fills SAVED

    def add(path, kind, origin=""):
        files.append({"file": str(Path(path).relative_to(dest)), "type": kind, "origin": origin,
                      "bytes": Path(path).stat().st_size, "md5": md5(path)})

    for i, c in enumerate(convs, 1):
        nm = safe_name(c.get("name") or c["uuid"][:8])
        target = dest / ".claude" / f"claude.ai conversation - {nm}.md"
        old = SAVED.get(c["uuid"], (None, None))[0]
        if old and Path(old).parent == dest / ".claude":
            # Outdated copy: keep the old one under 'previous versions', the new one takes its name.
            target = Path(old)
            keep = mig / "previous versions" / f"{target.stem} ({stamp}){target.suffix}"
            keep.parent.mkdir(parents=True, exist_ok=True)
            if not keep.exists():
                target.rename(keep)
                warnings.append(f"Old copy of '{target.name}' kept in 'previous versions'.")
        add(write_new(target, conv_md(c, proj, user, stamp), warnings), "conversation", c["uuid"])
        print(f"[{i}/{total}] '{nm}' ({len(c.get('chat_messages') or [])} msgs) · {timer(start, i, total)}", flush=True)
        for m in c.get("chat_messages") or []:
            for x in m.get("attachments") or []:
                if (x.get("extracted_content") or "").strip():
                    add(write_new(mig / "attachments (extracted text)" / safe_name(x.get("file_name") or "attachment.txt"),
                                  x["extracted_content"], warnings), "attachment (text)", c["uuid"])
            for x in m.get("files") or []:
                if x.get("file_name"):
                    warnings.append(f"Attachment '{x['file_name']}' ('{nm}') is not in the export: fetch it by hand if needed.")
    if proj:
        if (proj.get("prompt_template") or "").strip():
            add(write_new(mig / "project instructions.md",
                          f"# claude.ai project instructions: {proj.get('name')}\n\n{proj['prompt_template'].strip()}\n",
                          warnings), "instructions", proj["uuid"])
        if (proj.get("description") or "").strip():
            add(write_new(mig / "project description.md", proj["description"].strip() + "\n", warnings),
                "description", proj["uuid"])
        for d in proj.get("docs") or []:
            add(write_new(mig / "knowledge" / safe_name(d.get("filename") or "document.txt"), d.get("content") or "",
                          warnings), "knowledge", d.get("uuid", ""))
    print(f"[{len(convs) + 1}/{total}] instructions and knowledge · {timer(start, len(convs) + 1, total)}")
    for sub, nm, content, conv in rebuild_files(convs, warnings):
        add(write_new(mig / sub / nm, content, warnings), sub, conv or "")
    print(f"[{len(convs) + 2}/{total}] rebuilt artifacts · {timer(start, len(convs) + 2, total)}")
    tools, refs = external_refs(convs)
    for r in refs:
        warnings.append(f"Outside the export ({r['type']}): {r['id']} ('{r['conversation']}').")
    man = {"tool": f"claude-migration {VERSION}", "direction": "claude.ai -> Claude Code",
           "made_at": datetime.now().astimezone().isoformat(timespec="seconds"), "export": str(exp.path),
           "project": {"uuid": proj["uuid"], "name": proj.get("name"),
                       "link": f"https://claude.ai/project/{proj['uuid']}"} if proj else
                      {"uuid": "", "name": a.name or dest.name, "link": ""},
           "group": a.group or "", "dest": str(dest), "speakers": [user, "Claude"],
           "source": {"conversations": [{"uuid": c["uuid"], "name": c.get("name"),
                                         "messages": len(c.get("chat_messages") or []),
                                         "link": f"https://claude.ai/chat/{c['uuid']}"} for c in convs],
                      "messages": sum(len(c.get("chat_messages") or []) for c in convs),
                      "knowledge_files": len((proj or {}).get("docs") or []),
                      "instructions": bool(((proj or {}).get("prompt_template") or "").strip())},
           "tools_used": tools, "external_refs": refs, "files": files,
           "warnings": list(dict.fromkeys(warnings)), "fetched_separately": []}
    mig.mkdir(parents=True, exist_ok=True)
    (mig / "manifest.json").write_text(json.dumps(man, ensure_ascii=False, indent=1), encoding="utf-8")
    print(f"[{total}/{total}] manifest written · {timer(start, total, total)}")
    print(f"\n{len(files)} files in {dest}. Warnings: {len(man['warnings'])}.")
    for w in man["warnings"][:40]:
        print(" -", w)
    if len(man["warnings"]) > 40:
        print(f" ... and {len(man['warnings']) - 40} more (see manifest.json)")


# ------------------------------------------------------------------ after extract
def load_manifest(dest):
    p = Path(dest).expanduser().resolve() / MIG_DIR / "manifest.json"
    if not p.exists():
        sys.exit(f"No manifest at {p}")
    return p, json.loads(p.read_text(encoding="utf-8"))


def cmd_find_generated(a):
    dest = Path(a.dest).expanduser().resolve()
    mp, m = load_manifest(dest)
    idx = {}
    for root, dirs, fs in os.walk(Path(a.root).expanduser()):
        dirs[:] = [d for d in dirs if not d.startswith(".") and d not in SKIP_DIRS]
        for f in fs:
            idx.setdefault(f, []).append(os.path.join(root, f))
    have = {t.get("id") for t in m["fetched_separately"]}
    missing = []
    for r in m["external_refs"]:
        if r["type"] != "generated file" or r["id"] in have or r.get("ignore"):
            continue
        hits = idx.get(os.path.basename(r["id"]), [])
        inside = [h for h in hits if h.startswith(str(dest) + os.sep)]
        if inside:
            p = Path(inside[0])
            m["fetched_separately"].append({"id": r["id"], "file": str(p.relative_to(dest)),
                                            "type": "generated file (already on disk)", "md5": md5(p),
                                            "bytes": p.stat().st_size})
        elif hits:
            r["ignore"] = "kept elsewhere: " + hits[0]
        else:
            missing.append(r["id"])
    mp.write_text(json.dumps(m, ensure_ascii=False, indent=1), encoding="utf-8")
    print("Not found on disk:", ", ".join(missing) if missing else "none")


def cmd_register(a):
    dest = Path(a.dest).expanduser().resolve()
    mp, m = load_manifest(dest)
    if a.ignore:
        hit = False
        for r in m["external_refs"]:
            if r["id"] == a.id:
                r["ignore"], hit = a.reason or "not needed", True
        if not hit:
            sys.exit(f"No external reference with id {a.id}")
    else:
        p = Path(a.file).expanduser().resolve()
        m["fetched_separately"].append({"id": a.id or "", "file": str(p.relative_to(dest)), "type": a.type,
                                        "md5": md5(p), "bytes": p.stat().st_size})
    if a.warning:
        m["warnings"].append(a.warning)
    mp.write_text(json.dumps(m, ensure_ascii=False, indent=1), encoding="utf-8")
    print("Manifest updated.")


def verify(dest):
    dest = Path(dest).expanduser().resolve()
    p = dest / MIG_DIR / "manifest.json"
    if not p.exists():
        return None, [f"No manifest at {p}"]
    m = json.loads(p.read_text(encoding="utf-8"))
    fails = []
    for f in m["files"] + m.get("fetched_separately", []):
        q = dest / f["file"]
        if not q.exists():
            fails.append(f"Missing: {f['file']}")
        elif f.get("md5") and md5(q) != f["md5"]:
            fails.append(f"Checksum differs: {f['file']}")
    convs = m["source"]["conversations"]
    saved = [f for f in m["files"] if f["type"] == "conversation"]
    if len(saved) != len(convs):
        fails.append(f"Conversations: {len(saved)} saved of {len(convs)}.")
    heads = tuple(f"\n### {s} · " for s in m.get("speakers", ["User", "Claude"]))
    for f in saved:
        q = dest / f["file"]
        src = next((c for c in convs if c["uuid"] == f["origin"]), None)
        if q.exists() and src:
            text = q.read_text(encoding="utf-8")
            n = sum(text.count(h) for h in heads)
            if n != src["messages"]:
                fails.append(f"Messages in '{f['file']}': {n} of {src['messages']}.")
    nk = sum(1 for f in m["files"] if f["type"] == "knowledge")
    if nk != m["source"]["knowledge_files"]:
        fails.append(f"Knowledge files: {nk} of {m['source']['knowledge_files']}.")
    if not (dest / "CLAUDE.md").exists():
        fails.append("CLAUDE.md is missing.")
    got = {t.get("id") for t in m.get("fetched_separately", [])}
    for r in m.get("external_refs", []):
        if r["id"] not in got and not r.get("ignore"):
            fails.append(f"Not fetched yet ({r['type']}): {r['id']}")
    return m, fails


def cmd_verify(a):
    m, fails = verify(a.dest)
    if m is None:
        sys.exit(fails[0])
    print(f"Project: {m['project']['name']}")
    print("VERIFIED, no failures." if not fails else f"{len(fails)} failures:")
    for f in fails:
        print(" -", f)
    if not fails:
        print("This project is safe to delete on claude.ai (see the caveats in the report).")
    sys.exit(0 if not fails else 1)


def cmd_report(a):
    e = html.escape
    summary, delete, sections = [], [], []
    safe, not_ready = [], []
    for d in a.dests:
        m, fails = verify(d)
        if m is None:
            not_ready.append((str(d), "no migration manifest"))
            continue
        ok = not fails
        pname = m["project"]["name"] or Path(m["dest"]).name
        if ok:
            safe.append((pname, len(m["source"]["conversations"]), m["dest"]))
        else:
            not_ready.append((pname, f"{len(fails)} failures"))
        n_files = len(m["files"]) + len(m.get("fetched_separately", []))
        summary.append(f"<tr><td>{e(m['project']['name'] or '')}</td><td>{e(m.get('group', ''))}</td>"
                       f"<td>{len(m['source']['conversations'])}</td><td>{m['source']['messages']}</td>"
                       f"<td>{n_files}</td><td class='{'ok' if ok else 'bad'}'>"
                       f"{'Verified' if ok else str(len(fails)) + ' failures'}</td></tr>")
        if ok:
            links = ([m["project"]["link"]] if m["project"]["link"] else []) + [c["link"] for c in m["source"]["conversations"]]
            delete.append(f"<h3>{e(m['project']['name'] or '')}</h3><ul>" +
                          "".join(f"<li>☐ <a href='{e(l)}'>{e(l)}</a></li>" for l in links) + "</ul>")
        rows = "".join(f"<tr><td>{e(f['file'])}</td><td>{e(f['type'])}</td><td>{f['bytes']:,}</td>"
                       f"<td class='mono'>{f['md5']}</td></tr>" for f in m["files"] + m.get("fetched_separately", []))
        warns = "".join(f"<li>{e(x)}</li>" for x in m["warnings"]) or "<li>None.</li>"
        fl = "".join(f"<li>{e(x)}</li>" for x in fails) or "<li>None.</li>"
        sections.append(f"""<section><h2>{e(m['project']['name'] or '')}</h2>
<p>Folder: <b>{e(m['dest'])}</b><br>Migrated {e(m['made_at'][:16].replace('T', ' '))}</p>
<h4>Verification failures</h4><ul class='{'ok' if ok else 'bad'}'>{fl}</ul><h4>Warnings</h4><ul>{warns}</ul>
<h4>Files ({n_files})</h4><table><tr><th>File</th><th>Type</th><th>Bytes</th><th>md5</th></tr>{rows}</table></section>""")
    extra = ""
    if a.also_safe:
        extra = ("<h3>Migrated earlier, copies up to date</h3><ul>" +
                 "".join(f"<li>☐ <a href='{e(l)}'>{e(l)}</a></li>" for l in a.also_safe) + "</ul>")
    doc = f"""<!DOCTYPE html><html><head><meta charset="utf-8"><title>{e(a.title)}</title>
<style>@page{{size:A4;margin:16mm}}body{{font:10.5pt -apple-system,Helvetica,Arial,sans-serif;color:#1d1d1f}}
h1{{font-size:20pt;margin:0 0 4px}}h2{{font-size:14pt;border-bottom:2px solid #1d1d1f;padding-bottom:3px;margin-top:22px}}
h3{{font-size:11pt;margin:10px 0 2px}}h4{{font-size:10pt;margin:10px 0 2px}}table{{border-collapse:collapse;width:100%;font-size:8.5pt}}
td,th{{border:1px solid #ccc;padding:3px 5px;text-align:left;vertical-align:top}}th{{background:#f2f2f2}}
.ok{{color:#1a7f37}}.bad{{color:#c62828;font-weight:600}}.mono{{font-family:Menlo,monospace;font-size:7.5pt}}
section{{page-break-before:always}}a{{color:#0b57d0;word-break:break-all}}ul{{margin:2px 0}}</style></head><body>
<h1>{e(a.title)}</h1><p>{e(datetime.now().astimezone().strftime('%Y-%m-%d %H:%M'))} · claude-migration {VERSION}</p>
<table><tr><th>Project</th><th>Group</th><th>Conversations</th><th>Messages</th><th>Files</th><th>Verification</th></tr>{''.join(summary)}</table>
<h2>Safe to delete on claude.ai</h2>
<p>Only projects verified with no failures are listed. Delete the conversations, then the project. The copies are on disk.</p>
<p><b>Before deleting:</b></p><ul>{''.join(f"<li>{e(c)}</li>" for c in SAFE_CAVEATS)}</ul>
{''.join(delete) or '<p>Nothing is ready to delete yet.</p>'}{extra}
{''.join(sections)}</body></html>"""
    out = Path(a.out).expanduser()
    out.parent.mkdir(parents=True, exist_ok=True)
    h = out.with_suffix(".html")
    h.write_text(doc, encoding="utf-8")
    ok = to_pdf(h, out)
    print(f"Report: {out if ok else h}" + ("" if ok else " (no Chrome/Edge found: HTML only)"))
    print()
    if safe and not not_ready:
        print(f"ALL DONE. Everything migrated is verified: you can now safely delete on claude.ai "
              f"the {len(safe)} project(s) listed in the report's checklist.")
    elif safe:
        print(f"SAFE TO DELETE on claude.ai: {len(safe)} project(s). NOT READY (do not delete yet): {len(not_ready)}.")
    else:
        print("NOTHING IS SAFE TO DELETE YET: no project passed verification.")
    for n, k, dst in safe:
        print(f" - safe: {n} ({k} conversations) -> {dst}")
    for n, why in not_ready:
        print(f" - not ready: {n} ({why})")
    if a.also_safe:
        print(f" - also safe: {len(a.also_safe)} conversation(s) migrated earlier")
    if safe or a.also_safe:
        print("Before deleting:")
        for c in SAFE_CAVEATS:
            print(" -", c)


# ------------------------------------------------------------------ Claude Code -> claude.ai
def session_files(project_dir):
    """Claude Code transcripts (~/.claude/projects/*/*.jsonl) whose cwd is project_dir."""
    want = str(Path(project_dir).expanduser().resolve())
    base = Path(os.environ.get("CLAUDE_CONFIG_DIR", Path.home() / ".claude")) / "projects"
    found = []
    if not base.exists():
        return found
    for f in base.glob("*/*.jsonl"):
        cwd, title, first, last, n = None, None, None, None, 0
        try:
            with open(f, encoding="utf-8") as fh:
                for line in fh:
                    try:
                        d = json.loads(line)
                    except Exception:
                        continue
                    if d.get("type") == "custom-title":
                        title = d.get("customTitle") or title
                    if d.get("type") in ("user", "assistant") and not d.get("isSidechain"):
                        cwd = cwd or d.get("cwd")
                        ts = d.get("timestamp")
                        first, last = first or ts, ts or last
                        if transcript_text(d):
                            n += 1
        except Exception:
            continue
        if cwd and str(Path(cwd).resolve()) == want:
            found.append({"file": str(f), "session": f.stem, "title": title or f.stem[:8],
                          "first": first, "last": last, "messages": n})
    return sorted(found, key=lambda s: s["first"] or "")


REMINDER_RE = re.compile(r"<system-reminder>.*?</system-reminder>", re.S)


def transcript_text(d):
    msg = d.get("message") or {}
    c = msg.get("content")
    if isinstance(c, str):
        parts = [c]
    elif isinstance(c, list):
        parts = [b.get("text", "") for b in c if isinstance(b, dict) and b.get("type") == "text"]
    else:
        parts = []
    t = REMINDER_RE.sub("", "\n\n".join(parts)).strip()
    if d.get("type") == "user" and (t.startswith("<command-") or t.startswith("<local-command")):
        return ""
    return t


def session_md(s, user):
    lines = [f"# Claude Code session: {s['title']}", "",
             f"- Period: {when(s['first'], True)} to {when(s['last'], True)} ({s['messages']} messages)",
             f"- Session id: {s['session']}",
             f"- Read-only copy made on {today()}: text only (no tool calls or tool output).", "",
             "## Conversation", ""]
    with open(s["file"], encoding="utf-8") as fh:
        for line in fh:
            try:
                d = json.loads(line)
            except Exception:
                continue
            if d.get("type") not in ("user", "assistant") or d.get("isSidechain"):
                continue
            t = transcript_text(d)
            if not t:
                continue
            who = user if d["type"] == "user" else "Claude"
            lines += [f"### {who} · {when(d.get('timestamp'))}", "", t, ""]
    return "\n".join(lines).rstrip() + "\n"


def cmd_sessions(a):
    ss = session_files(a.project_dir)
    if not ss:
        print("No Claude Code sessions recorded for this folder.")
        return
    print("| Session | Title | Period | Messages |")
    print("|---|---|---|---|")
    for s in ss:
        print(f"| {s['session']} | {s['title']} | {when(s['first'], True)} to {when(s['last'], True)} | {s['messages']} |")


def cmd_pack(a):
    start = time.time()
    src = Path(a.project_dir).expanduser().resolve()
    out = Path(a.out).expanduser().resolve()
    if out.exists() and any(out.iterdir()):
        sys.exit(f"{out} is not empty: choose a new folder.")
    user = a.user_name or CFG.get("user_name") or "User"
    max_bytes = int(a.max_file_mb * 1024 * 1024)
    files, warnings, skipped = [], [], []

    def add(p, kind, origin=""):
        files.append({"file": str(Path(p).relative_to(out)), "type": kind, "origin": origin,
                      "bytes": Path(p).stat().st_size, "md5": md5(p)})

    out.mkdir(parents=True, exist_ok=True)
    # 1. instructions: CLAUDE.md (and AGENTS.md if any) become the project instructions
    instr = []
    for n in ("CLAUDE.md", "AGENTS.md", ".claude/CLAUDE.md"):
        p = src / n
        if p.exists():
            instr.append(f"<!-- from {n} -->\n" + p.read_text(encoding="utf-8", errors="replace").strip())
    if instr:
        q = out / "1 - project instructions.md"
        q.write_text("\n\n".join(instr) + "\n", encoding="utf-8")
        add(q, "instructions", "CLAUDE.md")
    else:
        warnings.append("No CLAUDE.md: write the project instructions by hand in claude.ai.")
    # 2. knowledge files
    sel = None
    if a.files:
        sel = [src / x.strip() for x in a.files.split(",") if x.strip()]
    cands = []
    if sel is not None:
        cands = [p for p in sel if p.is_file()]
    else:
        for root, dirs, fs in os.walk(src):
            dirs[:] = [d for d in dirs if not d.startswith(".") and d not in SKIP_DIRS]
            for f in fs:
                p = Path(root) / f
                if p.suffix.lower() in TEXT_EXT | DOC_EXT and p.name not in ("CLAUDE.md", "AGENTS.md"):
                    cands.append(p)
    for p in sorted(cands):
        rel = p.relative_to(src)
        if SECRET_RE.search(p.name):
            skipped.append(f"{rel} (looks like a secret: never uploaded)")
            continue
        if p.stat().st_size > max_bytes:
            skipped.append(f"{rel} (larger than {a.max_file_mb} MB)")
            continue
        q = out / "2 - knowledge files" / str(rel).replace(os.sep, " ∕ ")
        q.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(p, q)
        add(q, "knowledge", str(rel))
    print(f"[1/3] instructions and {len([f for f in files if f['type'] == 'knowledge'])} knowledge files · {timer(start, 1, 3)}")
    # 3. session transcripts
    ss = session_files(src)
    if a.sessions:
        keep = {x.strip() for x in a.sessions.split(",")}
        ss = [s for s in ss if s["session"] in keep or s["session"][:8] in keep]
    for s in ss:
        q = out / "3 - Claude Code conversations" / f"{when(s['first'], True)} - {safe_name(s['title'])} ({s['session'][:8]}).md"
        q.parent.mkdir(parents=True, exist_ok=True)
        q.write_text(session_md(s, user), encoding="utf-8")
        add(q, "conversation", s["session"])
    print(f"[2/3] {len(ss)} session transcripts · {timer(start, 2, 3)}")
    name = a.name or src.name
    guide = f"""# Upload guide: {name}

This pack was made by claude-migration {VERSION} on {today()} from `{src}`.
claude.ai has no import API, so these steps are done by you in the browser.

1. On claude.ai open **Projects → New project**, name it **{name}**.
2. Open the project's **instructions** and paste the text of `1 - project instructions.md`.
   (If it is too long for the field, keep the rules and the current state; the rest can go in as a file.)
3. In **Project knowledge**, upload the files from `2 - knowledge files/`.
   Large projects: start with the documents you use most; claude.ai limits project knowledge size.
4. Upload the Markdown files from `3 - Claude Code conversations/` too, so Claude in the project
   can read the history. (The conversations themselves cannot be recreated as chats.)
5. Start a chat in the project and ask: "Read the knowledge files and tell me where we left off."
6. Tick each step in the pack's checklist (`checklist.md`). Keep the local folder until you are sure;
   this tool never deletes it.
"""
    (out / "UPLOAD-GUIDE.md").write_text(guide, encoding="utf-8")
    add(out / "UPLOAD-GUIDE.md", "guide")
    check = [f"# Checklist: {name}", "", "- [ ] Project created on claude.ai", "- [ ] Instructions pasted"]
    check += [f"- [ ] Uploaded: {f['file']}" for f in files if f["type"] in ("knowledge", "conversation")]
    (out / "checklist.md").write_text("\n".join(check) + "\n", encoding="utf-8")
    man = {"tool": f"claude-migration {VERSION}", "direction": "Claude Code -> claude.ai",
           "made_at": datetime.now().astimezone().isoformat(timespec="seconds"), "source_dir": str(src),
           "name": name, "files": files, "skipped": skipped, "warnings": warnings,
           "sessions": [{k: s[k] for k in ("session", "title", "first", "last", "messages")} for s in ss]}
    (out / "manifest.json").write_text(json.dumps(man, ensure_ascii=False, indent=1), encoding="utf-8")
    print(f"[3/3] guide, checklist and manifest · {timer(start, 3, 3)}")
    print(f"\nPack ready: {out} ({len(files)} files). Skipped: {len(skipped)}.")
    for s in skipped[:30]:
        print(" - skipped:", s)
    for w in warnings:
        print(" -", w)


def cmd_verify_pack(a):
    out = Path(a.pack).expanduser().resolve()
    m = json.loads((out / "manifest.json").read_text(encoding="utf-8"))
    fails = [f"Missing: {f['file']}" for f in m["files"] if not (out / f["file"]).exists()]
    fails += [f"Checksum differs: {f['file']}" for f in m["files"]
              if (out / f["file"]).exists() and md5(out / f["file"]) != f["md5"]]
    print("VERIFIED, no failures." if not fails else f"{len(fails)} failures:")
    for f in fails:
        print(" -", f)
    if not fails:
        sk = m.get("skipped") or []
        print("\nThe pack is complete. Once you have uploaded it and checked the new project on claude.ai,")
        print(f"the Claude Code side ({m.get('source_dir')}) is safe to delete if you no longer want it there.")
        if sk:
            print(f"Careful: {len(sk)} item(s) were left out of the pack (code, large or secret-looking files);")
            print("they exist only in that folder. Keep it, or copy them elsewhere, before deleting.")
        print("Deleting is your decision: this tool never deletes anything.")
    sys.exit(0 if not fails else 1)


# ------------------------------------------------------------------ main
def main():
    root_default = CFG.get("root") or str(Path.cwd())
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--version", action="version", version=VERSION)
    sp = ap.add_subparsers(dest="cmd", required=True)
    p = sp.add_parser("list"); p.add_argument("--export", required=True); p.add_argument("--root", default=root_default)
    p.add_argument("--groups", help='JSON {"Group": [conversation uuids]} from the claude.ai sidebar')
    p.add_argument("--json", action="store_true")
    p = sp.add_parser("conversations"); p.add_argument("--export", required=True)
    p.add_argument("--root", default=root_default); p.add_argument("--project"); p.add_argument("--search")
    p.add_argument("--no-project", action="store_true")
    p = sp.add_parser("extract"); p.add_argument("--export", required=True); p.add_argument("--dest", required=True)
    p.add_argument("--project"); p.add_argument("--conversations", help="comma-separated uuids")
    p.add_argument("--name", help="project name when there is no claude.ai project")
    p.add_argument("--group", help="claude.ai sidebar group / Claude Code section")
    p.add_argument("--user-name"); p.add_argument("--root", default=root_default)
    p = sp.add_parser("find-generated"); p.add_argument("--dest", required=True); p.add_argument("--root", default=root_default)
    p = sp.add_parser("register"); p.add_argument("--dest", required=True); p.add_argument("--id")
    p.add_argument("--file"); p.add_argument("--type", default="fetched separately")
    p.add_argument("--ignore", action="store_true"); p.add_argument("--reason"); p.add_argument("--warning")
    p = sp.add_parser("verify"); p.add_argument("--dest", required=True)
    p = sp.add_parser("report"); p.add_argument("--dests", nargs="+", required=True); p.add_argument("--out", required=True)
    p.add_argument("--title", default="Migration report: claude.ai → Claude Code")
    p.add_argument("--also-safe", nargs="*", help="links of conversations migrated earlier and still up to date")
    p = sp.add_parser("sessions"); p.add_argument("--project-dir", required=True)
    p = sp.add_parser("pack"); p.add_argument("--project-dir", required=True); p.add_argument("--out", required=True)
    p.add_argument("--name"); p.add_argument("--files", help="comma-separated paths relative to the project (default: all docs and text)")
    p.add_argument("--sessions", help="comma-separated session ids (default: all)")
    p.add_argument("--max-file-mb", type=float, default=30.0); p.add_argument("--user-name")
    p = sp.add_parser("verify-pack"); p.add_argument("--pack", required=True)
    a = ap.parse_args()
    {"list": cmd_list, "conversations": cmd_conversations, "extract": cmd_extract,
     "find-generated": cmd_find_generated, "register": cmd_register, "verify": cmd_verify,
     "report": cmd_report, "sessions": cmd_sessions, "pack": cmd_pack, "verify-pack": cmd_verify_pack}[a.cmd](a)


if __name__ == "__main__":
    main()
