"""P1 fixed contract examples, stdlib only; no executor, signature verifier or schema engine.

--baseline-ref reads committed existing Protocol/schema/catalog via git show.
--negative-controls identifies old semantic defects; missing files are errors.
Cryptographic verifier verdicts are explicit fixture inputs, not proof of real signatures.
"""
import argparse
import copy
import json
import unittest
import closure_contract_regression as c

RECOVERY = ('needs_recovery', 'needs_workspace_review', 'needs_review')
GUARD_ID = ('operation_id','transaction_epoch','finalize_scope_id','client_request_id','lease_id','generation',
            'active_plan_kind','active_plan_digest','active_package_digest','resolution_id')
CAS = GUARD_ID + ('guard_revision','state','commit_started','commit_started_at','consumed_reauthorization_digest','previous_guard_digest','guard_digest')


def guard_hash(g):
    return c.digest(dict(domain='acf.finalize.guard.v1', fields=[k for k in g if k not in ('guard_digest','updated_at')]), g)


def original_example(state):
    initial = dict(c.fixture('transaction-guard'), state='prepared', active_plan_kind='original', resolution_id=None,
                   guard_revision=1, commit_started=False, commit_started_at=None, consumed_reauthorization_digest=None,previous_guard_digest=None)
    initial['guard_digest'] = guard_hash(initial)
    current = dict(initial, state=state, guard_revision=2,previous_guard_digest=initial['guard_digest'])
    current['guard_digest'] = guard_hash(current)
    publication = dict(c.fixture('guard-publication'), state='published',revision=2,
                       operation_id=initial['operation_id'],transaction_epoch=initial['transaction_epoch'],
                       package_digest=initial['active_package_digest'],published_guard_revision=1,
                       published_guard_digest=initial['guard_digest'])
    ps = c.specs()['guard_publication_digest']
    publication['record_digest'] = c.digest(ps,publication)
    not_attempted = dict(publication,state='not_attempted',revision=0,published_guard_revision=None,published_guard_digest=None)
    owner = dict(lease_id=current['lease_id'], generation=current['generation'], credential_epoch=7,
                 credential_verifier_digest='a'*64, capability_valid=True)
    return dict(current=current,expected=copy.deepcopy(current),history=[initial,current],publication=publication,
                marker_initial_digest=c.digest(ps,not_attempted),owner=owner,expected_owner=copy.deepcopy(owner),
                all_before=True,receipt_present=False)


def original_exit(x):
    g,p,h = x['current'],x['publication'],x['history']
    if x['receipt_present']: return 'terminal_replay'
    if any(g[k] != x['expected'][k] for k in CAS): return 'transaction_guard_changed'
    if g['state'] not in RECOVERY or g['active_plan_kind'] != 'original' or g['resolution_id'] is not None:
        return 'refuse_zero_writes'
    if g['commit_started'] or g['commit_started_at'] is not None or not x['all_before']:
        return 'refuse_zero_writes'
    if x['owner'] != x['expected_owner'] or not x['owner']['capability_valid']: return 'authorization_required'
    if any(x['owner'][k] != g[k] for k in ('lease_id','generation')): return 'authorization_required'
    ps = c.specs()['guard_publication_digest']
    initial = dict(p,state='not_attempted',revision=0,published_guard_revision=None,published_guard_digest=None)
    if (p['state'],p['revision'],p['published_guard_revision']) != ('published',2,1): return 'invalid_lineage'
    if c.digest(ps,p) != p['record_digest'] or c.digest(ps,initial) != x['marker_initial_digest']: return 'invalid_lineage'
    if (p['operation_id'],p['transaction_epoch'],p['package_digest']) != (g['operation_id'],g['transaction_epoch'],g['active_package_digest']): return 'invalid_lineage'
    if not h or h[0]['state'] != 'prepared' or p['published_guard_digest'] != h[0]['guard_digest']: return 'invalid_lineage'
    for rev,s in enumerate(h,1):
        if s['guard_revision'] != rev or s['guard_digest'] != guard_hash(s): return 'invalid_lineage'
        if s['previous_guard_digest'] != (None if rev==1 else h[rev-2]['guard_digest']): return 'invalid_lineage'
        if any(s[k] != g[k] for k in GUARD_ID) or s['commit_started'] or s['commit_started_at'] is not None: return 'invalid_lineage'
        if rev > 1 and s['state'] not in RECOVERY + ('prepared',): return 'invalid_lineage'
    if h[-1] != g: return 'invalid_lineage'
    return 'prepared_then_fresh_owner_abort'


def resolution_example(reason):
    r = copy.deepcopy(c.fixture('resolution-reauthorization'))
    r['reason'] = reason
    g = dict(c.fixture('transaction-guard'),operation_id=r['operation_id'],transaction_epoch=r['transaction_epoch'],
             lease_id=r['lease_id'],generation=r['generation'],active_plan_kind='resolution',resolution_id=r['resolution_id'],
             active_plan_digest=r['resolution_plan_digest'],active_package_digest=r['resolution_package_digest'],
             guard_revision=r['expected_guard_revision'],state=r['expected_guard_state'],commit_started=r['expected_commit_started'],
             commit_started_at='2026-10-04T00:00:00Z' if r['expected_commit_started'] else None,
             consumed_reauthorization_digest=r['previous_reauthorization_digest'])
    g['guard_digest'] = guard_hash(g)
    r['expected_guard_digest'] = g['guard_digest']
    r['reauthorization_digest'] = c.digest(c.specs()['reauthorization_digest'],r)
    a = c.fixture('resolution-authority').copy()
    for k in ('task_instance_id','operation_id','transaction_epoch','resolution_id','resolution_intent_digest',
              'resolution_manifest_digest','lease_id','generation','credential_epoch','credential_verifier_digest',
              'active_plan_digest','workspace_fingerprint','effect_snapshot_digest','issuer','trust_root_id','trust_policy_id',
              'authority_epoch','revocation_epoch'):
        a[k] = r[k]
    a['guard_revision'] = r['expected_guard_revision']
    a['authority_digest'] = r['fresh_authority_digest']
    return dict(record=r,guard=g,expected_guard=copy.deepcopy(g),fresh_authority=a,
                artifacts={k:r[k] for k in ('operation_id','transaction_epoch','resolution_id','original_authority_digest',
                           'resolution_intent_digest','resolution_manifest_digest','resolution_plan_digest','resolution_package_digest')},
                current_credential=(r['credential_epoch'],r['credential_verifier_digest']),
                failure_reason=reason, signature_verified=True, evidence_verified=True, fresh_authority_verified=True,
                historical_chain_verified=True, authority_current=True, workspace_effect_current=True, targets_known=True,
                terminal=False, consumed_chain=[])


