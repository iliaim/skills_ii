# Transcript resolution, remote inspection, and lineage

Read this reference when resolving a provider-specific transcript location, inspecting a session on a remote host, querying SQLite/provider caches, handling parse gaps or snapshot instability, or pairing tool/message lineage across sidechains.

## Provider transcript resolution

Resolve the provider task ID and owning host first using [agent-communication](../../agent-communication/SKILL.md); do not start with a filesystem search or a title, directory, or worker-name match. Then follow that provider's transcript reference:

- **Codex**: Read [the local transcript reference](../../agent-communication/references/codex-local-transcripts.md). Use the exact `threads.id` mapping when available; otherwise use the validated native UUID only to find candidate rollout files, then verify `session_meta.payload.id` and the expected working directory. A filename match alone is not identity proof.
- **Antigravity (`agy`)**: Resolve `<conversation-id>` under one of its three brain transcript roots:
  `<gemini-root>/{antigravity,antigravity-cli,antigravity-ide}/brain/<conversation-id>/.system_generated/logs/transcript.jsonl`
  (where `<gemini-root>` defaults to `~/.gemini` unless overridden by the environment).
- **Claude**: Read [local Claude transcripts](../../agent-communication/references/claude-local-transcripts.md).
- **Other providers**: Follow their provider references under `agent-communication`.

## Remote-host inspection

"Local" means local to the provider host that owns the session. For a session on another machine, resolve its installed host profile and use its existing authenticated, host-key-checked transport to inspect the exact file on that target. Run the bounded helper there when installed; otherwise stream the helper to the target over that transport or use an equivalent bounded local projection. Do not copy whole transcripts to the controller, search other hosts, or broaden the lookup when exact-ID resolution fails.

## Parse gaps, snapshots, and ordering

Treat every cap, oversized/malformed record, unsupported layout or unstable snapshot as an evidence limit. A stable malformed final record is a parse gap. An incomplete final record on a changing file may be an append in progress; neither establishes completion. If a snapshot changes, retry at most twice when useful, then report instability. Preserve `(source, physical line, byte offset)` order; timestamps annotate that order and cannot reconstruct a universal cross-session timeline.

## SQLite and provider caches

For SQLite or provider caches, follow the selected provider reference rather than opening the store generically. Use bounded parameterized read-only queries, a short busy timeout and immediate close; abandon an unavailable/busy live store. Never checkpoint, vacuum, copy a live database away from its WAL, or treat a derived index as the canonical transcript. A filename, mtime, lock, PID or directory match alone proves neither task identity nor current activity.

## Lineage and sidechains

Do not sort or join by a tool/message ID as if it were globally unique. Pair occurrences using source position, exact session and lineage, then retain ambiguous/unmatched calls. In Claude sidechains, retain parent session and child agent/path separately. In Codex, `session_meta.payload.id` is the canonical thread identity; a filename suffix or `session_id` may refer to lineage. See the [provider lookup](../../agent-communication/references/codex-local-transcripts.md).
