#!/usr/bin/env python3
"""Read local Codex logs and print usage. Python 3.9+, no packages/network.

Examples:
  codex-usage
  codex-usage --verbose
  codex-usage --day
  codex-usage --day 2026-09-14
  codex-usage --week
  codex-usage --week 2026-09-07 --verbose
  codex-usage --sort cache-hit:asc,cost
  codex-usage --month 2026-08
  codex-usage --scope user --json
  codex-usage --project . --week
  codex-usage --root /path/to/.codex --month 2026-09
"""
import argparse
import collections
import datetime as dt
import hashlib
import json
import ntpath
import os
from pathlib import Path, PurePosixPath, PureWindowsPath
import posixpath
import re
import sqlite3
import subprocess
import sys
import time
import unicodedata
from zoneinfo import ZoneInfo

VERSION = 'v1.0'
CACHE_RECORD_VERSION = 2
FIELDS = ('input_tokens', 'cached_input_tokens', 'cache_write_input_tokens',
          'output_tokens', 'reasoning_output_tokens', 'total_tokens')
SORT_FIELDS = {
    'cost': 'estimated_pro_week_percent',
    'model': 'model',
    'new': 'new_sessions',
    'active': 'active_sessions',
    'input': 'input_tokens',
    'cached-input': 'cached_input_tokens',
    'cache-hit': 'cache_hit_percent',
    'output': 'output_tokens',
    'total': 'total_tokens',
}
DEFAULT_SORT = ((SORT_FIELDS['cost'], True),)
# Standard short-context USD per million tokens (uncached input, cached input, output).
MODEL_RATES = {
    'gpt-6.2-astra': (8, 0.40, 40),
    'gpt-6.2-sol': (2, 0.10, 10),
    'gpt-6.1-sol': (2, 0.10, 10),
    'gpt-6.1-terra': (1, 0.05, 5),
    'gpt-6-astra': (10, 1, 50),
    'gpt-6-sol': (2, 0.20, 10),
    'gpt-6-luna': (0.10, 0.01, 0.50),
    'gpt-5.6-sol': (5, 0.50, 30),
    'gpt-5.6-terra': (2, 0.20, 12),
    'gpt-5.6-luna': (0.20, 0.02, 1.20),
}
# Assumed API-equivalent value of one week on the $200/month Pro plan.
PRO_WEEK_REFERENCE_USD = 1_095
KINDS = {'user': 'Conversations', 'subagent': 'Subagents', 'internal': 'Automatic reviews / internal'}
HEADER = re.compile(rb'"type"\s*:\s*"(session_meta|turn_context|token_usage_record|event_msg)"')
EVENT = re.compile(rb'"type"\s*:\s*"(token_count|task_started)"')


def timestamp(value):
    try:
        result = dt.datetime.fromisoformat(value.replace('Z', '+00:00'))
        return result if result.tzinfo else result.replace(tzinfo=dt.timezone.utc)
    except (TypeError, ValueError, AttributeError):
        return None


def values(usage):
    usage = usage or {}
    result = {key: int(usage.get(key, 0) or 0) for key in FIELDS}
    if 'total_tokens' not in usage:
        result['total_tokens'] = result['input_tokens'] + result['output_tokens']
    return result


def session_kind(meta):
    source = meta.get('source', {})
    if isinstance(source, dict) and 'subagent' in source:
        sub = source['subagent']
        return 'subagent' if isinstance(sub, dict) and 'thread_spawn' in sub else 'internal'
    if meta.get('thread_source') == 'subagent':
        return 'subagent'
    return 'user'


def absolute_project_path(value):
    """Normalize a recorded path without requiring the directory to exist."""
    if not isinstance(value, str) or not value or '\0' in value:
        return None
    if not value.startswith('/'):
        path = PureWindowsPath(ntpath.normpath(value))
        return path if path.is_absolute() else None
    return PurePosixPath(posixpath.normpath(value))


