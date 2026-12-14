"""Per-task output contract and bounded repair pass for the PLE agent."""

import json
import shlex
from pathlib import Path

import taskbridge

PROMPT = """
After reading the requirements, call declare_outputs with the exact files you
must deliver. For ZIPs include the required paths inside the archive, relative
to its root. Do not list inputs or scratch files. Use [] if no local file is
required. Update the declaration if you discover a different requirement.
The harness checks packaging only. Independently verify the governing inputs,
units and constraints against the saved results before reporting completion."""

OUTPUTS = {
    "type": "array",
    "items": {
        "type": "object",
        "required": ["path"],
        "properties": {
            "path": {"type": "string"},
            "members": {"type": "array", "items": {"type": "string"}},
        },
    },
}
CHECKER = Path(__file__).with_name("check_files.py").read_text()


class Delivery:
    def __init__(self):
        self.files = None
        self.retried = False

    async def declare(self, files):
        if not isinstance(files, list):
            return "error: files must be a list"
        for item in files:
            if not isinstance(item, dict) or not isinstance(item.get("path"), str):
                return "error: each file needs a path string"
            members = item.get("members", [])
            if not isinstance(members, list) or not all(
                isinstance(m, str) and m.strip() for m in members
            ):
                return "error: members must be a list of nonempty names"
            if not item["path"].strip() or "\0" in item["path"]:
                return "error: invalid path"
        if len(json.dumps(files)) > 32000:
            return "error: declaration too large; list required outputs only"
        self.files = files
        return f"Recorded {len(files)} files for the final packaging check."

    async def inspect(self, session, margin):
        left = session.time_left()
        if left is not None and left < margin + 45:
            await session.log("delivery: skipped near deadline")
            return None
        if self.files is None:
            return "No output declaration. Call declare_outputs for the task."
        if not self.files:
            return None
        cmd = shlex.join(["python3", "-I", "-c", CHECKER, json.dumps(self.files)])
        try:
            result = await session.exec(cmd, timeout_sec=15)
        except taskbridge.TaskError:
            await session.log("delivery: checker unavailable")
            return None
        if result["exit_code"] or result.get("timed_out") or result.get("truncated"):
            await session.log("delivery: checker inconclusive")
            return None
        issues = result["output"].strip()
        await session.log(
            f"delivery: {'failed' if issues else 'passed'} retry={self.retried}"
        )
        return issues[:2000]
