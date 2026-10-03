"""Bounded initial-live-guard contract oracle; stdlib, no runtime/lock/crypto executor.

Verifier outcomes are explicit fixtures. Concrete canonical bytes/digests and CAS
snapshots are independently compared. --baseline-ref tests only the existing
Protocol branch, via git objects; missing files/parse failures are not evidence.
"""
import argparse
import base64
import copy
import hashlib
import unittest
import closure_contract_regression as c
import final_p1_regression as f
import contract_regression as public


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
    effect = copy.deepcopy(c.fixture('effect-snapshot'))
    effect.update(status='none', external_identity=None, responsibility='none',
                  local_writer_live=False, terminality='none', effect_contract_digest=p['effect_contract_digest'])
    effect['snapshot_digest'] = f.hash_record('acf.finalize.effect-snapshot.v1', effect, ('snapshot_digest', 'sampled_at'))
    # The package's prepared Effect observation is the exact known snapshot.
    p['effect_snapshot_digest'] = effect['snapshot_digest']
    p['package_digest'] = f.hash_record('acf.finalize.package.v1', p, ('package_digest', 'published_at'))
    g['active_package_digest'] = p['package_digest']
    g['guard_digest'] = f.hash_record('acf.finalize.guard.v1', g, ('guard_digest', 'updated_at'))
    m['package_digest'] = pub['package_digest'] = p['package_digest']
    initial = dict(pub, state='not_attempted', revision=0)
    m['guard_publication_digest'] = rehash('guard_publication_digest', initial)
    m['marker_digest'] = rehash('candidate_marker_digest', m)
    pub['record_digest'] = rehash('guard_publication_digest', pub)
    pending['pending']['new_record_digest'] = g['guard_digest']
    pending['pending']['staged_record_locator'] = f"transactions/{p['operation_id']}/guard-history/1/{g['guard_digest']}.json"
    pending['record_digest'] = rehash('lookup_record_digest', pending)
    return dict(package=p, workspace=w, marker=m, publication=pub, proposal=g,
                proposal_locator=pending['pending']['staged_record_locator'], guard=copy.deepcopy(g),
                live_bytes=c.canonical(g), proposal_bytes=c.canonical(g), lookup=lookup,
                expected_lookup=copy.deepcopy(lookup), expected_publication=copy.deepcopy(pub),
                create_pending=pending, identity=identity, before_bytes=before_bytes,
                current_bytes=copy.deepcopy(before_bytes), receipt=None, lock_held=True,
                artifacts_verified=True, lookup_chain_verified=True, owner_verified=True, owner_valid=True,
                current_workspace=p['prepared_workspace_fingerprint'], current_head=p['expected_head'],
                current_effect=p['effect_snapshot_digest'], observations_verified=True,
                fresh_workspace=copy.deepcopy(w), fresh_effect=effect, observation_stable=True,
                effect_identity_verified=True, fresh_abort_gates=True,
                business_writes=0, owner_writes=0, formal_operation_count=1, normal_authority=False,
                now='2026-10-04T05:00:00Z')


def fresh_observation(x):
    """Verified typed current evidence; a review difference is not unknown evidence."""
    w, e, p = x['fresh_workspace'], x['fresh_effect'], x['package']
    assert x['observations_verified'] and x['observation_stable'] and x['effect_identity_verified']
    f.verify_workspace(w)
    assert (x['current_workspace'], x['current_head']) == (w['fingerprint']['fingerprint_digest'], w['components']['head'])
    assert e['snapshot_digest'] == x['current_effect'] == f.hash_record(
        'acf.finalize.effect-snapshot.v1', e, ('snapshot_digest', 'sampled_at'))
    assert e['effect_contract_digest'] == p['effect_contract_digest']
    assert e['status'] != 'unknown' and e['terminality'] != 'unknown' and e['responsibility'] != 'unknown'
    assert not e['local_writer_live']
    assert e['status'] == 'none' or e['external_identity'] is not None
    return dict(workspace_observation=dict(stability='stable', prepared_fingerprint=p['prepared_workspace_fingerprint'],
                current_fingerprint=x['current_workspace'], review_required=x['current_workspace'] != p['prepared_workspace_fingerprint']),
                effect_observation=copy.deepcopy(e), review_required=(
                x['current_workspace'] != p['prepared_workspace_fingerprint'] or x['current_head'] != p['expected_head']
                or x['current_effect'] != p['effect_snapshot_digest'] or not x['owner_valid']),
                authorization=dict(state='transaction_restricted', credential_authenticated=x['owner_valid'],
                                   write_authority_granted=False))