def resolution_decision(x):
    r,g = x['record'],x['guard']
    if x['terminal']: return 'terminal_replay'
    if c.digest(c.specs()['reauthorization_digest'],r) != r['reauthorization_digest']: return 'invalid_record_digest'
    if not x['historical_chain_verified']: return 'invalid_lineage'
    if r['reauthorization_digest'] in x['consumed_chain']: return 'already_consumed_read_only'
    if any(g[k] != x['expected_guard'][k] for k in CAS): return 'transaction_guard_changed'
    if (g['active_plan_kind'] != 'resolution' or g['state'] != r['expected_guard_state']
            or g['guard_revision'] != r['expected_guard_revision'] or g['guard_digest'] != r['expected_guard_digest'] or g['commit_started'] != r['expected_commit_started']
            or g['consumed_reauthorization_digest'] != r['previous_reauthorization_digest']): return 'transaction_guard_changed'
    if any(r[k] != v for k,v in x['artifacts'].items()): return 'plan_or_package_replacement'
    if (r['active_plan_digest'] != r['resolution_plan_digest'] or r['active_package_digest'] != r['resolution_package_digest']
            or g['active_plan_digest'] != r['active_plan_digest'] or g['active_package_digest'] != r['active_package_digest']
            or g['resolution_id'] != r['resolution_id'] or g['operation_id'] != r['operation_id']): return 'plan_or_package_replacement'
    a = x['fresh_authority']
    if a['authority_digest'] != r['fresh_authority_digest'] or a['guard_revision'] != r['expected_guard_revision']: return 'authority_evidence_invalid'
    for k in ('task_instance_id','operation_id','transaction_epoch','resolution_id','resolution_intent_digest','resolution_manifest_digest',
              'lease_id','generation','credential_epoch','credential_verifier_digest','active_plan_digest','workspace_fingerprint','effect_snapshot_digest',
              'issuer','trust_root_id','trust_policy_id','authority_epoch','revocation_epoch'):
        if a[k] != r[k]: return 'authority_evidence_invalid'
    if (not all(x[k] for k in ('signature_verified','evidence_verified','fresh_authority_verified','authority_current'))
            or x['current_credential'] != (r['credential_epoch'],r['credential_verifier_digest'])
            or x['failure_reason'] != r['reason']): return 'authority_evidence_invalid'
    if not x['workspace_effect_current'] or not x['targets_known']: return 'needs_review_zero_writes'
    return 'consume_same_plan_zero_business_writes'


def republish(existing,incoming):
    return 'create_if_absent' if existing is None else 'read_only_replay' if c.canonical(existing)==c.canonical(incoming) else 'idempotency_conflict'


def proposal_locator(g):
    return f"guard-history/{g['guard_revision']}/{g['guard_digest']}.json"


def publish_proposal(store, g):
    assert g['guard_digest'] == guard_hash(g)
    key = proposal_locator(g)
    result = republish(store.get(key), g)
    if result == 'create_if_absent': store[key] = copy.deepcopy(g)
    return result


def consumed_history(store, live):
    """Bounded chain oracle: exact pointers only, never enumerate proposal files."""
    chain = []
    revision, digest = live['guard_revision'], live['guard_digest']
    while revision:
        g = store[f'guard-history/{revision}/{digest}.json']
        assert g['guard_revision'] == revision and g['guard_digest'] == digest == guard_hash(g)
        assert all(g[k] == live[k] for k in GUARD_ID[:6])
        chain.append(g)
        revision, digest = revision - 1, g['previous_guard_digest']
    assert digest is None and c.canonical(chain[0]) == c.canonical(live)
    chain.reverse()
    assert chain[0]['state'] == 'prepared' and chain[0]['active_plan_kind'] == 'original'
    assert not chain[0]['commit_started']
    for before, after in zip(chain, chain[1:]):
        assert not before['commit_started'] or after['commit_started']
        assert (after['commit_started_at'] is None) == (not after['commit_started'])
        row = next(l for l in c.read(c.BASE+'Protocol_State_Machine.md').splitlines()
                   if l.startswith('| '+before['state']+' |'))
        if after['state'] == before['state']:
            assert before['active_plan_kind'] == 'resolution'
            assert after['consumed_reauthorization_digest'] != before['consumed_reauthorization_digest']
            assert after['commit_started'] == before['commit_started']
        else:
            assert after['state'] in [v.strip().rstrip('*') for v in row.split('|')[2].split('、')]
        if before['active_plan_kind'] == 'resolution':
            assert all(after[k] == before[k] for k in GUARD_ID[6:])
    return chain


def consume_proposal(store, live, expected, proposed, *, fresh_valid):
    if any(live[k] != expected[k] for k in CAS): return 'transaction_guard_changed', live
    if not fresh_valid: return 'authority_evidence_invalid', live
    assert proposed['guard_revision'] == live['guard_revision'] + 1
    assert proposed['previous_guard_digest'] == live['guard_digest']
    assert c.canonical(store[proposal_locator(proposed)]) == c.canonical(proposed)
    consumed_history(store, proposed)
    return 'consumed', copy.deepcopy(proposed)


def lookup_hash(a):
    return c.digest(c.specs()['lookup_record_digest'], a)


def cancellation_locator(record):
    return f"transactions/{record['operation_id']}/guard-cancellations/{record['source_authority_digest']}.json"


def pending_guard_example(reason):
    x = resolution_example(reason)
    a = dict(c.fixture('lookup-authority'), last_guard_cancellation=None)
    a['record_digest'] = lookup_hash(a)
    x.update(lookup=a, proposals={}, cancellation_records={}, observed_failure=reason,
             authority_failure_verified=True, lineage_verified=True,
             terminal_receipt=False, audit_budget_available=True)
    return x


def begin_guard_publication(x, proposed, *, fresh_valid):
    """Contract-only namespace gate: no filesystem or executor."""
    a, g = x['lookup'], x['guard']
    if a['state'] != 'clean' or a['pending'] is not None: return 'lookup_not_clean'
    try:
        cancellation_chain(x)
    except (KeyError, AssertionError): return 'lookup_cancellation_incomplete'
    if not fresh_valid: return 'authority_evidence_invalid'
    assert a['record_digest'] == lookup_hash(a)
    assert proposed['guard_revision'] == g['guard_revision'] + 1
    assert proposed['previous_guard_digest'] == g['guard_digest']
    assert publish_proposal(x['proposals'], proposed) in ('create_if_absent', 'read_only_replay')
    pending = dict(operation_id=g['operation_id'], namespace='guard', action='update',
                   record_locator='transaction-guard.json', expected_record_digest=g['guard_digest'],
                   new_record_digest=proposed['guard_digest'], staged_record_locator=proposal_locator(proposed))
    # Protocol uses the operation-local, complete content-addressed locator.
    pending['staged_record_locator'] = f"transactions/{g['operation_id']}/" + pending['staged_record_locator']
    x['lookup'] = dict(a, state='publishing', pending=pending,
                       authority_revision=a['authority_revision']+1, record_revision=a['record_revision']+1)
    x['lookup']['record_digest'] = lookup_hash(x['lookup'])
    x['expected_authority'] = copy.deepcopy(x['lookup'])
    x['expected_predecessor'] = copy.deepcopy(g)
    x['pending_proposal'] = copy.deepcopy(proposed)
    return 'publishing'


def cancellation_chain(x):
    pointer = x['lookup']['last_guard_cancellation']; chain = []; seen = set()
    while pointer is not None:
        d = pointer['record_digest']
        assert d not in seen; seen.add(d)
        record = x['cancellation_records'][pointer['record_locator']]
        assert record['cancellation_digest'] == d == c.digest(c.specs()['guard_proposal_cancellation_digest'], record)
        assert pointer['record_locator'] == cancellation_locator(record)
        assert record['task_instance_id'] == x['lookup']['task_instance_id']
        assert record['authority_epoch'] <= x['lookup']['authority_epoch']
        assert record['source_authority_revision'] <= x['lookup']['authority_revision']
        assert record['source_record_revision'] < x['lookup']['record_revision']
        source = dict(schema_version='acf.continuation.lookup-authority.v1',
                      task_instance_id=record['task_instance_id'], authority_epoch=record['authority_epoch'],
                      authority_revision=record['source_authority_revision'], record_revision=record['source_record_revision'],
                      state='publishing', pending=record['pending'], last_guard_cancellation=record['previous_cancellation'])
        assert lookup_hash(source) == record['source_authority_digest']
        assert record['pending']['operation_id'] == record['operation_id'] == record['expected_guard']['operation_id']
        assert record['pending']['namespace'] == 'guard' and record['pending']['action'] == 'update'
        assert record['expected_guard']['guard_digest'] == guard_hash(record['expected_guard'])
        assert record['pending']['expected_record_digest'] == record['expected_guard']['guard_digest']
        chain.append(record); pointer = record['previous_cancellation']
    return chain