def project_match_path(path):
    """Compare Windows drive paths in their WSL mount location."""
    if isinstance(path, PureWindowsPath) and re.fullmatch(r'[A-Za-z]:', path.drive):
        path = PurePosixPath('/mnt', path.drive[0].lower(), *path.parts[1:])
    if isinstance(path, PurePosixPath) and re.match(r'^/mnt/[a-z](?:/|$)', str(path)):
        return PurePosixPath(str(path).lower())
    return path


def parse_project_path(value):
    if not value or '\0' in value:
        raise argparse.ArgumentTypeError('invalid project path')
    path = absolute_project_path(value)
    if path is not None:
        return path
    try:
        return absolute_project_path(str(Path(value).expanduser().absolute()))
    except RuntimeError as exc:
        raise argparse.ArgumentTypeError(str(exc)) from exc


def discover(roots):
    found = set()
    unsupported = 0
    for root in roots:
        for folder in ('sessions', 'archived_sessions'):
            # Roots are already canonical. Resolving every file on a Windows
            # mount adds several slow cross-filesystem calls per path.
            for directory, _, names in os.walk(root / folder):
                for name in names:
                    if name.endswith('.jsonl'):
                        found.add(Path(directory) / name)
                    elif '.jsonl.' in name:
                        unsupported += 1
    return sorted(found), unsupported


def read_records(stream, limit, offset=0, line_number=0):
    """Read a bounded snapshot, retaining only metadata and counters."""
    records = []
    errors = 0
    stream.seek(offset)
    while offset < limit:
        line = stream.readline(limit - offset)
        if not line:
            break
        # Writers may still be appending the final JSON record. Retry it next run.
        if not line.endswith(b'\n'):
            break
        ordinal_fallback = line_number
        offset += len(line)
        line_number += 1
        match = HEADER.search(line[:180])
        if not match:
            continue
        kind = match[1].decode()
        if kind == 'event_msg' and not EVENT.search(line[:260]):
            continue
        try:
            obj = json.loads(line)
        except (ValueError, UnicodeError):
            errors += 1
            continue
        payload = obj.get('payload')
        if not isinstance(payload, dict):
            continue
        if kind == 'session_meta':
            allowed = ('id', 'timestamp', 'cwd', 'source', 'thread_source',
                       'forked_from_id', 'subagent_history_start_ordinal')
            payload = {k: payload[k] for k in allowed if k in payload}
        elif kind == 'turn_context':
            payload = {k: payload[k] for k in ('turn_id', 'model') if k in payload}
        elif kind == 'token_usage_record':
            payload = {k: payload[k] for k in ('thread_id', 'turn_id', 'response_id', 'usage') if k in payload}
        elif kind == 'event_msg':
            kind = payload.get('type')
            if kind == 'token_count':
                info = payload.get('info') or {}
                payload = {k: info[k] for k in ('total_token_usage', 'last_token_usage') if k in info}
            elif kind == 'task_started':
                payload = {'turn_id': payload.get('turn_id')}
            else:
                continue
        records.append((kind, obj.get('timestamp'), payload, obj.get('ordinal', ordinal_fallback)))
    return records, offset, line_number, errors


def file_identity(stat):
    return [stat.st_dev, stat.st_ino]


def file_signature(stat):
    return [stat.st_size, stat.st_mtime_ns, stat.st_ctime_ns, *file_identity(stat)]


def fingerprint(stream, offset):
    """Check the beginning and append boundary before reusing a log prefix."""
    stream.seek(0)
    head = stream.read(min(offset, 4096))
    stream.seek(max(0, offset - 4096))
    tail = stream.read(min(offset, 4096))
    return hashlib.sha256(head + tail).hexdigest()


def open_cache(directory):
    directory.mkdir(parents=True, exist_ok=True)
    connection = sqlite3.connect(directory / 'index-v1.sqlite3', timeout=0.2)
    try:
        connection.execute('CREATE TABLE IF NOT EXISTS files (path TEXT PRIMARY KEY, data TEXT NOT NULL)')
    except sqlite3.Error:
        connection.close()
        raise
    return connection


