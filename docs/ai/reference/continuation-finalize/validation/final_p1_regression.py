"""Two final B0 P1 oracles: fixed typed evidence, no runtime, filesystem or crypto executor."""
import base64
import copy
import hashlib
import json
import unittest
import closure_contract_regression as c

COMPONENTS = ('index_stage', 'tracked_dirty', 'untracked', 'rename_copy', 'symlink', 'stat_only', 'submodule')
OUTCOME = 'externally_cancelled_guard_publication'


def vectors():
    return json.loads(c.read(c.BASE + 'validation/final_p1_golden_vectors.json', True))


def hash_record(domain, record, excluded):
    return c.digest(dict(domain=domain, fields=[k for k in record if k not in excluded]), record)


def verify_workspace(x):
    """Leaf witnesses → components → fingerprint/snapshot → package; never trust stored parent hashes."""
    ss = c.specs()
    w, f, p = (x[k] for k in ('components', 'fingerprint', 'package'))
    assert set(w) == set(c.schema('workspace-components')['properties'])
    assert w['schema_version'] == 'acf.continuation.workspace-components.v1' and w['snapshot_version'] == 1
    assert p['prepared_workspace_snapshot_locator'] == 'prepared-workspace-components.json'
    assert x['resolved_locator'] == f"transactions/{p['operation_id']}/prepared-workspace-components.json"
    assert x['path_protection_verified']
    for name in COMPONENTS:
        entries = w[name]
        props = c.schema('workspace-components')['properties'][name]['items']['properties']
        assert all(set(e) == set(props) for e in entries)
        key = (lambda e: (e['source'].encode(), e['destination'].encode(), e['kind'])) if name == 'rename_copy' else (
            (lambda e: (e['path'].encode(), e['stage'])) if name == 'index_stage' else lambda e: e['path'].encode())
        keys = [key(e) for e in entries]
        assert keys == sorted(keys) and len(keys) == len(set(keys))
        paths = [e['path'] for e in entries] if name != 'rename_copy' else []
        # A single path may have multiple Git index stages; aliases must still be rejected.
        assert len(set(paths)) == len({p.casefold() for p in paths})
        for e in entries:
            for path in (e.get('path'), e.get('source'), e.get('destination')):
                if path is not None:
                    assert not path.startswith(('/', '\\')) and ':' not in path and '\\' not in path
                    assert all(part and part not in ('.', '..') and not part.endswith((' ', '.')) for part in path.split('/'))
            for state_field, digest_field in (('staged_state', 'staged_digest'), ('unstaged_state', 'unstaged_digest')):
                if state_field in e:
                    assert (e[digest_field] is None) == (e[state_field] == 'absent')
            if name == 'untracked':
                assert (e['content_digest'] is None) == (e['kind'] == 'symlink')
                assert (e['symlink_target'] is None) == (e['kind'] == 'file')
    expected_witnesses=set()
    for i,e in enumerate(w['tracked_dirty']):
        for state_field,digest_field in (('staged_state','staged_digest'),('unstaged_state','unstaged_digest')):
            if e[state_field]=='present': expected_witnesses.add(('tracked_dirty',i,digest_field))
    for i,e in enumerate(w['untracked']):
        if e['kind']=='file': expected_witnesses.add(('untracked',i,'content_digest'))
    actual_witnesses=[(v['component'],v['index'],v['digest_field']) for v in x['content_witnesses']]
    assert len(actual_witnesses)==len(set(actual_witnesses)) and set(actual_witnesses)==expected_witnesses
    for witness in x['content_witnesses']:
        entry = w[witness['component']][witness['index']]
        actual = hashlib.sha256(base64.b64decode(witness['bytes_b64'], validate=True)).hexdigest()
        assert entry[witness['digest_field']] == actual
    for name in COMPONENTS:
        assert f[name + '_digest'] == c.digest(ss[name + '_digest'], w)
    assert f['schema_version'] == 'acf.continuation.workspace-fingerprint.v1'
    assert f['head'] == w['head'] == p['expected_head'] and f['snapshot_version'] == w['snapshot_version']
    assert f['fingerprint_digest'] == hash_record('acf.finalize.workspace-fingerprint.v1', f, ('fingerprint_digest', 'sampled_at'))
    assert p['prepared_workspace_fingerprint'] == f['fingerprint_digest']
    assert p['prepared_workspace_snapshot_digest'] == c.digest(ss['prepared_workspace_snapshot_digest'], w)
    assert p['package_digest'] == hash_record('acf.finalize.package.v1', p, ('package_digest', 'published_at'))


