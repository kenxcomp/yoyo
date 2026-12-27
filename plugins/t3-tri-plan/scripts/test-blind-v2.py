"""Offline regression for the standalone blind-role and v2 receipt protocol."""
import copy
import hashlib
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
from tempfile import TemporaryDirectory
import unittest


HERE = Path(__file__).resolve().parent
sys.path.append(str(HERE.parents[1] / 't3-workflow/tests'))
from home_isolation import isolate_home

REFS = HERE.parent / 'references'
FIXTURE = HERE / 'fixtures' / 'blind-v2.json'
V3_DELIMITER = '<<<TRI_PLAN_INITIAL_DESIGN_MARKDOWN>>>'
COLLECTOR = HERE.parents[1] / 't3-workflow/scripts/t3-contribution.py'


def dump(data):
    return json.dumps(data, ensure_ascii=False, indent=2).encode() + b'\n'


def dump_v3(meta, design_md, newline=b'\n'):
    raw_meta = json.dumps(meta, ensure_ascii=False, indent=2).encode()
    if newline != b'\n':
        raw_meta = raw_meta.replace(b'\n', newline)
        design_bytes = design_md.encode().replace(b'\n', newline)
    else:
        design_bytes = design_md.encode()
    return raw_meta + newline + V3_DELIMITER.encode() + newline + design_bytes


def sha(data):
    return hashlib.sha256(data).hexdigest()


