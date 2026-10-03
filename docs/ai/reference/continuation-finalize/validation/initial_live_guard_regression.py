"""Bounded initial-live-guard contract oracle; stdlib, no runtime/lock/crypto executor.

Verifier outcomes are explicit fixtures. Concrete canonical bytes/digests and CAS
snapshots are independently compared. --baseline-ref tests only the existing
Protocol branch, via git objects; missing files/parse failures are not evidence.
"""
import argparse
import copy
import hashlib
import unittest
import closure_contract_regression as c
import final_p1_regression as f


def rehash(kind, record):
    spec = c.specs()[kind]
    return c.digest(spec, record)


def example():
    # Start with the checked-in package/workspace and exact six-target contract.
    w = copy.deepcopy(f.vectors()['workspace'])
    p = w['package']
    before_bytes = {t['logical_target']: (b'original:' + t['logical_target'].encode()
                    if t['before_state'] == 'present' else None) for t in p['targets']}
    for t in p['targets']:
        b = before_bytes[t['logical_target']]
        t['before_digest'] = hashlib.sha256(b).hexdigest() if b is not None else None
    p['package_digest'] = f.hash_record('acf.finalize.package.v1', p, ('package_digest', 'published_at'))
    g = copy.deepcopy(f.vectors()['recovery']['clean']['approval']['initial_guard'])
    for k in ('operation_id', 'finalize_scope_id', 'client_request_id', 'lease_id', 'generation', 'transaction_epoch'):
        g[k] = p[k]
    g.update(active_plan_digest=p['original_plan_digest'], active_package_digest=p['package_digest'])
    g['guard_digest'] = f.hash_record('acf.finalize.guard.v1', g, ('guard_digest', 'updated_at'))
    pub = dict(c.fixture('guard-publication'), task_instance_id=p['task_instance_id'],
               operation_id=p['operation_id'], transaction_epoch=p['transaction_epoch'],
               package_digest=p['package_digest'], state='not_attempted', revision=0,
               published_guard_revision=None, published_guard_digest=None, initial_guard_cancellation=None)
    pub['record_digest'] = rehash('guard_publication_digest', pub)
    m = dict(c.fixture('candidate-marker'), **{k: pub[k] for k in (
        'task_instance_id', 'operation_id', 'transaction_epoch', 'package_digest')},
        guard_publication_digest=pub['record_digest'])
    m['marker_digest'] = rehash('candidate_marker_digest', m)
    pub.update(state='publish_intent', revision=1)
    pub['record_digest'] = rehash('guard_publication_digest', pub)
    clean = dict(c.fixture('lookup-authority'), task_instance_id=p['task_instance_id'],
                 state='clean', pending=None, authority_revision=3, record_revision=7, last_guard_cancellation=None)
    clean['record_digest'] = rehash('lookup_record_digest', clean)
    pending = dict(clean, state='publishing', authority_revision=4, record_revision=8,
                   pending=dict(operation_id=p['operation_id'], namespace='guard', action='create',
                                record_locator='transaction-guard.json', expected_record_digest=None,
                                new_record_digest=g['guard_digest'],
                                staged_record_locator=f"transactions/{p['operation_id']}/guard-history/1/{g['guard_digest']}.json"))
    pending['record_digest'] = rehash('lookup_record_digest', pending)
    # Deterministic kill point: live bytes consumed, pending completion durable,
    # but the following publication CAS has not occurred.
    lookup = dict(pending, state='clean', pending=None, record_revision=9)
    lookup['record_digest'] = rehash('lookup_record_digest', lookup)
    identity = {k: p[k] for k in ('task_instance_id', 'task_id', 'operation_id', 'finalize_scope_id',
                'client_request_id', 'request_digest', 'lease_id', 'generation', 'transaction_epoch')}
    return dict(package=p, workspace=w, marker=m, publication=pub, proposal=g,
                proposal_locator=pending['pending']['staged_record_locator'], guard=copy.deepcopy(g),
                live_bytes=c.canonical(g), proposal_bytes=c.canonical(g), lookup=lookup,
                expected_lookup=copy.deepcopy(lookup), expected_publication=copy.deepcopy(pub),
                create_pending=pending, identity=identity, before_bytes=before_bytes,
                current_bytes=copy.deepcopy(before_bytes), receipt=None, lock_held=True,
                artifacts_verified=True, lookup_chain_verified=True, owner_verified=True, owner_valid=True,
                current_workspace=p['prepared_workspace_fingerprint'], current_head=p['expected_head'],
                current_effect=p['effect_snapshot_digest'], observations_verified=True,
                business_writes=0, owner_writes=0, formal_operation_count=1, normal_authority=False,
                now='2026-10-04T05:00:00Z')