def verify_measurement(x, admission=False):
    m, l = x['measurement'], x['ledger']
    assert set(m) == set(c.schema('storage-measurement')['properties'])
    assert (m['schema_version'], m['sampler_version'], m['measurement_method'], m['filesystem']) == (
        'acf.continuation.storage-measurement.v1', 1, 'GetDiskFreeSpaceExW', 'NTFS')
    assert m['storage_root_locator'] == 'continuation' and m['task_instance_id'] == l['task_instance_id']
    assert m['volume_identity'] == x['resolved_volume_identity'] and x['path_protection_verified']
    assert l['measurement_locator'] == f"storage-measurements/{m['measurement_id']}.json"
    assert x['resolved_locator'] == 'continuation/' + l['measurement_locator']
    assert all(type(m[k]) is int and m[k] >= 0 for k in ('source_ledger_revision', 'total_bytes', 'volume_free_bytes', 'caller_available_bytes'))
    # lpTotalNumberOfBytes is caller/quota-aware; volume free may exceed that value.
    assert m['caller_available_bytes'] <= min(m['volume_free_bytes'], m['total_bytes'])
    if l['ledger_revision']==0:
        assert m['source_ledger_revision']==0 and l['entries']==[] and l['held_total_bytes']==0
        assert l['accounting_state']=='clean' and l['pending_transition'] is None
    else:
        assert 0 <= m['source_ledger_revision'] < l['ledger_revision']
    if admission:
        assert x['lock_held'] and x['sample_current'] and m['source_ledger_revision'] == x['expected_ledger_revision']
        assert l['ledger_revision'] == x['expected_ledger_revision'] + 1
    d = c.digest(c.specs()['measurement_digest'], m)
    assert d == m['measurement_digest'] == l['measurement_digest']
    assert l['measured_free_bytes'] == m['caller_available_bytes']
    entries = l['entries']
    assert len({e['reservation_id'] for e in entries}) == len(entries)
    for e in entries:
        r = x['reservations'][e['reservation_id']]
        assert r['task_instance_id'] == l['task_instance_id']
        assert r['reservation_digest'] == hash_record('acf.finalize.reservation.v1', r, ('reservation_digest', 'updated_at'))
        for field, rfield in [('reservation_revision', 'revision'), ('reservation_digest', 'reservation_digest'),
                              ('state', 'state'), ('reserved_bytes', 'reserved_bytes'), ('resolution_extra_bytes', 'resolution_extra_bytes'),
                              ('operation_id', 'operation_id'), ('client_request_id', 'client_request_id'), ('lease_id', 'lease_id'), ('generation', 'generation')]:
            assert e[field] == r[rfield]
    assert l['held_total_bytes'] == sum(e['reserved_bytes'] + e['resolution_extra_bytes'] for e in entries)
    assert l['ledger_digest'] == c.digest(c.specs()['ledger_digest'], l)


