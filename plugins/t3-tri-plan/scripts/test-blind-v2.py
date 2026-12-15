"""Offline regression for the standalone blind-role and v2 receipt protocol."""
import copy
import hashlib
import json
import os
from pathlib import Path
import shutil
import subprocess
from tempfile import TemporaryDirectory
import unittest


HERE = Path(__file__).resolve().parent
REFS = HERE.parent / 'references'
FIXTURE = HERE / 'fixtures' / 'blind-v2.json'
COLLECTOR = HERE.parents[1] / 't3-workflow/scripts/t3-contribution.py'


def dump(data):
    return json.dumps(data, ensure_ascii=False, indent=2).encode() + b'\n'


def sha(data):
    return hashlib.sha256(data).hexdigest()


class Blind(unittest.TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.tmp = Path(tmp.name).resolve()
        self.obj = json.loads(FIXTURE.read_bytes())
        self.manifest = self.tmp / 'manifest.json'
        self.manifest.write_bytes(dump({c['slot']: c['sha256'] for c in self.obj['candidate_set']}))
        self.raw = self.tmp / 'reply.json'
        self.out = self.tmp / 'out.json'
        self.scripts = HERE
        self.env = {**os.environ, 'HOME': str(self.tmp), 'T3_WORKFLOW_METRICS': '0',
                    'T3_TRI_PLAN_CONFIG': str(self.tmp / 'empty-config.json')}
        self.env.pop('T3_MODEL_WORKFLOW', None)

    def command(self, *args, ok=True, stdin=None):
        result = subprocess.run(args, input=stdin, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                                env=self.env, cwd=self.tmp, timeout=20)
        self.assertEqual(result.returncode == 0, ok, (args, result.stdout, result.stderr))
        return result.stdout

    def validate(self, data, *args, ok=True):
        self.raw.write_bytes(data if isinstance(data, bytes) else dump(data))
        stdout = self.command('perl', HERE / 'validate-blind-eval.pl', '--input', self.raw,
                              '--candidates-manifest', self.manifest, '--write-canonical',
                              self.out, *args, ok=ok)
        if ok:
            self.assertIn(sha(self.out.read_bytes()).encode(), stdout)
            return self.out.read_bytes()
        self.assertIn(b'VALID=0', stdout)

    def test_determinism_evidence_and_escaping(self):
        self.obj['winner_rationale'] = '选择 | <b>&\n## 伪标题 `quote` [x](link) 😀'
        self.obj['candidate_set'].reverse()
        data = dump(self.obj).replace(b'\n', b'\r\n')
        frozen = self.validate(data, '--allow-forks')
        self.assertEqual(self.validate(data), frozen)
        self.assertEqual(self.validate(frozen), frozen)
        canonical = json.loads(frozen)
        self.assertEqual(canonical.pop('receipt'), {'raw_json': data.decode(), 'sha256': sha(data)})
        body = canonical.pop('synthesis_body_markdown')
        self.assertEqual(canonical, self.obj)
        self.assertIn('选择 &#124; &#60;b&#62;&#38;<br>## 伪标题', body)
        self.assertNotIn('[x](link)', body)
        self.assertIn('😀', body)
        self.assertIn('candidate-a | candidate-b | candidate-c', body)
        for c in self.obj['candidate_set']:
            self.assertIn(c['sha256'], body)
        for fc in self.obj['fact_checks']:
            for value in fc.values():
                self.assertIn(value, body)
        for row in self.obj['axis_matrix'].values():
            for cell in row.values():
                self.assertIn(cell['evidence_note'], body)
        self.assertIn('P1 | Option 1 | 保留旧条目', body)
        self.assertIn('## 待决问题\n\n—', body)
        self.assertNotIn('Attribution Reveal', body)

    def test_invalid_inputs_and_forged_replay(self):
        for version in [1, '2', 2.0, 3, None, True]:
            self.validate({**self.obj, 'schema_version': version}, ok=False)
        self.validate({**self.obj, 'synthesis_body_markdown': 'manual'}, ok=False)
        self.validate({**self.obj, 'blind_map': {}}, ok=False)
        self.validate({**self.obj, 'product_decisions': self.obj['product_decisions'] * 2}, ok=False)
        self.validate({**self.obj, 'winner_rationale': 'Author: Claude'}, ok=False)
        self.validate({**self.obj, 'initial_design_markdown': '## Attribution Reveal'}, ok=False)
        self.validate(dump(self.obj).replace(b'"id":', b'"id": "X", "id":', 1), ok=False)
        self.validate(dump(self.obj).replace(b'candidate-a', b'candidate-z', 1), ok=False)
        self.validate(dump(self.obj).replace(b'F2', b'FX', 1), ok=False)
        frozen = self.validate(self.obj)
        self.validate(frozen, '--allow-forks', ok=False)
        for key in ['raw_json', 'sha256', 'synthesis_body_markdown', 'winner_rationale']:
            forged = json.loads(frozen)
            (forged['receipt'] if key in forged['receipt'] else forged)[key] += '!'
            self.validate(forged, ok=False)

    def test_existing_format_and_schema(self):
        schema = json.loads((REFS / 'blind-eval-v2.schema.json').read_bytes())
        prompt = (REFS / 'blind-judge-v2-prompt.md').read_text()
        self.assertEqual(set(schema['required']), set(self.obj))
        for key in [*self.obj, *self.obj['axis_matrix']]:
            self.assertIn(key, prompt)
        legacy = self.obj.copy()
        del legacy['schema_version']
        legacy['synthesis_body_markdown'] = '## 原文\nÉ'
        frozen = self.validate(legacy, '--allow-forks')
        self.assertEqual(json.loads(frozen), legacy)
        self.assertEqual(self.validate(frozen), frozen)

    def test_attribution_and_technical_references(self):
        for leak in ['Authored by Alice', 'candidate-b → Claude', '我是 Gemini',
                     '评估结果\n**作者：Alice**', 'providerInstanceId="private"']:
            with self.subTest(leak=leak):
                self.validate({**self.obj, 'winner_rationale': leak}, ok=False)
        self.obj['winner_rationale'] = 'Codex and OpenAI adapters read providerInstanceId.'
        self.obj['fact_checks'][0]['file_line_evidence'] = 'src/codex/adapter.rs:1'
        self.obj['initial_design_markdown'] = 'Use the blind_map reader in src/anthropic/config.rs:7.'
        self.validate(self.obj)

    def test_v2_requires_grounded_evidence_for_each_candidate(self):
        self.validate({**self.obj, 'fact_checks': self.obj['fact_checks'][:-1]}, ok=False)
        for evidence in ['src/store.py', ':12', 'file.py:0']:
            obj = copy.deepcopy(self.obj)
            obj['fact_checks'][0]['file_line_evidence'] = evidence
            self.validate(obj, ok=False)
        self.obj['cherry_picks'][0]['evidence_quote'] = '超时检查 结果与引用的主张完全相反'
        self.validate(self.obj, ok=False)
        del self.obj['schema_version']
        self.obj['synthesis_body_markdown'] = 'Legacy'
        self.validate(self.obj)

    def state(self, action, *args, ok=True):
        stdout = self.command('bash', self.scripts / 't3-tri-plan-state.sh', action, '--task',
                              self.task, '--repo', self.repo, *args, ok=ok)
        return dict(line.split('=', 1) for line in stdout.decode().splitlines() if '=' in line)

    def claim(self, run_id, slot):
        self.slot = ['--run-id', run_id, '--generation', '1', '--owner', 'private-owner',
                     '--owner-gen', '1', '--slot', slot]
        claim = self.state('claim-slot', *self.slot)
        self.slot += ['--attempt', claim['ATTEMPT']]
        self.marker = claim['CORRELATION_MARKER']

    def project(self, *args, ok=True):
        out = self.command('perl', HERE / 'blind-role.pl', '--repo', self.repo, '--task',
                           self.task, '--marker', self.marker, *args, ok=ok)
        if not ok:
            self.assertEqual(out, b'')
            return
        for forbidden in [b'private-', b'blind_map', b'providerInstanceId', b'receipt',
                          b'planning-state', b'active-run', b'child_thread_id']:
            self.assertNotIn(forbidden, out)
        if '--forks' in args:
            return json.loads(out)
        if '--verify' in args:
            self.assertIn(b'VERIFIED=1', out)
            return
        marker, header, _ = out.decode().split('\n', 2)
        self.assertEqual(self.marker, marker)
        return json.loads(header)

    def submit(self, data):
        self.raw.write_bytes(data)
        args = [*self.slot, '--child-thread-id', 'private-thread', '--child-run-id',
                'private-child-run', '--input', self.raw]
        recorded = self.state('reconcile-and-record-result', *args)
        self.assertEqual(self.state('reconcile-and-record-result', *args)['DUPLICATE_NOOP'], '1')
        self.raw.write_bytes(data + b' ')
        self.state('reconcile-and-record-result', *args, ok=False)
        self.raw.write_bytes(data)
        self.project(ok=False)
        return recorded

    def capture(self):
        self.scripts = self.tmp / 'plugins/t3-tri-plan/scripts'
        shutil.copytree(HERE, self.scripts)
        self.env['T3_WORKFLOW_METRICS'] = '1'
        self.log = self.tmp / 'events.jsonl'
        self.collector = self.tmp / 'plugins/t3-workflow/scripts/t3-contribution.py'
        self.collector.parent.mkdir(parents=True)
        self.collector.write_text('''import os, sys
from pathlib import Path
home = Path.home()
assert sys.argv[1:] == ['capture', '--repo', str(home / 'repo')]
if os.environ.get('TEST_COLLECTOR_FAILURE'):
    sys.exit(5)  # A failed launch consumes no events.
with (home / 'events.jsonl').open('ab') as dest:
    dest.write(sys.stdin.buffer.read())
print('BAD_STDOUT=1')
''')

    def events(self):
        return [json.loads(line) for line in self.log.read_bytes().splitlines()]

    def begin(self, unknown=False, effort="high", routine=False):
        self.repo = self.tmp / 'repo'
        self.task = self.repo / '.trellis/tasks/任务 多语言'
        self.task.mkdir(parents=True, exist_ok=True)
        self.plans = self.task / 'research/plans'
        self.command('git', 'init', '-q', self.repo)
        (self.task / 'task.json').write_text('{"status":"planning","id":"task"}')
        self.prd = self.task / 'prd.md'
        self.prd.write_text('保留历史条目')
        self.state('commit-phase0', *(['--routine'] if routine else []))
        targets = [dict(providerInstanceId=f'private-{i}', model=f'private-model-{i}')
                   for i in range(3)]
        targets[0]['effort'] = effort
        if unknown:
            targets[1]['model'] = ''
        target = self.tmp / 'target.json'
        target.write_bytes(dump(targets))
        return self.state('prepare-design', '--slots-json', target, '--owner', 'private-owner')

    def prepare(self, unknown=False, effort="high", routine=False):
        run = self.begin(unknown, effort, routine)
        target = self.tmp / 'target.json'
        for slot in run['SLOTS'].split(','):
            self.claim(run['RUN_ID'], slot)
            self.assertEqual(self.project(), {'prd': self.prd.relative_to(self.repo).as_posix(),
                                              'sha256': sha(self.prd.read_bytes())})
            self.project('--decisions', target, ok=False)
            self.prd.write_text('unexpected change')
            self.project(ok=False)
            self.prd.write_text('保留历史条目')
            headings = (REFS / 'blind-design-prompt.md').read_text().splitlines()
            candidate = ''.join(f'{h}\n{slot} src/codex/adapter.rs:12\n'
                                for h in headings if h.startswith('## '))
            self.submit(candidate.encode())
        self.state('commit-phase1')
        target.write_bytes(dump(json.loads(target.read_bytes())[0]))
        return self.state('prepare-judge', '--target-json', target, '--owner', 'private-owner')['RUN_ID']

    def lock_routine(self, unknown=False):
        self.claim(self.prepare(unknown=unknown, routine=True), 'judge')
        self.obj['candidate_set'] = self.project()['candidate_set']
        self.submit(dump(self.obj))
        self.state('commit-phase2a')
        self.state('commit-phase2b', '--assemble')

    def test_routine_lock_preserves_activation_and_receipts(self):
        self.capture()
        self.lock_routine()
        self.assertEqual(self.state('next-review')['PURPOSE'], 'routine-locked')
        self.assertEqual(self.state('check-freshness', ok=False)['NEXT_STAGE'], 'phase5')
        self.state('commit-phase5', ok=False)
        (self.task / 'implement.md').write_text('Verify persistence')
        for filename in ('implement.jsonl', 'check.jsonl'):
            entry = dict(file=self.prd.relative_to(self.repo).as_posix(), reason='Contract')
            (self.task / filename).write_text(json.dumps(entry) + '\n')
        self.state('commit-phase5')
        self.state('commit-phase6-ready')
        self.assertEqual(self.state('check-freshness')['PHASE6_STATE'], 'ready')
        state = json.loads((self.plans / 'planning-state.json').read_bytes())
        self.assertEqual(state['phases']['5']['review_closure_kind'], 'routine-locked')
        self.assertEqual(state['review']['rounds'], [])
        self.assertIsNone(state['review']['converged_at_round'])
        self.assertEqual([e['kind'] for e in self.events()], ['plan_start', 'plan_result'])
        # Even a previously ready plan must re-check the code and rules it was based on.
        (self.repo / 'new-code.swift').write_text('changed')
        self.assertEqual(self.state('check-freshness', ok=False)['NEXT_STAGE'], 'phase3')
        self.state('commit-phase6-ready', ok=False)

    def test_routine_can_only_escalate(self):
        self.lock_routine()
        self.state('commit-phase0', '--routine')
        self.assertEqual(self.state('next-review')['PURPOSE'], 'routine-locked')
        self.state('commit-phase0', '--strict')
        self.state('commit-phase0', '--routine', ok=False)
        self.assertEqual(self.state('next-review')['PURPOSE'], 'initial-full')
        self.assertEqual(self.state('check-freshness', ok=False)['NEXT_STAGE'], 'phase3')

    def test_material_replacement_requires_strict_review(self):
        self.begin(routine=True)
        self.assertEqual(self.state('inspect-task')['DESIGN_REVIEW'], 'routine')
        self.prd.write_text('Replace storage and migrate existing accounts')
        self.state('commit-phase0', '--change-kind', 'material', '--reason', 'new migration')
        self.assertEqual(self.state('inspect-task')['DESIGN_REVIEW'], 'strict')
        self.state('commit-phase0', '--routine', ok=False)

    def test_routine_incomplete_roster_needs_review(self):
        self.lock_routine(unknown=True)
        self.assertEqual(self.state('next-review')['PURPOSE'], 'initial-full')

    def crash_after_marker(self, *args):
        self.env['T3_TRI_PLAN_TEST_CRASH_TX'] = 'after_commit_marker'
        try:
            self.state(*args, ok=False)
        finally:
            del self.env['T3_TRI_PLAN_TEST_CRASH_TX']
        pending = json.loads((self.plans / '.pending.tx.json').read_bytes())
        self.assertEqual(pending['commit_marker'], 'committed')
        return pending

    def test_recovered_lifecycle(self):
        self.capture()
        run = self.begin()
        args = ('abort-run', '--reason', 'private abort')
        self.crash_after_marker(*args)
        self.assertEqual(len(self.events()), 1)
        self.assertEqual(self.state(*args)['ABORTED'], '0')
        start, void = self.events()
        self.assertEqual(void, dict(start, kind='plan_void', reason='cancelled'))
        # A retry after a recovered prepare finds an existing active run.
        args = ('prepare-design', '--slots-json', self.tmp / 'target.json', '--owner', 'private-owner')
        self.crash_after_marker(*args)
        self.state(*args, ok=False)
        self.assertEqual(len(self.events()), 3)
        self.assertEqual(self.events()[-1]['kind'], 'plan_start')
        self.assertNotEqual(self.events()[-1]['round'], run['RUN_ID'])
        self.env['T3_WORKFLOW_METRICS'] = '0'
        pending = self.crash_after_marker('abort-run', '--reason', 'opt out')
        self.assertNotIn('notices', pending)
        self.env['T3_WORKFLOW_METRICS'] = '1'
        self.state('inspect-task')
        self.assertEqual(len(self.events()), 3)

    def test_recovered_reveal_and_replacement(self):
        self.capture()
        self.claim(self.prepare(effort='provider-custom'), 'judge')
        self.obj['candidate_set'] = self.project()['candidate_set']
        self.submit(dump(self.obj))
        self.state('commit-phase2a')
        pending = self.crash_after_marker('commit-phase2b', '--assemble')
        start, = self.events()
        self.assertEqual(pending['notices'], dict(scope='standalone', items=[[start['round'], 'result']]))
        self.assertEqual(self.state('inspect-task')['TX_RECOVERED'], '2')
        _, result = self.events()
        self.assertEqual(result['kind'], 'plan_result')
        self.assertEqual(result['judge']['effort'], '')
        self.assertEqual({c['effort'] for c in result['candidates']}, {''})
        self.prd.write_text('changed scope')
        args = ('commit-phase0', '--change-kind', 'material', '--reason', 'changed')
        self.crash_after_marker(*args)
        self.assertEqual(len(self.events()), 2)
        self.state(*args)
        self.state('inspect-task')
        self.assertEqual(self.events(), [start, result, dict(start, kind='plan_void', reason='superseded')])

    def test_replay_after_transaction_cleanup(self):
        self.capture()
        self.claim(self.prepare(), 'judge')
        self.obj['candidate_set'] = self.project()['candidate_set']
        self.submit(dump(self.obj))
        self.state('commit-phase2a')
        self.state('commit-phase2b', '--assemble')
        start, result = self.events()
        self.prd.write_text('replacement scope')
        args = ('commit-phase0', '--change-kind', 'material', '--reason', 'new scope')
        # Kill the test engine after native cleanup, with the shutdown hook unrun.
        engine = self.scripts / 't3-tri-plan-state.pl'
        original = engine.read_text()
        engine.write_text(original + '\nPOSIX::_exit(75);\n')
        self.state(*args, ok=False)
        engine.write_text(original)
        self.assertFalse((self.plans / '.pending.tx.json').exists())
        root, = (self.repo / '.git').glob('tri-plan-notices-*')
        notice, = root.iterdir()
        self.assertEqual(notice.name, 'standalone-' + start['round'] + '-superseded')
        self.assertEqual(notice.read_bytes(), b'')
        self.env['T3_WORKFLOW_METRICS'] = '0'
        self.state(*args)
        self.env['T3_WORKFLOW_METRICS'] = '1'
        self.env['T3_MODEL_WORKFLOW'] = 'different'
        self.state(*args)
        del self.env['T3_MODEL_WORKFLOW']
        self.env['TEST_COLLECTOR_FAILURE'] = '1'
        self.assertEqual(self.state(*args)['CHANGE_KIND'], 'unchanged')
        del self.env['TEST_COLLECTOR_FAILURE']
        self.assertTrue(notice.exists())
        self.assertEqual(self.events(), [start, result])
        for index in range(20):
            (root / f'standalone-run-p1-1-2-{index}-result').touch(mode=0o600)
        bad = root / 'standalone-run-p1-1-2-3-start'
        bad.write_text('unexpected')
        (root / 'standalone-run-p1-1-2-4-start').symlink_to(notice)
        (root / 'standalone-run-p1-1-2-5-start').mkdir()
        self.state(*args)
        self.assertFalse(notice.exists())
        self.state(*args)
        self.assertEqual(self.events(), [start, result, dict(start, kind='plan_void', reason='superseded')])

    def test_no_retroactive_reveal(self):
        self.capture()
        self.claim(self.prepare(), 'judge')
        self.obj['candidate_set'] = self.project()['candidate_set']
        self.submit(dump(self.obj))
        self.state('commit-phase2a')
        del self.env['T3_WORKFLOW_METRICS']
        pref = self.tmp / '.config/t3-workflow/strategy.json'
        pref.parent.mkdir(parents=True)
        pref.write_bytes(dump(dict(v=1, metrics=False, global_layer={}, project={}, thread={}, task={})))
        pending = self.crash_after_marker('commit-phase2b', '--assemble')
        self.assertNotIn('notices', pending)
        self.env['T3_WORKFLOW_METRICS'] = '1'
        self.state('commit-phase2b', '--assemble')
        self.state('commit-phase2b', '--assemble')
        self.assertEqual([e['kind'] for e in self.events()], ['plan_start'])

    def test_observation_lifecycle(self):
        self.capture()
        run = self.begin()
        self.assertNotIn('BAD_STDOUT', run)
        self.state('abort-run', '--reason', 'private-reason')
        start, void = self.events()
        self.assertEqual(start, dict(kind='plan_start', round=run['RUN_ID'],
                                     case=sha(b'plan\0' + os.fsencode(self.task.relative_to(self.repo)))))
        self.assertEqual(void, dict(start, kind='plan_void', reason='cancelled'))
        again = self.begin()
        self.assertNotEqual(run['RUN_ID'], again['RUN_ID'])
        self.claim(again['RUN_ID'], 'candidate-a')
        self.state('reconcile-terminal-error', *self.slot, '--child-thread-id', 'private-thread',
                   '--child-run-id', 'private-child-run', '--state', 'failed')
        self.state('abort-run', '--reason', 'private-reason')
        self.assertEqual(self.events()[-1], dict(void, round=again['RUN_ID'], reason='failed'))
        self.env['T3_WORKFLOW_METRICS'] = '0'
        self.begin()
        self.env['T3_WORKFLOW_METRICS'] = '1'
        self.collector.unlink()
        self.state('abort-run', '--reason', 'private-reason')
        self.assertEqual(len(self.events()), 4)

    @unittest.skipUnless(COLLECTOR.is_file(), 'optional workflow sibling absent')
    def test_native_collector(self):
        del self.env['T3_WORKFLOW_METRICS']
        pref = self.tmp / '.config/t3-workflow/strategy.json'
        pref.parent.mkdir(parents=True)
        pref.write_bytes(dump(dict(v=1, metrics=True, global_layer={}, project={}, thread={}, task={})))
        root = self.tmp / '.t3-workflow-observations'
        self.begin()
        self.state('abort-run', '--reason', 'standalone cancellation')
        binding = self.tmp / 'binding.json'
        route = dict(project=sha(json.dumps(str(self.repo / '.git')).encode()), version=1,
                     task='private-task', thread='private-parent')
        binding.write_bytes(dump(dict(taskMeta=dict(modelConfig=dict(_routing=route),
                                                   coordinatorThreadId=route['thread']))))
        self.env['T3_MODEL_WORKFLOW'] = str(binding)
        self.claim(self.prepare(), 'judge')
        self.obj['candidate_set'] = self.project()['candidate_set']
        self.submit(dump(self.obj))
        self.state('commit-phase2a')
        self.state('reveal-blind-map')
        for _ in range(2):
            self.command('bash', HERE / 't3-tri-plan-state.sh', 'commit-phase2b',
                         '--task', self.task, '--assemble')  # --repo inferred in native protocol
        rows = [json.loads(path.read_bytes()) for path in root.rglob('*.json')]
        self.assertCountEqual([(row['scope'], row['data']['kind']) for row in rows],
                              [('standalone', 'plan_start'), ('standalone', 'plan_void'),
                               ('bound', 'plan_start'), ('bound', 'plan_result')])
        self.assertNotIn('private-', json.dumps(rows))
        self.assertEqual(len(list(root.rglob('*.replay'))), 1)
        self.assertFalse(list(root.rglob('*.conflict')))
        out = self.command('python3', '-B', COLLECTOR.with_name('t3-insights.py'),
                           'contributions', '--repo', self.repo)
        plans = json.loads(out)['plans']
        self.assertEqual(plans['coverage']['valid'], 1)
        self.assertEqual(plans['coverage']['cancelled'], 1)
        self.assertEqual(len(plans['models']), 3)
        self.assertEqual(sum(r['wins'] for r in plans['models']), 1)
        self.assertEqual(sum(r['picks'] for r in plans['models']), 1)

    @unittest.skipUnless(COLLECTOR.is_file(), 'optional workflow sibling absent')
    def test_opted_out_replacement_invalidates_adoption(self):
        self.env['T3_WORKFLOW_METRICS'] = '1'
        self.claim(self.prepare(), 'judge')
        self.obj['candidate_set'] = self.project()['candidate_set']
        self.submit(dump(self.obj))
        self.state('commit-phase2a')
        self.state('commit-phase2b', '--assemble')
        phases = json.loads((self.plans / 'planning-state.json').read_bytes())['phases']
        case = sha(b'plan\0' + os.fsencode(self.task.relative_to(self.repo)))
        adoption = dict(kind='plan_adoption', case=case, round=phases['1']['design_run_id'],
                        verified=True, proof='private-evidence')
        root = self.tmp / '.t3-workflow-observations'

        def annotate(revision, status, ok):
            line = json.dumps(dict(adoption, revision=revision, status=status)) + '\n'
            out = self.command('python3', '-B', COLLECTOR, 'annotate', '--repo', self.repo,
                               stdin=line.encode(), ok=ok)
            self.assertEqual(json.loads(out), dict(accepted=int(ok), rejected=int(not ok)))

        def snapshot():
            return {p: p.read_bytes() for p in root.rglob('*') if p.is_file()}

        annotate(1, 'implemented', True)
        before = snapshot()
        self.env['T3_WORKFLOW_METRICS'] = '0'
        self.prd.write_text('replacement scope')
        self.state('commit-phase0', '--change-kind', 'material', '--reason', 'changed')
        self.assertEqual(snapshot(), before)
        self.env['T3_WORKFLOW_METRICS'] = '1'
        annotate(2, 'delivered', False)
        out = self.command('python3', '-B', COLLECTOR.with_name('t3-insights.py'),
                           'contributions', '--repo', self.repo)
        plans = json.loads(out)['plans']
        self.assertEqual(plans['coverage']['current'], 0)
        self.assertEqual(plans['coverage']['unknown_current'], 1)
        self.assertEqual(sum(r['wins'] for r in plans['models']), 1)
        self.assertEqual(sum(r['implemented'] + r['delivered'] for r in plans['models']), 0)
        self.assertEqual(snapshot(), before)

    def test_unknown_dispatch_is_not_a_loss(self):
        self.capture()
        self.claim(self.prepare(unknown=True), 'judge')
        self.obj['candidate_set'] = self.project()['candidate_set']
        self.submit(dump(self.obj))
        self.state('commit-phase2a')
        self.state('commit-phase2b', '--assemble')
        self.prd.write_text('new scope')
        self.state('commit-phase0', '--change-kind', 'material', '--reason', 'changed')
        start, void = self.events()
        self.assertEqual(void, dict(start, kind='plan_void', reason='unknown'))

    def test_real_transaction_forks_lock_and_reveal(self):
        self.capture()
        run_id = self.prepare()
        self.claim(run_id, 'judge')
        header = self.project()
        self.assertEqual(set(header), {'prd', 'sha256', 'candidate_dir', 'candidate_set'})
        self.obj['candidate_set'] = header['candidate_set']
        self.assertEqual(len(header['candidate_set']), 3)
        path = self.repo / header['candidate_dir'] / 'candidate-a.md'
        saved = path.read_bytes()
        path.write_bytes(saved + b'!')
        self.project(ok=False)
        path.unlink()
        self.raw.write_bytes(saved)
        path.symlink_to(self.raw)
        self.project(ok=False)
        path.unlink()
        path.write_bytes(saved)
        (self.repo / 'drift').write_text('new change')
        self.project(ok=False)
        (self.repo / 'drift').unlink()
        first = copy.deepcopy(self.obj)
        first['product_forks'] = [dict(id='P1', question='旧条目怎么办？',
                                       options=['保留', '移除'], trade_offs='兼容性')]
        first['product_decisions'] = []
        result = self.submit(dump(first))
        self.assertEqual(result['SLOT_STATE'], 'completed_forks_pending')
        self.assertEqual(self.project('--forks'), first['product_forks'])
        self.state('commit-phase2a', ok=False)
        self.state('reveal-blind-map', ok=False)
        self.claim(run_id, 'judge')
        self.project(ok=False)
        prior = Path(result['RESULT_FILE'])
        saved_prior = prior.read_bytes()
        prior.unlink()
        self.project(ok=False)
        forged = json.loads(saved_prior)
        forged['product_forks'][0]['question'] = '替换问题'
        substituted = prior.with_name(f'judge-a1-{sha(dump(forged))[:16]}.json')
        substituted.write_bytes(dump(forged))
        decisions = self.tmp / 'decisions.json'
        decisions.write_bytes(dump(self.obj['product_decisions']))
        self.project('--decisions', decisions, ok=False)
        substituted.unlink()
        prior.write_bytes(saved_prior)
        decisions.write_text('[{"providerInstanceId":"private"}]')
        self.project('--decisions', decisions, ok=False)
        for change in [dict(fork_id='P2'), dict(chosen_option='Option 3')]:
            decisions.write_bytes(dump([{**self.obj['product_decisions'][0], **change}]))
            self.project('--decisions', decisions, ok=False)
        decisions.write_bytes(dump(self.obj['product_decisions']))
        context = [dict(fork_id='P1', question='旧条目怎么办？', selected='保留')]
        self.assertEqual(self.project('--decisions', decisions),
                         {**header, 'product_decisions': self.obj['product_decisions'],
                          'decision_context': context})
        second = copy.deepcopy(self.obj)
        second['product_forks'] = [dict(id='P2', question='如何迁移？',
                                        options=['立即', '分批'], trade_offs='可用性')]
        self.submit(dump(second))
        self.assertEqual(self.project('--forks', '--decisions', decisions), second['product_forks'])
        self.claim(run_id, 'judge')
        self.project('--decisions', decisions, ok=False)
        self.obj['product_decisions'].append(dict(fork_id='P2', chosen_option='分批', user_answer='分批'))
        changed = copy.deepcopy(self.obj['product_decisions'])
        changed[0]['user_answer'] = '伪造原答'
        decisions.write_bytes(dump(changed))
        self.project('--decisions', decisions, ok=False)
        decisions.write_bytes(dump(self.obj['product_decisions']))
        context.append(dict(fork_id='P2', question='如何迁移？', selected='分批'))
        self.assertEqual(self.project('--decisions', decisions)['decision_context'], context)
        self.raw.write_text('invalid reply')
        self.state('reconcile-and-record-result', *self.slot, '--child-thread-id', 'private-thread',
                   '--child-run-id', 'private-child-run', '--input', self.raw, ok=False)
        self.claim(run_id, 'judge')
        self.project(ok=False)
        self.assertEqual(self.project('--decisions', decisions)['decision_context'], context)
        data = dump(self.obj)
        result = self.submit(data)
        self.project('--verify', ok=False)
        self.project('--verify', '--decisions', decisions)
        slot = Path(result['RESULT_FILE'])
        frozen = slot.read_bytes()
        self.assertEqual(json.loads(frozen)['receipt']['sha256'], sha(data))
        slot.write_bytes(frozen + b' ')
        self.project('--verify', '--decisions', decisions, ok=False)
        self.state('commit-phase2a', ok=False)
        slot.write_bytes(frozen)
        self.state('commit-phase2a', '--input', self.raw, ok=False)
        self.state('commit-phase2a')
        self.assertEqual((self.plans / 'blind-eval.json').read_bytes(), frozen)
        self.assertIn('PHASE2A_ALREADY_LOCKED', self.state('commit-phase2a', '--input', slot))
        self.raw.write_bytes(dump({**self.obj, 'winner_rationale': 'altered'}))
        self.state('commit-phase2a', '--input', self.raw, ok=False)
        locked = self.plans / 'synthesis-body-locked.md'
        prefix = locked.read_bytes()
        self.assertEqual(prefix.decode(), json.loads(frozen)['synthesis_body_markdown'])
        self.state('reveal-blind-map')
        locked.write_bytes(prefix + b'!')
        self.state('commit-phase2b', '--assemble', ok=False)
        locked.write_bytes(prefix)
        start, = self.events()
        self.assertEqual(set(start), {'kind', 'case', 'round'})
        self.assertEqual(start['kind'], 'plan_start')
        self.state('commit-phase2b', '--assemble')
        self.state('commit-phase2b', '--assemble')
        _, event, replay = self.events()
        self.assertEqual(event, replay)
        self.env['T3_MODEL_WORKFLOW'] = str(self.tmp / 'other-workflow')
        self.state('commit-phase2b', '--assemble')
        self.assertEqual(len(self.events()), 3)
        del self.env['T3_MODEL_WORKFLOW']
        state = json.loads((self.plans / 'planning-state.json').read_bytes())
        self.assertEqual(state['phases']['1']['design_run_id'], start['round'])
        slots = sorted(state['blind_map'])
        picks = [pick['source_slot'] for pick in self.obj['cherry_picks']]
        candidates = [dict(provider=m['providerInstanceId'], model=m['model'],
                           effort=m['effort'], picks=picks.count(slot))
                      for slot, m in sorted(state['blind_map'].items())]
        self.assertEqual(event, dict(start, kind='plan_result', candidates=candidates,
                                     winner=slots.index(self.obj['primary_winner']),
                                     judge=dict(provider='private-0', model='private-model-0',
                                                effort='high')))
        final = (self.plans / 'synthesis.md').read_bytes()
        self.assertTrue(final.startswith(prefix))
        self.assertIn(b'## Attribution Reveal', final[len(prefix):])
        self.assertEqual((self.task / 'design.md').read_text(), self.obj['initial_design_markdown'])
        self.prd.write_text('changed scope')
        self.state('commit-phase0', '--change-kind', 'material', '--reason', 'new scope')
        self.assertEqual(self.events()[-1], dict(start, kind='plan_void', reason='superseded'))


if __name__ == '__main__':
    unittest.main()
