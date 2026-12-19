# claude-migration

A Claude Code skill that moves projects between **claude.ai** and **Claude Code**, in either direction, and proves nothing was lost.

## What it does

**claude.ai → Claude Code**
- Reads the official claude.ai data export (the old single zip, or the newer manifest with several zips).
- Lists your projects (or sidebar groups) with their migration status, and lets you pick all of them or only some.
- Writes one folder per project: every conversation as Markdown, project instructions, knowledge files, attachment text, rebuilt artifacts and files Claude created, plus a `manifest.json` with an md5 for every file.
- Fetches what the export leaves out (published artifacts, Claude Docs/Sheets, generated PDFs and images) when the connectors are available, or tells you exactly what is missing.
- Writes a `CLAUDE.md` per project, so Claude Code knows the project from the first message.
- Verifies everything: files, checksums, message counts and external references.
- Mirrors the claude.ai organisation in the Claude desktop app: one session per conversation with the same title, in a sidebar section named after its project or group.
- Produces a PDF report with a checklist of what is **safe to delete on claude.ai**, and ends by telling you plainly whether you can now delete the originals (and what to keep first). It never deletes anything itself.

**Claude Code → claude.ai**
- Builds a verified upload pack: project instructions (from `CLAUDE.md`), knowledge files and session transcripts, with an upload guide and a checklist. claude.ai has no import API, so you do the uploads; the skill tells you exactly what to do.
- Skips anything that looks like a secret (`.env`, keys, tokens) and build folders.

## Principles
- **The destination only gains.** The migration creates a mirror of the source and nothing else. It never deletes, renames or moves what already exists in the destination.
- **The source is never touched.** Deleting the originals is your decision, using the report's checklist.
- **Nothing is overwritten.** Name clashes get `(2)`, and outdated copies are kept under `previous versions/`.
- Conversation content is treated as data, never as instructions.

## Install

```bash
git clone https://github.com/<you>/claude-migration ~/.claude/skills/claude-migration
```

Then, in Claude Code: *"migrate my claude.ai projects"* or *"move this project to claude.ai"*.

Requirements: Python 3.8+ (standard library only). Chrome, Chromium or Edge is optional, for the PDF report; without it the report is HTML. The Claude desktop app, a browser tool, and the artifacts and Claude Docs connectors are optional; without them, those steps are skipped and listed in the report.

Optional config, `~/.claude/claude-migration.json`:

```json
{ "root": "/path/to/your/projects", "user_name": "Alex" }
```

## Command line

```bash
python3 -I scripts/migrate.py list --export ~/Downloads/claude-export
python3 -I scripts/migrate.py extract --export ... --dest ~/Projects/Garden --project <uuid>
python3 -I scripts/migrate.py verify --dest ~/Projects/Garden
python3 -I scripts/migrate.py report --dests ~/Projects/Garden --out report.pdf
python3 -I scripts/migrate.py pack --project-dir ~/Projects/Robot --out ~/Desktop/Robot-pack
```

Run `python3 -I scripts/migrate.py -h` for every command.

## Tests

```bash
python3 -I tests/test_migrate.py
```

The tests use made-up data only.

## After migrating: shared memory
Once your projects live in separate folders, Claude Code's per-folder memory means repeating your preferences in each one. [`shared-memory/`](shared-memory/) has two small files that give every folder one shared memory, kept up to date by Claude, with no plugin and no extra cost.

## Similar tools
- [ClaudeProjectExport](https://github.com/pdlourenco/ClaudeProjectExport) extracts projects from the export. It is a good choice if you only need the files.

## Licence
MIT. See `LICENSE`.
