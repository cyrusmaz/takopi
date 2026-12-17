---
name: sinan-config
description: "Read or change sinan's saved Builder and Reviewer runtime, model, and effort bindings, or refresh the available-models catalogue from installed CLIs. Use for 'sinan-config', 'show the loop models', 'update available models', 'refresh models', or requests to change a role's model or effort; repository discovery belongs to sinan-setup."
---

# Configure loop roles

Use `.sinan/bin/sinan-config` in the host checkout; it reads
`.sinan/bindings.md` before changing any settings. With no requested change,
show its `get` output; an unbound role is unbound, never an inferred default.
The settings belong to this repository, not the orchestrator's current model.

```bash
.sinan/bin/sinan-config get
.sinan/bin/sinan-config get reviewer
.sinan/bin/sinan-config set reviewer effort xhigh
.sinan/bin/sinan-config set builder effort high reviewer effort xhigh
.sinan/bin/sinan-config set reviewer runtime codex model <exact-id> effort high
.sinan/bin/sinan-config refresh-models [--dry-run] [--probe-claude]
```

Use `--repo <checkout>` before the subcommand when targeting another checkout.
Only supply fields the user requested; changing a runtime may also require an
explicit model and effort. When the user asks to browse or pick models, check
installed CLIs (`claude`, `codex`, `agy`) and read `.sinan/models.md` first if
present (else the bundled `models.md` beside `sinan-setup`, or discover exact
IDs and supported efforts from the installed runtime's catalogue when needed),
then present the resulting choices as **numbered presets** (plus a custom
option) showing each role's runtime, exact model ID, and effort level in plain
English. To refresh the host's
available-models table on command without conflicting with `install.sh`, run
`.sinan/bin/sinan-config refresh-models --dry-run` first to preview the diff,
then run without `--dry-run` to write `.sinan/models.md` (pass `--probe-claude`
when the user also wants live Claude alias resolution). If discovery cannot
settle a choice, ask for an exact ID; never invent or silently substitute one.
User-named IDs need not occur in a bundled catalogue.

Before setting, run the same command with `set --dry-run` to validate the
change. Summarize the resulting Builder and Reviewer settings in plain English
before writing — keep internal frontmatter and protocol jargon out of chat, and
show raw `.sinan/bindings.md` or `.claude/agents/` diffs only on request. The
script validates the resulting pair and projects Claude definitions using shared
code; do not edit the bindings or frontmatter by hand. Resolve a rejected pair
with the user rather than silently raising reviewer effort. If the script
reports that model strength is not ordered, an explicit user selection of both
roles (picking a numbered preset or naming both roles) is cross-vendor approval
with no second confirmation turn; otherwise show the exact pair and obtain
approval before writing. Retaining an existing model pair requires no renewed
approval. An explicit requested edit otherwise authorizes writing it without
another confirmation. Unknown model availability is left to sinan-run's
preflight.

After writing, report both saved Builder and Reviewer settings and the changed
files in plain English. Commit only
the configuration changes this request owns, including changed Claude role
definitions; preserve unrelated work already present in those files. If it
cannot be separated safely, leave it uncommitted and explain. Future loop
worktrees need the commit on the loop's base branch; a commit on another
branch still needs landing, and this skill does not authorize merging or
pushing. Existing worktrees retain their own bindings. Restart a native Claude
session when its installed definitions changed; a running loop's selected
roles do not change retroactively.