def drift(x, kind='untracked'):
    """Real content witness/component/fingerprint drift; prepared package is immutable."""
    w = x['fresh_workspace']
    if kind == 'head': w['components']['head'] = '2'*40
    else:
        data = b'user WIP retained verbatim'
        entry = dict(path='user-notes.txt', kind='file', content_digest=hashlib.sha256(data).hexdigest(), symlink_target=None)
        w['components']['untracked'].append(entry)
        w['content_witnesses'].append(dict(component='untracked', index=len(w['components']['untracked'])-1,
                                           digest_field='content_digest', bytes_b64=base64.b64encode(data).decode()))
        witness_paths = [(v, w['components']['untracked'][v['index']]['path'])
                         for v in w['content_witnesses'] if v['component']=='untracked']
        w['components']['untracked'].sort(key=lambda e: e['path'].encode())
        paths = [e['path'] for e in w['components']['untracked']]
        for witness, path in witness_paths: witness['index'] = paths.index(path)
    for name in f.COMPONENTS: w['fingerprint'][name+'_digest'] = rehash(name+'_digest', w['components'])
    w['fingerprint']['head'] = w['components']['head']
    w['fingerprint']['fingerprint_digest'] = f.hash_record('acf.finalize.workspace-fingerprint.v1', w['fingerprint'], ('fingerprint_digest', 'sampled_at'))
    w['package']['expected_head'] = w['components']['head']
    w['package']['prepared_workspace_fingerprint'] = w['fingerprint']['fingerprint_digest']
    w['package']['prepared_workspace_snapshot_digest'] = rehash('prepared_workspace_snapshot_digest', w['components'])
    w['package']['package_digest'] = f.hash_record('acf.finalize.package.v1', w['package'], ('package_digest', 'published_at'))
    x['current_head'] = w['components']['head']; x['current_workspace'] = w['fingerprint']['fingerprint_digest']


def reported_result(x, replay=False):
    """Invocation output only; no durable observation or mutation of x."""
    r = copy.deepcopy(c.fixture('operation-result')); p=x['package']; g=x['guard']
    r.update(command='operation recover',ok=True,error_code=None,exit_code=0,call_disposition='replayed' if replay else 'resumed',
             formal_operation_created=False,operation_existence='present',changed_files=[],runtime_changed_files=[],planned_runtime_changes=[])
    r['operation'].update(operation_id=p['operation_id'],client_request_id=p['client_request_id'],request_digest=p['request_digest'],
                          operation_state='prepared',active_plan_kind='original',active_plan_digest=g['active_plan_digest'],resolution_id=None)
    r['historical_result'].update(terminal_outcome=None,business_committed=False,domain_outcome=None,receipt_digest=None)
    r['transaction'].update(guard_state='prepared',requires_recovery=False,guard_operation_id=g['operation_id'],
                            guard_revision=1,transaction_integrity='all_before')
    r['cleanup']['reservation_state']='operation_owned'
    r.update(fresh_observation(x)); r['routing']='review' if r['review_required'] else 'no_action'
    if not replay: r['runtime_changed_files']=[f"transactions/{p['operation_id']}/guard-publication.json"]
    return r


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
        fresh_observation(x)  # Review-only drift may complete consumed metadata.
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