def cancel_initial(x, stop_after=None):
    """I0–I4 memory oracle, with current cryptographic verdicts as explicit fixture inputs."""
    ss = c.specs()
    p, a, source = x['publication'], x['approval'], x['approval']['source_lookup_authority']
    ptr = {'record_locator':f"initial-guard-cancellations/{a['cancellation_digest']}.json", 'record_digest':a['cancellation_digest']}
    try:
        assert x['lock_held'] and x['identity_verified'] and x['proposal_verified'] and x['reservation_accounted'] and x['headroom_reserved']
        assert p['record_digest'] == c.digest(ss['guard_publication_digest'], p)
        assert a['cancellation_digest'] == c.digest(ss['initial_guard_cancellation_digest'], a)
        assert source['record_digest'] == c.digest(ss['lookup_record_digest'], source)
        assert a['initial_guard']['guard_digest'] == hash_record('acf.finalize.guard.v1', a['initial_guard'], ('guard_digest', 'updated_at'))
        assert a['authority_evidence']['evidence_digest'] == hash_record('acf.finalize.authority-evidence.v1', a['authority_evidence'], ('evidence_digest',))
        assert c.digest(ss['initial_guard_cancellation_signature'],a) == x['verified_signature_payload_sha256']
        assert a['signature_b64'] == x['verified_signature_b64']
        initial_intent=dict(p,state='publish_intent',revision=1,initial_guard_cancellation=None)
        assert c.digest(ss['guard_publication_digest'],initial_intent) == a['source_publication_digest']
        for k in ('task_instance_id', 'operation_id', 'transaction_epoch', 'package_digest'):
            assert p[k] == a[k] == x['package'][k]
        g = a['initial_guard']
        assert (g['operation_id'],g['transaction_epoch'],g['active_package_digest'],g['lease_id'],g['generation']) == (
            a['operation_id'],a['transaction_epoch'],a['package_digest'],a['lease_id'],a['generation'])
        assert (g['state'],g['guard_revision'],g['active_plan_kind'],g['resolution_id'],g['commit_started'],g['commit_started_at']) == ('prepared',1,'original',None,False,None)
        assert a['action'] == 'cancel_initial_guard_publication'
        assert a['all_before_targets'] == [{k:t[k] for k in ('ordinal','logical_target','before_state','before_digest')} for t in x['package']['targets']]
        c.six_targets(a['all_before_targets'])
        assert x['guard'] is None
        if x['receipt'] is not None:
            assert x['receipt']['initial_guard_cancellation'] == ptr and x['receipt']['domain_outcome'] == OUTCOME
            assert x['audit'] == a and p['state'] == 'cancelled' and p['initial_guard_cancellation'] == ptr
            return 'terminal_read_only_replay'
        assert x['current_targets'] == a['all_before_targets']
        if source['state'] == 'publishing':
            q = source['pending']
            assert q == dict(operation_id=a['operation_id'], namespace='guard', action='create', record_locator='transaction-guard.json',
                             expected_record_digest=None,new_record_digest=g['guard_digest'],
                             staged_record_locator=f"transactions/{g['operation_id']}/guard-history/1/{g['guard_digest']}.json")
        else:
            assert source['state'] == 'clean' and source['pending'] is None
        successor = copy.deepcopy(source)
        if source['state'] == 'publishing':
            successor.update(state='clean',pending=None,record_revision=source['record_revision']+1)
            successor['record_digest'] = c.digest(ss['lookup_record_digest'], successor)
        if p['state'] == 'publish_intent':
            assert p['revision'] == 1 and p['initial_guard_cancellation'] is None
            assert p['record_digest'] == a['source_publication_digest'] and x['lookup'] == source
            assert all(x[k] for k in ('owner_invalid_verified','signature_verified','trust_scope_verified','authority_current','workspace_effect_current'))
            assert x['current_workspace_fingerprint'] == a['workspace_fingerprint'] and x['current_effect_snapshot_digest'] == a['effect_snapshot_digest']
            assert a['valid_from'] <= x['now'] < a['expires_at']
            if x['audit'] is not None: assert x['audit'] == a
        else:
            assert p['state'] == 'cancelled' and p['revision'] == 2 and p['initial_guard_cancellation'] == ptr and x['audit'] == a
            assert x['lookup'] in (source, successor)
    except (AssertionError, KeyError):
        return 'refuse_zero_writes'
    if x['audit'] is None: x['audit'] = copy.deepcopy(a)
    if stop_after == 'approval': return 'interrupted'
    if p['state'] == 'publish_intent':
        p.update(state='cancelled',revision=2,initial_guard_cancellation=ptr)
        p['record_digest'] = c.digest(ss['guard_publication_digest'], p)
    if stop_after == 'fence': return 'interrupted'
    if x['lookup'] == source: x['lookup'] = successor
    if stop_after == 'clean': return 'interrupted'
    if x['receipt_pending'] is None:
        r=copy.deepcopy(x['receipt_template'])
        r.update(terminal_outcome='aborted', business_committed=False,domain_outcome=OUTCOME,initial_guard_cancellation=ptr)
        r['canonical_result_digest']=c.digest(ss['canonical_result_digest'],r)
        r['receipt_digest']=hash_record('acf.finalize.receipt.v1',r,('receipt_digest','published_at'))
        x['receipt_pending']=r
    if stop_after == 'receipt_pending': return 'interrupted'
    x['receipt']=copy.deepcopy(x['receipt_pending'])
    if stop_after == 'receipt': return 'interrupted'
    x['responsibility']='not_required_or_fully_accounted_gc'
    return 'aborted_zero_business_writes'


