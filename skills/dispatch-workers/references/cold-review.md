# Cold Reviewer Isolation & Verdict Contract

Single source of truth for cold read-only reviewer profiles across `dispatch-workers` and `orchestrate-agents`. See the selected provider reference linked from [SKILL.md](../SKILL.md) (`providers/{codex,claude,agy,grok}.md`) for exact CLI flags.

## When to run a cold review

Use proportionate parent verification for ordinary work. Require **one cold read-only review of the exact candidate revision** when the user, project policy (including `review.makerChecker`), or consequential risk (security, permissions, destructive actions, shared state, integration, or ambiguous evidence) requires independent assurance. Add another reviewer only for a distinct required assurance question; do not stack reviewers merely because both policy and risk apply.

## Cold-context isolation & verdict contract

- **Cold context only**: Never use `fork_thread` or session forks, never pass maker reasoning or desired conclusions, and never review code you authored or closely steered. Review grants no merge, publish, or cleanup authority.
- **Minimal review brief**: Pass only the target checkout or exact commit SHA, prefetched diff/PR (`git range-diff` on repair rounds), issue/contract, and CI log bundle.
- **Unified verdict token**: Require `` `APPROVE` vs `CHANGES REQUIRED` `` mapped criterion-by-criterion to observed checks and files, declaring the profile used.

## 4-Profile Cold Reviewer Isolation Matrix

| Profile | Network / MCP | Filesystem scope | When to use |
| --- | --- | --- | --- |
| **`R0`** *(default)* | Offline; zero MCP, zero WebFetch/WebSearch | Target checkout read-only + prefetched diff/contract/CI bundle | Default for every automated and PR cold review. |
| **`R0+split`** | Main reviewer: none. Lookup helper: web only, zero MCP | Main reviewer: repo read-only. Lookup helper: **fresh `0700` empty temp dir (zero repo FS)** | Verifying an external spec, library API, or CVE via a **Tier-2 stateless lookup subprocess** (`safe_exec.py dispatch --provider claude|codex --role lookup --profile R0+split --brief-file <sanitized-question.txt>`) receiving only the sanitized question — **never** a Tier-1 workspace subagent. |
| **`R0-runtime`** | Loopback only (`127.0.0.1` / `localhost`); zero outbound web tools, zero MCP (loopback-only restriction is policy/sandbox-enforced rather than guaranteed by `--permission-mode plan` alone) | Target checkout read-only + local test server/DB/Playwright logs | Local UI/API/runtime verification (`safe_exec.py` supports Claude only and rejects `codex`, `agy`, and `grok` fail-closed; Codex `-s read-only` blocks loopback in macOS Seatbelt). |
| **`R1-curated`** | Explicit per-run human-approved read-only MCP/doc source | Target checkout read-only | Narrow interactive attended sessions only (**refused with exit `2` by `safe_exec.py` and FORBIDDEN in unattended `repo-queue` loops**). |

## Fail-closed fallback (`--strict-r0`)

If policy requires strict `R0` (zero web/MCP) and neither `claude` nor `codex` is available (only `agy` `R0-soft` or `grok` soft read-only), refuse silent downgrade (`safe_exec.py --strict-r0` exits `2`) and escalate via `Decide:`.
