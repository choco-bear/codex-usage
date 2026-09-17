# codex-usage

A local, account-independent Codex usage report for Linux and WSL. Shows tokens
and unique session counts by model. English output, no network calls, no API key,
no third-party Python packages.

## Requirements

- Linux or WSL, Python 3.9+, Git, and system timezone data (`tzdata`).
- Retained Codex JSONL session logs. The tool cannot recover deleted logs.

On Ubuntu/WSL, install missing prerequisites with:

```bash
sudo apt update
sudo apt install python3 git tzdata
```

## Install from a clone

Choose any parent directory for your clone. Replace `<repository-url>` with the
URL or local path of this Git repository:

```bash
git clone <repository-url> codex-usage
cd codex-usage
python3 install.py
```

The installer copies the script to `~/.local/share/codex-usage/codex-usage.py`
and links `~/.local/bin/codex-usage` to it. No sudo or pip is needed for installation.
It replaces an existing command at that path when reinstalling. Existing logs
and usage caches are preserved. The clone can be moved without breaking the command.

If `~/.local/bin` is not already on your PATH, run:

```bash
export PATH="$HOME/.local/bin:$PATH"
```

Add that same line to `~/.bashrc` (or `~/.zshrc`) to keep it in new shells.
Then verify:

```bash
codex-usage --help
codex-usage
```

For a different installation directory: `python3 install.py --prefix /your/prefix`.
Its `bin` directory must be on PATH. Use the same prefix when updating.

## Usage

```bash
codex-usage                           # Current month: conversations + subagents
codex-usage -v                        # Combined, conversations, then subagents
codex-usage --scope user              # Conversations only
codex-usage --scope subagent          # Subagents only
codex-usage --scope all -v            # Also include internal/automatic reviews
codex-usage --day                     # Today
codex-usage --day 2026-09-14           # A specific day
codex-usage --week                    # This week, Monday through Sunday
codex-usage --week 2026-09-07 -v       # Week containing this date
codex-usage --month 2026-08            # A specific month
codex-usage --week --scope user       # Options can be combined
codex-usage --day --json              # Machine-readable report
codex-usage --tz America/New_York     # Change calendar boundaries
codex-usage --timings                 # Runtime/cache statistics on stderr
```

`--daily` and `--weekly` are aliases for `--day` and `--week`. Choose only one
period option. The default timezone is `Asia/Seoul`. Current periods include
only records up to the start of the command; JSON exposes an exclusive period end.

## Log locations

By default, the tool combines existing directories at:

- `~/.codex` inside Linux/WSL;
- `$CODEX_HOME`, if set;
- `/mnt/c/Users/*/.codex` for readable Windows profiles on the usual WSL C: mount.

It reads `sessions/` and `archived_sessions/` below each root. Windows usernames
are discovered rather than hardcoded. This may include multiple readable Windows
profiles. For a specific profile, a different mount, or a custom location, pass
one or more explicit roots. Explicit roots replace automatic discovery:

```bash
codex-usage --root "$HOME/.codex" --root /mnt/c/Users/YOUR_NAME/.codex
```

## What the numbers mean

- **New:** unique conversation/thread IDs created in the period, attributed to
  their first recorded model. Subagents have their own IDs.
- **Active:** unique IDs with execution records in the period. Changing models
  can place one ID in multiple model rows; the overall session count is deduplicated.
- Reopening the same conversation in the UI does not count as a new session.
- Total tokens are input plus output. Cached input is already part of input;
  reasoning tokens are already part of output. Do not add these twice.
- By default, totals combine conversations and subagents and exclude automatic
  review/internal sessions. `--verbose` adds separate tables for selected categories.
- Usage comes from retained local logs, not account billing or subscription quotas.
  Other devices and missing/deleted logs are not represented.

Per-response usage records are preferred; older logs use cumulative counter deltas.
Duplicate response IDs and identifiable inherited fork history are excluded.
Compressed logs and ambiguous older forks are reported as collection limitations.
The parser depends on Codex's local log format; future format changes may require updates.

## Cache and performance

Sanitized metadata/counters are cached in
`${XDG_CACHE_HOME:-~/.cache}/codex-usage/index-v1.sqlite3` by default.
`CODEX_USAGE_CACHE_DIR` overrides the cache directory. Prompts and tool output are
not stored in this cache. The cache contains local paths and session identifiers;
it is not part of this repository.

Unchanged files are reused; appended files are read from their previous boundary.
An initial scan takes longer than subsequent runs. Runtime depends on log size
and filesystem speed. Keep the cache on the Linux filesystem for WSL performance.

```bash
codex-usage --rebuild-cache            # Force a full scan and replace cached entries
codex-usage --no-cache                 # Full scan without reading/writing cache
```

Truncated/replaced files are reread. If you manually edit the interior of an old
log while also appending to it, use `--rebuild-cache` to ensure a fresh scan.

## Update

From any directory:

```bash
codex-usage --update
codex-usage --version
```

The installer remembers the clone location and installation prefix in
`~/.local/share/codex-usage/installation.json`. `--update` pulls the current
branch's configured upstream with `git pull --ff-only`, then reinstalls using
the same prefix. With no remote configured, it reinstalls the local checkout.
It does not choose or create a remote automatically.

Uncommitted changes, a detached HEAD, or a remote without a tracking branch stop
the update with an explanation. Diverged histories and failed pulls stop before
installation; no reset or automatic merge is performed. Commit/stash edits first,
or install local edits directly with `python3 install.py`. `--version` reports the
installed commit, with `-dirty` if local changes were present when installed.

If the clone was moved, run `python3 install.py` in its new location to refresh
the remembered path. The installed command itself keeps working after a move.

For a manual update, change into your existing clone (wherever you placed it),
then run:

```bash
git pull --ff-only
python3 install.py
```

For local edits, run `python3 install.py` after changing the source. The installed
copy does not automatically change when the clone changes. A remote must be
configured before `git pull` can be used.

## Development and tests

```bash
python3 codex_usage.py --help
python3 -m unittest discover -s tests -v
```

Tests use synthetic logs in temporary directories, including period boundaries,
token accounting, caching, and installation. No real session logs are required.

## Uninstall

For the default installation:

```bash
rm "$HOME/.local/bin/codex-usage"
rm "$HOME/.local/share/codex-usage/codex-usage.py"
rm "$HOME/.local/share/codex-usage/installation.json"
rmdir "$HOME/.local/share/codex-usage"
```

The repository, original Codex logs, and usage cache are retained.
