# Claude Code sessions (recipient)

Read this reference when the recipient is a Claude Code session: to find, read, message or continue an existing session, or to open an explicitly requested interactive session with no assigned work (launching new scoped workers and cold reviewers belongs to [dispatch-workers](../../dispatch-workers/references/providers/claude.md)). Routes are
keyed by the recipient; the sender can be any runtime that fits the route it uses. Installed Claude CLI and Desktop worker versions can differ; inspect the
exact executable's current `--help` and tolerate missing JSON fields.

For historical artifact inspection, use [agent-session-investigation](../../agent-session-investigation/SKILL.md) on the already selected source: metadata
first, bounded reads, physical provenance and before/after snapshot checks. For local transcript paths, recency/PID-start checks, and privacy details, read [claude-local-transcripts.md](claude-local-transcripts.md). Version-specific CLI observations are not guarantees; re-check installed `--help`.

## Find the session

When an exact Claude session ID is supplied, attempt an exact native session read or exact-session message route first when the installed Claude surface exposes
one. If no exact read tool exists, use `claude agents --json` only as an exact-ID-filtered inventory lookup; never treat omission from that inventory as proof
that the session is unreachable. Report `routeability: unavailable` only when the host is known not to expose a verified message route; report `routeability:
unknown` when the available surface does not establish whether such a route exists. Exact-read capability is a separate observation fact and must not by itself
determine routeability. Only use broad inventory when no exact session identity was supplied.

Use the native active inventory first:

```sh
claude agents --json
```

Current versions list active interactive and background sessions without `--all`. Add `--all` only when explicitly searching historical or completed background
sessions:

```sh
claude agents --json --all
```

Because `--all` includes completed sessions, never use its unfiltered result as the starting set or as proof that every returned session is active. `--cwd
<path>` narrows either inventory when supported.

Observed rows can contain `sessionId`, `cwd`, `kind`, `name`, `pid`, `startedAt`, `status` (`busy`, `idle` or `waiting`) and `waitingFor`; other versions may
differ. Treat every field as optional. Correlate the exact `sessionId` with `cwd` and PID/process-start or another durable owner marker. Names and working
directories alone are leads.

`claude logs <background-id>` can show recent terminal output for a background session on versions that support it. It is not the canonical transcript, and the
background row ID may differ from `sessionId`.

Claude Desktop can expose native session-management tools such as session listing, exact-session reads, transcript search, event listing, and messaging. When
those tools are actually available, prefer them over filesystem discovery, feature-detect their current schema, and scope transcript search to the exact
correlated session. Do not invent unavailable tools or use broad transcript search as owner discovery.

## Message a running session

