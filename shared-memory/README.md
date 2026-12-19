# Shared memory for Claude Code

**The problem.** Claude Code's automatic memory is stored per folder. Tell it "I have Xcode, never ask" in one project, open another project, and it asks again. After migrating many claude.ai projects into separate folders, you end up repeating the same preferences everywhere.

**The fix.** Two plain text files:

| File | Goes to | What it does |
|---|---|---|
| [`CLAUDE.md`](CLAUDE.md) | `~/.claude/CLAUDE.md` | Read by Claude Code at the start of every session, in any folder. It loads the shared memory and tells Claude how to keep it up to date. |
| [`shared-memory.md`](shared-memory.md) | any folder you like, e.g. `~/claude-memory/` | Your preferences, one line each, with dates. Claude adds to it as you work. |

## Install

```bash
mkdir -p ~/claude-memory
cp shared-memory.md ~/claude-memory/
cp CLAUDE.md ~/.claude/CLAUDE.md   # or paste its contents into the one you already have
```

If you keep the memory somewhere else, change the `@~/claude-memory/shared-memory.md` line in `CLAUDE.md`. Then open a new session in any folder and ask something you told it before.

## Why not an automatic memory plugin?
Plugins such as claude-mem capture every tool call and summarise it with an extra model call. That costs tokens or plan allowance, runs a background service, and stores full transcripts. Here Claude writes only what you actually asked for, into a file you can read and edit, at no extra cost and with nothing running in the background.

## Limits
- The memory is only as good as what Claude writes down. Read the file now and then and fix it.
- If the file lives on an external disk that isn't connected, the rules still load but the list doesn't.