def read_logs(paths, diagnostics, cache_dir=None, rebuild=False, stats=None):
    """Cache sanitized records on Linux; changed append-only logs read only tails.

    Unchanged files use size, nanosecond mtime/ctime and filesystem identity.
    Truncation, replacement, or a changed prefix/boundary triggers a full read.
    --rebuild-cache handles unusual edits inside an otherwise appended log.
    """
    stats = stats if stats is not None else collections.Counter()
    logs = []
    cached = {}
    connection = None
    if cache_dir is not None:
        try:
            connection = open_cache(cache_dir)
            if not rebuild:
                cached = dict(connection.execute('SELECT path, data FROM files'))
        except (OSError, sqlite3.Error):
            diagnostics['cache_unavailable'] += 1
            if connection is not None:
                connection.close()
            connection = None
    try:
        for path in paths:
            key = str(path)
            entry = None
            try:
                stat = path.stat()
                if key in cached:
                    try:
                        candidate = json.loads(cached[key])
                        if (candidate.get('record_version') == CACHE_RECORD_VERSION
                                and candidate.get('signature') and isinstance(candidate.get('records'), list)
                                and isinstance(candidate.get('offset'), int)
                                and isinstance(candidate.get('lines'), int)
                                and isinstance(candidate.get('errors'), int)
                                and isinstance(candidate.get('fingerprint'), str)):
                            entry = candidate
                    except (ValueError, TypeError, AttributeError):
                        pass
                if entry is not None and entry['signature'] == file_signature(stat):
                    stats['cached_files'] += 1
                else:
                    # A large buffer avoids tens of thousands of small reads
                    # across WSL's Windows filesystem boundary on the first run.
                    with path.open('rb', buffering=1024 * 1024) as stream:
                        append = (entry is not None and stat.st_size > entry['signature'][0]
                                  and file_identity(stat) == entry['signature'][3:]
                                  and fingerprint(stream, entry['offset']) == entry['fingerprint'])
                        offset = entry['offset'] if append else 0
                        lines = entry['lines'] if append else 0
                        records, consumed, lines, errors = read_records(stream, stat.st_size, offset, lines)
                        stats['bytes_read'] += consumed - offset
                        if append:
                            records = entry['records'] + records
                            errors += entry['errors']
                        entry = {'record_version': CACHE_RECORD_VERSION,
                                 'signature': file_signature(stat), 'offset': consumed,
                                 'lines': lines, 'errors': errors, 'records': records,
                                 'fingerprint': fingerprint(stream, consumed)}
                        stats['appended_files' if append else 'full_reads'] += 1
                    if connection is not None:
                        try:
                            connection.execute('INSERT OR REPLACE INTO files VALUES (?, ?)',
                                               (key, json.dumps(entry, separators=(',', ':'))))
                        except sqlite3.Error:
                            diagnostics['cache_write_failures'] += 1
                            # Another invocation may be updating the index.
                            # Do not pay a lock timeout again for every file.
                            connection.rollback()
                            connection.close()
                            connection = None
                diagnostics['unreadable_records'] += entry['errors']
                records = [(kind, timestamp(when), payload, ordinal)
                           for kind, when, payload, ordinal in entry['records']]
                meta = next((r[2] for r in records if r[0] == 'session_meta'), None)
                if meta and meta.get('id'):
                    logs.append((meta, records))
                else:
                    diagnostics['files_without_metadata'] += 1
            except OSError:
                diagnostics['unreadable_files'] += 1
        if connection is not None:
            try:
                connection.commit()
            except sqlite3.Error:
                diagnostics['cache_write_failures'] += 1
    finally:
        if connection is not None:
            connection.close()
    return logs


def cache_hit_percent(usage):
    if usage['input_tokens']:
        return 100 * usage['cached_input_tokens'] / usage['input_tokens']
    return None


def estimated_pro_week_percent(model, usage):
    if not any(usage.values()):
        return 0.0
    if model not in MODEL_RATES:
        return None
    input_rate, cached_rate, output_rate = MODEL_RATES[model]
    cached = usage['cached_input_tokens']
    fresh = usage['input_tokens'] - cached
    cost_usd = (fresh * input_rate + cached * cached_rate
                + usage['output_tokens'] * output_rate) / 1_000_000
    return 100 * cost_usd / PRO_WEEK_REFERENCE_USD