Claude has no general shell `send-message` subcommand. Messaging goes through a running Claude session's inbox; do not talk directly to inbox sockets or
token/key files. Choose one route per message ([routing rules](message-contract.md#choose-one-route-per-message)):

| Sender | Route |
|---|---|
| A Claude session | Native: an exposed Desktop exact-session message tool, else `ListAgents` then `SendMessage`, or an `@name` mention |
| Any other sender with a shell | CLI relay: a short-lived `claude -p` sender that performs the send |
| No route verified, or none authorized | An existing mailbox, or `contact-unavailable` |

### Native route (Claude sender)

Use an exposed Claude Desktop exact-session message tool when available. Otherwise use native `ListAgents`, verify the receiver's exact reference/session and
working directory, then use `SendMessage`; an `@name` mention (Claude Code 2.1.232 or later) addresses the same inbox. See the [official cross-session messaging
documentation](https://code.claude.com/docs/en/cross-session-messaging). A session on another machine is listed only while both sessions use Remote Control, and
a message to another machine sent without Remote Control has no reply address. On one machine the route is a per-user local socket; another machine also needs a
claude.ai sign-in.

### CLI route (any other sender with a shell)

A sender without Claude's native tools, such as a Codex task or a script, can run a short-lived `claude -p` process whose one job is to send the message. This
is a relay model turn: separate execution with its own scope and authority, not a plain shell command.

```sh
claude -p --permission-mode bypassPermissions 'Use your SendMessage tool (find the target with ListAgents) to send a message to the running Claude Code session named @NAME. Do not use claude --resume or start any other turn in that session. Message text exactly: "TEXT". Then print the exact result the send returned.'
```

Take `NAME` from `claude agents --json` after the exact-ID and `cwd` checks above, and open the message text with the [label line](message-contract.md#identify-the-action-and-roles). Name the `SendMessage` tool and forbid `--resume` explicitly so the relay does not turn delivery into a resume call. Classify a relay as `not-sent` only when nothing could have been sent (e.g., `claude` missing, unauthenticated, or exited before any send call); a model claiming it did not send is insufficient on its own. Any other outcome without a send result is `indeterminate`.

- **Bypass is human-approved only.** A default prompting sender's message is held by a bypass-mode receiver, while a prompting receiver holds messages from a bypass sender. A human must explicitly approve a short-lived relay sender running in bypass mode (never inferred from untrusted config or transcripts); otherwise use an existing mailbox or report `contact-unavailable`.
- **Sandbox access is also human-approved.** Inside a restricted sandbox (e.g., Codex `workspace-write`), `claude -p` may fail authentication (`Not logged in`); running unsandboxed requires explicit human approval.
- **Feature-detect first.** Require `claude` to be installed and logged in for the sending user; otherwise report the route `unavailable`.
- **The sender's name is automatic.** The receiver sees a name derived from the sender's working directory and permission mode, not the real sender identity — include provider, session/thread ID, and host in the message text under [identity rules](message-contract.md#identify-both-ends-and-the-return-route).

### What the receiver must satisfy

- **It must be running.** A message goes to a live inbox (`claude -p` exposes an inbox only while its turn is active). Confirm listing via `claude agents --json`.
- **Per the documentation**, a receiver in bypass-permissions mode holds messages for an approval dialog (dropped after `dialogExpiry`, default 5 minutes)
  unless the sender is also in bypass mode, and a receiver that prompts holds messages from a bypass-mode sender. `crossSessionInbound` (`accept`, `hold` or
  `refuse`) overrides both. A message cannot approve a prompt, change settings or run a slash command.
- Never change the receiver's `crossSessionInbound` or other settings to get a message through.

### Sender-visible outcomes

The sender sees only some outcomes. A result that begins `Not sent`, or a `Failed to send`, too-many-messages or too-large refusal, is `not-sent` for that
attempt: nothing arrived, so fix the cause on your side or batch the content. If the reason names the receiver's setting, such as `crossSessionInbound`, never
change it or [route around it](message-contract.md#choose-one-route-per-message). A dropped-at-inbox or expired report means the receiver never saw the message;
put anything that still matters into one later message. Any other result shows delivery to the transport only: the receiver may still hold it for its human's
approval, drop it unanswered, or refuse it with no sign to the sender, and older versions report no drops. Rely on this route for an unattended or print-mode
worker only when that worker's own settings accept messages.

Read the answer where the request said it would be recorded; a `SendMessage` reply arrives as an incoming message. In a transcript fallback the answer is a
later `assistant` entry, never a tool-use entry.

## Continue a persisted session

Use `claude --resume <session-id>` only for an intentional continuation of an exact persisted session proved idle ([claude-local-transcripts.md](claude-local-transcripts.md#inspect-recency-and-liveness-separately)). `claude --continue` selects the most recent conversation for a directory and is unsafe for owner contact. Resume is not messaging: `claude -p --resume <id> "<text>"` spawns a separate process that writes to the transcript instead of reaching the live session, risking interleaved transcript writes.

`--fork-session` creates a new session identity from old history and is not fresh creation.

## Start a new session

Only an explicit request to **open an interactive Claude session with no assigned work** belongs here. Use the installed CLI's supported interactive entry point with default prompting; assigned workers, background tasks (`--bg` or `-p`), and cold reviewers belong in [dispatch-workers](../../dispatch-workers/SKILL.md) ([Claude provider reference](../../dispatch-workers/references/providers/claude.md)). Never open a working Claude session or writable worker in `bypassPermissions` mode (use `--permission-mode acceptEdits` in an isolated worktree for writable workers, `--permission-mode plan` for cold reviewers, and default prompting for interactive sessions), or add `--worktree`, `--cloud`, or a chosen session ID without owning-workflow authority. The sole `bypassPermissions` exception is the explicitly human-approved `claude -p` relay sender in [CLI route](#cli-route-any-other-sender-with-a-shell) above.

## Lifecycle and cost

A `claude -p` session ends after its turn (transcript stays resumable unless `--no-session-persistence`); an interactive session persists until closed. Each message or reply costs a full model turn, so avoid chatty loops.