class Blind(unittest.TestCase):
    def setUp(self):
        isolate_home(self)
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
        self.assertIn('# Blind Synthesis Report\n\n', body)
        self.assertIn('P1 | Option 1 | 保留旧条目', body)
        self.assertIn('## Open Product Forks\n\n—', body)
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

    def review_round(self, findings, second=None):
        route = self.state('next-review')
        target = self.tmp / 'reviewers.json'
        target.write_bytes(dump([dict(providerInstanceId=f'provider{i}', model=f'model{i}')
                                 for i in range(1 if second is None else 2)]))
        run = self.state('prepare-review', '--purpose', route['PURPOSE'], '--mode', route['MODE'],
                         '--slots-json', target, '--owner', 'private-owner')
        result = dict(summary='Review', mode=route['MODE'], verdict='findings' if findings else 'clean',
                      reviewed_design_sha256=run['REVIEWED_DESIGN_SHA256'], findings=findings,
                      verified=[], step_back=[], out_of_scope=[])
        for index, slot in enumerate(run['SLOTS'].split(',')):
            self.claim(run['RUN_ID'], slot)
            self.raw.write_bytes(dump(dict(result, findings=second if index else findings)))
            self.state('reconcile-and-record-result', *self.slot, '--child-thread-id', f'thread{index}',
                       '--child-run-id', f'run{index}', '--input', self.raw)
        args = []
        if second is not None:
            merged = dict(findings[0], sources=['slot1', 'slot2'], merge_rationale='same commit path',
                          merged_from=[dict(slot=slot, index=0) for slot in ['slot1', 'slot2']])
            self.raw.write_bytes(dump(dict(result, findings=[merged])))
            args = ['--merged-input', self.raw]
        return self.state('finish-review-round', *args)

    @staticmethod
    def finding(stage='implementation'):
        finding = dict(severity='BLOCKER', resolution_stage=stage, reopens='', reopen_kind='',
                       title='Replay', location='design.md:1', pattern='lost ack', still_wrong='',
                       instances=['design.md:1'], fix='retain identity', prevent='test replay',
                       evidence='src/app.py:1', violates_review_md_rule='')
        if stage == 'implementation':
            finding['verification'] = dict(invariant='最多提交一次', entrypoint='cli consume',
                                           scenario='lost ack', expected='one commit')
        return finding

    def test_implementation_obligations_survive_council_and_confirmation(self):
        self.lock_routine()
        self.state('commit-phase0', '--strict')
        first, second = self.finding(), self.finding()
        second['verification']['scenario'] = 'parallel replay'
        self.assertEqual(self.review_round([first], [second])['VERDICT'], 'clean')
        self.assertEqual(self.state('next-review')['PURPOSE'], 'confirmation-full')
        reopened = dict(first, reopens='D1', reopen_kind='new_evidence', still_wrong='another caller')
        self.assertEqual(self.review_round([reopened])['CONVERGED'], '1')
        ledger = (self.plans / 'review-ledger.md').read_text()
        self.assertIn('moved-to-implement', ledger)
        self.assertIn('new_evidence', ledger)
        rows = [line for line in ledger.splitlines() if line.startswith('- [ ] D1 [BLOCKER]')]
        self.assertEqual(len(rows), 2)
        for filename in ('implement.jsonl', 'check.jsonl'):
            entry = dict(file=self.prd.relative_to(self.repo).as_posix(), reason='Contract')
            (self.task / filename).write_text(json.dumps(entry) + '\n')
        path = self.task / 'implement.md'
        text = '\n'.join(rows)
        for wrong in ('D1', rows[0], text.replace('D1 ', 'D10 '), text.replace('one commit', 'two')):
            path.write_text(wrong)
            self.state('commit-phase5', ok=False)
        state_file = self.plans / 'planning-state.json'
        original = state_file.read_bytes()
        partial = json.loads(original)
        partial['review']['classes']['D1']['verification_checks'].pop()
        state_file.write_bytes(dump(partial))
        path.write_text(rows[0])
        self.state('commit-phase5', ok=False)
        state_file.write_bytes(original)
        path.write_text(text)
        self.state('commit-phase5')
        self.state('commit-phase6-ready')
        self.assertEqual(self.state('check-freshness')['PHASE6_STATE'], 'ready')

    def test_design_cannot_be_deferred_by_disposition(self):
        self.lock_routine()
        self.state('commit-phase0', '--strict')
        self.assertEqual(self.review_round([self.finding('design')])['VERDICT'], 'dirty')
        self.raw.write_bytes(dump([dict(id='D1', disposition='moved-to-implement')]))
        self.state('commit-phase4-revision', '--dispositions-json', self.raw, ok=False)
        self.assertEqual(self.state('next-review')['PURPOSE'], 'disposition-required')

    def test_old_history_still_uses_severity_gate(self):
        self.lock_routine()
        self.state('commit-phase0', '--strict')
        state_file = self.plans / 'planning-state.json'
        old = json.loads(state_file.read_bytes())
        del old['review']['review_contract']
        state_file.write_bytes(dump(old))
        self.assertEqual(self.review_round([self.finding()])['VERDICT'], 'dirty')
        self.assertEqual(self.state('next-review')['PURPOSE'], 'disposition-required')
        self.raw.write_bytes(dump([dict(id='D1', disposition='moved-to-implement')]))
        self.state('commit-phase4-revision', '--dispositions-json', self.raw)
        self.assertNotIn('## Implementation checks', (self.plans / 'review-ledger.md').read_text())

    def test_retiring_an_obligation_requires_scope_decision(self):
        self.lock_routine()
        self.state('commit-phase0', '--strict')
        self.review_round([self.finding()])
        for kind in ('adopted', 'out-of-scope'):
            self.raw.write_bytes(dump([dict(id='D1', disposition=kind)]))
            self.state('commit-phase4-revision', '--dispositions-json', self.raw, ok=False)
        self.raw.write_bytes(dump([dict(id='D1', disposition='out-of-scope',
                                        note='User split replay into a follow-up')]))
        self.state('commit-phase4-revision', '--dispositions-json', self.raw)
        ledger = (self.plans / 'review-ledger.md').read_text()
        self.assertNotIn('- [ ] D1 ', ledger)
        self.assertIn('User split replay', ledger)

    def test_review_contract_and_legacy_replay(self):
        review = dict(summary='Review', mode='full', reviewed_design_sha256='a'*64,
                      verdict='findings', verified=[], step_back=[], out_of_scope=[])
        def parse(finding, contract, ok=True):
            self.raw.write_bytes(dump(dict(review, findings=[finding])))
            self.manifest.write_bytes(dump(contract))
            return self.command('perl', HERE / 'parse-design-review.pl', '--input', self.raw,
                                '--ledger-manifest', self.manifest, ok=ok)
        current = dict(review_contract=2)
        legacy = self.finding('design')
        del legacy['resolution_stage'], legacy['reopen_kind']
        self.assertIn(b'EFFECTIVE_VERDICT=dirty', parse(legacy, {}))
        self.assertIn(b'EFFECTIVE_VERDICT=dirty', parse(self.finding(), {}))
        parse(legacy, current, ok=False)
        parse(self.finding(), dict(review_contract='2'), ok=False)
        parse(dict(self.finding(), reopen_kind='regression'), current, ok=False)
        parse(dict(self.finding(), resolution_stage='advisory'), current, ok=False)
        parse(dict(self.finding(), resolution_stage='design'), current, ok=False)
        for invalid in (None, ' ', 12, True, []):
            f = self.finding()
            f['verification']['entrypoint'] = invalid
            parse(f, current, ok=False)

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

    def make_v3(self, obj=None, design_md=None):
        src = copy.deepcopy(self.obj if obj is None else obj)
        md = src.pop('initial_design_markdown') if design_md is None else design_md
        src.pop('initial_design_markdown', None)
        src['schema_version'] = 3
        return src, md

    def test_trade_offs_array_and_file_line_formats(self):
        # trade_offs as array of non-empty strings: allowed, rendered with <br>, raw_json untouched.
        forked = copy.deepcopy(self.obj)
        forked['product_forks'] = [dict(
            id='P2',
            question='缓存策略？',
            options=['本地优先', '远端优先'],
            trade_offs=['本地优先降低延迟', '远端优先保证强一致 | <strict>'],
        )]
        raw_forked = dump(forked)
        frozen = self.validate(raw_forked, '--allow-forks')
        canonical = json.loads(frozen)
        self.assertEqual(canonical['product_forks'][0]['trade_offs'],
                         ['本地优先降低延迟', '远端优先保证强一致 | <strict>'])
        self.assertEqual(canonical['receipt'], {'raw_json': raw_forked.decode(), 'sha256': sha(raw_forked)})
        self.assertIn('本地优先降低延迟<br>远端优先保证强一致 &#124; &#60;strict&#62;',
                      canonical['synthesis_body_markdown'])
        # Invalid trade_offs values must fail closed.
        for bad_trade_offs in ['', '   ', [], ['ok', ''], ['ok', '   '], [123], 42, True, {'a': 'b'}]:
            with self.subTest(bad_trade_offs=bad_trade_offs):
                bad = copy.deepcopy(forked)
                bad['product_forks'][0]['trade_offs'] = bad_trade_offs
                self.validate(bad, '--allow-forks', ok=False)
        # Legitimate adjacent fork options must NOT false-positive on cross-item attribution_reveal check.
        legit_opts = copy.deepcopy(forked)
        legit_opts['product_forks'][0]['options'] = ['Always display attribution', 'Reveal sources on request']
        legit_opts['product_forks'][0]['trade_offs'] = ['Always display attribution', 'Reveal sources on request']
        self.validate(legit_opts, '--allow-forks')
        legit_v3_meta, legit_v3_md = self.make_v3(legit_opts)
        self.validate(dump_v3(legit_v3_meta, legit_v3_md), '--allow-forks')

        # Anonymity leak inside trade_offs/options arrays (single element, split before/after arrow, multiline scalar) must fail closed.
        for bad_arr in [
            ['正常取舍', 'Author: Claude'],
            ['candidate-b →', 'Claude Sonnet recommends two steps'],
            ['candidate-b', '→ Claude Sonnet recommends two steps'],
            ['Submitted by', 'Architecture team'],
            ['Authored by', 'Claude'],
            ['我是', 'Gemini'],
        ]:
            with self.subTest(leak_arr=bad_arr):
                leak = copy.deepcopy(forked)
                leak['product_forks'][0]['trade_offs'] = bad_arr
                self.validate(leak, '--allow-forks', ok=False)
                v3_leak_meta, v3_leak_md = self.make_v3(leak)
                self.validate(dump_v3(v3_leak_meta, v3_leak_md), '--allow-forks', ok=False)
                leak_opt = copy.deepcopy(forked)
                leak_opt['product_forks'][0]['options'] = bad_arr
                self.validate(leak_opt, '--allow-forks', ok=False)
                v3_opt_meta, v3_opt_md = self.make_v3(leak_opt)
                self.validate(dump_v3(v3_opt_meta, v3_opt_md), '--allow-forks', ok=False)
        for bad_multiline in ['Authored by\nAlice', 'Submitted by\nArchitecture team']:
            with self.subTest(bad_multiline=bad_multiline):
                ml = copy.deepcopy(self.obj)
                ml['initial_design_markdown'] = f'# Design\n\n{bad_multiline}\n'
                self.validate(ml, ok=False)
                v3_ml_meta, v3_ml_md = self.make_v3(ml)
                self.validate(dump_v3(v3_ml_meta, v3_ml_md), ok=False)

        # Legacy v1 keeps trade_offs strictly string-only (rejects array, accepts string).
        v1_arr = copy.deepcopy(forked)
        del v1_arr['schema_version']
        v1_arr['synthesis_body_markdown'] = 'Legacy'
        self.validate(v1_arr, '--allow-forks', ok=False)
        v1_arr['product_forks'][0]['trade_offs'] = '纯字符串取舍'
        self.validate(v1_arr, '--allow-forks')

        # Shared v2/v3 contract table: (1) legacy colon, (2) explicit line markers (:L, #L, L, line, lines, -L<N>),
        # and (3) directory-qualified space/comma citations with shared range & sentence punctuation rules.
        valid_ev_cases = [
            'IOSCardReadOnlyCell.swift:519',
            'Makefile:12',
            'IOSCardReadOnlyCell.swift:L519',
            'IOSCardReadOnlyCell.swift#L519',
            'IOSCardReadOnlyCell.swift L519',
            'IOSCardReadOnlyCell.swift line 519',
            'IOSCardReadOnlyCell.swift 10-L20',
            'server.ts 10-L20',
            'Sources/App/IOSCardReadOnlyCell.swift 519',
            'Sources/App/IOSCardReadOnlyCell.swift 519 (readOnlyCell)',
            'Sources/App/IOSCardReadOnlyCell.swift Line 519-530',
            'src/server.ts 10-L20',
            'src/server.ts 10-20',
            'src/server.ts 10–20.',
            'src/my.file_v2.ts 42 (helper)',
            'See src/server.ts line 42.',
            'See src/server.ts line 42. Next check.',
            'src/server.ts#L42.',
            '位置：src/server.ts 42',
            '`a/b.pl` line 12',
            '`a/b.pl` L12',
            '`a/b.pl`, line 12',
            'a/b.pl, line 12',
            'a/b.pl#L12',
            'a/b.pl#L10-L20.',
            'a/b.pl lines 10-20.',
            'a/b.pl 10–20.',
            '/Users/dev/project/src/server.ts#L42',
            '/Users/dev/project/src/server.ts line 42',
            '/Users/dev/project/src/server.ts 42',
            '/Users/dev/project/src/server.ts 10-L20.',
            '/server.ts 42',
            'Makefile#L12',
            'Makefile:L12',
            'Makefile L12',
            'Makefile line 12',
            'Dockerfile line 12',
            'Dockerfile L12',
            'Dockerfile#L12',
            'Dockerfile 10-L20',
            'src/Makefile:L12',
            'src/Makefile#L12',
            'src/Makefile line 12',
            'scripts/build lines 10-20.',
            '/app/Dockerfile line 12',
            'README#L5',
            'CODEOWNERS L3',
            '.gitignore line 4',
            '`gradlew` line 12',
        ]
        # Cross-product check across path kind x explicit separator x range x trailing punctuation.
        for path in ['src/server.ts', 'server.ts']:
            for sep in [':L', '#L', ' L', ' line ', ' lines ', ', line ']:
                for rng in ['42', '10-20', '10-L20', '10–20']:
                    for tail in ['', '.', '. Next', ')', ', ok']:
                        valid_ev_cases.append(f'{path}{sep}{rng}{tail}')
        for rng in ['42', '10-20', '10-L20', '10–20']:
            for tail in ['', '.', '. Next', ')', ', ok']:
                valid_ev_cases.append(f'src/server.ts {rng}{tail}')

        for valid_ev in valid_ev_cases:
            with self.subTest(valid_ev=valid_ev):
                ok_obj = copy.deepcopy(self.obj)
                ok_obj['fact_checks'][0]['file_line_evidence'] = valid_ev
                self.validate(ok_obj)
                ok_v3_meta, ok_v3_md = self.make_v3(ok_obj)
                self.validate(dump_v3(ok_v3_meta, ok_v3_md))

        # Unmarked bare filenames, dotted product version phrases, URLs, bare numbers, zero lines, and
        # cross-line splits must fail closed in both v2 and v3 (including behind cherry_picks).
        for invalid_ev in [
            '519',
            'line 519',
            'L519',
            'see line 519',
            'foo bar 519',
            'HTTP/1.1 200',
            'v1.2 519',
            'IOSCardReadOnlyCell.swift 519',
            'IOSCardReadOnlyCell.swift 519.',
            'IOSCardReadOnlyCell.swift 519 (readOnlyCell)',
            'See README.md 42 for details',
            'README.md 2 times',
            'i.e 3 items',
            'Node.js 22',
            'Node.js 22.',
            'Node.js 22 (LTS)',
            'Node.js 22 版本文档',
            'Node.js 22, LTS',
            'Node.js 22; see docs',
            'Node.js 22/24',
            'Node.js 22。',
            'Node.js 22.x documentation',
            'Node.js 22 LTS documentation',
            'Node.js 20-22 are supported',
            'Node.js 20-22 (LTS)',
            'Vue.js 3.4',
            'Vue.js 3 官方文档',
            'Next.js 14',
            'Next.js 14.',
            'Next.js 15.1.0',
            'Next.js 15, React 19',
            'ASP.NET 8 (preview)',
            'Node.js 22-rc1',
            'https://example.com/node.js 22',
            'https://example.com#L12',
            'https://example.com/Makefile#L12',
            '//example.com/node.js 22',
            '//example.com/Makefile#L12',
            'line 12',
            'version L12',
            'Version L12',
            'version line 12',
            'version#L12',
            'ERROR line 12',
            'WARN L12',
            'Makefile 12',
            'Dockerfile 12',
            'src/Makefile 12',
            'src/Foo.swift 519-530-999',
            'src/IOSCardReadOnlyCell.swift 0',
            'IOSCardReadOnlyCell.swift L0',
            'IOSCardReadOnlyCell.swift line 0',
            'See src/Foo.swift\n2. next item',
        ]:
            with self.subTest(invalid_ev=invalid_ev):
                bad_obj = copy.deepcopy(self.obj)
                bad_obj['fact_checks'][1]['file_line_evidence'] = invalid_ev
                bad_obj['cherry_picks'][0]['evidence_quote'] = invalid_ev
                self.validate(bad_obj, ok=False)
                bad_v3_meta, bad_v3_md = self.make_v3(bad_obj)
                self.validate(dump_v3(bad_v3_meta, bad_v3_md), ok=False)

    def test_strict_json_still_rejects_malformed_inputs(self):
        # Unescaped quote, trailing comma, markdown fence, BOM, invalid UTF-8 must all fail closed.
        raw_v2 = dump(self.obj)
        self.validate(raw_v2.replace('"共享事务"'.encode(), '"共享"事务"'.encode(), 1), ok=False)
        self.validate(raw_v2.replace(b'"schema_version": 2,', b'"schema_version": 2,,', 1), ok=False)
        self.validate(b'```json\n' + raw_v2 + b'```\n', ok=False)
        self.validate(b'\xef\xbb\xbf' + raw_v2, ok=False)
        self.validate(raw_v2 + b'\xff', ok=False)

    def test_v3_split_payload_freeze_replay_and_fail_closed(self):
        schema_v3 = json.loads((REFS / 'blind-eval-v3.schema.json').read_bytes())
        prompt_v3 = (REFS / 'blind-judge-v3-prompt.md').read_text()
        meta, _ = self.make_v3()
        self.assertEqual(set(schema_v3['required']), set(meta))
        self.assertNotIn('initial_design_markdown', schema_v3['required'])
        self.assertIn(V3_DELIMITER, prompt_v3)
        for key in [*meta, *meta['axis_matrix']]:
            self.assertIn(key, prompt_v3)
        for forbidden in ['private-', 'blind_map', 'providerInstanceId', 'receipt',
                          'planning-state', 'active-run', 'child_thread_id']:
            self.assertNotIn(forbidden, prompt_v3)

        # Unescaped quotes, backticks, Swift/JSON blocks in Markdown section succeed without JSON escaping.
        rich_md = (
            '# 批量导入设计\n\n'
            '```swift\n'
            'let msg = "Hello \\"World\\" and unescaped quotes!"\n'
            'let json = """{"key": "value", "line": 519}"""\n'
            '```\n\n'
            'Inline `foo("bar")` and mention `' + V3_DELIMITER + '` inline is fine.\n\n'
            '## 不变量\n'
            'I-1 所有写入经 src/store.py 12 的同一事务。\n'
        )
        meta['fact_checks'][0]['file_line_evidence'] = 'Sources/App/IOSCardReadOnlyCell.swift 519'
        raw_lf = dump_v3(meta, rich_md, newline=b'\n')
        frozen = self.validate(raw_lf, '--allow-forks')
        self.assertEqual(self.validate(raw_lf), frozen)
        self.assertEqual(self.validate(frozen), frozen)
        self.validate(frozen, '--allow-forks', ok=False)

        canonical = json.loads(frozen)
        self.assertEqual(canonical['schema_version'], 3)
        self.assertEqual(canonical['initial_design_markdown'], rich_md)
        self.assertEqual(canonical['receipt'], {'raw_payload': raw_lf.decode(), 'sha256': sha(raw_lf)})
        self.assertIn('Sources/App/IOSCardReadOnlyCell.swift 519', canonical['synthesis_body_markdown'])

        # CRLF raw v3 payload also freezes and replays deterministically.
        raw_crlf = dump_v3(meta, rich_md, newline=b'\r\n')
        frozen_crlf = self.validate(raw_crlf)
        self.assertEqual(self.validate(frozen_crlf), frozen_crlf)
        self.assertEqual(json.loads(frozen_crlf)['receipt']['sha256'], sha(raw_crlf))

        # Tampered canonical v3 envelope fields must fail replay.
        for key in ['raw_payload', 'sha256', 'initial_design_markdown', 'synthesis_body_markdown', 'winner_rationale']:
            with self.subTest(tampered=key):
                forged = json.loads(frozen)
                (forged['receipt'] if key in forged['receipt'] else forged)[key] += '!'
                self.validate(forged, ok=False)
        wrong_receipt_key = json.loads(frozen)
        wrong_receipt_key['receipt'] = {'raw_json': wrong_receipt_key['receipt']['raw_payload'],
                                        'sha256': wrong_receipt_key['receipt']['sha256']}
        self.validate(wrong_receipt_key, ok=False)

        # Fail-closed v3 wire errors: missing/tampered/duplicate delimiter, empty design,
        # fenced JSON, BOM, extra keys in JSON, wrong schema_version, anonymity leak in MD or meta.
        bad_cases = [
            ('missing_delimiter_json_only', dump(meta)),
            ('missing_delimiter_with_md_field', dump({**meta, 'initial_design_markdown': rich_md})),
            ('tampered_delimiter_short', dump(meta) + b'<<<TRI_PLAN_INITIAL_DESIGN>>>\n' + rich_md.encode()),
            ('tampered_delimiter_trailing_space',
             json.dumps(meta).encode() + b'\n' + V3_DELIMITER.encode() + b' \n' + rich_md.encode()),
            ('duplicate_delimiter_consecutive',
             json.dumps(meta).encode() + b'\n' + V3_DELIMITER.encode() + b'\n' + V3_DELIMITER.encode() + b'\n# ok\n'),
            ('duplicate_delimiter_in_body',
             raw_lf + b'\n' + V3_DELIMITER.encode() + b'\n# extra\n'),
            ('empty_design_eof', json.dumps(meta).encode() + b'\n' + V3_DELIMITER.encode()),
            ('whitespace_design', dump_v3(meta, '   \n\t\n')),
            ('fenced_json_meta', b'```json\n' + raw_lf),
            ('bom_v3', b'\xef\xbb\xbf' + raw_lf),
            ('invalid_utf8_v3', raw_lf + b'\xff'),
            ('initial_design_inside_meta', dump_v3({**meta, 'initial_design_markdown': 'dup'}, rich_md)),
            ('synthesis_inside_meta', dump_v3({**meta, 'synthesis_body_markdown': 'manual'}, rich_md)),
            ('receipt_inside_meta', dump_v3({**meta, 'receipt': {'raw_payload': 'x', 'sha256': '0' * 64}}, rich_md)),
            ('v2_version_with_v3_delim', dump_v3({**meta, 'schema_version': 2}, rich_md)),
            ('v4_version_with_v3_delim', dump_v3({**meta, 'schema_version': 4}, rich_md)),
            ('leak_in_markdown', dump_v3(meta, rich_md + '\n## Attribution Reveal\n')),
            ('leak_author_in_markdown', dump_v3(meta, rich_md + '\ncandidate-b → Claude\n')),
            ('leak_in_meta', dump_v3({**meta, 'winner_rationale': 'Author: Claude'}, rich_md)),
            ('dup_key_in_meta', raw_lf.replace(b'"id":', b'"id": "X", "id":', 1)),
        ]
        for name, payload in bad_cases:
            with self.subTest(bad_v3=name):
                self.validate(payload, '--allow-forks', ok=False)

        # Whitespace-padded delimiter line gives a specific delimiter diagnostic instead of a JSON error.
        padded_delim = json.dumps(meta).encode() + b'\n' + V3_DELIMITER.encode() + b' \n' + rich_md.encode()
        self.raw.write_bytes(padded_delim)
        pad_out = self.command('perl', HERE / 'validate-blind-eval.pl', '--input', self.raw,
                               '--candidates-manifest', self.manifest, '--allow-forks', ok=False)
        self.assertIn(b'malformed v3 delimiter line', pad_out)

    def test_v3_real_transaction_forks_verify_lock_and_reveal(self):
        run_id = self.prepare()
        self.claim(run_id, 'judge')
        # Default judge dispatch emits v3 prompt; --judge-protocol v2 falls back to v2; invalid flag rejected.
        out_v3 = self.command('perl', HERE / 'blind-role.pl', '--repo', self.repo, '--task',
                              self.task, '--marker', self.marker)
        self.assertIn(V3_DELIMITER.encode(), out_v3)
        out_v2 = self.command('perl', HERE / 'blind-role.pl', '--repo', self.repo, '--task',
                              self.task, '--marker', self.marker, '--judge-protocol', 'v2')
        self.assertNotIn(V3_DELIMITER.encode(), out_v2)
        self.command('perl', HERE / 'blind-role.pl', '--repo', self.repo, '--task',
                     self.task, '--marker', self.marker, '--judge-protocol', 'v1', ok=False)

        header = self.project()
        meta1, design1 = self.make_v3()
        meta1['candidate_set'] = header['candidate_set']
        meta1['fact_checks'][0]['file_line_evidence'] = 'Sources/App/IOSCardReadOnlyCell.swift 519'
        meta1['product_forks'] = [dict(
            id='P1',
            question='旧条目怎么办？',
            options=['保留', '移除'],
            trade_offs=['保留保证兼容', '移除简化逻辑'],
        )]
        meta1['product_decisions'] = []
        res1 = self.submit(dump_v3(meta1, design1))
        self.assertEqual(res1['SLOT_STATE'], 'completed_forks_pending')
        self.assertEqual(self.project('--forks'), meta1['product_forks'])
        self.assertEqual(self.project('--forks', '--judge-protocol', 'v3'), meta1['product_forks'])
        self.state('commit-phase2a', ok=False)

        # Attempt 2 with user decision and rich unescaped Markdown in v3 split payload.
        self.claim(run_id, 'judge')
        decisions = self.tmp / 'decisions-v3.json'
        decisions.write_bytes(dump(self.obj['product_decisions']))
        header2 = self.project('--decisions', decisions)
        self.assertEqual(header2['decision_context'],
                         [dict(fork_id='P1', question='旧条目怎么办？', selected='保留')])

        rich_md = '# 最终设计\n\n```swift\nlet s = "unescaped \\"quotes\\" ok"\n```\n'
        meta2, _ = self.make_v3()
        meta2['candidate_set'] = header['candidate_set']
        meta2['fact_checks'][0]['file_line_evidence'] = 'IOSCardReadOnlyCell.swift line 519'
        raw2 = dump_v3(meta2, rich_md)
        res2 = self.submit(raw2)
        self.assertEqual(res2['SLOT_STATE'], 'completed_valid')
        self.project('--verify', ok=False)
        self.project('--verify', '--decisions', decisions)
        self.project('--verify', '--decisions', decisions, '--judge-protocol', 'v3')

        slot_file = Path(res2['RESULT_FILE'])
        frozen = slot_file.read_bytes()
        self.assertEqual(json.loads(frozen)['receipt']['sha256'], sha(raw2))
        self.assertEqual(json.loads(frozen)['receipt']['raw_payload'], raw2.decode())

        # Tampering the frozen slot file blocks both --verify and commit-phase2a.
        slot_file.write_bytes(frozen + b' ')
        self.project('--verify', '--decisions', decisions, ok=False)
        self.state('commit-phase2a', ok=False)
        slot_file.write_bytes(frozen)

        self.state('commit-phase2a')
        self.assertEqual((self.plans / 'blind-eval.json').read_bytes(), frozen)
        self.state('reveal-blind-map')
        self.state('commit-phase2b', '--assemble')
        self.assertEqual((self.task / 'design.md').read_text(), rich_md)
        locked_prefix = (self.plans / 'synthesis-body-locked.md').read_bytes()
        final_synth = (self.plans / 'synthesis.md').read_bytes()
        self.assertTrue(final_synth.startswith(locked_prefix))
        self.assertIn(b'## Attribution Reveal', final_synth[len(locked_prefix):])

    def test_v2_fallback_retained_across_fork_retry(self):
        run_id = self.prepare()
        self.claim(run_id, 'judge')
        out_v2 = self.command('perl', HERE / 'blind-role.pl', '--repo', self.repo, '--task',
                              self.task, '--marker', self.marker, '--judge-protocol', 'v2')
        self.assertNotIn(V3_DELIMITER.encode(), out_v2)
        header = self.project('--judge-protocol', 'v2')
        first = copy.deepcopy(self.obj)
        first['candidate_set'] = header['candidate_set']
        first['product_forks'] = [dict(
            id='P1',
            question='归属展示策略？',
            options=['Always display attribution', 'Reveal sources on request'],
            trade_offs=['兼容旧版', '简化逻辑'],
        )]
        first['product_decisions'] = []
        self.submit(dump(first))
        self.assertEqual(self.project('--forks', '--judge-protocol', 'v2'), first['product_forks'])
        # Next attempt without --judge-protocol automatically inherits v2 from attempt 1's receipt.
        self.claim(run_id, 'judge')
        decisions = self.tmp / 'decisions-v2-fallback.json'
        decisions.write_bytes(dump(self.obj['product_decisions']))
        out_next = self.command('perl', HERE / 'blind-role.pl', '--repo', self.repo, '--task',
                                self.task, '--marker', self.marker, '--decisions', decisions)
        self.assertNotIn(V3_DELIMITER.encode(), out_next)
        self.assertIn(b'schema_version = integer 2', out_next)

    def test_legacy_pre_upgrade_v2_and_v3_receipts_replay_and_lock(self):
        """Pre-upgrade v2 and v3 canonical receipts (Chinese synthesis headings) replay & lock cleanly."""
        # Build legacy Chinese synthesis canonical receipts via BlindReport::freeze_v2 / freeze_v3(..., 1)
        for proto in ('v2', 'v3'):
            with self.subTest(proto=proto):
                self.tearDown()
                self.setUp()
                run_id = self.prepare()
                self.claim(run_id, 'judge')
                header = self.project('--judge-protocol', proto)
                if proto == 'v2':
                    obj = copy.deepcopy(self.obj)
                    obj['candidate_set'] = header['candidate_set']
                    obj['product_decisions'] = []
                    raw = dump(obj)
                else:
                    meta, design = self.make_v3()
                    meta['candidate_set'] = header['candidate_set']
                    meta['product_decisions'] = []
                    raw = dump_v3(meta, design)
                # Submit raw first so slot exists cleanly, then replace canonical slot file with pre-upgrade legacy bytes
                res = self.submit(raw)
                self.assertEqual(res['SLOT_STATE'], 'completed_valid')
                slot_file = Path(res['RESULT_FILE'])
                raw_file = self.tmp / f'legacy-{proto}-raw.txt'
                raw_file.write_bytes(raw)
                legacy_canon = self.command(
                    'perl', f'-I{HERE}/lib', '-e',
                    'use strict; use warnings; use StrictJson qw(unwrap_typed encode_canonical); '
                    'use BlindReport qw(prepare_blind_input freeze_v2 freeze_v3); '
                    'my @AXES = qw(architecture_fit ssot_invariants hidden_callers migration_compat '
                    'real_entrypoint_tests abstraction_restraint prd_scope_fidelity rollback_viability '
                    'unique_risks key_assumptions dependency_order failure_recovery_acceptance); '
                    'open my $fh, "<:raw", $ARGV[0] or die $!; local $/; my $b = <$fh>; close $fh; '
                    'my ($ver, $root, $rb, $rep, $dt) = prepare_blind_input($b, 1); '
                    'my $u = unwrap_typed($root); '
                    'if ($ver == 2) { freeze_v2($u, $rb, \\@AXES, 1); } else { freeze_v3($u, $dt, $rb, \\@AXES, 1); } '
                    'binmode STDOUT, ":raw"; print encode_canonical($u);',
                    raw_file,
                )
                self.assertIn('# 盲审综合报告'.encode('utf-8'), legacy_canon)
                self.assertNotEqual(legacy_canon, slot_file.read_bytes())

                # Rebind active-run slot sha & filename to simulate pre-upgrade recorded canonical file
                legacy_sha = sha(legacy_canon)
                legacy_rel = f'research/plans/runs/{run_id}/results/judge-a1-{legacy_sha[:16]}.json'
                slot_file.unlink()
                legacy_slot_file = self.task / legacy_rel
                legacy_slot_file.write_bytes(legacy_canon)
                active_path = self.plans / 'active-run.json'
                ar = json.loads(active_path.read_bytes())
                ar['slots']['judge']['result_sha256'] = legacy_sha
                ar['slots']['judge']['result_file'] = legacy_rel
                active_path.write_bytes(dump(ar))

                # Both --verify and commit-phase2a MUST accept the untouched pre-upgrade receipt
                self.project('--verify', '--judge-protocol', proto)
                self.state('commit-phase2a')
                self.assertEqual((self.plans / 'blind-eval.json').read_bytes(), legacy_canon)
                self.assertIn('# 盲审综合报告', (self.plans / 'synthesis-body-locked.md').read_text(encoding='utf-8'))

                # Tampering 1 byte of a legacy receipt MUST still fail closed in validate-blind-eval.pl
                tampered = self.tmp / f'legacy-{proto}-tampered.json'
                tampered_obj = json.loads(legacy_canon)
                tampered_obj['synthesis_body_markdown'] += '!'
                tampered.write_bytes(dump(tampered_obj))
                manifest = self.tmp / f'legacy-{proto}-manifest.json'
                manifest.write_bytes(dump({c['slot']: c['sha256'] for c in header['candidate_set']}))
                proc = subprocess.run(
                    ['perl', HERE / 'validate-blind-eval.pl', '--input', tampered, '--candidates-manifest', manifest],
                    capture_output=True, text=True,
                )
                self.assertNotEqual(proc.returncode, 0)

    def test_localized_historical_decision_survives_second_fork_retry(self):
        """A localized user_answer bound in attempt 1 stays valid across a second fork retry and lock."""
        run_id = self.prepare()
        self.claim(run_id, 'judge')
        header1 = self.project()
        meta1, design1 = self.make_v3()
        meta1['candidate_set'] = header1['candidate_set']
        meta1['product_forks'] = [dict(id='P1', question='Keep legacy rows?', options=['Keep', 'Drop'], trade_offs='Compat vs simplicity')]
        meta1['product_decisions'] = []
        self.assertEqual(self.submit(dump_v3(meta1, design1))['SLOT_STATE'], 'completed_forks_pending')

        # Attempt 2 carries a localized (Chinese) user_answer and introduces a second fork P2
        self.claim(run_id, 'judge')
        d1 = [dict(fork_id='P1', chosen_option='Option 1', user_answer='保留旧条目以确保兼容')]
        d1_file = self.tmp / 'dec-r1.json'
        d1_file.write_bytes(dump(d1))
        header2 = self.project('--decisions', d1_file)
        self.assertEqual(header2['product_decisions'], d1)
        meta2, design2 = self.make_v3()
        meta2['candidate_set'] = header1['candidate_set']
        meta2['product_decisions'] = d1
        meta2['product_forks'] = [dict(id='P2', question='Retry timeout?', options=['5s', '15s'], trade_offs='Latency vs reliability')]
        self.assertEqual(self.submit(dump_v3(meta2, design2))['SLOT_STATE'], 'completed_forks_pending')

        # Attempt 3 preserves historical localized P1 verbatim while adding English P2
        self.claim(run_id, 'judge')
        d2 = d1 + [dict(fork_id='P2', chosen_option='Option 2', user_answer='Use 15s for slow networks')]
        d2_file = self.tmp / 'dec-r2.json'
        d2_file.write_bytes(dump(d2))
        header3 = self.project('--decisions', d2_file)
        self.assertEqual(header3['product_decisions'], d2)
        meta3, design3 = self.make_v3()
        meta3['candidate_set'] = header1['candidate_set']
        meta3['product_decisions'] = d2
        meta3['product_forks'] = []
        self.assertEqual(self.submit(dump_v3(meta3, design3))['SLOT_STATE'], 'completed_valid')
        self.project('--verify', '--decisions', d2_file)
        self.state('commit-phase2a')


if __name__ == '__main__':
    unittest.main()
