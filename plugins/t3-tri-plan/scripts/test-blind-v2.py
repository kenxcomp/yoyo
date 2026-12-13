"""Offline regression for the standalone blind-role and v2 receipt protocol."""
import copy
import hashlib
import json
import os
from pathlib import Path
import subprocess
from tempfile import TemporaryDirectory
import unittest


HERE = Path(__file__).resolve().parent
REFS = HERE.parent / 'references'
FIXTURE = HERE / 'fixtures' / 'blind-v2.json'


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

    def command(self, *args, ok=True):
        env = {**os.environ, 'T3_TRI_PLAN_CONFIG': str(self.tmp / 'empty-config.json')}
        result = subprocess.run(args, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                                env=env, cwd=self.tmp, timeout=20)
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
        stdout = self.command('bash', HERE / 't3-tri-plan-state.sh', action, '--task',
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

    def prepare(self):
        self.repo = self.tmp / 'repo'
        self.task = self.repo / '.trellis/tasks/任务 多语言'
        self.task.mkdir(parents=True)
        self.plans = self.task / 'research/plans'
        self.command('git', 'init', '-q', self.repo)
        (self.task / 'task.json').write_text('{"status":"planning","id":"task"}')
        self.prd = self.task / 'prd.md'
        self.prd.write_text('保留历史条目')
        self.state('commit-phase0')
        targets = [dict(providerInstanceId=f'private-{i}', model=f'private-model-{i}')
                   for i in range(3)]
        target = self.tmp / 'target.json'
        target.write_bytes(dump(targets))
        run = self.state('prepare-design', '--slots-json', target, '--owner', 'private-owner')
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
        target.write_bytes(dump(targets[0]))
        return self.state('prepare-judge', '--target-json', target, '--owner', 'private-owner')['RUN_ID']

    def test_real_transaction_forks_lock_and_reveal(self):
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
        self.state('commit-phase2b', '--assemble')
        final = (self.plans / 'synthesis.md').read_bytes()
        self.assertTrue(final.startswith(prefix))
        self.assertIn(b'## Attribution Reveal', final[len(prefix):])
        self.assertEqual((self.task / 'design.md').read_text(), self.obj['initial_design_markdown'])


if __name__ == '__main__':
    unittest.main()