def parse_sort_keys(spec):
    keys = []
    for term in spec.split(','):
        name, separator, direction = term.strip().partition(':')
        if name not in SORT_FIELDS:
            raise argparse.ArgumentTypeError(f"unknown sort key {name!r} (choose from {', '.join(SORT_FIELDS)})")
        if separator and direction not in ('asc', 'desc'):
            raise argparse.ArgumentTypeError(f"invalid direction {direction!r} for {name!r} (use asc or desc)")
        descending = direction == 'desc' if separator else name != 'model'
        keys.append((SORT_FIELDS[name], descending))
    return keys


def summarize_models(rows, sort_keys=DEFAULT_SORT):
    models = []
    for model, row in rows:
        usage = values(row['usage'])
        models.append({'model': model, 'new_sessions': len(row['new']), 'active_sessions': len(row['active']),
                       **usage, 'cache_hit_percent': cache_hit_percent(usage),
                       'estimated_pro_week_percent': estimated_pro_week_percent(model, usage)})
    models.sort(key=lambda row: row['model'])
    totals = {key: sum(row[key] for row in models) for key in FIELDS}
    totals['cache_hit_percent'] = cache_hit_percent(totals)
    estimates = [row['estimated_pro_week_percent'] for row in models]
    if None in estimates:
        totals['estimated_pro_week_percent'] = None
        totals['priced_models_pro_week_percent'] = sum(value for value in estimates if value is not None)
    else:
        totals['estimated_pro_week_percent'] = sum(estimates)
    # Stable sorts preserve lower-priority keys and the final alphabetical tie-break.
    for field, descending in reversed(sort_keys):
        if descending:
            models.sort(key=lambda row: (row[field] is not None, row[field]), reverse=True)
        else:
            models.sort(key=lambda row: (row[field] is None, row[field]))
    return models, totals


