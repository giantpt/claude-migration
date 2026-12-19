# My instructions for Claude Code (read in every folder)

<!-- Copy this file to ~/.claude/CLAUDE.md (or merge it into the one you have).
     Change the path on the @ line to where you keep shared-memory.md. -->

## Shared memory: I don't want to repeat myself
Claude Code's automatic memory is kept per folder, so what I tell you in one project is lost in the others. That's why there is a **shared memory** for every folder, loaded here:

@~/claude-memory/shared-memory.md

Rules for keeping it (no need to ask me each time):
1. **Write it down straight away.** Whenever I state a preference, correct the way you work, give a general permission or repeat a request I already made, record it right then, without asking:
   - if it applies to every project → `~/claude-memory/shared-memory.md`, in the right section, with the date;
   - if it only applies to one project → in that project's `CLAUDE.md`.
   Then tell me in one line: "Noted: …".
2. **Check before acting.** Before proposing or doing something, see whether the shared memory or the project's `CLAUDE.md` already answers it. Never ask again what is already written there.
3. **Project status.** At the end of a work session in a project, update the **"Current status and next steps"** section of that project's `CLAUDE.md` (date, what got done, what is left, pending decisions), so the next session picks up without explanations.
4. **Keep it clean.** One rule per line, no duplicates. If a new rule contradicts an old one, replace the old one and tell me. Never store passwords, keys, codes or payment details.
5. The per-folder automatic memory still exists for things that belong to that folder only. Anything shared moves to the shared memory.