def guard_create_allowed(x):
    return x['publication']['state'] == 'publish_intent' and x['guard'] is None and x['receipt'] is None


class FinalP1Regression(unittest.TestCase):
    def test_bottom_up_fixed_positive_bytes(self):
        v=vectors()
        verify_workspace(v['workspace']); verify_measurement(v['storage'],admission=True)
        for name, record in [('prepared_workspace_snapshot_digest',v['workspace']['components']),('measurement_digest',v['storage']['measurement'])]:
            self.assertEqual(c.wire(c.specs()[name],record).hex(),v['golden'][name]['wire_hex'])
            self.assertEqual(c.digest(c.specs()[name],record),v['golden'][name]['sha256'])

    def test_fixed_negative_binding_vectors(self):
        v=vectors()
        for case in v['negative_vectors']:
            x=copy.deepcopy(v[case['source']]); obj=x
            for part in case['path'][:-1]: obj=obj[part]
            obj[case['path'][-1]]=case['replacement']
            with self.subTest(name=case['name']), self.assertRaises(AssertionError):
                (verify_workspace if case['source']=='workspace' else verify_measurement)(x)

    def test_projection_fields_exclusions_and_domains(self):
        v=vectors(); ss=c.specs()
        for name, record, domain, excluded in [
            ('prepared_workspace_snapshot_digest',v['workspace']['components'],'acf.finalize.prepared-workspace-snapshot.v1',['sampled_at']),
            ('measurement_digest',v['storage']['measurement'],'acf.finalize.storage-measurement.v1',['measurement_digest'])]:
            self.assertEqual(ss[name]['domain'],domain); self.assertEqual(ss[name]['excluded'],excluded)
            self.assertEqual(set(ss[name]['fields']),set(record)-set(excluded))
            for k in ss[name]['fields']:
                bad=copy.deepcopy(record); value=bad[k]
                bad[k]=value+1 if type(value) is int else value+'changed' if isinstance(value,str) else value+[{}]
                self.assertNotEqual(c.digest(ss[name],bad),v['golden'][name]['sha256'],k)
            for k in excluded:
                self.assertEqual(c.digest(ss[name],dict(record,**{k:'changed'})),v['golden'][name]['sha256'])
            wrong=dict(ss[name],domain='acf.finalize.workspace-fingerprint.v1')
            self.assertNotEqual(c.digest(wrong,record),v['golden'][name]['sha256'])
        changed=copy.deepcopy(v['storage']); changed['sample_current']=False
        with self.assertRaises(AssertionError): verify_measurement(changed,admission=True)
        # Old evidence can describe a completed prefix; it cannot authorize another admission.
        verify_measurement(changed)
        initialized=copy.deepcopy(v['storage']); initialized['ledger'].update(ledger_revision=0,entries=[],held_total_bytes=0)
        initialized['ledger']['ledger_digest']=c.digest(ss['ledger_digest'],initialized['ledger'])
        verify_measurement(initialized)

    def test_exact_crash_prefix_clean_and_pending_terminal(self):
        for state in ('clean','pending'):
            x=copy.deepcopy(vectors()['recovery'][state]); before=copy.deepcopy(x)
            self.assertEqual((x['publication']['state'],x['publication']['revision'],x['guard']),('publish_intent',1,None))
            self.assertTrue(x['owner_invalid_verified'])
            self.assertEqual(cancel_initial(x),'aborted_zero_business_writes')
            self.assertEqual(x['package'],before['package']); self.assertEqual(x['current_targets'],before['current_targets'])
            self.assertEqual(x['business_writes'],0); self.assertEqual(x['owner_writes'],0); self.assertEqual(x['formal_operation_count'],1)
            self.assertIsNone(x['guard']); self.assertFalse(guard_create_allowed(x))
            self.assertEqual(x['receipt']['domain_outcome'],OUTCOME)
            snapshot=copy.deepcopy(x); self.assertEqual(cancel_initial(x),'terminal_read_only_replay'); self.assertEqual(x,snapshot)

    def test_every_crash_replay_prefix_and_fence_race(self):
        for state in ('clean','pending'):
            for stop in ('approval','fence','clean','receipt_pending','receipt'):
                x=copy.deepcopy(vectors()['recovery'][state]); self.assertEqual(cancel_initial(x,stop),'interrupted')
                if stop=='approval':
                    before=copy.deepcopy(x); x['authority_current']=False
                    stale=copy.deepcopy(x); self.assertEqual(cancel_initial(x),'refuse_zero_writes'); self.assertEqual(x,stale)
                    x=before
                else:
                    x['authority_current']=False; x['now']='2026-10-04T05:00:00Z'
                    self.assertFalse(guard_create_allowed(x))
                result=cancel_initial(x)
                if stop=='receipt':
                    self.assertEqual(result,'terminal_read_only_replay')
                    # Explicit responsibility recover is separate from read-only terminal replay.
                    x['responsibility']='not_required_or_fully_accounted_gc'
                else: self.assertEqual(result,'aborted_zero_business_writes')
                snap=copy.deepcopy(x); self.assertEqual(cancel_initial(x),'terminal_read_only_replay'); self.assertEqual(x,snap)
                self.assertEqual(x['business_writes'],0)
        x=copy.deepcopy(vectors()['recovery']['pending']); x['guard']=copy.deepcopy(x['approval']['initial_guard'])
        before=copy.deepcopy(x); self.assertEqual(cancel_initial(x),'refuse_zero_writes'); self.assertEqual(x,before)

    def test_unsafe_proofs_and_post_fence_drift_reject_without_writes(self):
        for state in ('clean','pending'):
            for key in ('lock_held','identity_verified','proposal_verified','reservation_accounted','headroom_reserved',
                        'owner_invalid_verified','signature_verified','trust_scope_verified','authority_current','workspace_effect_current'):
                x=copy.deepcopy(vectors()['recovery'][state]); x[key]=False; snap=copy.deepcopy(x)
                self.assertEqual(cancel_initial(x),'refuse_zero_writes',key); self.assertEqual(x,snap)
            for mutation in (
                lambda x:x['publication'].update(transaction_epoch='successor'),
                lambda x:x['lookup'].update(record_revision=x['lookup']['record_revision']+1),
                lambda x:x['current_targets'][0].update(before_digest='0'*64),
                lambda x:x.update(now='2026-10-04T05:00:00Z'),
                lambda x:x.update(current_workspace_fingerprint='0'*64),
                lambda x:x['approval']['initial_guard'].update(commit_started=True),
                lambda x:x['approval']['authority_evidence'].update(issuer='forged'),
                lambda x:x['approval']['all_before_targets'].pop(),
                lambda x:x['approval'].update(issuer='untrusted-signer'),
                lambda x:x['approval'].update(signature_b64='b3RoZXI='),
            ):
                x=copy.deepcopy(vectors()['recovery'][state]); mutation(x); snap=copy.deepcopy(x)
                self.assertEqual(cancel_initial(x),'refuse_zero_writes'); self.assertEqual(x,snap)
            x=copy.deepcopy(vectors()['recovery'][state]); cancel_initial(x,'fence'); x['current_targets'][0]['before_digest']='0'*64
            snap=copy.deepcopy(x); self.assertEqual(cancel_initial(x),'refuse_zero_writes'); self.assertEqual(x,snap)
        # A self-consistent forged record digest still does not match the independently verified signature payload.
        x=copy.deepcopy(vectors()['recovery']['clean']); x['approval']['issuer']='forged'
        x['approval']['cancellation_digest']=c.digest(c.specs()['initial_guard_cancellation_digest'],x['approval'])
        snap=copy.deepcopy(x); self.assertEqual(cancel_initial(x),'refuse_zero_writes'); self.assertEqual(x,snap)


if __name__=='__main__': unittest.main(verbosity=2)
