"""WS027 two P1 contract counterexamples; no Phase B/C runtime.

--baseline-ref reads existing code/vectors via git show, without checkout or
regeneration. Exactly the two old acceptance flaws must fail (exit=1).
"""
import argparse
import base64
import copy
import hashlib
import json
import unittest
import closure_contract_regression as c
import final_p1_regression as f
import initial_live_guard_regression as live

ORACLE = f.verify_workspace
WORKSPACE = None


def rehash_workspace(w):
    """Build self-consistent parents even for inadmissible leaves/submodules."""
    ss = c.specs()
    components, fingerprint, package = (w[k] for k in ('components', 'fingerprint', 'package'))
    for name in f.COMPONENTS:
        fingerprint[name + '_digest'] = c.digest(ss[name + '_digest'], components)
    fingerprint['fingerprint_digest'] = f.hash_record('acf.finalize.workspace-fingerprint.v1', fingerprint, ('fingerprint_digest', 'sampled_at'))
    package['prepared_workspace_fingerprint'] = fingerprint['fingerprint_digest']
    package['prepared_workspace_snapshot_digest'] = c.digest(ss['prepared_workspace_snapshot_digest'], components)
    package['package_digest'] = f.hash_record('acf.finalize.package.v1', package, ('package_digest', 'published_at'))


class WorkspaceFlawRegression(unittest.TestCase):
    def test_raw_sha256_leaves_rejected_even_with_consistent_parents(self):
        w = copy.deepcopy(WORKSPACE)
        w['components']['submodule'] = []
        for witness in w['content_witnesses']:
            data = base64.b64decode(witness['bytes_b64'], validate=True)
            raw = hashlib.sha256(data).hexdigest()
            self.assertNotEqual(raw, c.content_digest(data))
            w['components'][witness['component']][witness['index']][witness['digest_field']] = raw
        rehash_workspace(w)
        with self.assertRaises(AssertionError, msg='P1-1: raw SHA256(bytes) accepted as frozen content leaf'):
            ORACLE(w)

    def test_dirty_internal_wip_same_old_fingerprint_both_rejected(self):
        # Old projection cannot distinguish two real internal byte witnesses.
        internal_bytes = (b'first uncommitted internal WIP\n', b'changed uncommitted internal WIP\n')
        self.assertNotEqual(internal_bytes[0], internal_bytes[1])
        states = []
        for data in internal_bytes:
            w = copy.deepcopy(WORKSPACE)
            w['components']['submodule'] = [dict(path='sub', head='3' * 40, index_head='3' * 40, dirty=True)]
            rehash_workspace(w)
            states.append((data, w))
        self.assertEqual(states[0][1], states[1][1], 'old path/head/index_head/dirty projection must be identical')
        accepted = []
        for data, w in states:
            before = copy.deepcopy(w)
            try:
                ORACLE(w)
            except AssertionError:
                pass
            else:
                accepted.append(data)
            self.assertEqual(w, before)
        self.assertEqual(accepted, [], 'P1-2: both invisible internal WIP states must fail closed')


class WorkspaceBoundaryRegression(unittest.TestCase):
    def test_fixed_leaf_wire_hashes_and_safe_empty_component(self):
        v = f.vectors()
        f.verify_workspace(v['workspace'])
        self.assertEqual(v['workspace']['components']['submodule'], [])
        self.assertEqual(len(v['content_golden_vectors']), len(v['workspace']['content_witnesses']))
        for leaf, witness in zip(v['content_golden_vectors'], v['workspace']['content_witnesses']):
            self.assertTrue(all(leaf[k] == witness[k] for k in witness))
            wire = leaf['domain'].encode('ascii') + b'\0' + base64.b64decode(leaf['bytes_b64'], validate=True)
            self.assertEqual(leaf['domain'], 'acf.finalize.workspace-content.v1')
            self.assertEqual(wire.hex(), leaf['wire_hex'])
            self.assertEqual(hashlib.sha256(wire).hexdigest(), leaf['sha256'])
            entry = v['workspace']['components'][leaf['component']][leaf['index']]
            self.assertEqual(entry[leaf['digest_field']], leaf['sha256'])

    def test_schema_and_frozen_prepare_recovery_boundary(self):
        props = c.schema('workspace-components')['properties']
        self.assertEqual(props['submodule']['maxItems'], 0)
        self.assertEqual(props['index_stage']['items']['properties']['mode']['not'], dict(const='160000'))
        for path in ('Schema_Catalog.md', 'Protocol_State_Machine.md', 'Test_Contract.md'):
            text = c.read(c.BASE + path)
            self.assertIn('submodule', text)
            self.assertIn('160000', text)
            self.assertIn('raw SHA256(bytes)', text)
        for dirty in (False, True):
            for head in ('3' * 40, '4' * 40):
                w = copy.deepcopy(WORKSPACE)
                w['components']['submodule'] = [dict(path='sub', head=head, index_head='3' * 40, dirty=dirty)]
                rehash_workspace(w)
                with self.assertRaises(AssertionError):
                    f.verify_workspace(w)
        w = copy.deepcopy(WORKSPACE)
        w['components']['index_stage'][0]['mode'] = '160000'
        rehash_workspace(w)
        with self.assertRaises(AssertionError):
            f.verify_workspace(w)
        w = copy.deepcopy(WORKSPACE)
        del w['components']['submodule']
        with self.assertRaises(AssertionError):
            f.verify_workspace(w)

    def test_fresh_recovery_submodule_or_gitlink_zero_writes(self):
        for kind in ('submodule', 'gitlink'):
            x = live.example()
            w = x['fresh_workspace']
            if kind == 'submodule':
                w['components']['submodule'] = [dict(path='sub', head='3' * 40, index_head='3' * 40, dirty=True)]
            else:
                w['components']['index_stage'][0]['mode'] = '160000'
            rehash_workspace(w)
            x['current_workspace'] = w['fingerprint']['fingerprint_digest']
            before = copy.deepcopy(x)
            self.assertEqual(live.complete(x), 'review_zero_writes')
            self.assertEqual(x, before)
            self.assertEqual((x['business_writes'], x['owner_writes']), (0, 0))


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--baseline-ref')
    args = parser.parse_args()
    c.BASELINE = args.baseline_ref
    if args.baseline_ref:
        # Existing baseline script and vectors must parse/import successfully;
        # setup errors are not the expected two behavioural assertion failures.
        path = c.BASE + 'validation/final_p1_regression.py'
        namespace = dict(__name__='ws027_baseline_final_p1')
        exec(compile(c.read(path), path, 'exec'), namespace)
        ORACLE = namespace['verify_workspace']
        WORKSPACE = json.loads(c.read(c.BASE + 'validation/final_p1_golden_vectors.json'))['workspace']
        ORACLE(copy.deepcopy(WORKSPACE))  # Prove valid baseline setup first.
        suite = unittest.defaultTestLoader.loadTestsFromTestCase(WorkspaceFlawRegression)
    else:
        WORKSPACE = f.vectors()['workspace']
        suite = unittest.TestSuite(unittest.defaultTestLoader.loadTestsFromTestCase(k) for k in (
            WorkspaceFlawRegression, WorkspaceBoundaryRegression))
    result = unittest.TextTestRunner(verbosity=2).run(suite)
    if args.baseline_ref:
        print(f'Baseline evidence: tests={result.testsRun}; failures={len(result.failures)}; errors={len(result.errors)}', flush=True)
    raise SystemExit(0 if result.wasSuccessful() else 1)