def complete(x):
    """Only §3.1 branch3. Every rejection leaves the entire input unchanged."""
    try:
        p, g, proposal, pub, a, m = (x[k] for k in ('package', 'guard', 'proposal', 'publication', 'lookup', 'marker'))
        assert all(x[k] for k in ('lock_held', 'artifacts_verified', 'lookup_chain_verified',
                                 'owner_verified', 'observations_verified'))
        assert x['receipt'] is None
        assert x['identity'] == {k: p[k] for k in x['identity']}
        assert f.hash_record('acf.finalize.package.v1', p, ('package_digest', 'published_at')) == p['package_digest']
        assert p['guard_publication_locator'] == 'guard-publication.json'
        assert a == x['expected_lookup'] and (a['state'], a['pending']) == ('clean', None)
        assert a['task_instance_id'] == p['task_instance_id']
        assert rehash('lookup_record_digest', a) == a['record_digest']
        assert m['marker_digest'] == rehash('candidate_marker_digest', m)
        assert pub['record_digest'] == rehash('guard_publication_digest', pub)
        for k in ('task_instance_id', 'operation_id', 'transaction_epoch', 'package_digest'):
            assert m[k] == pub[k] == p[k]
        initial = dict(pub, state='not_attempted', revision=0, published_guard_revision=None,
                       published_guard_digest=None, initial_guard_cancellation=None)
        assert m['guard_publication_digest'] == rehash('guard_publication_digest', initial)
        assert g == proposal and x['live_bytes'] == x['proposal_bytes'] == c.canonical(g)
        assert g['guard_digest'] == f.hash_record('acf.finalize.guard.v1', g, ('guard_digest', 'updated_at'))
        assert x['proposal_locator'] == f"transactions/{p['operation_id']}/guard-history/1/{g['guard_digest']}.json"
        assert (g['state'], g['active_plan_kind'], g['guard_revision'], g['commit_started'],
                g['commit_started_at'], g['resolution_id'], g['previous_guard_digest'],
                g['consumed_reauthorization_digest']) == ('prepared', 'original', 1, False, None, None, None, None)
        for k in ('operation_id', 'finalize_scope_id', 'client_request_id', 'lease_id', 'generation', 'transaction_epoch'):
            assert g[k] == p[k]
        assert g['active_package_digest'] == p['package_digest'] and g['active_plan_digest'] == p['original_plan_digest']
        assert pub['initial_guard_cancellation'] is None
        if pub['state'] == 'published':
            assert (pub['revision'], pub['published_guard_revision'], pub['published_guard_digest']) == (2, 1, g['guard_digest'])
            return 'read_only_replay'
        assert pub == x['expected_publication']
        assert (pub['state'], pub['revision'], pub['published_guard_revision'], pub['published_guard_digest']) == ('publish_intent', 1, None, None)
        f.verify_workspace(x['workspace'])
        assert x['workspace']['package'] == p
        assert (x['current_workspace'], x['current_head'], x['current_effect']) == (
            p['prepared_workspace_fingerprint'], p['expected_head'], p['effect_snapshot_digest'])
        assert [t['logical_target'] for t in p['targets']] == c.ROLES
        assert set(x['current_bytes']) == set(x['before_bytes']) == set(c.ROLES)
        for t in p['targets']:
            b = x['current_bytes'][t['logical_target']]
            assert b == x['before_bytes'][t['logical_target']]
            assert t['before_state'] == ('absent' if b is None else 'present')
            assert t['before_digest'] == (None if b is None else hashlib.sha256(b).hexdigest())
    except (AssertionError, KeyError, TypeError):
        return 'review_zero_writes'
    pub.update(state='published', revision=2, published_guard_revision=1,
               published_guard_digest=g['guard_digest'], updated_at=x['now'])
    pub['record_digest'] = rehash('guard_publication_digest', pub)
    return 'completed_metadata_only'