def aggregate(logs, start, end, as_of, scope='combined', verbose=False, sort_keys=DEFAULT_SORT, *, project=None):
    sessions = {}
    contexts = {}
    modern_turns = set()
    diagnostics = collections.Counter()
    for meta, records in logs:
        owner = meta['id']
        created = timestamp(meta.get('timestamp'))
        if owner not in sessions:
            sessions[owner] = {'created': created, 'kind': session_kind(meta), 'initial': None}
        elif created and (not sessions[owner]['created'] or created < sessions[owner]['created']):
            sessions[owner]['created'] = created
        boundary = meta.get('subagent_history_start_ordinal', -1) if meta.get('forked_from_id') else -1
        for kind, when, payload, ordinal in records:
            if kind == 'turn_context' and payload.get('turn_id'):
                contexts[payload['turn_id']] = payload.get('model') or 'unknown'
                if ordinal > boundary and when:
                    old = sessions[owner]['initial']
                    if old is None or when < old[0]:
                        sessions[owner]['initial'] = (when, payload.get('model') or 'unknown')
            elif kind == 'token_usage_record':
                modern_turns.add((payload.get('thread_id', owner), payload.get('turn_id')))

    def in_period(when):
        return when is not None and start <= when < end and when <= as_of

    included = ('user', 'subagent') if scope == 'combined' else tuple(KINDS) if scope == 'all' else (scope,)
    selected = {sid for sid, info in sessions.items() if info['kind'] in included}
    if project is not None:
        project = project_match_path(project)
        project_sessions = {meta['id'] for meta, _ in logs
                            if (cwd := absolute_project_path(meta.get('cwd'))) is not None
                            and project_match_path(cwd).is_relative_to(project)}
        selected.intersection_update(project_sessions)
    rows = collections.defaultdict(lambda: {'usage': collections.Counter(), 'active': set(), 'new': set()})
    active_by_kind = collections.defaultdict(set)
    new_by_kind = collections.defaultdict(set)
    seen = set()
    methods = collections.Counter()

    def activity(owner, model):
        if owner in selected:
            kind = sessions[owner]['kind']
            rows[(kind, model)]['active'].add(owner)
            active_by_kind[kind].add(owner)

    def add(owner, model, when, usage, key, method):
        if key in seen:
            diagnostics['duplicate_usage_records'] += 1
            return
        seen.add(key)
        if owner in selected and in_period(when):
            activity(owner, model)
            rows[(sessions[owner]['kind'], model)]['usage'].update(usage)
            methods[method] += 1

    for owner in selected:
        info = sessions[owner]
        if in_period(info['created']):
            model = info['initial'][1] if info['initial'] else 'unknown'
            rows[(info['kind'], model)]['new'].add(owner)
            new_by_kind[info['kind']].add(owner)

    for meta, records in logs:
        owner = meta['id']
        boundary = meta.get('subagent_history_start_ordinal', -1) if meta.get('forked_from_id') else -1
        current_turn = None
        previous = None
        has_boundary = 'subagent_history_start_ordinal' in meta
        # Old forks without an explicit history boundary cannot be safely counted
        # from timestamp-rewritten legacy events. Modern response records remain usable.
        unsafe_legacy_fork = bool(meta.get('forked_from_id')) and not has_boundary
        for kind, when, payload, ordinal in records:
            inherited = ordinal <= boundary
            if kind in ('task_started', 'turn_context'):
                current_turn = payload.get('turn_id') or current_turn
                if not inherited and not unsafe_legacy_fork and in_period(when):
                    activity(owner, contexts.get(current_turn, 'unknown'))
            elif kind == 'token_usage_record':
                actual_owner = payload.get('thread_id', owner)
                if actual_owner != owner:
                    diagnostics['inherited_response_records'] += 1
                    continue
                usage = values(payload.get('usage'))
                model = contexts.get(payload.get('turn_id'), 'unknown')
                response_id = payload.get('response_id')
                key = ('response', response_id) if response_id else (
                    'response_fallback', owner, payload.get('turn_id'), when, tuple(usage.values()))
                add(owner, model, when, usage, key, 'response_records')
            elif kind == 'token_count' and payload.get('total_token_usage'):
                total = values(payload['total_token_usage'])
                last = values(payload.get('last_token_usage'))
                before = previous
                previous = total
                if inherited or (owner, current_turn) in modern_turns:
                    continue
                if unsafe_legacy_fork:
                    if in_period(when):
                        diagnostics['ambiguous_fork_counters_skipped'] += 1
                    continue
                if total == before:
                    continue
                if before and all(total[k] >= before[k] for k in FIELDS):
                    usage = {k: total[k] - before[k] for k in FIELDS}
                else:
                    usage = last
                    if before is None and total != last and in_period(when):
                        diagnostics['missing_legacy_baselines'] += 1
                if not usage['total_tokens']:
                    continue
                key = ('legacy', owner, current_turn, tuple(total.values()))
                add(owner, contexts.get(current_turn, 'unknown'), when, usage, key, 'legacy_counters')

    combined_rows = collections.defaultdict(lambda: {'usage': collections.Counter(), 'active': set(), 'new': set()})
    for (_, model), row in rows.items():
        combined_rows[model]['usage'].update(row['usage'])
        combined_rows[model]['active'].update(row['active'])
        combined_rows[model]['new'].update(row['new'])
    output, totals = summarize_models(combined_rows.items(), sort_keys)
    summary = {'new_sessions': len(set().union(*new_by_kind.values())),
               'active_sessions': len(set().union(*active_by_kind.values()))}
    result = {'sessions': summary, 'models': output, 'totals': totals,
              'pro_week_reference_usd': PRO_WEEK_REFERENCE_USD,
              'record_methods': dict(methods), 'diagnostics': dict(diagnostics)}
    if verbose and len(included) > 1:
        result['breakdown'] = []
        for kind in included:
            kind_rows = ((model, row) for (row_kind, model), row in rows.items() if row_kind == kind)
            models, totals = summarize_models(kind_rows, sort_keys)
            result['breakdown'].append({
                'scope': kind,
                'sessions': {'new_sessions': len(new_by_kind[kind]),
                             'active_sessions': len(active_by_kind[kind])},
                'models': models, 'totals': totals})
    return result


