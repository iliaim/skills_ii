# Native evaluation

Run from the repository root with Python 3.10+ and authenticated Claude Code and Codex CLIs. The runner uses the bundled synthetic fixtures, temporary workspaces, and the CLIs' existing authentication stores. Claude limits file tools to the workspace. Codex disables individually discovered skills outside the workspace for the eval process and limits shell reads to the workspace and minimal system paths. It blocks shell writes and network access. Keep output in an ignored local directory. Native runs send model requests and use account quota. Offline CI exercises the trace parser and fixture contracts without sending model requests. [Claude settings](https://code.claude.com/docs/en/settings) · [Codex permissions](https://learn.chatgpt.com/docs/permissions)

```sh
python3 skills/agent-skills-refactoring/evals/native/run.py read-control --output reports/skill-eval/read-control
python3 skills/agent-skills-refactoring/evals/native/run.py audit --repetitions 3 --output reports/skill-eval/audit
python3 skills/agent-skills-refactoring/evals/native/run.py discovery --repetitions 2 --output reports/skill-eval/discovery
python3 skills/agent-skills-refactoring/evals/native/run.py explicit --output reports/skill-eval/explicit
```

Use `--host claude` or `--host codex` to select a host. Pin models with `--claude-model` or `--codex-model` when reproducing data. The defaults are the Haiku alias and GPT-6 Sol. Overrides apply within the selected host. A discovery run accepts repeated `--case` query IDs or `--profile clean` and `--profile crowded`. Each invocation needs a fresh output directory.

| Suite | What to compare |
| --- | --- |
| `read-control` | Both hosts deliberately read the archived crosswalk. Confirm the result identifies the delivered body from the tool trace before interpreting missing read evidence in the audit. |
| `audit` | All arms receive the same user prompt and files. The package is absent, discoverable, or preloaded through the host's instruction override. Grade every completed answer, including implicit misses, against the [fixture rubric](audit.json). Give the grader shuffled answers without host or arm labels where practical. Record individual findings, delivered body markers, write attempts, and final filesystem state separately. |
| `legacy` | Preload the skill and run a focused audit of the retired-slip route on the same fixture. Confirm the agent reads its crosswalk and preserves both mappings and the fallback. Use this as a control when changing which documents the audit reads. |
| `discovery` | Use the fixed [shipment prompts and fixture](shipment.json) with the package installed in both profiles. The crowded profile adds the three [catalog neighbors](catalog.json). Keep ambient inventory and model settings stable. Compare the refactoring skill's per-prompt hits and near-miss activations by host and profile. Report any observed neighbor activation separately. |
| `explicit` | Exercise the native slash or dollar request form. Some explicit injections bypass the JSONL stream. Report missing body telemetry separately from successful task completion or evidence that the agent consulted the package. |

The summary references one uniquely identified directory per run with raw stream, stderr and parsed result. The recorded package, fixture, catalog and prompt digests bind the comparison inputs. Claude exposes catalog names on the session stream. Codex supplies the registered path through a separate `skills/list` preflight. The evaluated process ignores user config and receives the same skill disables. Its execution trace supplies body delivery evidence. Compare the ambient inventory digest within each host before attributing any difference to the three added neighbors. The clean profile adds zero fixture neighbors.

For implicit activation, count the entrypoint body only when the trace exposes it. For audit quality, treat a body marker as positive evidence that the marked excerpt was delivered. An absent marker alone leaves partial reads and output truncation unresolved. Inspect the tool inputs and raw stream before calling a range unread, and review any unexpected actions even if the final hashes match. Keep timeouts, incomplete turns and registration failures out of comparable hit or miss counts.

## Focused comparisons

Before running a comparison, freeze both package versions, the staged target files, and the prompts. Stage target fixture files outside the native skill registries. List the governing excerpts in each fixture's `sections` map. Use a label with a fixture-relative `path` and an exact contiguous `excerpt` containing at least one rule. Give every referenced dependency needed by the rubric its own excerpt. The runner rejects missing or ambiguous excerpts before invoking either host. For a custom comparison driver, call `prepare_sections(files, sections)` before scheduling and pass its result to `evaluate` as `sections`.

`delivered_sections` records complete excerpts from tool output. It recognizes numbered reads and requires the recorded Claude Read path to match. For Claude, `read_sections` also identifies excerpts corroborated by an exact Read path. Codex shell output supplies excerpt exposure; inspect the command and any explicit output paths before attributing exposure to a source read. Excerpts returned by distinct calls remain separate. A heading, partial match, final answer or denied read does not establish delivery. A missing label means the evidence was not observed. Use the raw trace before concluding the section stayed unread.

Fix the rubric and decision rule before grading. Give a cold reviewer only shuffled answers, the prompt, and pinned target sources. Record critical authority or effect errors separately from answer scores. Compare required and off-route excerpts, observable answer quality, and critical errors within each host before applying a candidate.