def owner_abort_closeout(x, stop=None):
    """Bounded existing owner-abort prefix: receipt → responsibilities → exact clear.

Fresh credential/Effect verifier verdicts are explicit inputs, not an executor.
"""
    p, g = x['package'], x['guard']
    if g is None and x['receipt'] is not None:
        try:
            r=x['receipt']
            for k in ('operation_id','task_instance_id','lease_id','generation','transaction_epoch','request_digest'):
                assert r[k]==p[k]
            assert r['canonical_result_digest']==rehash('canonical_result_digest',r)
            assert r['receipt_digest']==f.hash_record('acf.finalize.receipt.v1',r,('receipt_digest','published_at'))
            assert x['responsibility'] is not None
            assert x['lookup']['state']=='clean' and x['lookup']['pending'] is None
            assert x['lookup']['record_digest']==rehash('lookup_record_digest',x['lookup'])
        except (AssertionError,KeyError,TypeError): return 'refuse_zero_writes'
        return 'terminal_read_only_replay'
    try:
        assert x['lock_held'] and x['fresh_abort_gates'] and x['owner_valid'] and x['owner_verified']
        proof = copy.deepcopy(x); proof['receipt'] = None; proof['lookup'] = copy.deepcopy(x['expected_lookup'])
        assert complete(proof) == 'read_only_replay'
        fresh_observation(x)
        for t in p['targets']:
            b = x['current_bytes'][t['logical_target']]
            assert t['before_state'] == ('absent' if b is None else 'present')
            assert t['before_digest'] == (None if b is None else hashlib.sha256(b).hexdigest())
        assert c.owner_abort_eligible(guard_state=g['state'], plan_kind=g['active_plan_kind'],
            commit_started=g['commit_started'], commit_started_at=g['commit_started_at'],
            capability_valid=x['owner_valid'], all_before=x['current_bytes']==x['before_bytes'], publication_lineage_valid=True)
        r = dict(c.fixture('terminal-receipt'), **{k:p[k] for k in (
            'operation_id', 'finalize_scope_id', 'task_instance_id', 'client_request_id', 'request_digest',
            'lease_id', 'generation', 'transaction_epoch', 'original_plan_digest')}, terminal_outcome='aborted',
            business_committed=False, domain_outcome='owner_authorized_abort', effective_plan_kind='original',
            effective_plan_digest=g['active_plan_digest'], resolution_id=None, resolution_authority_digest=None,
            resolution_package_digest=None, effective_resolution_authority_digest=None,
            resolution_reauthorization_digests=[], initial_guard_cancellation=None,
            cleanup_intent_digest=p['cleanup_intent_source']['cleanup_intent_digest'])
        r['canonical_result_digest'] = rehash('canonical_result_digest', r)
        r['receipt_digest'] = f.hash_record('acf.finalize.receipt.v1', r, ('receipt_digest', 'published_at'))
        if x['receipt'] is not None: assert x['receipt'] == r
        receipt_pending = f.receipt_authority_prefix(x['expected_lookup'],r)
        receipt_clean = f.receipt_authority_clean(receipt_pending)
        assert x['lookup'] in (x['expected_lookup'],receipt_pending,receipt_clean)
        if x['receipt'] is None: assert x['lookup'] in (x['expected_lookup'],receipt_pending)
        reservation = x['reservation']; ledger = x['ledger']; entry = ledger['entries'][0]
        assert reservation['reservation_id'] == p['reservation_id'] == entry['reservation_id']
        for k in ('task_instance_id', 'operation_id', 'client_request_id', 'lease_id', 'generation'):
            assert reservation[k] == p[k] == r[k]
            assert (ledger if k=='task_instance_id' else entry)[k] == p[k]
        assert reservation['state'] == entry['state'] == 'operation_owned' and reservation['gc_state'] == 'none'
        assert ledger['accounting_state'] == 'clean' and ledger['pending_transition'] is None
        assert reservation['reservation_digest'] == entry['reservation_digest'] == f.hash_record(
            'acf.finalize.reservation.v1', reservation, ('reservation_digest','updated_at'))
        assert reservation['revision'] == entry['reservation_revision']
        assert ledger['held_total_bytes'] == sum(e['reserved_bytes']+e['resolution_extra_bytes'] for e in ledger['entries'])
        assert all(entry[k] == reservation[k] for k in ('reserved_bytes','resolution_extra_bytes'))
    except (AssertionError, KeyError, TypeError): return 'refuse_zero_writes'
    if x['receipt'] is None:
        x['lookup'] = receipt_pending
        x['receipt'] = r
    if stop == 'receipt': return 'interrupted'
    x['lookup'] = receipt_clean
    x['responsibility'] = dict(cleanup='not_required', index='not_required', handoff='not_required',
                                future_gc=(reservation['reservation_id'], reservation['revision'], reservation['reservation_digest']))
    if stop == 'responsibility': return 'interrupted'
    # Existing §6.1 exact guard/delete namespace publication; no successor clear.
    delete_pending = dict(receipt_clean,state='publishing',authority_revision=receipt_clean['authority_revision']+1,
        record_revision=receipt_clean['record_revision']+1,pending=dict(operation_id=g['operation_id'],namespace='guard',
        action='delete',record_locator='transaction-guard.json',expected_record_digest=g['guard_digest'],
        new_record_digest=None,staged_record_locator=None))
    delete_pending['record_digest']=rehash('lookup_record_digest',delete_pending)
    x['lookup']=delete_pending
    x['guard'] = None
    x['lookup']=f.receipt_authority_clean(delete_pending)
    return 'aborted_responsibilities_closed'