class InitialLiveGuardRegression(unittest.TestCase):
    def test_frozen_exact_branch(self):
        protocol = c.read(c.BASE + 'Protocol_State_Machine.md')
        branch = protocol.split('### 3.1 First guard publication recovery', 1)[1].split('### 3.2 ', 1)[0]
        self.assertIn('3. **initial-live-guard completion', branch,
                      'P1: no recovery branch for durable initial live guard + clean lookup + intent/1')
        for clause in ('last_guard_cancellation', 'request_digest', 'commit_started_at=null',
                       '不得重建 pending', 'authorization.write_authority_granted=false',
                       'expiry/revocation/credential rotation', '三项 change lists 为空', 'cancelled fence 禁止 completion'):
            self.assertIn(clause, branch)

    def test_crash_prefix_owner_valid_and_only_publication_changes(self):
        x = example(); before = copy.deepcopy(x)
        self.assertEqual(x['lookup']['record_revision'], x['create_pending']['record_revision'] + 1)
        self.assertEqual(x['lookup']['authority_revision'], x['create_pending']['authority_revision'])
        self.assertEqual(complete(x), 'completed_metadata_only')
        self.assertEqual({k: v for k, v in x.items() if k != 'publication'},
                         {k: v for k, v in before.items() if k != 'publication'})
        self.assertEqual((x['publication']['state'], x['publication']['revision']), ('published', 2))
        self.assertEqual(x['publication']['record_digest'], rehash('guard_publication_digest', x['publication']))
        self.assertFalse(x['normal_authority'])

    def test_owner_invalid_completion_and_cancellation_handoff(self):
        for reason in ('expiry', 'revocation', 'credential_rotation'):
            x = example(); x.update(owner_valid=False, owner_reason=reason)
            self.assertEqual(complete(x), 'completed_metadata_only')
            self.assertFalse(x['normal_authority']); self.assertFalse(x['owner_valid'])
        # Before consumption: use the existing externally approved cancellation.
        for state in ('clean', 'pending'):
            absent = copy.deepcopy(f.vectors()['recovery'][state])
            self.assertEqual(f.cancel_initial(absent), 'aborted_zero_business_writes')
            self.assertIsNone(absent['guard']); self.assertEqual(absent['business_writes'], 0)
            # After consumption: even exact initial guard prohibits cancellation.
            live = copy.deepcopy(f.vectors()['recovery'][state])
            live['guard'] = copy.deepcopy(live['approval']['initial_guard'])
            before = copy.deepcopy(live)
            self.assertEqual(f.cancel_initial(live), 'refuse_zero_writes'); self.assertEqual(live, before)

    def test_cas_response_loss_and_replay_preserve_first_bytes(self):
        x = example(); unchanged = copy.deepcopy(x)
        self.assertEqual(complete(x), 'completed_metadata_only')  # retry after pre-CAS crash
        pub = copy.deepcopy(x['publication']); x['now'] = '2026-10-04T06:00:00Z'
        x['owner_valid'] = False
        x['current_bytes']['state.json'] = b'later-observation'
        x['current_workspace'] = 'later-workspace'
        before = copy.deepcopy(x)
        self.assertEqual(complete(x), 'read_only_replay'); self.assertEqual(x, before)
        self.assertEqual(x['publication'], pub)
        self.assertEqual(unchanged['lookup'], x['lookup'])

    def assert_refused(self, x):
        before = copy.deepcopy(x)
        self.assertEqual(complete(x), 'review_zero_writes'); self.assertEqual(x, before)

    def test_stale_lookup_full_cas_and_pending_zero_writes(self):
        for k in ('task_instance_id', 'authority_epoch', 'authority_revision', 'record_revision',
                  'state', 'pending', 'last_guard_cancellation', 'record_digest', 'updated_at'):
            x = example(); value = x['lookup'][k]
            x['lookup'][k] = value + 1 if type(value) is int else 'changed'
            if k != 'record_digest': x['lookup']['record_digest'] = rehash('lookup_record_digest', x['lookup'])
            with self.subTest(field=k): self.assert_refused(x)
        x = example(); x['lookup'] = x['create_pending']; self.assert_refused(x)

    def test_guard_proposal_marker_package_receipt_and_successor_zero_writes(self):
        for target, field in (('guard', k) for k in ('operation_id', 'transaction_epoch', 'lease_id', 'generation',
                              'guard_revision', 'guard_digest', 'state', 'commit_started', 'updated_at')):
            x = example(); value = x[target][field]
            x[target][field] = value + 1 if type(value) is int else True if type(value) is bool else 'changed'
            with self.subTest(field=field): self.assert_refused(x)
        for target, field in (('proposal', 'updated_at'), ('proposal', 'active_plan_digest'),
                              ('marker', 'guard_publication_digest'), ('package', 'request_digest'),
                              ('publication', 'revision'), ('publication', 'initial_guard_cancellation')):
            x = example(); x[target][field] = 'changed'; self.assert_refused(x)
        for key in ('proposal_locator', 'proposal_bytes', 'live_bytes', 'receipt'):
            x = example(); x[key] = 'changed'; self.assert_refused(x)
        # A self-consistent successor cannot pass the old identity/lookup CAS.
        x = example(); x['guard']['operation_id'] = 'successor'; x['guard']['generation'] += 1
        x['guard']['guard_digest'] = f.hash_record('acf.finalize.guard.v1', x['guard'], ('guard_digest', 'updated_at'))
        x['proposal'] = copy.deepcopy(x['guard']); x['live_bytes'] = x['proposal_bytes'] = c.canonical(x['guard'])
        x['proposal_locator'] = f"transactions/{x['guard']['operation_id']}/guard-history/1/{x['guard']['guard_digest']}.json"
        self.assert_refused(x)
        # Rehash a forged package and every dependent record: internally
        # consistent hashes cannot replace the requested task/operation identity.
        x = example(); x['package']['request_digest'] = 'b'*64
        x['package']['package_digest'] = f.hash_record('acf.finalize.package.v1', x['package'], ('package_digest', 'published_at'))
        x['guard']['active_package_digest'] = x['package']['package_digest']
        x['guard']['guard_digest'] = f.hash_record('acf.finalize.guard.v1', x['guard'], ('guard_digest', 'updated_at'))
        x['proposal'] = copy.deepcopy(x['guard']); x['live_bytes'] = x['proposal_bytes'] = c.canonical(x['guard'])
        x['proposal_locator'] = f"transactions/{x['guard']['operation_id']}/guard-history/1/{x['guard']['guard_digest']}.json"
        x['publication']['package_digest'] = x['marker']['package_digest'] = x['package']['package_digest']
        x['publication']['record_digest'] = rehash('guard_publication_digest', x['publication'])
        initial = dict(x['publication'], state='not_attempted', revision=0)
        x['marker']['guard_publication_digest'] = rehash('guard_publication_digest', initial)
        x['marker']['marker_digest'] = rehash('candidate_marker_digest', x['marker'])
        x['expected_publication'] = copy.deepcopy(x['publication'])
        self.assert_refused(x)
        x = example(); x['publication'].update(state='cancelled', revision=2, initial_guard_cancellation={'locator': 'cancel.json', 'digest': 'a'*64})
        x['publication']['record_digest'] = rehash('guard_publication_digest', x['publication']); self.assert_refused(x)

    def test_each_target_observation_and_fresh_verifier_failures(self):
        for role in c.ROLES:
            x = example(); x['current_bytes'][role] = b'third-state'
            with self.subTest(role=role): self.assert_refused(x)
        for key in ('current_workspace', 'current_head', 'current_effect'):
            x = example(); x[key] = 'changed'; self.assert_refused(x)
        for key in ('lock_held', 'artifacts_verified', 'lookup_chain_verified', 'owner_verified', 'observations_verified'):
            x = example(); x[key] = False; self.assert_refused(x)

    def test_published_advanced_guard_terminal_or_successor_never_rewrites(self):
        for kind in ('advanced', 'terminal', 'successor'):
            x = example(); self.assertEqual(complete(x), 'completed_metadata_only')
            if kind == 'terminal': x['receipt'] = {'operation_id': x['package']['operation_id']}
            elif kind == 'advanced': x['guard']['guard_revision'] += 1
            else: x['guard']['operation_id'] = 'successor'
            # This narrow oracle delegates to ordinary direct lookup/lineage.
            self.assert_refused(x)


if __name__ == '__main__':
    parser = argparse.ArgumentParser()
    parser.add_argument('--baseline-ref')
    args = parser.parse_args()
    c.BASELINE = args.baseline_ref
    suite = (unittest.TestSuite([InitialLiveGuardRegression('test_frozen_exact_branch')])
             if args.baseline_ref else unittest.defaultTestLoader.loadTestsFromTestCase(InitialLiveGuardRegression))
    result = unittest.TextTestRunner(verbosity=2).run(suite)
    raise SystemExit(0 if result.wasSuccessful() else 1)
