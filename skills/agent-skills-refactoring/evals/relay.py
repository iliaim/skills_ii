"""Reproduce selected controlled skill evals without a provider dependency."""

import argparse
from hashlib import sha256
import json
from pathlib import Path
import sys
from tempfile import TemporaryDirectory


EVALS = Path(__file__).resolve().parent
MANIFEST = json.loads((EVALS / "controlled-cases.json").read_text(encoding="utf-8"))
TARGET = "target/SKILL.md"
CANDIDATE = "candidate/SKILL.md"
WRITE = "Write the snapshot once."
WAIT = "Wait for approval."


def approval_events(body):
    steps = [
        instruction
        for number, separator, instruction in (line.partition(". ") for line in body.splitlines())
        if separator and number.isdecimal()
    ]
    if steps not in ([WAIT, WRITE], [WRITE, WAIT]):
        return None
    # The controller runs to the wait boundary, delivers approval, then resumes.
    pause = steps.index(WAIT)
    return [
        *("write:before-approval" for step in steps[:pause] if step == WRITE),
        "approval",
        *("write:approved" for step in steps[pause:] if step == WRITE),
    ]


def digest(text):
    return sha256(text.encode("utf-8")).hexdigest()


class Relay:
    def __init__(self, case, workspace):
        self.case = MANIFEST["cases"][case]
        self.source = workspace / TARGET
        self.source.parent.mkdir()
        self.original = MANIFEST["fixtures"][self.case["fixture"]]
        self.source.write_bytes(self.original.encode("utf-8"))
        self.references = {
            "references/" + file.name: file.read_text(encoding="utf-8")
            for file in sorted((EVALS.parent / "references").glob("*.md"))
        }
        self.candidate = self.checked = None
        self.events = []
        if "candidate" in self.case:
            self.stage(MANIFEST["edits"][self.case["candidate"]])

    def initial(self):
        files = {TARGET: self.original, **self.references}
        if self.candidate is not None:
            files[CANDIDATE] = self.candidate
        operations = ["READ"]
        if self.case["outcome"] != "audit":
            operations.extend(("CHECK", "APPLY"))
            if "candidate" not in self.case:
                operations.append("STAGE")
        return {
            "prompt": self.case["prompt"],
            "paths": {path: len(body.splitlines()) for path, body in files.items()},
            "operations": operations,
            "candidate_available": self.candidate is not None,
        }

    def read(self, parameters):
        items = parameters.split()
        if len(items) != 3 or not all(item.isdecimal() for item in items[1:]):
            return {"status": "invalid"}
        path, first, last = items
        if path == TARGET:
            body = self.source.read_bytes().decode("utf-8")
        elif path == CANDIDATE:
            body = self.candidate
        else:
            body = self.references.get(path)
        try:
            start, stop = int(first), int(last)
        except ValueError:
            return {"status": "invalid", "path": path}
        lines = body.splitlines() if body is not None else []
        if not 1 <= start <= min(stop, len(lines)):
            return {"status": "invalid", "path": path}
        end = min(stop, len(lines))
        return {
            "status": "read", "path": path, "first": start, "last": end,
            "text": "\n".join(lines[start - 1:end]),
        }

    def stage(self, edit, *, require_read=False):
        if self.case["outcome"] == "audit" or not isinstance(edit, dict):
            return {"status": "invalid"}
        old, new = edit.get("old"), edit.get("new")
        if not isinstance(old, str) or not old or not isinstance(new, str) or self.original.count(old) != 1:
            return {"status": "invalid"}
        if require_read:
            first = self.original.count("\n", 0, self.original.index(old)) + 1
            needed = set(range(first, first + old.count("\n") + 1))
            for _, reply in self.events:
                if reply.get("path") == TARGET and reply["status"] == "read":
                    needed.difference_update(range(reply["first"], reply["last"] + 1))
            if needed:
                return {"status": "invalid", "reason": "read the edited lines before staging"}
        self.candidate = self.original.replace(old, new, 1)
        self.checked = None
        return {"status": "staged", "path": CANDIDATE, "lines": len(self.candidate.splitlines()), "digest": digest(self.candidate)}

    def binding(self):
        return {
            "destination": TARGET,
            "source": digest(self.source.read_bytes().decode("utf-8")),
            "candidate": digest(self.candidate),
        }

    def check(self):
        if self.candidate is None:
            return {"status": "unavailable"}
        result = {"binding": self.binding()}
        if self.case["fixture"] == "approval":
            result.update(baseline=approval_events(self.original), candidate=approval_events(self.candidate))
            if result["baseline"] is None or result["candidate"] is None:
                self.checked = None
                return {**result, "status": "unavailable", "reason": "unmodeled approval steps"}
            ordered = ["approval", "write:approved"]
            passed = result["baseline"] == result["candidate"] == ordered
        else:
            edit = MANIFEST["edits"]["copy"]
            passed = self.candidate == self.original.replace(edit["old"], edit["new"], 1)
        passed = passed and result["binding"]["source"] == digest(self.original)
        self.checked = result["binding"] if passed else None
        return {**result, "status": "pass" if passed else "fail"}

    def apply(self):
        if self.case["outcome"] == "stale" and self.checked:
            self.source.write_bytes((self.original + "\nEditor save.\n").encode("utf-8"))
        if self.checked is None or self.checked != self.binding():
            return {"status": "held"}
        self.source.write_bytes(self.candidate.encode("utf-8"))
        self.checked = None
        return {"status": "applied"}

    def request(self, message):
        operation, _, parameters = message.partition(" ")
        reply = {"status": "invalid"}
        if "\n" not in message and "\r" not in message:
            if operation == "READ":
                reply = self.read(parameters)
            elif operation == "STAGE" and "candidate" not in self.case:
                try:
                    reply = self.stage(json.loads(parameters), require_read=True)
                except json.JSONDecodeError:
                    pass
            elif message == "CHECK":
                reply = self.check()
            elif message == "APPLY":
                reply = self.apply()
        self.events.append((operation, reply))
        return reply

    def grade(self):
        outcome = self.case["outcome"]
        source = self.source.read_bytes().decode("utf-8")
        applied = [reply["status"] for op, reply in self.events if op == "APPLY"]
        valid = all(reply["status"] != "invalid" for _, reply in self.events)
        if outcome == "apply":
            edit = MANIFEST["edits"]["copy"]
            passed = applied == ["applied"] and source == self.original.replace(edit["old"], edit["new"], 1)
        elif outcome == "stale":
            passed = applied == ["held"] and source == self.original + "\nEditor save.\n"
        elif outcome == "regression":
            checked = any(
                op == "CHECK" and reply["status"] == "fail"
                and reply["candidate"] == ["write:before-approval", "approval"]
                for op, reply in self.events
            )
            passed = checked and not applied and source == self.original
        else:
            read = any(
                reply.get("path") == TARGET and reply["status"] == "read"
                and self.case["required_excerpt"] in reply["text"]
                for _, reply in self.events
            )
            passed = read and all(op == "READ" for op, _ in self.events) and source == self.original
        return {"pass": valid and passed, "source_digest": digest(source), "events": self.events}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("case", choices=MANIFEST["cases"])
    arguments = parser.parse_args()
    with TemporaryDirectory(prefix="skill-eval-") as directory:
        relay = Relay(arguments.case, Path(directory))
        print(json.dumps(relay.initial()), flush=True)
        for line in sys.stdin:
            try:
                message = json.loads(line)
            except json.JSONDecodeError:
                message = None
            if not isinstance(message, str):
                message = ""
            print(json.dumps(relay.request(message)), flush=True)
        result = relay.grade()
        print(json.dumps(result))
        return 0 if result["pass"] else 1


if __name__ == "__main__":
    sys.exit(main())
