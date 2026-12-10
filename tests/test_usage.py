import collections
import contextlib
import importlib.util
import io
import json
import os
import sqlite3
import subprocess
import sys
from pathlib import Path
import tempfile
import unittest

BASE = Path(__file__).resolve().parents[1]


def load(name, path):
    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


m = load('usage', BASE / 'codex_usage.py')
START = m.timestamp('2026-08-31T15:00:00Z')
END = m.timestamp('2026-09-30T15:00:00Z')
NOW = m.timestamp('2026-09-20T00:00:00Z')


def row(kind, payload, when='2026-09-01T00:00:00Z'):
    return json.dumps({'timestamp': when, 'type': kind, 'payload': payload}) + '\n'


def meta(tid, source='vscode', *, cwd=None):
    payload = {'id': tid, 'timestamp': '2026-09-01T00:00:00Z', 'source': source}
    if cwd is not None:
        payload['cwd'] = cwd
    return row('session_meta', payload)


def context(turn, model):
    return row('turn_context', {'turn_id': turn, 'model': model})


def response(tid, turn, rid, n=100):
    return row('token_usage_record', {'thread_id': tid, 'turn_id': turn, 'response_id': rid,
                                     'usage': {'input_tokens': n, 'cached_input_tokens': n // 2,
                                               'output_tokens': 10, 'total_tokens': n + 10}})


class UsageTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix='codex-usage-test-')
        self.base = Path(self.temp.name)
        self.cache = self.base / 'cache'
        self.file = self.base / 'a.jsonl'
        self.file.write_text(meta('a') + context('t', 'alpha') + response('a', 't', 'r1'))

    def tearDown(self):
        self.temp.cleanup()

    def read(self, paths=None, cached=True, rebuild=False):
        diag, stats = collections.Counter(), collections.Counter()
        logs = m.read_logs(paths if paths is not None else [self.file], diag,
                           self.cache if cached else None, rebuild, stats)
        return logs, diag, stats

    def assert_full_matches(self, paths=None):
        cached = self.read(paths)
        uncached = self.read(paths, cached=False)
        self.assertEqual(cached[0], uncached[0])
        self.assertEqual(cached[1], uncached[1])
        self.assertEqual(m.aggregate(cached[0], START, END, NOW),
                         m.aggregate(uncached[0], START, END, NOW))
        return cached

    def test_cold_warm_append_partial(self):
        self.assertEqual(self.read()[2]['full_reads'], 1)
        warm = self.read()
        self.assertEqual(warm[2]['cached_files'], 1)
        self.assertEqual(warm[2]['bytes_read'], 0)
        extra = context('t2', 'beta') + response('a', 't2', 'r2', 200)
        with self.file.open('a') as stream:
            stream.write(extra[:-8])
        partial = self.assert_full_matches()
        self.assertEqual(partial[2]['appended_files'], 1)
        with self.file.open('a') as stream:
            stream.write(extra[-8:])
        result = self.assert_full_matches()
        self.assertEqual(result[2]['appended_files'], 1)
        report = m.aggregate(result[0], START, END, NOW)
        self.assertEqual(report['totals']['total_tokens'], 320)
        self.assertEqual(report['sessions']['active_sessions'], 1)
        self.assertEqual(sum(r['active_sessions'] for r in report['models']), 2)

    def test_rewrite_truncate_replace_rebuild(self):
        self.read()
        self.file.write_text(self.file.read_text().replace('alpha', 'omega'))
        self.assertEqual(self.assert_full_matches()[2]['full_reads'], 1)
        self.file.write_text(meta('b'))
        self.assertEqual(self.assert_full_matches()[2]['full_reads'], 1)
        replacement = self.base / 'replacement'
        replacement.write_text(meta('c') + context('z', 'gamma') + response('c', 'z', 'r3', 500))
        os.replace(replacement, self.file)
        self.assertEqual(self.assert_full_matches()[2]['full_reads'], 1)
        self.assertEqual(self.read(rebuild=True)[2]['full_reads'], 1)

    def test_deleted_archived_duplicate(self):
        self.read()
        archived = self.base / 'archived.jsonl'
        self.file.rename(archived)
        self.assert_full_matches([archived])
        self.file.write_bytes(archived.read_bytes())
        report = m.aggregate(self.read([self.file, archived])[0], START, END, NOW)
        self.assertEqual(report['totals']['total_tokens'], 110)
        self.assertEqual(report['sessions']['new_sessions'], 1)
        self.assertEqual(self.read([])[0], [])

    def test_default_combined_and_scopes(self):
        sub, internal = self.base / 'sub.jsonl', self.base / 'internal.jsonl'
        sub.write_text(meta('s', {'subagent': {'thread_spawn': {}}}) + context('s1', 'alpha') + response('s', 's1', 'r-s', 200))
        internal.write_text(meta('i', {'subagent': {'other': 'guardian'}}) + context('i1', 'review') + response('i', 'i1', 'r-i', 300))
        logs = self.read([self.file, sub, internal])[0]
        combined = m.aggregate(logs, START, END, NOW)
        self.assertEqual(combined['totals']['total_tokens'], 320)
        self.assertEqual(len(combined['models']), 1)
        self.assertEqual(combined['models'][0]['active_sessions'], 2)
        self.assertEqual(combined['sessions'], {'new_sessions': 2, 'active_sessions': 2})
        for scope, total in [('user', 110), ('subagent', 210), ('internal', 310), ('all', 630)]:
            report = m.aggregate(logs, START, END, NOW, scope)
            self.assertEqual(report['totals']['total_tokens'], total)
        combined.update(month='2026-09', timezone='Asia/Seoul', as_of=NOW.isoformat(), scope='combined')
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            m.display(combined)
        self.assertEqual(out.getvalue().count('Model '), 2)  # table header and explanatory note
        self.assertNotIn('review', out.getvalue())
        self.assertFalse(any('\uac00' <= c <= '\ud7a3' for c in out.getvalue()))
        verbose = m.aggregate(logs, START, END, NOW, verbose=True)
        self.assertEqual([r['scope'] for r in verbose['breakdown']], ['user', 'subagent'])
        self.assertEqual(verbose['totals']['total_tokens'],
                         sum(r['totals']['total_tokens'] for r in verbose['breakdown']))
        verbose.update(month='2026-09', timezone='Asia/Seoul', as_of=NOW.isoformat(), scope='combined')
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            m.display(verbose)
        self.assertEqual(out.getvalue().count('Total tokens'), 3)
        self.assertEqual(out.getvalue().count('[Conversations + subagents]'), 1)
        self.assertEqual(out.getvalue().count('[Conversations]'), 1)
        self.assertEqual(out.getvalue().count('[Subagents]'), 1)

    def test_cache_and_pro_percentages_by_model_and_scope(self):
        sessions = self.base / 'sessions'
        sessions.mkdir()
        sol_usage = {'input_tokens': 9_000_000, 'cached_input_tokens': 6_000_000,
                     'output_tokens': 1_000_000, 'reasoning_output_tokens': 750_000}
        (sessions / 'conversation.jsonl').write_text(
            meta('a') + context('t', 'gpt-6.2-sol') + row('token_usage_record', {
                'thread_id': 'a', 'turn_id': 't', 'response_id': 'r1', 'usage': sol_usage}))
        luna_usage = {'input_tokens': 1_000_000, 'cached_input_tokens': 1_000_000}
        (sessions / 'subagent.jsonl').write_text(
            meta('s', {'subagent': {'thread_spawn': {}}}) + context('st', 'gpt-6-luna') +
            row('token_usage_record', {
                'thread_id': 's', 'turn_id': 'st', 'response_id': 'r2', 'usage': luna_usage}))
        (sessions / 'idle.jsonl').write_text(meta('idle'))
        command = [sys.executable, str(BASE / 'codex_usage.py'), '--root', str(self.base),
                   '--day', '2026-09-01', '--verbose', '--no-cache']
        report = json.loads(subprocess.check_output(command + ['--json'], text=True))
        models = {item['model']: item for item in report['models']}
        sections = {item['scope']: item for item in report['breakdown']}
        # Sol costs $6 in fresh input, $0.60 in cache hits, and $10 in output.
        for metrics in (models['gpt-6.2-sol'], sections['user']['totals']):
            self.assertAlmostEqual(metrics['cache_hit_percent'], 100 * 6 / 9)
            self.assertAlmostEqual(metrics['estimated_pro_week_percent'], 100 * 16.60 / 1095)
        for metrics in (models['gpt-6-luna'], sections['subagent']['models'][0],
                        sections['subagent']['totals']):
            self.assertEqual(metrics['cache_hit_percent'], 100)
            self.assertAlmostEqual(metrics['estimated_pro_week_percent'], 100 * 0.01 / 1095)
        self.assertIsNone(models['unknown']['cache_hit_percent'])
        self.assertEqual(report['totals']['cache_hit_percent'], 70)
        self.assertAlmostEqual(report['totals']['estimated_pro_week_percent'], 100 * 16.61 / 1095)
        output = subprocess.check_output(command, text=True)
        self.assertIn('Cache hit 70.00%', output)
        self.assertIn('Est. Pro week 1.52%', output)

    def test_unpriced_usage_leaves_full_estimate_unavailable(self):
        with self.file.open('a') as stream:
            stream.write(context('t2', 'gpt-6.2-sol') + response('a', 't2', 'r2', 200))
        report = m.aggregate(self.read()[0], START, END, NOW)
        models = {item['model']: item for item in report['models']}
        self.assertIsNone(models['alpha']['estimated_pro_week_percent'])
        self.assertGreater(models['gpt-6.2-sol']['estimated_pro_week_percent'], 0)
        self.assertIsNone(report['totals']['estimated_pro_week_percent'])
        self.assertEqual(report['totals']['priced_models_pro_week_percent'],
                         models['gpt-6.2-sol']['estimated_pro_week_percent'])
        self.assertEqual(report['totals']['cache_hit_percent'], 50)

    def test_model_sort_order(self):
        sessions = self.base / 'sessions'
        sessions.mkdir()
        sol, luna, unpriced = 'gpt-6.2-sol', 'gpt-6-luna', 'unpriced'
        log = meta('a')
        for model, size in ((unpriced, 0), (luna, 400), (sol, 100)):
            log += context(model, model) + response('a', model, model, size)
        (sessions / 'models.jsonl').write_text(log)
        command = [sys.executable, str(BASE / 'codex_usage.py'), '--root', str(self.base),
                   '--day', '2026-09-01', '--verbose', '--no-cache']
        for options, expected in (
                ([], [sol, luna, unpriced]),
                (['--sort', 'cost:asc'], [luna, sol, unpriced]),
                (['--sort', 'total'], [luna, sol, unpriced]),
                (['--sort', 'cache-hit'], [luna, sol, unpriced]),
                (['--sort', 'cache-hit:asc,model:desc'], [sol, luna, unpriced]),
                (['--sort', 'cache-hit:asc', '--sort', 'model:desc'], [sol, luna, unpriced])):
            with self.subTest(options=options):
                report = json.loads(subprocess.check_output(command + ['--json', *options], text=True))
                for section in (report, report['breakdown'][0]):
                    self.assertEqual([r['model'] for r in section['models']], expected)
        output = subprocess.check_output(command + ['--sort', 'model:desc'], text=True)
        table_models = [line.split()[0] for line in output.splitlines()
                        if line.startswith((sol + ' ', luna + ' ', unpriced + ' '))]
        self.assertEqual(table_models, [unpriced, sol, luna] * 2)

    def test_project_filter_applies_to_reports(self):
        sessions = self.base / 'sessions'
        sessions.mkdir()
        project = self.base / 'project'
        sources = [
            ('project-root', str(project), 'vscode'),
            ('project-child', str(project / 'src'), {'subagent': {'thread_spawn': {}}}),
            ('prefix-sibling', str(self.base / 'project-other'), 'vscode'),
            ('unknown-cwd', None, 'vscode'),
            ('windows-project', r'C:\Work\Project\src', 'vscode'),
        ]
        for tid, cwd, source in sources:
            (sessions / f'{tid}.jsonl').write_text(
                meta(tid, source, cwd=cwd) + context(tid, tid) + response(tid, tid, tid))
        command = [sys.executable, str(BASE / 'codex_usage.py'), '--root', str(self.base),
                   '--day', '2026-09-01', '--no-cache']
        full = json.loads(subprocess.check_output(command + ['--json'], text=True))
        self.assertEqual(full['totals']['total_tokens'], 550)
        self.assertNotIn('project', full)

        project_command = command + ['--project', 'project']
        report = json.loads(subprocess.check_output(project_command + ['--json'], text=True, cwd=self.base))
        self.assertEqual(report['project'], str(project))
        self.assertEqual(report['sessions'], {'new_sessions': 2, 'active_sessions': 2})
        self.assertEqual(report['totals']['total_tokens'], 220)
        scoped = json.loads(subprocess.check_output(
            project_command + ['--scope', 'subagent', '--json'], text=True, cwd=self.base))
        self.assertEqual([model['model'] for model in scoped['models']], ['project-child'])
        output = subprocess.check_output(project_command, text=True, cwd=self.base)
        self.assertIn(f'Project: {project}', output)
        self.assertIn('Total: 220 tokens', output)

        for windows_project in (r'c:\work\project', '/mnt/c/Work/Project'):
            with self.subTest(project=windows_project):
                report = json.loads(subprocess.check_output(
                    command + ['--project', windows_project, '--json'], text=True))
                self.assertEqual([model['model'] for model in report['models']], ['windows-project'])

    def test_project_filter_refreshes_old_cache(self):
        sessions = self.base / 'sessions'
        sessions.mkdir()
        project = str(self.base / 'project')
        (sessions / 'project.jsonl').write_text(
            meta('a', cwd=project) + context('t', 'alpha') + response('a', 't', 'r1'))
        env = {**os.environ, 'CODEX_USAGE_CACHE_DIR': str(self.cache)}
        command = [sys.executable, str(BASE / 'codex_usage.py'), '--root', str(self.base),
                   '--day', '2026-09-01', '--json']
        subprocess.run(command, env=env, check=True, capture_output=True)
        with contextlib.closing(sqlite3.connect(self.cache / 'index-v1.sqlite3')) as cache, cache:
            [(path, data)] = cache.execute('SELECT path, data FROM files')
            entry = json.loads(data)
            entry.pop('record_version', None)
            for kind, _, payload, _ in entry['records']:
                if kind == 'session_meta':
                    del payload['cwd']
            cache.execute('UPDATE files SET data = ? WHERE path = ?', (json.dumps(entry), path))

        filtered_command = command + ['--project', project, '--timings']
        for options, timings in (([], '1 fully read'), ([], '1 cached'), (['--no-cache'], '1 fully read')):
            result = subprocess.run(filtered_command + options, env=env, check=True, capture_output=True, text=True)
            self.assertIn(timings, result.stderr)
            report = json.loads(result.stdout)
            self.assertEqual(report['totals']['total_tokens'], 110)
            self.assertEqual(report['sessions'], {'new_sessions': 1, 'active_sessions': 1})

    def test_cache_corruption_falls_back(self):
        self.cache.mkdir()
        (self.cache / 'index-v1.sqlite3').write_text('corrupt')
        logs, diag, _ = self.read()
        self.assertEqual(diag['cache_unavailable'], 1)
        self.assertEqual(m.aggregate(logs, START, END, NOW)['totals']['total_tokens'], 110)

    def test_legacy_month_boundary_reset_and_fork(self):
        self.file.write_text(
            meta('a') + context('t', 'alpha') +
            row('event_msg', {'type': 'token_count', 'info': {
                'total_token_usage': m.values({'input_tokens': 100}),
                'last_token_usage': m.values({'input_tokens': 100})}}, '2026-08-31T14:59:59Z') +
            row('event_msg', {'type': 'token_count', 'info': {
                'total_token_usage': m.values({'input_tokens': 300}),
                'last_token_usage': m.values({'input_tokens': 200})}}, '2026-08-31T15:00:01Z') +
            row('event_msg', {'type': 'token_count', 'info': {
                'total_token_usage': m.values({'input_tokens': 10}),
                'last_token_usage': m.values({'input_tokens': 10})}}))
        sub = self.base / 'fork.jsonl'
        sub.write_text(row('session_meta', {
            'id': 's', 'timestamp': '2026-09-01T00:00:00Z',
            'source': {'subagent': {'thread_spawn': {}}},
            'forked_from_id': 'a', 'subagent_history_start_ordinal': 2}) +
            context('parent', 'unused') + response('a', 'parent', 'inherited') +
            context('child', 'beta') + response('s', 'child', 'new', 200))
        logs = self.assert_full_matches([self.file, sub])[0]
        report = m.aggregate(logs, START, END, NOW)
        self.assertEqual(report['totals']['total_tokens'], 420)
        self.assertEqual(report['sessions']['active_sessions'], 2)
        self.assertNotIn('unused', [r['model'] for r in report['models']])

    def test_calendar_periods(self):
        now = m.dt.datetime(2026, 9, 15, 12, tzinfo=m.ZoneInfo('Asia/Seoul'))
        kind, start, end, _ = m.period_bounds(now, day='today')
        self.assertEqual(kind, 'day')
        self.assertEqual(start.isoformat(), '2026-09-15T00:00:00+09:00')
        self.assertEqual(end.isoformat(), '2026-09-16T00:00:00+09:00')
        _, start, end, _ = m.period_bounds(now, week='today')
        self.assertEqual((start.date().isoformat(), end.date().isoformat()), ('2026-09-14', '2026-09-21'))
        _, start, end, _ = m.period_bounds(now, week='2027-01-03')
        self.assertEqual((start.date().isoformat(), end.date().isoformat()), ('2026-12-28', '2027-01-04'))
        _, start, end, _ = m.period_bounds(now, month='2024-02')
        self.assertEqual((end-start).days, 29)
        self.assertEqual(m.period_bounds(now)[1].date().isoformat(), '2026-09-01')
        eastern = now.astimezone(m.ZoneInfo('America/New_York'))
        _, start, end, _ = m.period_bounds(eastern, day='2026-03-08')
        self.assertEqual(end.timestamp()-start.timestamp(), 23*3600)
        for bad in ['2026-02-30', '2026-9-01', 'bad']:
            with self.assertRaises(ValueError):
                m.period_bounds(now, day=bad)

    def test_daily_weekly_boundaries_and_combination(self):
        now = m.dt.datetime(2026, 9, 20, 23, tzinfo=m.ZoneInfo('Asia/Seoul'))
        text = meta('a') + context('t', 'alpha')
        for i, stamp in enumerate(['2026-09-13T14:59:59Z', '2026-09-13T15:00:00Z',
                                   '2026-09-14T14:59:59Z', '2026-09-14T15:00:00Z',
                                   '2026-09-20T15:00:00Z']):
            text += response('a', 't', str(i)).replace('2026-09-01T00:00:00Z', stamp)
        self.file.write_text(text)
        logs = self.read()[0]
        _, start, end, _ = m.period_bounds(now, day='2026-09-14')
        daily = m.aggregate(logs, start, end, now)
        self.assertEqual(daily['totals']['total_tokens'], 220)
        self.assertEqual(daily['sessions']['new_sessions'], 0)
        _, start, end, _ = m.period_bounds(now, week='2026-09-15')
        weekly = m.aggregate(logs, start, end, now, verbose=True)
        self.assertEqual(weekly['totals']['total_tokens'], 330)
        summed = 0
        for i in range(7):
            a = start + m.dt.timedelta(days=i)
            summed += m.aggregate(logs, a, a+m.dt.timedelta(days=1), now)['totals']['total_tokens']
        self.assertEqual(summed, weekly['totals']['total_tokens'])

    def test_period_cli_validation(self):
        for args in [('--day', '--week'), ('--month', '2026-09', '--day'), ('--day', '2026-02-30')]:
            result = subprocess.run([sys.executable, str(BASE/'codex_usage.py'), *args],
                                    capture_output=True, text=True)
            self.assertEqual(result.returncode, 2, result.stderr)
        for flag in ('--day', '--daily', '--week', '--weekly'):
            root = self.base/'root'
            sessions = root/'sessions'
            sessions.mkdir(parents=True, exist_ok=True)
            (sessions/'test.jsonl').write_bytes(self.file.read_bytes())
            result = subprocess.run([sys.executable, str(BASE/'codex_usage.py'), flag,
                                     '2026-09-01', '--root', str(root), '--json', '--no-cache'],
                                    capture_output=True, text=True)
            self.assertEqual(result.returncode, 0, result.stderr)
            data = json.loads(result.stdout)
            self.assertEqual(data['period'], 'day' if flag in ('--day', '--daily') else 'week')
            self.assertIn('period_end_exclusive', data)


if __name__ == '__main__':
    unittest.main()
