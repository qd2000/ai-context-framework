# WS027 whole-Gate review at 3c72a15

Fresh-context read-only review of `3c72a1567ad9c998983b11b83fef4fcf6dea33c2` returned `GATE_B0_NEEDS_FIX` with no P0 and four P1 contract blockers.

## P1 blockers

1. Migration source/control parity is incomplete. The typed v1 source snapshot must cover every currently supported persisted control field and loader-accepted legacy/default value, including generation semantics, and the mapping/recovery contract must be deterministic for already-used then released tasks.
2. The v2 handoff request must carry the complete typed checkpoint required by the authority plan. Completion/evidence/constraint-retirement semantics must be part of request identity and applied to the proposed state before Effect Gate and original-plan derivation. A separate legacy checkpoint call must not be required.
3. Owner abort, pre-guard auto-abandon, and resolution abort need distinct durable proof/publication/recovery contracts. The protocol must distinguish a true pre-guard crash from loss of a previously published guard, define terminal publication order and recovery, and preserve owner context for ordinary abort/abandon rather than treating them as successful handoff cleanup.
4. Legacy initialization must be explicitly covered by the v2 compatibility fence, including reset/force behavior. Existing v2 or unresolved transaction authority must be checked before any legacy initialization side effect; compatibility override options must not bypass the fence.

## Acceptance

- Update the frozen schema/catalog/protocol/test contract and deterministic validation evidence only within WS027 authority scope.
- Re-run the established schema-instance, closure, migration and public contract regressions, strict ACF check, diff check and explicit WS027 files guard.
- Obtain a new fresh-context read-only whole-Gate review on the exact resulting commit.
- Do not start Phase B/C until the whole-Gate reviewer returns `GATE_B0_PASS`.