def width(text):
    return sum(2 if unicodedata.east_asian_width(c) in 'WF' else 1 for c in text)


def table(headers, rows):
    sizes = [max(width(str(row[i])) for row in [headers] + rows) for i in range(len(headers))]
    for index, row in enumerate([headers] + rows):
        parts = []
        for i, cell in enumerate(row):
            cell = str(cell)
            gap = ' ' * (sizes[i] - width(cell))
            parts.append(cell + gap if i == 0 else gap + cell)
        print('  '.join(parts))
        if index == 0:
            print('  '.join('─' * size for size in sizes))


def format_percent(value):
    if value is None:
        return 'N/A'
    if 0 < value < 0.01:
        return '<0.01%'
    return f'{value:.2f}%'


def display(report):
    labels = {'combined': 'Conversations + subagents', 'all': 'All sessions, including internal reviews', **KINDS}
    label = report.get('period_label', report.get('month', ''))
    print(f"\nCodex local usage | {label} | {report['timezone']}")
    print(f"As of: {report['as_of']}")
    if 'project' in report:
        print(f"Project: {report['project']}")
    for section in [report, *report.get('breakdown', [])]:
        print(f"\n[{labels[section['scope']]}]")
        count = section['sessions']
        print(f"Sessions: {count['new_sessions']} created / {count['active_sessions']} active in this period\n")
        headers = ['Model', 'New', 'Active', 'Input', 'Cached input', 'Cache hit', 'Output', 'Total tokens',
                   'Est. Pro week']
        rows = [[row['model'], row['new_sessions'], row['active_sessions'],
                 f"{row['input_tokens']:,}", f"{row['cached_input_tokens']:,}",
                 format_percent(row['cache_hit_percent']), f"{row['output_tokens']:,}",
                 f"{row['total_tokens']:,}", format_percent(row['estimated_pro_week_percent'])]
                for row in section['models']]
        table(headers, rows)
        totals = section['totals']
        print(f"\nTotal: {totals['total_tokens']:,} tokens"
              f"  (input {totals['input_tokens']:,} + output {totals['output_tokens']:,})")
        print(f"Reasoning tokens within output: {totals['reasoning_output_tokens']:,}")
        estimate = format_percent(totals['estimated_pro_week_percent'])
        if totals['estimated_pro_week_percent'] is None:
            unpriced = ', '.join(row['model'] for row in section['models']
                                if row['estimated_pro_week_percent'] is None)
            subtotal = format_percent(totals['priced_models_pro_week_percent'])
            estimate += f' ({subtotal} for priced models, missing rates for {unpriced})'
        print(f"Cache hit {format_percent(totals['cache_hit_percent'])}  |  Est. Pro week {estimate}")
    print("\nEst. Pro week compares the selected period with one week on the $200/month Pro plan.")
    print(f"The estimate assumes ${report['pro_week_reference_usd']:,} per week at Standard short-context API rates.")
    print('\nNew: unique sessions by their first model. Active: unique sessions used in this period.')
    print('Model changes can place one session in multiple Active rows. Reopening a session is not counted.')
    print('Cached tokens are included in input; reasoning is included in output. Retained local logs only.')
    problems = {k: v for k, v in report['diagnostics'].items() if v and k in (
        'unsupported_compressed_files', 'unreadable_files', 'unreadable_records',
        'files_without_metadata', 'ambiguous_fork_counters_skipped', 'missing_legacy_baselines',
        'cache_unavailable', 'cache_write_failures')}
    if problems:
        print('Collection notes: ' + json.dumps(problems, ensure_ascii=False))


