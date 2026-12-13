"""Run bounded native CLI evaluations with the host's existing authentication."""

from concurrent.futures import ThreadPoolExecutor
import json
import os
from pathlib import Path
import subprocess
import time


_CODEX_DISABLED = (
    "apps", "artifact", "browser_use", "computer_use", "goals", "hooks",
    "image_generation", "memories", "multi_agent", "multi_agent_v2",
    "network_proxy", "plugins", "standalone_web_search", "tool_suggest",
    "workspace_dependencies",
)
_CLAUDE_TOOLS = "Read,Glob,Skill"
_CLAUDE_SETTINGS = {
    "disableAllHooks": True,
    "disableClaudeAiConnectors": True,
    "syncClaudeAiPlugins": False,
    "syncClaudeAiSkills": False,
    "permissions": {"blockReadsOutsideWorkingDirectories": True},
}
_CATALOG_TIMEOUT = 15



def _codex_skill_flags(disabled_paths):
    entries = [f"{{path={json.dumps(path, ensure_ascii=False)},enabled=false}}" for path in disabled_paths]
    return ["-c", f"skills.config=[{','.join(entries)}]"]


def _codex_disabled_flags() -> list[str]:
    return [flag for feature in _CODEX_DISABLED for flag in ("--disable", feature)]


def version(host: str) -> str:
    if host not in ("claude", "codex"):
        raise ValueError(f"Unsupported native eval host: {host}")
    process = subprocess.run(
        [host, "--version"], capture_output=True, text=True, timeout=10, check=True,
    )
    return process.stdout.strip()


def run(
    host: str, model: str, cwd: Path, prompt: str, timeout: int,
    *, preload: str | None = None, disabled_paths: tuple[str, ...] = (),
) -> subprocess.CompletedProcess[str]:
    """Return the CLI's native JSONL and let the caller handle failures and timeouts."""
    env = os.environ.copy()
    if host == "codex":
        command = [
            "codex", *_codex_disabled_flags(), *_codex_skill_flags(disabled_paths), "-a", "never", "exec",
            "--ignore-user-config", "--ignore-rules", "--ephemeral", "--json",
            "--skip-git-repo-check", "-m", model,
            "-c", 'default_permissions="native-eval"',
            "-c", 'permissions.native-eval.filesystem={":root"="deny",":minimal"="read",":workspace_roots"={"."="read"}}',
            "-c", "permissions.native-eval.network.enabled=false",
            "-c", 'web_search="disabled"', "-c", 'model_reasoning_effort="low"',
            "-c", 'shell_environment_policy.inherit="none"',
        ]
        if preload is not None:
            # TOML basic strings accept JSON escapes except for UTF-16 surrogate
            # pairs. Keep non-ASCII literal and escape DEL, which TOML forbids.
            quoted = json.dumps(preload, ensure_ascii=False).replace("\x7f", r"\u007f")
            command.extend(("-c", f"developer_instructions={quoted}"))
    elif host == "claude":
        env.pop("CLAUDECODE", None)
        env.pop("CLAUDE_CODE_PLUGIN_DIRS", None)
        env.update(
            CLAUDE_CODE_DISABLE_AUTO_MEMORY="1",
            CLAUDE_CODE_DISABLE_BUNDLED_SKILLS="1",
            CLAUDE_CODE_DISABLE_CLAUDE_MDS="1",
            CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC="1",
        )
        command = [
            "claude", "-p", "--setting-sources", "project", "--strict-mcp-config",
            "--settings", json.dumps(_CLAUDE_SETTINGS), "--tools", _CLAUDE_TOOLS,
            "--allowedTools", _CLAUDE_TOOLS, "--permission-mode", "dontAsk",
            "--no-chrome", "--no-session-persistence", "--output-format", "stream-json",
            "--verbose", "--model", model,
        ]
        if preload is not None:
            command.extend(("--append-system-prompt", preload))
    else:
        raise ValueError(f"Unsupported native eval host: {host}")

    return subprocess.run(
        [*command, "--", prompt], cwd=cwd, env=env, input="", capture_output=True,
        encoding="utf-8", errors="replace", timeout=timeout,
    )


def codex_catalog(cwd: Path, disabled_paths: tuple[str, ...] = ()) -> list[dict]:
    """Return native skills/list records for one workspace using the stdio app server."""
    cwd = cwd.resolve(strict=True)
    command = ["codex", "app-server", *_codex_disabled_flags(), *_codex_skill_flags(disabled_paths)]
    deadline = time.monotonic() + _CATALOG_TIMEOUT
    with ThreadPoolExecutor(max_workers=1) as reader, subprocess.Popen(
        command, cwd=cwd, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
        stderr=subprocess.DEVNULL, encoding="utf-8",
    ) as process:
        def send(message: dict) -> None:
            process.stdin.write(json.dumps(message) + "\n")
            process.stdin.flush()

        def read_response(request_id: int) -> dict:
            for line in process.stdout:
                event = json.loads(line)
                if event.get("id") == request_id:
                    result = event.get("result")
                    if not isinstance(result, dict):
                        raise RuntimeError(f"Codex app-server rejected skill catalog request {request_id}")
                    return result
            raise RuntimeError("Codex app-server exited before returning the skill catalog")

        def response(request_id: int) -> dict:
            try:
                return reader.submit(read_response, request_id).result(deadline - time.monotonic())
            except TimeoutError:
                raise TimeoutError("Timed out waiting for the Codex skill catalog") from None

        try:
            send({
                "id": 1, "method": "initialize",
                "params": {"clientInfo": {"name": "skill_native_eval", "version": "1"}},
            })
            response(1)
            send({"method": "initialized"})
            send({
                "id": 2, "method": "skills/list",
                "params": {"cwds": [str(cwd)], "forceReload": True},
            })
            for batch in response(2).get("data", []):
                if Path(batch["cwd"]).resolve() == cwd:
                    if batch.get("errors"):
                        raise RuntimeError("Codex reported errors while discovering workspace skills")
                    return batch["skills"]
            raise RuntimeError("Codex app-server returned no skill catalog for the workspace")
        finally:
            if process.poll() is None:
                process.kill()


def controlled_codex_catalog(cwd: Path) -> tuple[list[dict], tuple[str, ...]]:
    """Disable ambient skills while keeping the CLI on its normal authentication store."""
    disabled = ()
    for _ in range(3):
        catalog = codex_catalog(cwd, disabled)
        outside = {
            row["path"] for row in catalog
            if row["enabled"] and not Path(row["path"]).resolve().is_relative_to(cwd)
        }
        if not outside:
            return catalog, disabled
        disabled = tuple(sorted(set(disabled) | outside))
    raise RuntimeError("ambient Codex skill remained enabled")