def abort_fixture(x):
    r = copy.deepcopy(c.fixture('reservation'))
    for k in ('reservation_id','task_instance_id','operation_id','client_request_id','lease_id','generation'): r[k] = x['package'][k]
    r['reservation_digest'] = f.hash_record('acf.finalize.reservation.v1', r, ('reservation_digest','updated_at'))
    entry = {k:r[k] for k in ('reservation_id','operation_id','client_request_id','lease_id','generation',
                              'state','reserved_bytes','resolution_extra_bytes','reservation_digest')}
    entry['reservation_revision'] = r['revision']
    x.update(reservation=r, ledger=dict(task_instance_id=r['task_instance_id'], accounting_state='clean',
             pending_transition=None, entries=[entry], held_total_bytes=r['reserved_bytes']+r['resolution_extra_bytes']), responsibility=None)


class InitialLiveGuardRegression(unittest.TestCase):
    def test_wip_review_contract(self):
        protocol = c.read(c.BASE + 'Protocol_State_Machine.md')
        branch = protocol.split('### 3.1 First guard publication recovery', 1)[1].split('### 3.2 ', 1)[0]
        self.assertIn('review-only observation drift', branch,
                      'P1: prepared-fingerprint equality traps consumed initial guard after benign WIP drift')
        self.assertNotIn('完整证据与 prepare observation 精确相等', branch)
        for clause in ('effect_observation', 'fresh owner abort', '不新增 durable observation', '未知/不稳定'):
            self.assertIn(clause, branch)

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
            x = example(); drift(x); x['current_bytes'][role] = b'third-state'
            with self.subTest(role=role): self.assert_refused(x)
        for key in ('current_workspace', 'current_head', 'current_effect'):
            x = example(); x[key] = 'changed'; self.assert_refused(x)
        for key in ('lock_held', 'artifacts_verified', 'lookup_chain_verified', 'owner_verified', 'observations_verified',
                    'observation_stable','effect_identity_verified'):
            x = example(); x[key] = False; self.assert_refused(x)

    def test_combined_wip_completion_fresh_owner_abort_terminal_closeout(self):
        for kind in ('untracked','head'):
            for stop in (None, 'receipt', 'responsibility'):
                x = example(); drift(x, kind); abort_fixture(x); before = copy.deepcopy(x)
                self.assertEqual(complete(x), 'completed_metadata_only')
                observation = fresh_observation(x)
                self.assertTrue(observation['review_required']); self.assertTrue(observation['workspace_observation']['review_required'])
                self.assertFalse(observation['authorization']['write_authority_granted'])
                self.assertEqual(x['guard'], before['guard']); self.assertEqual(x['lookup'], before['lookup'])
                # The metadata observation grants no abort authority; owner gates
                # and future-GC responsibility must be freshly proven separately.
                for field in ('owner_valid','fresh_abort_gates'):
                    bad = copy.deepcopy(x); bad[field] = False; snap = copy.deepcopy(bad)
                    self.assertEqual(owner_abort_closeout(bad), 'refuse_zero_writes'); self.assertEqual(bad, snap)
                bad = copy.deepcopy(x); bad['ledger']['held_total_bytes'] = 0; snap = copy.deepcopy(bad)
                self.assertEqual(owner_abort_closeout(bad), 'refuse_zero_writes'); self.assertEqual(bad, snap)
                result = owner_abort_closeout(x, stop)
                if stop:
                    self.assertEqual(result, 'interrupted'); self.assertIsNotNone(x['guard'])
                    receipt = copy.deepcopy(x['receipt'])
                    self.assertEqual(owner_abort_closeout(x), 'aborted_responsibilities_closed')
                    self.assertEqual(x['receipt'], receipt)
                else: self.assertEqual(result, 'aborted_responsibilities_closed')
                r = x['receipt']
                self.assertEqual((r['terminal_outcome'],r['domain_outcome'],r['business_committed']), ('aborted','owner_authorized_abort',False))
                for k in ('operation_id','task_instance_id','lease_id','generation','transaction_epoch','request_digest'):
                    self.assertEqual(r[k], before['package'][k])
                self.assertEqual(r['canonical_result_digest'], rehash('canonical_result_digest',r))
                self.assertEqual(r['receipt_digest'], f.hash_record('acf.finalize.receipt.v1',r,('receipt_digest','published_at')))
                self.assertIsNone(x['guard']); self.assertIsNotNone(x['responsibility']['future_gc'])
                self.assertEqual((x['lookup']['state'],x['lookup']['pending']),('clean',None))
                self.assertEqual(x['lookup']['authority_revision'],before['lookup']['authority_revision']+2)
                self.assertEqual(x['lookup']['record_revision'],before['lookup']['record_revision']+4)
                self.assertEqual(x['lookup']['record_digest'],rehash('lookup_record_digest',x['lookup']))
                for key in ('current_bytes','fresh_workspace','fresh_effect','reservation','ledger','package','marker','proposal'):
                    self.assertEqual(x[key],before[key],key)
                self.assertEqual((x['business_writes'],x['owner_writes'],x['formal_operation_count']), (0,0,1))
                snap = copy.deepcopy(x); self.assertEqual(owner_abort_closeout(x),'terminal_read_only_replay'); self.assertEqual(x,snap)

    def test_known_effect_review_drift_and_unsafe_evidence(self):
        x = example(); e=x['fresh_effect']
        e.update(status='submitted', external_identity='external-1', responsibility='external_system', terminality='nonterminal')
        e['snapshot_digest'] = f.hash_record('acf.finalize.effect-snapshot.v1',e,('snapshot_digest','sampled_at'))
        x['current_effect'] = e['snapshot_digest']; before=copy.deepcopy(x)
        self.assertEqual(complete(x), 'completed_metadata_only')
        observation=fresh_observation(x)
        self.assertTrue(observation['review_required']); self.assertEqual(observation['effect_observation'],e)
        self.assertEqual(x['current_bytes'],before['current_bytes']); self.assertEqual(x['guard'],before['guard'])
        for key,value in (('status','unknown'),('terminality','unknown'),('responsibility','unknown'),
                          ('local_writer_live',True),('effect_contract_digest','b'*64),('external_identity',None)):
            bad=example(); bad['fresh_effect']=copy.deepcopy(e); bad['fresh_effect'][key]=value
            bad['fresh_effect']['snapshot_digest']=f.hash_record('acf.finalize.effect-snapshot.v1',bad['fresh_effect'],('snapshot_digest','sampled_at'))
            bad['current_effect']=bad['fresh_effect']['snapshot_digest']; self.assert_refused(bad)

    def test_wip_response_loss_replay_reports_fresh_review_without_metadata_writes(self):
        x=example(); drift(x); self.assertEqual(complete(x),'completed_metadata_only')
        pub=copy.deepcopy(x['publication']); first=fresh_observation(x)
        drift(x,'head'); x['now']='2026-10-04T06:00:00Z'; before=copy.deepcopy(x)
        self.assertEqual(complete(x),'read_only_replay'); self.assertEqual(x,before)
        current=fresh_observation(x)
        self.assertNotEqual(first['workspace_observation']['current_fingerprint'],current['workspace_observation']['current_fingerprint'])
        self.assertTrue(current['review_required']); self.assertFalse(current['authorization']['write_authority_granted'])
        self.assertEqual(x['publication'],pub)

    def test_public_review_observation_and_permissions(self):
        x=example(); drift(x); self.assertEqual(complete(x),'completed_metadata_only')
        for replay in (False,True):
            r=reported_result(x,replay); public.assert_projection(r)
            self.assertEqual(r['effect_observation'],x['fresh_effect'])
            self.assertEqual(r['workspace_observation']['current_fingerprint'],x['current_workspace'])
            self.assertEqual((r['review_required'],r['routing'],r['authorization']['write_authority_granted']), (True,'review',False))
            for key,value in (('routing','no_action'),('routing','normal_handoff')):
                bad=copy.deepcopy(r); bad[key]=value
                with self.assertRaises(AssertionError): public.assert_projection(bad)
            bad=copy.deepcopy(r); bad['authorization']['write_authority_granted']=True
            with self.assertRaises(AssertionError): public.assert_projection(bad)
            if replay: self.assertEqual([r[k] for k in ('changed_files','runtime_changed_files','planned_runtime_changes')],[[],[],[]])
        self.assertEqual(c.schema('operation-result')['properties']['effect_observation']['$ref'],'effect-snapshot.schema.json')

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
    suite = (unittest.TestSuite([InitialLiveGuardRegression('test_wip_review_contract')])
             if args.baseline_ref else unittest.defaultTestLoader.loadTestsFromTestCase(InitialLiveGuardRegression))
    result = unittest.TextTestRunner(verbosity=2).run(suite)
    raise SystemExit(0 if result.wasSuccessful() else 1)
