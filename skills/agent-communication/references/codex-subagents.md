# Codex current-task subagents

Read only when communicating with a live subagent belonging to the **current active Codex parent turn**. Persisted app tasks use [codex.md](codex.md).

Feature-detect the live collaboration tools; they are separate from persisted app tasks. Keep the exact agent ID/canonical task name returned by the original dispatch — never invent one from a label. When the current surface exposes the following documented behavior:

- `send_message` queues context for an existing agent but **does not trigger a turn**. Use it for an agent that is running and needs the in-scope update; observe its later action-bound response.
- `followup_task` sends a follow-up to an existing agent and **triggers a turn if it is idle**. Use it for authorized unfinished work or a new bounded in-scope follow-up to that same live-task agent. It also delivers to a running agent; do not blindly duplicate a request through both tools.
- `list_agents` can resolve the agent's current state; `wait_agent` waits for a mailbox/status update. A wake-up/status change is not itself the action result: inspect the resulting message and evidence.

If state is unknown, inspect the exact agent before choosing. A queue/trigger result is not completion; its action-bound native response supplies evidence without a separate ACK exchange ([message-contract.md](message-contract.md#receipt-and-acknack) when durable/replay correlation applies). If an earlier `send_message` already queued this action to an idle agent and continuation authority exists, make one `followup_task` a continuation cue to process the already queued action/revision without retransmitting the payload as a new assignment. Uncertain execution requires reconciliation before repeating effects. Without continuation authority or a supported trigger, leave the action pending and report the gap. This procedure grants no permission to create a thread, resume a persisted session, interrupt a writer, or take over its work.
