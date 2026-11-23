# Workspace: a real folder as the agent's files

By default the files an agent writes live in its checkpointed state, not on your disk. Give it a `workspace` and the
built-in file tools (`ls`, `read_file`, `write_file`, `edit_file`, `glob`, `grep`) work on a folder instead:

```toml
workspace = "work"          # relative to the agent file's folder
```

or, with options:

```toml
[workspace]
path = "work"
read_only = false           # true: nothing in it is ever written
protect = [".git"]          # paths or globs never written ("secrets/**", "*.lock")
max_file_bytes = 2000000    # larger files are neither read nor written
allow_git = false           # true: the agent may write .git (off: never, whatever protect says)
```

In Python: `Agent(name=..., prompt=..., workspace="work")`, or `workspace={"path": "work", "read_only": True}`.
Unset, nothing changes.

## Paths

The agent sees virtual paths: `/src/app.py` is `<folder>/src/app.py`. The real location of the folder never appears in
what the model sees. Skills, knowledge and memory keep their read-only mounts (`/skills/<n>/`, `/knowledge/<n>/`,
`/memory/<n>/`) on top. What deepagents offloads (big tool results, old history) goes to `/.adk_scratch/`, which lives
in the run's state, never in the folder.

## Safety rules

Every path the tools touch is checked as hostile, because a sandbox (or the agent itself) can write the folder:

| Rule | What it stops |
|---|---|
| no `..`, `~`, NUL, drive letter or `//server` path | leaving the folder by name |
| every component is `lstat`-ed; a symlink or a Windows reparse point (junction, mount point) anywhere on the path is refused, never followed | `leak.txt -> ~/.ssh/id_rsa`, a linked or junctioned folder |
| links are left out of `ls`, `glob` and `grep` results | reading a link's target through a search |
| the resolved path must still be inside the folder | anything the checks above missed |
| `max_file_bytes` on reads and writes | filling the context or the disk |
| `protect` and `read_only` on writes, edits, deletes and uploads | planting git hooks or config that host tools would obey |
| names are compared the way the filesystem compares them: per component, trailing dots and spaces dropped and case folded on Windows and macOS; with the folder known, the target's real path (8.3 short names expanded) is compared with each protected entry's real path | `.GIT/config`, `.git./config`, `.git /x`, `GIT~1/config` reaching the real `.git` |
| a `.git` component is never written unless `allow_git` | a `protect` list that forgot it |
| `:` in a name and reserved device names (`CON`, `NUL`, `COM1`, `LPT1`...) are refused, for reads too | alternate data streams (`a.txt:evil`) and devices |
| the folder itself must exist, be a folder, and not be a link | a workspace that is really somewhere else |

Check-then-open is not atomic: something that races the agent inside the folder could swap a component between the
check and the open. Run untrusted code in a [sandbox](sandbox.md), never beside the agent.

## For host code

`adk.workspace` exposes the same checks for a host's own tools: `check(root, path)`, `read_bytes`, `write_bytes`,
`list_dir`, `protected`, and `WorkspaceBackend` (deepagents' `FilesystemBackend` with the checks). A refusal is a
`PathRefused` (a `PermissionError`).
