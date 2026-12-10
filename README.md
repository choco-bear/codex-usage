# codex-usage

A local, account-independent Codex usage report for Ubuntu. Shows tokens,
session counts, cache hit rate, and estimated share of a Pro week by model.
English output, no network calls, no API key,
no third-party Python packages.

## Requirements

- Ubuntu with Python 3.9+, Git, and system timezone data (`tzdata`).
- Retained Codex JSONL session logs. The tool cannot recover deleted logs.

Install missing prerequisites with:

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
codex-usage --week --project .        # This week for the current directory
codex-usage --day --json              # Machine-readable report
codex-usage --tz America/New_York     # Change calendar boundaries
codex-usage --timings                 # Runtime/cache statistics on stderr
```

`--daily` and `--weekly` are aliases for `--day` and `--week`. Choose only one
period option. The default timezone is `Asia/Seoul`. Current periods include
only records up to the start of the command; JSON exposes an exclusive period end.

### Filtering by project

Use `--project PATH` to include sessions whose recorded starting directory is
`PATH` or one of its subdirectories. Relative paths are interpreted from the
current directory. Sessions without a recorded working directory are excluded
when the filter is active.

Windows drive paths such as `C:\Users\me\my-project` also match their WSL
counterparts, such as `/mnt/c/Users/me/my-project`. The text report displays the
filter path, and JSON includes it in the `project` field when the filter is active.

### Sorting models

By default, models appear in descending order of estimated cost (`Est. Pro week`).
Use `--sort` with any of `cost`, `model`, `new`, `active`, `input`, `cached-input`,
`cache-hit`, `output`, or `total`. Numeric columns default to highest first and
model names default to alphabetical order. Append `:asc` or `:desc` to change direction.

```bash
codex-usage --sort total                 # Most total tokens first
codex-usage --sort cache-hit:asc         # Lowest cache hit rate first
codex-usage --sort active,cost           # Most active sessions first, then highest cost
```

Comma-separated keys and repeated `--sort` options are applied from left to right.
Missing values sort last in either direction. Model names break any remaining ties
alphabetically. The order applies to each model list in text, verbose, and JSON reports.

## Log locations

On Ubuntu, the standard log locations are `~/.codex` and `$CODEX_HOME` (if set).
The tool combines existing roots and reads `sessions/` and `archived_sessions/`
below each root.

For custom locations or an explicit set of directories, pass one or more
`--root` options. Explicit roots replace automatic discovery:

```bash
codex-usage --root "$HOME/.codex" --root /path/to/another/.codex
```

## What the numbers mean

- **New:** unique conversation/thread IDs created in the period, attributed to
  their first recorded model. Subagents have their own IDs.
- **Active:** unique IDs with execution records in the period. Changing models
  can place one ID in multiple model rows; the overall session count is deduplicated.
- Reopening the same conversation in the UI does not count as a new session.
- Total tokens are input plus output. Cached input is already part of input;
  reasoning tokens are already part of output. Do not add these twice.
- **Cache hit** is the percentage of input tokens served from cache. Each total
  uses the summed cached and input counts. It shows `N/A` when there is no input.
- **Est. Pro week** compares the selected period's usage with one week on the
  $200/month ChatGPT Pro plan. The report assumes a weekly API-equivalent value
  of **$1,095**. This is an unofficial estimate. The default report compares the
  current month to one week and can exceed 100%. Use `--week` for just the
  current Monday–Sunday period.
- By default, totals combine conversations and subagents and exclude automatic
  review/internal sessions. `--verbose` adds separate tables for selected categories.
- Usage comes from retained local logs, not account billing or subscription quotas.
  Other devices and missing/deleted logs are not represented.

Per-response usage records are preferred; older logs use cumulative counter deltas.
Duplicate response IDs and identifiable inherited fork history are excluded.
Compressed logs and ambiguous older forks are reported as collection limitations.
The parser depends on Codex's local log format; future format changes may require updates.

The estimate prices uncached input (`input − cached input`), cached input, and
output separately for each model, then divides their combined cost by $1,095
and multiplies by 100. For example, 100 million cached GPT-6.2 Sol input
tokens at $0.10 per million cost $10 in API terms, or **0.91%** of one Pro week.
The built-in rates use Standard speed and short context as of December 9, 2026.
Speed, long-context, and cache-write price adjustments are excluded.
[OpenAI API pricing](https://developers.openai.com/api/docs/pricing)

If a model with recorded usage has no built-in rate, the full estimate is
`N/A` and the report identifies the missing rate. JSON uses
`cache_hit_percent` and `estimated_pro_week_percent`, with `null` for
unavailable values. A partial total includes `priced_models_pro_week_percent`.
For the account's measured usage and reset time, see Settings → Usage in Codex.
[OpenAI usage guidance](https://help.openai.com/en/articles/20001516-managing-usage-with-gpt-6-astra-in-work-and-codex)

## Cache and performance

Sanitized metadata/counters are cached in
`${XDG_CACHE_HOME:-~/.cache}/codex-usage/index-v1.sqlite3` by default.
`CODEX_USAGE_CACHE_DIR` overrides the cache directory. Prompts and tool output are
not stored in this cache. The cache contains local paths, recorded working
directories, and session identifiers. It is not part of this repository.
Older cache entries are refreshed automatically to pick up working directories.

Unchanged files are reused; appended files are read from their previous boundary.
An initial scan takes longer than subsequent runs. Runtime depends on log size
and filesystem speed. Keep the cache on a fast local filesystem for best performance.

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
or install local edits directly with `python3 install.py`. `--version` prints the
release number, for example `codex-usage v1.0`. The installer records the source
commit separately in the `revision` field of `installation.json`.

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

For a new release, set `VERSION` in `codex_usage.py` to the new number (for
example, `v1.1`) and tag the release commit with the same name. Commits between
releases keep the current version number.

## Uninstall

For the default installation:

```bash
rm "$HOME/.local/bin/codex-usage"
rm "$HOME/.local/share/codex-usage/codex-usage.py"
rm "$HOME/.local/share/codex-usage/installation.json"
rmdir "$HOME/.local/share/codex-usage"
```

The repository, original Codex logs, and usage cache are retained.