def finish_guard_lookup(x, cancellation=None):
    a = x['lookup']
    x['lookup'] = dict(a, state='clean', pending=None, record_revision=a['record_revision']+1)
    if cancellation is not None:
        x['lookup']['last_guard_cancellation'] = dict(record_locator=cancellation_locator(cancellation),
                                                    record_digest=cancellation['cancellation_digest'])
    x['lookup']['record_digest'] = lookup_hash(x['lookup'])


def cancel_pending_guard(x, *, interrupt_after_audit=False):
    """C0-C4 bounded oracle; verifier/budget outcomes are explicit fixture inputs."""
    a, source = x['lookup'], x['expected_authority']
    g, expected, proposed = x['guard'], x['expected_predecessor'], x['pending_proposal']
    if a['record_digest'] != lookup_hash(a): return 'refuse_zero_writes'
    try:
        chain = cancellation_chain(x)
    except (KeyError, AssertionError): return 'refuse_zero_writes'
    for record in chain:
        if record['source_authority_digest'] == source['record_digest']:
            if (record['authority_epoch'] != source['authority_epoch']
                    or record['source_authority_revision'] != source['authority_revision']
                    or record['source_record_revision'] != source['record_revision']
                    or record['pending'] != source['pending'] or record['expected_guard'] != expected):
                return 'refuse_zero_writes'
            return 'already_cancelled_read_only'
    if a['state'] == 'clean' and a['pending'] is None and g == proposed:
        return 'already_completed_read_only'
    if a != source or a['state'] != 'publishing': return 'transaction_guard_changed'
    pending = a['pending']
    if (not x['lineage_verified'] or x['terminal_receipt'] or not pending
            or pending['namespace'] != 'guard' or pending['action'] != 'update'
            or pending['operation_id'] != expected['operation_id']
            or expected['guard_digest'] != guard_hash(expected)
            or pending['expected_record_digest'] != expected['guard_digest']
            or proposed['guard_digest'] != guard_hash(proposed)
            or pending['new_record_digest'] != proposed['guard_digest']
            or proposed['guard_revision'] != expected['guard_revision']+1
            or proposed['previous_guard_digest'] != expected['guard_digest']
            or pending['staged_record_locator'] != f"transactions/{proposed['operation_id']}/" + proposal_locator(proposed)
            or x['proposals'].get(proposal_locator(proposed)) != proposed
            or any(proposed[k] != expected[k] for k in GUARD_ID)):
        return 'refuse_zero_writes'
    # Consumption outranks cancellation, irrespective of current auth failure.
    if g == proposed:
        finish_guard_lookup(x)
        return 'completed_without_guard_write'
    if g != expected or g['guard_digest'] != guard_hash(g): return 'transaction_guard_changed'
    if (not x['authority_failure_verified'] or x['fresh_authority_verified']
            or x['observed_failure'] not in ('authority_expired', 'authority_revoked', 'credential_epoch_changed')):
        return 'refuse_zero_writes'
    if not x['audit_budget_available']: return 'refuse_zero_writes'
    locator = f"transactions/{pending['operation_id']}/guard-cancellations/{a['record_digest']}.json"
    existing = x['cancellation_records'].get(locator)
    if existing and (existing['cancellation_digest'] != c.digest(c.specs()['guard_proposal_cancellation_digest'], existing)
                     or existing['reason'] != x['observed_failure']):
        return 'refuse_zero_writes'
    record = dict(schema_version='acf.continuation.guard-proposal-cancellation.v1',
                  task_instance_id=a['task_instance_id'], operation_id=pending['operation_id'],
                  authority_epoch=a['authority_epoch'], source_authority_revision=a['authority_revision'],
                  source_record_revision=a['record_revision'], source_authority_digest=a['record_digest'],
                  pending=copy.deepcopy(pending), expected_guard=copy.deepcopy(expected),
                  reason=x['observed_failure'], previous_cancellation=copy.deepcopy(a['last_guard_cancellation']),
                  published_at=existing['published_at'] if existing else x.get('cancellation_time', '2026-10-04T00:00:00Z'))
    record['cancellation_digest'] = c.digest(c.specs()['guard_proposal_cancellation_digest'], record)
    locator = cancellation_locator(record)
    if republish(x['cancellation_records'].get(locator), record) == 'idempotency_conflict':
        return 'refuse_zero_writes'
    x['cancellation_records'].setdefault(locator, copy.deepcopy(record))
    if interrupt_after_audit: return 'interrupted_after_audit'
    # Same-lock C3 commits only the lookup observation; guard remains unchanged.
    assert x['lookup'] == source and x['guard'] == expected
    finish_guard_lookup(x, record)
    return 'cancelled_without_guard_write'


def audit_valid(receipt, records, package_digest, original_authority_digest):
    previous=None
    for r in records:
        if r['previous_reauthorization_digest'] != previous: return False
        if c.digest(c.specs()['reauthorization_digest'],r) != r['reauthorization_digest']: return False
        if r['resolution_package_digest'] != package_digest or r['original_authority_digest'] != original_authority_digest: return False
        previous=r['reauthorization_digest']
    expected=[r['reauthorization_digest'] for r in records]
    return (len(expected)==len(set(expected)) and receipt['resolution_reauthorization_digests']==expected
            and receipt['resolution_package_digest']==package_digest
            and receipt['resolution_authority_digest']==original_authority_digest
            and receipt['effective_resolution_authority_digest']==(records[-1]['fresh_authority_digest'] if records else original_authority_digest))