def period_bounds(now, month=None, day=None, week=None):
    """Calendar periods in the selected timezone; weeks run Monday–Sunday."""
    if day is not None or week is not None:
        value = day if day is not None else week
        if value == 'today':
            date = now.date()
        else:
            if not re.fullmatch(r'\d{4}-\d{2}-\d{2}', value):
                raise ValueError('Date must use YYYY-MM-DD format')
            date = dt.date.fromisoformat(value)
        if day is not None:
            kind = 'day'
            last = date + dt.timedelta(days=1)
            label = f'Day: {date.isoformat()}'
        else:
            kind = 'week'
            date -= dt.timedelta(days=date.weekday())
            last = date + dt.timedelta(days=7)
            label = f'Week: {date.isoformat()} to {(last - dt.timedelta(days=1)).isoformat()} (Mon-Sun)'
        start = dt.datetime.combine(date, dt.time(), tzinfo=now.tzinfo)
        end = dt.datetime.combine(last, dt.time(), tzinfo=now.tzinfo)
    else:
        kind = 'month'
        value = month or now.strftime('%Y-%m')
        if not re.fullmatch(r'\d{4}-\d{2}', value):
            raise ValueError('Month must use YYYY-MM format')
        start = dt.datetime.strptime(value, '%Y-%m').replace(tzinfo=now.tzinfo)
        end = (start.replace(day=28) + dt.timedelta(days=4)).replace(day=1)
        label = f'Month: {value}'
    return kind, start, end, label


def default_roots():
    """Discover Linux logs and readable Windows profiles on the usual WSL mount."""
    roots = [str(Path.home() / '.codex'), os.environ.get('CODEX_HOME', '')]
    windows_users = Path('/mnt/c/Users')
    if windows_users.is_dir():
        roots.extend(str(p) for p in windows_users.glob('*/.codex') if p.is_dir())
    return roots


def installation_info():
    path = Path(__file__).resolve().with_name('installation.json')
    if not path.exists():
        return None
    return json.loads(path.read_text())


def update_installation():
    info = installation_info()
    if not info:
        raise ValueError('Installation information is missing. Run python3 install.py from your clone first.')
    repository = Path(info['repository'])
    if not (repository / 'install.py').is_file():
        raise ValueError('The original clone was moved or removed. Run python3 install.py from its new location.')

    def git(*args):
        return subprocess.run(['git', '-C', str(repository), *args], check=True,
                              capture_output=True, text=True).stdout.strip()

    if Path(git('rev-parse', '--show-toplevel')).resolve() != repository.resolve():
        raise ValueError('The recorded source is not the root of a Git repository. Reinstall from your clone.')
    if git('status', '--porcelain'):
        raise ValueError('Source repository has uncommitted changes. Commit or stash them before --update; '
                         'use python3 install.py to install local edits directly.')
    branch = git('branch', '--show-current')
    if not branch:
        raise ValueError('Source repository has a detached HEAD. Check out a branch before --update.')
    if git('remote'):
        upstream = subprocess.run(['git', '-C', str(repository), 'rev-parse',
                                   '--abbrev-ref', '@{upstream}'], capture_output=True, text=True)
        if upstream.returncode:
            raise ValueError('This branch has no upstream. Configure its tracking branch before --update.')
        print(f'Updating {repository} from {upstream.stdout.strip()}...', flush=True)
        subprocess.run(['git', '-C', str(repository), 'pull', '--ff-only'], check=True)
    else:
        print('No Git remote configured; reinstalling the current local checkout.', flush=True)
    subprocess.run([sys.executable, str(repository / 'install.py'), '--prefix', info['prefix']], check=True)
    print('Update complete.')


