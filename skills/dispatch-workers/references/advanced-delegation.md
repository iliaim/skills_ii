# Advanced delegation

Load the resource-claim section for contested shared resources or writer coordination that must survive turn boundaries. Load descendant rules only when an explicitly authorized orchestration permits a user-visible descendant. Ordinary native work uses its scoped brief, native identity, and verified isolated checkout; this annex adds no authority or template requirement to that path.

## Writable-child resource claims

When formal resource admission is required, declare a claim for every repository or external shared resource the child may mutate:

```text
resource_id
destination_fingerprint
paths_or_scope
access_mode
owner
base_revision
claim_interval
conflict_policy
integration_owner
```

Unknown or overlapping write claims keep dispatch held or serialized. Use isolated worktrees for concurrent repository writers and a named integration owner for the combined revision. A timeout or lost route does not release a claim; the named owner must authorize release or transfer after terminal evidence. These declarations do not imply a runtime lock; without an enforcing controller, serialize procedurally and report any material limitation.

## Bounded descendant-delegation handoff

Hierarchical user-visible task creation is not implied by authority to perform a child objective.
The direct parent must receive a signed or otherwise immutable delegation envelope before it may
create one. The envelope names the root and direct parent identities, logical child key,
destination fingerprint, depth, active and total descendant budgets, allowed actions and outcomes,
writer/resource claims, integration owner, stop rule, and a parent-issued envelope identity or digest
bound to native parent-issuance evidence. Recomputing a digest proves integrity only; it does not
authenticate the issuer.
The direct parent records a pending-create entry before each descendant creation, performs exactly one
creation call, and returns raw provider result, immutable report identity/digest, and registration
evidence to the root coordinator. Without that envelope, or when registration/reconciliation support
is unavailable, descendant creation remains held and the branch stays `indeterminate`/`incomplete`;
title, path, bounded-list absence, or a child-generated replacement never substitutes for the handoff.