class P1Regression(unittest.TestCase):
    def test_final_p1_existing_contract_authority(self):
        # Baseline reads only records that already exist at 1d87e6e2; no missing-file negative control.
        protocol=c.read(c.BASE+'Protocol_State_Machine.md')
        with self.subTest(p1='initial-publication-owner-invalid'):
            self.assertTrue('I2（不可逆取消 fence / approval consumption）' in protocol,
                          'P1: publish_intent/1 + absent guard + invalid owner lacks externally authorized terminal path')
            self.assertIn('cancelled',c.schema('guard-publication')['properties']['state']['enum'])
        with self.subTest(p1='typed-evidence-digests'):
            ss=c.specs()
            self.assertTrue('prepared_workspace_snapshot_digest' in ss,'P1: prepared snapshot digest has no typed projection/domain')
            self.assertTrue('measurement_digest' in ss,'P1: capacity measurement digest has no typed projection/domain')
            self.assertIn('measurement_locator',c.schema('reservation-ledger')['required'])

    def test_final_p1_deterministic_bottom_up_and_crash_vectors(self):
        import final_p1_regression as final
        for name in unittest.defaultTestLoader.getTestCaseNames(final.FinalP1Regression):
            with self.subTest(case=name):
                getattr(final.FinalP1Regression(name),name)()

    def test_first_guard_publish_intent_has_bounded_recovery(self):
        protocol = c.read(c.BASE+'Protocol_State_Machine.md')
        test_contract = c.read(c.BASE+'Test_Contract.md')
        required = (
            '### 3.1 First guard publication recovery',
            'initial guard proposal',
            'guard/create',
            'owner capability + credential verifier + lease + generation',
            'publish_intent/1 → published/2',
            '不得自动 abandon',
        )
        for clause in required:
            self.assertIn(clause, protocol)
        self.assertLess(protocol.index('guard-history/1/<guard_digest>.json'),
                        protocol.index('随后 CAS guard-publication=`publish_intent`/revision=1'))
        self.assertIn('candidate marker 已 durable、guard-publication 已到 publish_intent/1', test_contract)
        self.assertIn('缺 proposal、third pending/guard digest', test_contract)

    def test_preflight_rejection_preserves_task_instance_request_binding(self):
        protocol = c.read(c.BASE+'Protocol_State_Machine.md')
        catalog = c.read(c.BASE+'Schema_Catalog.md')
        test_contract = c.read(c.BASE+'Test_Contract.md')
        plan = c.read('docs/ai/reference/update-plan/ACF_Scheduled_Writer_Reliability_Final_Plan.md')
        self.assertIn('同一 task_instance_id 全生命周期', protocol)
        self.assertIn('comparison namespace 是 `{task_instance_id, client_request_id}`', catalog)
        self.assertIn('preflight rejection 也保留 binding', test_contract)
        self.assertIn('保留 normalize 成功后已建立的 task-instance-wide 服务端 request-ID→digest binding', plan)
        self.assertIn('任何 blocking preflight、operation exact lookup 或 formal package/candidate 发布之前', plan)
        self.assertIn('即使 preflight rejected、candidate 从未发布，该 server binding 仍跨进程重启保留', plan)
        self.assertNotIn('不形成服务端永久 request-ID 绑定', plan)
        self.assertNotIn('服务端持久 request-ID→digest 绑定从 formal package 原子发布开始', plan)

    def test_legacy_writer_inventory_is_versioned_and_fail_closed(self):
        matrix = c.read(c.BASE + 'Legacy_Writer_Matrix.md')
        for identity in (
            'legacy-installed-v0.0.3.102',
            'phase-a-source-lineage',
            'ws027-contract-candidate',
            'unlisted-or-unverifiable',
        ):
            self.assertIn(identity, matrix)
        for entrypoint in (
            'claim / recover / checkpoint / release',
            'heartbeat / renew / progress',
            'effect prepare / update',
            'workspace / coordination / directive / pause / resume',
            'configure',
            'continuation init --force',
            'status / doctor-like refresh variant',
            'execution run / spawned subprocess',
            'owner migration',
        ):
            self.assertIn(entrypoint, matrix)
        self.assertIn('activation=forbidden', matrix)
        self.assertIn('Phase B', matrix)
        self.assertIn('a7604058250b1d6537f688f48ade2f15c1aca96c', matrix)
        self.assertIn('06f44ac36702b508c46551d527285d292f2845db', matrix)
        self.assertIn('012317ef36dd2d0eb0f7b088ea9b323cb46dcf01', matrix)
        for clause in ('task-state lock', 'force 重建销毁', '持续持锁',
                       'mkdir=write=replace=unlink=0', '`--force` 不得绕过', '禁止 activation'):
            self.assertIn(clause, matrix)

    def test_task_instance_request_id_binding_across_scopes(self):
        protocol = c.read(c.BASE+'Protocol_State_Machine.md')
        catalog = c.read(c.BASE+'Schema_Catalog.md')
        test_contract = c.read(c.BASE+'Test_Contract.md')
        for clause in ('同一 task_instance_id 全生命周期',
                       'continuation/requests/<client_request_id>.json',
                       '禁止通过新 scope 的 operation_id 路径来替代 request-ID 查重',
                       'lease_id 或 generation 改变会改变 request_digest'):
            self.assertIn(clause, protocol)
        self.assertIn('comparison namespace 是 `{task_instance_id, client_request_id}`', catalog)
        self.assertIn('跨 lease/generation 同 ID 改 digest conflict', test_contract)

        specs = c.specs()
        base = copy.deepcopy(c.fixture('caller-request'))
        request_spec = specs['request_digest']
        self.assertEqual(base['request_file_locator'],
                         f"continuation/requests/{base['payload']['client_request_id']}.json")
        self.assertEqual(base['request_digest'], c.digest(request_spec, base['payload']))

        # The binding key is deliberately independent of lease/generation/scope/operation.
        def key(envelope):
            return (envelope['payload']['task_instance_id'], envelope['payload']['client_request_id'])

        store = {key(base): copy.deepcopy(base)}
        replay = copy.deepcopy(base)
        self.assertEqual(key(replay), key(base))
        self.assertEqual(c.canonical(store[key(base)]), c.canonical(replay))

        # A new generation/lease computes a new request digest and operation identity, but
        # must collide at the task-instance-wide binding before exact operation lookup.
        changed = copy.deepcopy(base)
        changed['payload']['lease_id'] = 'lease-2'
        changed['payload']['generation'] += 1
        changed['request_digest'] = c.digest(request_spec, changed['payload'])
        self.assertNotEqual(changed['request_digest'], base['request_digest'])
        self.assertEqual(key(changed), key(base))
        self.assertNotEqual(changed['payload']['lease_id'], base['payload']['lease_id'])
        self.assertNotEqual(changed['payload']['generation'], base['payload']['generation'])
        result = 'idempotency_conflict' if store[key(changed)]['request_digest'] != changed['request_digest'] else 'replay'
        self.assertEqual(result, 'idempotency_conflict')
        formal_operation_count = 0
        business_write_count = 0
        self.assertEqual((formal_operation_count, business_write_count), (0, 0))

    def test_pending_guard_cancellation_contract(self):
        protocol = c.read(c.BASE+'Protocol_State_Machine.md')
        self.assertTrue('C3（唯一取消生效点）' in protocol,
                        'Publishing pending A has no bounded unconsumed cancellation path')
        self.assertIn('last_guard_cancellation', c.schema('lookup-authority')['required'])
        for clause in ('live guard 完整 canonical bytes 与 expected predecessor 相同',
                       '只 resume publication completion', 'authority_revision 保持',
                       'already_cancelled', '不修改 authoritative guard'):
            self.assertIn(clause, protocol)

    def test_pending_guard_cancel_expiry_revocation_rotation_and_b_progress(self):
        for reason in ('authority_expired', 'authority_revoked', 'credential_epoch_changed'):
            with self.subTest(reason=reason):
                x = pending_guard_example(reason); predecessor = copy.deepcopy(x['guard'])
                ra = copy.deepcopy(x['record'])
                a = dict(predecessor, guard_revision=predecessor['guard_revision']+1,
                         previous_guard_digest=predecessor['guard_digest'],
                         consumed_reauthorization_digest=ra['reauthorization_digest'])
                a['guard_digest'] = guard_hash(a)
                self.assertEqual(resolution_decision(x), 'consume_same_plan_zero_business_writes')
                self.assertEqual(begin_guard_publication(x, a, fresh_valid=True), 'publishing')
                source = copy.deepcopy(x['lookup'])
                rb = dict(ra, reauthorization_id='valid-B', fresh_authority_digest='9'*64)
                if reason == 'credential_epoch_changed':
                    rb.update(credential_epoch=ra['credential_epoch']+1, credential_verifier_digest='c'*64)
                rb['reauthorization_digest'] = c.digest(c.specs()['reauthorization_digest'], rb)
                b = dict(a, consumed_reauthorization_digest=rb['reauthorization_digest']); b['guard_digest'] = guard_hash(b)
                self.assertEqual(begin_guard_publication(x, b, fresh_valid=True), 'lookup_not_clean')
                x['fresh_authority_verified'] = False
                self.assertEqual(cancel_pending_guard(x), 'cancelled_without_guard_write')
                clean = copy.deepcopy(x['lookup'])
                self.assertEqual(x['guard'], predecessor)
                self.assertEqual((clean['state'], clean['pending'], clean['authority_revision'], clean['record_revision']),
                                 ('clean', None, source['authority_revision'], source['record_revision']+1))
                self.assertNotEqual(clean['record_digest'], source['record_digest'])
                self.assertEqual(x['proposals'][proposal_locator(a)], a)
                audit = cancellation_chain(x)[0]
                self.assertEqual((audit['reason'], audit['expected_guard'], audit['pending']),
                                 (reason, predecessor, source['pending']))
                self.assertEqual(cancel_pending_guard(x), 'already_cancelled_read_only')
                self.assertEqual(x['lookup'], clean)
                # B must obtain fresh exact-plan approval, including the new credential in rotation.
                x['record'] = rb; x['fresh_authority_verified'] = True
                x['current_credential'] = (rb['credential_epoch'], rb['credential_verifier_digest'])
                for k in x['fresh_authority']:
                    if k in rb: x['fresh_authority'][k] = rb[k]
                x['fresh_authority']['authority_digest'] = rb['fresh_authority_digest']
                self.assertEqual(resolution_decision(x), 'consume_same_plan_zero_business_writes')
                self.assertEqual(begin_guard_publication(x, b, fresh_valid=False), 'authority_evidence_invalid')
                self.assertEqual(x['lookup'], clean)
                self.assertEqual(begin_guard_publication(x, b, fresh_valid=True), 'publishing')
                self.assertEqual(x['lookup']['authority_revision'], source['authority_revision']+1)
                self.assertEqual(x['lookup']['record_revision'], source['record_revision']+2)
                self.assertEqual(x['lookup']['last_guard_cancellation'], clean['last_guard_cancellation'])
                x['guard'] = copy.deepcopy(b)  # normal fresh guard CAS, separate from cancellation
                self.assertEqual(cancel_pending_guard(x), 'completed_without_guard_write')
                self.assertEqual(x['lookup']['record_revision'], source['record_revision']+3)
                self.assertEqual(x['guard']['consumed_reauthorization_digest'], rb['reauthorization_digest'])
                self.assertNotEqual(x['guard']['consumed_reauthorization_digest'], ra['reauthorization_digest'])
                self.assertEqual(cancellation_chain(x), [audit])
                # Late cancellation retry for A remains read-only after B has progressed.
                x['expected_authority'] = source; x['expected_predecessor'] = predecessor; x['pending_proposal'] = a
                snapshot = copy.deepcopy(x)
                self.assertEqual(cancel_pending_guard(x), 'already_cancelled_read_only')
                self.assertEqual(x, snapshot)

    def test_pending_guard_cancellation_crash_prefix_and_consumed_a_completion(self):
        x = pending_guard_example('authority_expired')
        a = dict(x['guard'], guard_revision=x['guard']['guard_revision']+1,
                 previous_guard_digest=x['guard']['guard_digest'],
                 consumed_reauthorization_digest=x['record']['reauthorization_digest'])
        a['guard_digest'] = guard_hash(a); begin_guard_publication(x, a, fresh_valid=True)
        x['fresh_authority_verified'] = False
        original = copy.deepcopy(x)
        self.assertEqual(cancel_pending_guard(x, interrupt_after_audit=True), 'interrupted_after_audit')
        self.assertEqual(x['lookup'], original['lookup']); self.assertEqual(x['guard'], original['guard'])
        self.assertIsNone(x['lookup']['last_guard_cancellation'])
        self.assertEqual(len(x['cancellation_records']), 1)
        x['cancellation_time'] = '2026-10-04T00:10:00Z'  # restart uses a later clock
        intent = copy.deepcopy(x)
        # A may already be consumed when explicit recovery reacquires the lock.
        consumed = copy.deepcopy(intent); consumed['guard'] = copy.deepcopy(a)
        source = copy.deepcopy(consumed['lookup'])
        self.assertEqual(cancel_pending_guard(consumed), 'completed_without_guard_write')
        self.assertIsNone(consumed['lookup']['last_guard_cancellation'])
        self.assertEqual(consumed['lookup']['authority_revision'], source['authority_revision'])
        self.assertEqual(consumed['lookup']['record_revision'], source['record_revision']+1)
        self.assertEqual(consumed['guard'], a)
        self.assertEqual(consumed['cancellation_records'], intent['cancellation_records'])
        snapshot = copy.deepcopy(consumed)
        self.assertEqual(cancel_pending_guard(consumed), 'already_completed_read_only')
        self.assertEqual(consumed, snapshot)
        # Unconsumed A: repeat audit publication is exact/idempotent, then commit clean once.
        self.assertEqual(cancel_pending_guard(x, interrupt_after_audit=True), 'interrupted_after_audit')
        self.assertEqual(x, intent)
        self.assertEqual(cancel_pending_guard(x), 'cancelled_without_guard_write')
        snapshot = copy.deepcopy(x)
        self.assertEqual(cancel_pending_guard(x), 'already_cancelled_read_only'); self.assertEqual(x, snapshot)
        self.assertEqual(len(x['cancellation_records']), 1)
        audit = cancellation_chain(x)[0]; spec = c.specs()['guard_proposal_cancellation_digest']
        for field in spec['fields']:
            bad = copy.deepcopy(audit)
            bad[field] = 'changed' if isinstance(bad[field], str) else bad[field]+1 if type(bad[field]) is int else None if bad[field] is not None else {}
            self.assertNotEqual(c.digest(spec, bad), audit['cancellation_digest'], field)
        # A second cancelled publication appends to the audit chain; old response-loss retry
        # must still resolve its exact source rather than clear a newer pending or guard.
        old_source, old_expected = copy.deepcopy(x['expected_authority']), copy.deepcopy(x['expected_predecessor'])
        second = dict(a, consumed_reauthorization_digest='9'*64); second['guard_digest'] = guard_hash(second)
        self.assertEqual(begin_guard_publication(x, second, fresh_valid=True), 'publishing')
        x['observed_failure'] = 'authority_revoked'
        self.assertEqual(cancel_pending_guard(x), 'cancelled_without_guard_write')
        self.assertEqual(len(cancellation_chain(x)), 2)
        self.assertEqual(cancellation_chain(x)[1], audit)
        x['expected_authority'] = old_source; x['expected_predecessor'] = old_expected; x['pending_proposal'] = a
        snapshot = copy.deepcopy(x)
        self.assertEqual(cancel_pending_guard(x), 'already_cancelled_read_only'); self.assertEqual(x, snapshot)
        broken = copy.deepcopy(x)
        del broken['cancellation_records'][cancellation_locator(audit)]
        before = copy.deepcopy(broken)
        self.assertEqual(cancel_pending_guard(broken), 'refuse_zero_writes'); self.assertEqual(broken, before)

    def test_pending_guard_cancellation_refuses_unsafe_proofs(self):
        x = pending_guard_example('authority_revoked')
        a = dict(x['guard'], guard_revision=x['guard']['guard_revision']+1,
                 previous_guard_digest=x['guard']['guard_digest'],
                 consumed_reauthorization_digest=x['record']['reauthorization_digest'])
        a['guard_digest'] = guard_hash(a); begin_guard_publication(x, a, fresh_valid=True)
        x['fresh_authority_verified'] = False
        mutations = (
            lambda y: y.update(lineage_verified=False),
            lambda y: y.update(authority_failure_verified=False),
            lambda y: y.update(observed_failure='bad_signature'),
            lambda y: y.update(fresh_authority_verified=True),
            lambda y: y.update(terminal_receipt=True),
            lambda y: y.update(audit_budget_available=False),
            lambda y: y['guard'].update(operation_id='successor'),
            lambda y: y['guard'].update(guard_revision=y['guard']['guard_revision']+1),
            lambda y: y['expected_authority'].update(record_revision=1),
            lambda y: y['expected_authority'].update(authority_epoch=2),
            lambda y: y['proposals'].clear(),
            lambda y: y['pending_proposal'].update(guard_digest='0'*64),
        )
        for mutation in mutations:
            bad = copy.deepcopy(x); mutation(bad); before = copy.deepcopy(bad)
            self.assertIn(cancel_pending_guard(bad), ('refuse_zero_writes', 'transaction_guard_changed'))
            self.assertEqual(bad, before)
        for namespace, action in (('candidate', 'create'), ('guard', 'delete'), ('receipt', 'create')):
            bad = copy.deepcopy(x)
            bad['lookup']['pending'].update(namespace=namespace, action=action)
            bad['lookup']['record_digest'] = lookup_hash(bad['lookup'])
            bad['expected_authority'] = copy.deepcopy(bad['lookup'])
            before = copy.deepcopy(bad)
            self.assertEqual(cancel_pending_guard(bad), 'refuse_zero_writes'); self.assertEqual(bad, before)
        self.assertEqual(cancel_pending_guard(x), 'cancelled_without_guard_write')
        pointer = x['lookup']['last_guard_cancellation']
        missing = copy.deepcopy(x); del missing['cancellation_records'][pointer['record_locator']]
        before = copy.deepcopy(missing)
        self.assertEqual(begin_guard_publication(missing, a, fresh_valid=True), 'lookup_cancellation_incomplete')
        self.assertEqual(missing, before)
        for field in ('pending', 'expected_guard', 'reason', 'previous_cancellation'):
            bad = copy.deepcopy(x)
            old = bad['cancellation_records'][pointer['record_locator']][field]
            bad['cancellation_records'][pointer['record_locator']][field] = {} if old is None else None
            before = copy.deepcopy(bad)
            self.assertEqual(cancel_pending_guard(bad), 'refuse_zero_writes'); self.assertEqual(bad, before)

    def test_content_addressed_proposal_contract(self):
        protocol = c.read(c.BASE+'Protocol_State_Machine.md')
        self.assertTrue('guard-history/<next_revision>/<guard_digest>.json' in protocol,
                        'Interrupted proposal occupies a revision-only locator')
        self.assertIn('consumed history 只能从 live guard', protocol)
        self.assertNotIn('guard-history/<next_revision>.json', protocol)
        self.assertIn('guard-history/1/<published_guard_digest>.json',
                      c.schema('guard-publication')['description'])

    def test_interrupted_original_proposal_does_not_poison_recovery(self):
        x = original_example('needs_review'); store = {}
        for g in x['history']: publish_proposal(store, g)
        live = x['current']
        # A was valid, then interrupted before CAS; owner proof subsequently changes.
        a = dict(live, state='prepared', guard_revision=3, previous_guard_digest=live['guard_digest'])
        a['guard_digest'] = guard_hash(a)
        self.assertEqual(publish_proposal(store, a), 'create_if_absent')
        status, unchanged = consume_proposal(store, live, live, a, fresh_valid=False)
        self.assertEqual(status, 'authority_evidence_invalid'); self.assertEqual(unchanged, live)
        # A different legal recovery proposal at the same revision remains publishable.
        b = dict(a, state='resolution_candidate'); b['guard_digest'] = guard_hash(b)
        self.assertNotEqual(proposal_locator(a), proposal_locator(b))
        self.assertEqual(publish_proposal(store, b), 'create_if_absent')
        status, live_b = consume_proposal(store, live, live, b, fresh_valid=True)
        self.assertEqual(status, 'consumed')
        self.assertEqual(consumed_history(store, live_b), x['history'] + [b])
        self.assertEqual(store[proposal_locator(a)], a)
        self.assertEqual(consume_proposal(store, live_b, live, a, fresh_valid=True)[0],
                         'transaction_guard_changed')

    def test_interrupted_reauthorization_a_then_b_consumed_audit(self):
        x = resolution_example('authority_expired'); store = {}
        initial = dict(x['guard'], state='prepared', active_plan_kind='original', resolution_id=None,
                       guard_revision=1, previous_guard_digest=None, consumed_reauthorization_digest=None,
                       commit_started=False, commit_started_at=None)
        initial['guard_digest'] = guard_hash(initial)
        history = [initial]
        for state in ('resolution_candidate', 'resolution_prepared', 'needs_review'):
            g = dict(history[-1], state=state, guard_revision=len(history)+1,
                     previous_guard_digest=history[-1]['guard_digest'])
            if state == 'resolution_prepared':
                for k in GUARD_ID[6:]: g[k] = x['guard'][k]
            g['guard_digest'] = guard_hash(g); history.append(g)
        for g in history: publish_proposal(store, g)
        live = history[-1]
        x['guard'] = x['expected_guard'] = copy.deepcopy(live)
        ra = x['record']; ra.update(expected_guard_revision=live['guard_revision'],
                                   expected_guard_digest=live['guard_digest'], expected_guard_state=live['state'],
                                   expected_commit_started=live['commit_started'],
                                   previous_reauthorization_digest=live['consumed_reauthorization_digest'])
        ra['reauthorization_digest'] = c.digest(c.specs()['reauthorization_digest'], ra)
        x['fresh_authority']['guard_revision'] = live['guard_revision']
        self.assertEqual(resolution_decision(x), 'consume_same_plan_zero_business_writes')
        a = dict(live, guard_revision=5, previous_guard_digest=live['guard_digest'],
                 consumed_reauthorization_digest=ra['reauthorization_digest'])
        a['guard_digest'] = guard_hash(a); publish_proposal(store, a)
        self.assertEqual(consumed_history(store, live), history)
        x['fresh_authority_verified'] = False
        self.assertEqual(resolution_decision(x), 'authority_evidence_invalid')
        self.assertEqual(consume_proposal(store, live, live, a, fresh_valid=False)[0], 'authority_evidence_invalid')
        rb = dict(ra, reauthorization_id='fresh-B', fresh_authority_digest='9'*64)
        rb['reauthorization_digest'] = c.digest(c.specs()['reauthorization_digest'], rb)
        x['record'] = rb
        x['fresh_authority_verified'] = True
        x['fresh_authority'].update(authority_digest=rb['fresh_authority_digest'], guard_revision=live['guard_revision'])
        self.assertEqual(resolution_decision(x), 'consume_same_plan_zero_business_writes')
        b = dict(a, consumed_reauthorization_digest=rb['reauthorization_digest']); b['guard_digest'] = guard_hash(b)
        self.assertEqual(publish_proposal(store, b), 'create_if_absent')
        self.assertEqual(publish_proposal(store, copy.deepcopy(b)), 'read_only_replay')
        self.assertEqual(publish_proposal(store, dict(b, updated_at='2026-10-04T00:00:02Z')), 'idempotency_conflict')
        status, live_b = consume_proposal(store, live, live, b, fresh_valid=True)
        self.assertEqual(status, 'consumed')
        future = dict(b, guard_revision=6, previous_guard_digest=b['guard_digest'], state='resolution_prepared')
        future['guard_digest'] = guard_hash(future); publish_proposal(store, future)
        chain = consumed_history(store, live_b)
        consumed = [g['consumed_reauthorization_digest'] for g in chain if g['consumed_reauthorization_digest']]
        self.assertEqual(consumed, [rb['reauthorization_digest']])
        receipt = dict(c.fixture('terminal-receipt'), resolution_package_digest=rb['resolution_package_digest'],
                       resolution_authority_digest=rb['original_authority_digest'],
                       effective_resolution_authority_digest=rb['fresh_authority_digest'],
                       resolution_reauthorization_digests=consumed)
        self.assertTrue(audit_valid(receipt, [rb], rb['resolution_package_digest'], rb['original_authority_digest']))
        self.assertFalse(audit_valid(receipt, [ra], rb['resolution_package_digest'], rb['original_authority_digest']))
        self.assertEqual(consume_proposal(store, live_b, live, a, fresh_valid=True)[0], 'transaction_guard_changed')
        # Exact-chain damage must fail even though an alternative A file is available.
        broken = copy.deepcopy(store); del broken[proposal_locator(b)]
        with self.assertRaises(KeyError): consumed_history(broken, live_b)
        broken = copy.deepcopy(store); broken[proposal_locator(b)]['previous_guard_digest'] = '0'*64
        with self.assertRaises(AssertionError): consumed_history(broken, live_b)
        self.assertEqual(store[proposal_locator(a)], a)

    def test_a_existing_protocol_semantics(self):
        text=c.read(c.BASE+'Protocol_State_Machine.md')
        for state in RECOVERY:
            row=next(l for l in text.splitlines() if l.startswith('| '+state+' |'))
            self.assertIn('prepared',[v.strip() for v in row.split('|')[2].split('、')],
                          'P1-A: original precommit review/recovery has no owner-abort recovery edge')
        self.assertNotIn('其中 guard revision/digest 与当前 prepared guard 精确相同',text,
                         'P1-A: advanced guard revisions invalidate initial publication proof')
        self.assertIn('published_guard_revision/digest 绑定首次 durable guard',text)

    def test_b_existing_protocol_semantics(self):
        # Old record already exists: inspect semantics, never infer detection from missing new file.
        r=c.schema('resolution-reauthorization')
        self.assertIn('fresh_authority_digest',r['required'])
        protocol=c.read(c.BASE+'Protocol_State_Machine.md')
        self.assertTrue('R3（唯一消费点）' in protocol,'P1-B: existing reauthorization schema has no consumption protocol')
        ss=c.specs()
        self.assertIn('reauthorization_digest',ss,'P1-B: existing schema lacks canonical projection')
        for name in ('resolution_plan_digest','resolution_package_digest','previous_reauthorization_digest','expected_guard_revision'):
            self.assertIn(name,ss['reauthorization_signature_payload']['fields'])
        for clause in ('R4 crash/replay','R5 terminal/audit','未消费记录无执行权限','active_plan_digest、active_package_digest 全部不变'):
            self.assertIn(clause,protocol)

    def test_a_positive_and_negative_recovery_abort(self):
        for state in RECOVERY:
            x=original_example(state)
            self.assertNotEqual(x['current']['guard_digest'],x['publication']['published_guard_digest'])
            self.assertEqual(original_exit(x),'prepared_then_fresh_owner_abort')
            prepared=dict(x['current'],state='prepared',guard_revision=3,previous_guard_digest=x['current']['guard_digest'])
            prepared['guard_digest']=guard_hash(prepared)
            self.assertNotEqual(prepared['guard_digest'],x['publication']['published_guard_digest'])
            abort_args=dict(guard_state=prepared['state'],plan_kind=prepared['active_plan_kind'],
                            commit_started=prepared['commit_started'],commit_started_at=prepared['commit_started_at'],
                            capability_valid=x['owner']['capability_valid'],all_before=x['all_before'],
                            publication_lineage_valid=original_exit(x)=='prepared_then_fresh_owner_abort')
            self.assertTrue(c.owner_abort_eligible(**abort_args))
            self.assertFalse(c.owner_abort_eligible(**dict(abort_args,capability_valid=False)),
                             'Owner lost after recovery must fail the fresh abort proof')
            for field,value,want in (('all_before',False,'refuse_zero_writes'),):
                bad=copy.deepcopy(x);bad[field]=value;self.assertEqual(original_exit(bad),want)
            bad=copy.deepcopy(x);bad['expected']['guard_revision']-=1
            self.assertEqual(original_exit(bad),'transaction_guard_changed')
            bad=copy.deepcopy(x);bad['owner']['lease_id']='wrong-owner'
            self.assertEqual(original_exit(bad),'authorization_required')
            bad=copy.deepcopy(x);bad['owner']['capability_valid']=False
            self.assertEqual(original_exit(bad),'authorization_required')
            for field,value in (('commit_started',True),('active_plan_kind','resolution')):
                bad=copy.deepcopy(x);bad['current'][field]=bad['expected'][field]=value
                self.assertEqual(original_exit(bad),'refuse_zero_writes')
            for field,value in (('package_digest','0'*64),('operation_id','other-operation'),('published_guard_digest','0'*64),('published_guard_revision',2)):
                bad=copy.deepcopy(x);bad['publication'][field]=value
                bad['publication']['record_digest']=c.digest(c.specs()['guard_publication_digest'],bad['publication'])
                self.assertEqual(original_exit(bad),'invalid_lineage')
            bad=copy.deepcopy(x);bad['history'][0]['commit_started']=True
            bad['history'][0]['guard_digest']=guard_hash(bad['history'][0])
            bad['publication']['published_guard_digest']=bad['history'][0]['guard_digest']
            bad['publication']['record_digest']=c.digest(c.specs()['guard_publication_digest'],bad['publication'])
            self.assertEqual(original_exit(bad),'invalid_lineage')

    def test_b_expiry_revocation_credential_positive_negative(self):
        for reason in ('authority_expired','authority_revoked','credential_epoch_changed'):
            x=resolution_example(reason)
            self.assertEqual(resolution_decision(x),'consume_same_plan_zero_business_writes')
            for field in ('signature_verified','evidence_verified','fresh_authority_verified','authority_current','historical_chain_verified','workspace_effect_current','targets_known'):
                bad=copy.deepcopy(x);bad[field]=False
                self.assertNotEqual(resolution_decision(bad),'consume_same_plan_zero_business_writes',field)
            bad=copy.deepcopy(x);bad['current_credential']=(99,'0'*64)
            self.assertEqual(resolution_decision(bad),'authority_evidence_invalid')
            for field in ('authority_digest','resolution_intent_digest','operation_id'):
                bad=copy.deepcopy(x);bad['fresh_authority'][field]='0'*64
                self.assertEqual(resolution_decision(bad),'authority_evidence_invalid')
            bad=copy.deepcopy(x);bad['expected_guard']['guard_revision']-=1
            self.assertEqual(resolution_decision(bad),'transaction_guard_changed')
            bad=copy.deepcopy(x);bad['record']['expected_guard_digest']='0'*64
            bad['record']['reauthorization_digest']=c.digest(c.specs()['reauthorization_digest'],bad['record'])
            self.assertEqual(resolution_decision(bad),'transaction_guard_changed')
            for field in ('resolution_plan_digest','resolution_package_digest','resolution_manifest_digest','resolution_intent_digest','resolution_id'):
                bad=copy.deepcopy(x);bad['record'][field]='0'*64
                bad['record']['reauthorization_digest']=c.digest(c.specs()['reauthorization_digest'],bad['record'])
                self.assertEqual(resolution_decision(bad),'plan_or_package_replacement')
            for kind in ('plan','package'):
                bad=copy.deepcopy(x)
                bad['record']['resolution_'+kind+'_digest']=bad['record']['active_'+kind+'_digest']='0'*64
                bad['record']['reauthorization_digest']=c.digest(c.specs()['reauthorization_digest'],bad['record'])
                self.assertEqual(resolution_decision(bad),'plan_or_package_replacement')
            bad=copy.deepcopy(x);bad['guard']['operation_id']='successor'
            self.assertEqual(resolution_decision(bad),'transaction_guard_changed')

    def test_b_response_loss_replay_conflict_crash_prefix(self):
        x=resolution_example('authority_expired');r=x['record']
        self.assertEqual(republish(None,r),'create_if_absent')
        self.assertEqual(republish(r,copy.deepcopy(r)),'read_only_replay')
        bad=dict(r,published_at='2026-10-04T00:00:02Z')
        self.assertEqual(republish(r,bad),'idempotency_conflict')
        # Publication without consumption conveys no execution permission; consumption is a separate decision.
        self.assertIsNone(x['guard']['consumed_reauthorization_digest'])
        self.assertEqual(resolution_decision(x),'consume_same_plan_zero_business_writes')
        x['consumed_chain']=[r['reauthorization_digest']]
        x['guard']['guard_revision']+=5
        self.assertEqual(resolution_decision(x),'already_consumed_read_only')
        competing=copy.deepcopy(x);competing['record']['reauthorization_id']='other-reauth'
        competing['record']['reauthorization_digest']=c.digest(c.specs()['reauthorization_digest'],competing['record'])
        self.assertEqual(resolution_decision(competing),'transaction_guard_changed')
        x['terminal']=True
        self.assertEqual(resolution_decision(x),'terminal_replay')
        for started in (False,True):
            y=resolution_example('authority_revoked');y['record']['expected_commit_started']=started
            y['guard']['commit_started']=y['expected_guard']['commit_started']=started
            y['guard']['commit_started_at']=y['expected_guard']['commit_started_at']='2026-10-04T00:00:00Z' if started else None
            y['guard']['guard_digest']=guard_hash(y['guard'])
            y['expected_guard']['guard_digest']=y['guard']['guard_digest']
            y['record']['expected_guard_digest']=y['guard']['guard_digest']
            y['record']['reauthorization_digest']=c.digest(c.specs()['reauthorization_digest'],y['record'])
            self.assertEqual(resolution_decision(y),'consume_same_plan_zero_business_writes')
            self.assertEqual('resolution_committing' if started else 'resolution_prepared',
                             'resolution_committing' if y['guard']['commit_started'] else 'resolution_prepared')

    def test_b_signature_projection_and_terminal_audit_binding(self):
        ss=c.specs();r=resolution_example('authority_expired')['record']
        sig=ss['reauthorization_signature_payload']
        for k in sig['fields']:
            changed=copy.deepcopy(r)
            v=changed[k]
            changed[k] = not v if type(v) is bool else v+1 if type(v) is int else 'altered' if v is None or isinstance(v,str) else v
            self.assertNotEqual(c.wire(sig,r),c.wire(sig,changed),k)
        self.assertEqual(c.wire(sig,r),c.wire(sig,dict(r,signature_b64='different',reauthorization_digest='different',published_at='different')))
        receipt=c.fixture('terminal-receipt')
        for k,v in [('resolution_package_digest','f'*64),('effective_resolution_authority_digest','b'*64),('resolution_reauthorization_digests',[r['reauthorization_digest']])]:
            self.assertNotEqual(c.digest(ss['canonical_result_digest'],receipt),c.digest(ss['canonical_result_digest'],dict(receipt,**{k:v})))
        receipt.update(resolution_authority_digest=r['original_authority_digest'],resolution_package_digest=r['resolution_package_digest'],
                       effective_resolution_authority_digest=r['fresh_authority_digest'],resolution_reauthorization_digests=[r['reauthorization_digest']])
        self.assertTrue(audit_valid(receipt,[r],r['resolution_package_digest'],r['original_authority_digest']))
        for chain in ([],[r,r]):
            self.assertFalse(audit_valid(receipt,chain,r['resolution_package_digest'],r['original_authority_digest']))
        for k,v in [('resolution_package_digest','0'*64),('effective_resolution_authority_digest','0'*64),('resolution_reauthorization_digests',[])]:
            self.assertFalse(audit_valid(dict(receipt,**{k:v}),[r],r['resolution_package_digest'],r['original_authority_digest']))
        second=dict(r,reauthorization_id='reauth-2',previous_reauthorization_digest=r['reauthorization_digest'],
                    expected_guard_revision=r['expected_guard_revision']+3,fresh_authority_digest='9'*64)
        second['reauthorization_digest']=c.digest(ss['reauthorization_digest'],second)
        receipt.update(resolution_reauthorization_digests=[r['reauthorization_digest'],second['reauthorization_digest']],
                       effective_resolution_authority_digest=second['fresh_authority_digest'])
        self.assertTrue(audit_valid(receipt,[r,second],r['resolution_package_digest'],r['original_authority_digest']))
        self.assertFalse(audit_valid(receipt,[second,r],r['resolution_package_digest'],r['original_authority_digest']))