def main():
    started = time.perf_counter()
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    management = parser.add_mutually_exclusive_group()
    management.add_argument('--update', action='store_true', help='Pull the source branch (fast-forward only) and reinstall')
    management.add_argument('--version', action='store_true', help='Show the release version')
    period = parser.add_mutually_exclusive_group()
    period.add_argument('--month', help='YYYY-MM (default when no period is specified: current month)')
    period.add_argument('--day', '--daily', nargs='?', const='today', metavar='YYYY-MM-DD',
                        help='Daily usage; omit the date for today')
    period.add_argument('--week', '--weekly', nargs='?', const='today', metavar='YYYY-MM-DD',
                        help='Monday-Sunday week containing this date; omit the date for this week')
    parser.add_argument('--tz', default='Asia/Seoul', help='Period-boundary timezone (default: Asia/Seoul)')
    parser.add_argument('--root', action='append', help='Codex data directory; repeat to combine roots instead of auto-detection')
    parser.add_argument('--project', type=parse_project_path, metavar='PATH',
                        help='Include sessions started in this directory or its subdirectories')
    parser.add_argument('--scope', choices=['combined', *KINDS, 'all'], default='combined',
                        help='Default: combined conversations + subagents. all also includes internal reviews')
    parser.add_argument('--sort', type=parse_sort_keys, action='extend', metavar='KEY[:asc|desc][,...]',
                        help=f"Sort by {', '.join(SORT_FIELDS)}. Default is cost:desc (estimated Pro week). "
                             "Numeric keys default to desc and model to asc. List tie-breakers after a comma "
                             "or repeat --sort.")
    parser.add_argument('--json', action='store_true', help='Output JSON')
    parser.add_argument('-v', '--verbose', action='store_true',
                        help='Show combined totals, conversations and subagents separately')
    parser.add_argument('--no-cache', action='store_true', help='Read all logs without using or updating the cache')
    parser.add_argument('--rebuild-cache', action='store_true', help='Rebuild the index from all logs')
    parser.add_argument('--timings', action='store_true', help='Print elapsed time and cache statistics to stderr')
    args = parser.parse_args()
    if args.version:
        print(f'codex-usage {VERSION}')
        return
    if args.update:
        try:
            update_installation()
        except (OSError, ValueError, KeyError, subprocess.CalledProcessError) as exc:
            parser.exit(1, f'Error: {exc}\n')
        return
    try:
        zone = ZoneInfo(args.tz)
        as_of = dt.datetime.now(zone)
        period_kind, start, end, period_label = period_bounds(as_of, args.month, args.day, args.week)
    except (ValueError, KeyError) as exc:
        parser.error(str(exc))
    candidates = args.root or default_roots()
    roots = sorted({Path(p).expanduser().resolve() for p in candidates if p and Path(p).expanduser().is_dir()})
    paths, compressed = discover(roots)
    if not paths:
        parser.error('No local session logs found. Specify --root /path/to/.codex.')
    diagnostics = collections.Counter({'unsupported_compressed_files': compressed})
    cache_dir = Path(os.environ.get('CODEX_USAGE_CACHE_DIR') or
                     str(Path(os.environ.get('XDG_CACHE_HOME') or str(Path.home() / '.cache')) / 'codex-usage'))
    stats = collections.Counter()
    logs = read_logs(paths, diagnostics, None if args.no_cache else cache_dir, args.rebuild_cache, stats)
    report = aggregate(logs, start, end, as_of, args.scope, args.verbose, args.sort or DEFAULT_SORT,
                       project=args.project)
    report['diagnostics'].update(diagnostics)
    report.update(period=period_kind, period_label=period_label,
                  period_start=start.isoformat(), period_end_exclusive=end.isoformat(),
                  timezone=args.tz, as_of=as_of.isoformat(timespec='seconds'),
                  roots=[str(p) for p in roots], files_scanned=len(paths), scope=args.scope)
    if args.project is not None:
        report['project'] = str(args.project)
    if period_kind == 'month':
        report['month'] = start.strftime('%Y-%m')
    if args.json:
        print(json.dumps(report, ensure_ascii=False, indent=2))
    else:
        display(report)
    if args.timings:
        elapsed = time.perf_counter() - started
        print(f"Elapsed: {elapsed:.3f}s | {stats['cached_files']} cached, "
              f"{stats['appended_files']} appended, {stats['full_reads']} fully read | "
              f"{stats['bytes_read'] / 1048576:.2f} MiB read", file=sys.stderr)


if __name__ == '__main__':
    try:
        main()
    except KeyboardInterrupt:
        sys.exit(130)