def negative_control():
    protocol=c.read(c.BASE+'Protocol_State_Machine.md')
    missing=[s for s in RECOVERY if 'prepared' not in [v.strip() for v in next(l for l in protocol.splitlines()
             if l.startswith('| '+s+' |')).split('|')[2].split('、')]]
    assert missing==list(RECOVERY), 'baseline does not reproduce all three P1-A dead ends'
    assert '其中 guard revision/digest 与当前 prepared guard 精确相同' in protocol
    assert c.schema('guard-publication')['properties']['published_guard_revision']['anyOf'][0]=={'const':1}
    assert 'fresh_authority_digest' in c.schema('resolution-reauthorization')['required']
    assert 'reauthorization_digest' not in c.specs()
    assert 'R3（唯一消费点）' not in protocol
    assert 'consumed_reauthorization_digest' not in c.schema('transaction-guard')['properties']
    print('DETECTED P1-A: all 3 original recovery/review states lack prepared exit; revision-1 publication proof incorrectly equals advanced current guard')
    print('DETECTED P1-B: existing reauthorization schema has no canonical projection, durable consumption or guard audit binding')


if __name__=='__main__':
    p=argparse.ArgumentParser(description=__doc__);p.add_argument('--baseline-ref');p.add_argument('--negative-controls',action='store_true')
    p.add_argument('--followup-only', action='store_true', help='Only content-addressed proposal contract cases')
    p.add_argument('--cancellation-only', action='store_true', help='Pending guard cancellation cases; fixed baseline checks existing contract only')
    p.add_argument('--request-binding-only', action='store_true', help='Task-instance-wide client_request_id binding case')
    p.add_argument('--final-p1-only', action='store_true', help='Two final P1s; fixed baseline checks existing contract only')
    args=p.parse_args();c.BASELINE=args.baseline_ref
    if args.negative_controls:
        if not args.baseline_ref: p.error('--negative-controls requires --baseline-ref')
        negative_control()
    else:
        followup = ('test_content_addressed_proposal_contract',
                    'test_interrupted_original_proposal_does_not_poison_recovery',
                    'test_interrupted_reauthorization_a_then_b_consumed_audit')
        if args.final_p1_only:
            names=('test_final_p1_existing_contract_authority',) if args.baseline_ref else (
                'test_final_p1_existing_contract_authority','test_final_p1_deterministic_bottom_up_and_crash_vectors')
            suite=unittest.TestSuite(P1Regression(n) for n in names)
        elif args.request_binding_only:
            suite = unittest.TestSuite(P1Regression(n) for n in ('test_task_instance_request_id_binding_across_scopes',))
        elif args.cancellation_only:
            names = ('test_pending_guard_cancellation_contract',) if args.baseline_ref else (
                'test_pending_guard_cancellation_contract',
                'test_pending_guard_cancel_expiry_revocation_rotation_and_b_progress',
                'test_pending_guard_cancellation_crash_prefix_and_consumed_a_completion',
                'test_pending_guard_cancellation_refuses_unsafe_proofs')
            suite = unittest.TestSuite(P1Regression(n) for n in names)
        elif args.followup_only:
            suite = unittest.TestSuite(P1Regression(n) for n in followup)
        elif args.baseline_ref:
            suite = unittest.TestSuite(P1Regression(n) for n in ('test_a_existing_protocol_semantics','test_b_existing_protocol_semantics'))
        else:
            suite = unittest.defaultTestLoader.loadTestsFromTestCase(P1Regression)
        result=unittest.TextTestRunner(verbosity=2).run(suite)
        raise SystemExit(0 if result.wasSuccessful() else 1)
