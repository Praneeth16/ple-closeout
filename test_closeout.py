import asyncio
import base64
import json
import os
import shlex
import sys
import tempfile
import unittest
import zipfile
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

import websockets

import harness
import serve
import taskbridge
from check_files import check


def reply(text="", tool=None, **args):
    result = serve.Reply()
    result.text = text
    result.finish = "tool_calls" if tool else "stop"
    if tool:
        result.calls[0] = {
            "id": f"call_{tool}",
            "name": tool,
            "arguments": json.dumps(args),
            "extra": {},
            "function_extra": {},
        }
    return result


class CloseoutTests(unittest.IsolatedAsyncioTestCase):
    async def test_call_budget_counts_requests_without_rewriting_history(self):
        async def chunks():
            delta = SimpleNamespace(content="ok", tool_calls=[])
            yield SimpleNamespace(
                choices=[SimpleNamespace(delta=delta, finish_reason="stop")], usage=None
            )

        async def capture(early):
            with patch.dict(os.environ, CALL_BUDGET="4", EARLY_DELIVERY=early):
                agent = serve.Agent(
                    taskbridge.Session(None, {"instruction": "Write file"})
                )
            messages = [
                {"role": "system", "content": "system"},
                {"role": "user", "content": "Write file"},
            ]
            create = AsyncMock(side_effect=lambda **kwargs: chunks())
            with (
                patch.object(serve.client.chat.completions, "create", create),
                patch.object(serve, "CACHE_MARK", False),
            ):
                for choice in ("auto", "auto", "auto", "none"):
                    await agent.stream(messages, choice, 0)
            self.assertEqual(messages[-1]["content"], "Write file")
            return [c.kwargs["messages"][-1]["content"] for c in create.await_args_list]

        control = await capture("0")
        early = await capture("1")
        for n, text, treatment in zip((4, 3, 2, 1), control, early, strict=True):
            self.assertIn(f"{n} of 4 model requests left", text)
            self.assertTrue(text.endswith("respond before the limit.]"))
            self.assertTrue(treatment.startswith(text))
        self.assertIn("first draft", early[0])
        self.assertIn("first draft", early[1])
        self.assertIn("missing outputs", early[2])
        self.assertEqual(early[3], control[3])

    async def test_mixed_stream_blocks_keep_text_and_tool_calls_separate(self):
        async def chunks():
            for content, calls in [
                ([{"type": "reasoning", "summary": [{"text": "opaque"}]}], []),
                ("Reading ", []),
                ([{"type": "text", "text": "file"}], []),
                (
                    None,
                    [
                        SimpleNamespace(
                            index=0,
                            id="call_1",
                            type="function",
                            function=SimpleNamespace(
                                name="read_file", arguments='{"path":"a"}'
                            ),
                        )
                    ],
                ),
            ]:
                delta = SimpleNamespace(content=content, tool_calls=calls)
                choice = SimpleNamespace(
                    delta=delta, finish_reason="tool_calls" if calls else None
                )
                yield SimpleNamespace(choices=[choice], usage=None)

        agent = serve.Agent(taskbridge.Session(None, {"instruction": "Read a"}))
        with patch.object(
            serve.client.chat.completions, "create", AsyncMock(return_value=chunks())
        ):
            result = await agent.stream([], "auto", 0)
        self.assertEqual(result.text, "Reading file")
        self.assertEqual(result.finish, "tool_calls")
        self.assertEqual(result.calls[0]["name"], "read_file")
        self.assertNotIn("opaque", json.dumps(result.message()))

    async def test_repair_over_websocket(self):
        name = "owner's report.txt"
        replies = [
            reply(tool="declare_outputs", files=[{"path": name}]),
            reply("Done prematurely"),
            reply(tool="write_file", path=name, content="Verified result"),
            reply("Delivered"),
        ]

        async def handler(ws):
            await taskbridge._session(ws, serve.solve)

        with (
            tempfile.TemporaryDirectory() as tmp,
            patch.object(serve.Agent, "complete", side_effect=replies),
            patch.dict(os.environ, CHECK_DELIVERY="1"),
        ):
            checks = []
            async with (
                asyncio.timeout(10),
                websockets.serve(handler, "127.0.0.1", 0) as server,
            ):
                port = server.sockets[0].getsockname()[1]
                async with websockets.connect(
                    f"ws://127.0.0.1:{port}", proxy=None
                ) as ws:
                    task = {
                        "type": "task",
                        "instruction": f"Write {name}",
                        "workdir": "/app",
                    }
                    await ws.send(json.dumps(task))
                    while True:
                        msg = json.loads(await ws.recv())
                        if msg["type"] == "done":
                            self.assertEqual(msg["final_message"], "Delivered")
                            break
                        if msg["type"] == "log":
                            continue
                        result = {"type": "result", "id": msg["id"], "ok": True}
                        if msg["type"] == "write_file":
                            self.assertEqual(msg["path"], f"/app/{name}")
                            data = base64.b64decode(msg["content_b64"])
                            result["size"] = (Path(tmp) / name).write_bytes(data)
                        else:
                            self.assertEqual(msg["type"], "exec")
                            argv = shlex.split(msg["command"])
                            self.assertEqual(
                                argv[:4], ["python3", "-I", "-c", harness.CHECKER]
                            )
                            proc = await asyncio.create_subprocess_exec(
                                sys.executable,
                                *argv[1:],
                                cwd=tmp,
                                stdout=asyncio.subprocess.PIPE,
                            )
                            output, _ = await proc.communicate()
                            self.assertEqual(proc.returncode, 0)
                            checks.append(output.decode())
                            result.update(exit_code=0, output=checks[-1])
                        await ws.send(json.dumps(result))
            self.assertEqual(checks, [f"{name}: missing or not a file\n", ""])
            self.assertEqual((Path(tmp) / name).read_text(), "Verified result")

    def test_archive_members(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "package.zip"
            with zipfile.ZipFile(path, "w") as archive:
                archive.writestr("results/data.csv", "value\n1")
                archive.writestr("empty.txt", "")
            self.assertIsNone(check(path, ["results/data.csv"]))
            self.assertIn("missing", check(path, ["data.csv"]))
            self.assertIn("empty.txt", check(path, ["empty.txt"]))

    async def test_corrupt_archive(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "package.zip"
            path.write_text("invalid zip")
            proc = await asyncio.create_subprocess_exec(
                sys.executable,
                "-I",
                "-c",
                harness.CHECKER,
                json.dumps([{"path": str(path)}]),
                stdout=asyncio.subprocess.PIPE,
            )
            output, _ = await proc.communicate()
            self.assertEqual(proc.returncode, 0)
            self.assertIn(b"not a zip", output)

    async def test_repair_is_bounded(self):
        session = taskbridge.Session(None, {"instruction": "Write a report"})
        session.log = AsyncMock()
        session.exec = AsyncMock(return_value={"exit_code": 0, "output": "missing"})
        agent = serve.Agent(session)
        agent.complete = AsyncMock(
            side_effect=[
                reply(tool="declare_outputs", files=[{"path": "report"}]),
                reply("Done"),
                reply("Done again"),
            ]
        )
        self.assertIn("Unresolved packaging check", await agent.run())
        self.assertEqual(session.exec.await_count, 2)

    async def test_no_check_near_deadline(self):
        session = taskbridge.Session(None, {"instruction": "Answer"})
        session.log = AsyncMock()
        session.time_left = lambda: 190
        delivery = harness.Delivery()
        await delivery.declare([{"path": "report"}])
        self.assertIsNone(await delivery.inspect(session, 180))

    async def test_baseline(self):
        with patch.dict(os.environ, CHECK_DELIVERY="0"):
            agent = serve.Agent(taskbridge.Session(None, {"instruction": "Answer"}))
        agent.complete = AsyncMock(return_value=reply("Done"))
        self.assertEqual(await agent.run(), "Done")
        self.assertEqual(agent.tools, serve.TOOLS)
        self.assertNotIn("declare_outputs", agent.messages[0]["content"])
        agent.complete.assert_awaited_once()

    async def test_duplicate_read_is_opt_in_and_byte_exact(self):
        instruction = "Read `spec.txt` first.\n" + "100 kW ± 2%\n" * 60
        session = taskbridge.Session(None, {"instruction": instruction})
        session.log = AsyncMock()
        session.read_file = AsyncMock(return_value=instruction.encode())
        with patch.dict(os.environ, READ_CONTEXT="reminder"):
            control = serve.Agent(session)
        with patch.dict(os.environ, READ_CONTEXT="dedup"):
            candidate = serve.Agent(session)
        self.assertEqual(await control.read_file("spec.txt"), instruction)
        self.assertIn("exactly matches", await candidate.read_file("spec.txt"))
        for changed in (instruction.replace("kW", "MW", 1), instruction.rstrip()):
            session.read_file.return_value = changed.encode()
            self.assertEqual(await candidate.read_file("spec.txt"), changed)

    async def test_reminder_and_dedup_differ_only_in_read_result(self):
        instruction = "Read `spec.txt` first.\n" + "Load: 12 kW\n" * 60
        histories = []
        for arm in ("reminder", "dedup"):
            session = taskbridge.Session(None, {"instruction": instruction})
            session.log = AsyncMock()
            session.exec = AsyncMock(
                return_value={"exit_code": 0, "output": "spec.txt"}
            )
            session.read_file = AsyncMock(return_value=instruction.encode())
            with patch.dict(os.environ, READ_CONTEXT=arm):
                agent = serve.Agent(session)
            agent.complete = AsyncMock(
                side_effect=[
                    reply(tool="bash", command="ls"),
                    reply(tool="read_file", path="spec.txt"),
                    reply(tool="declare_outputs", files=[]),
                    reply("Done"),
                ]
            )
            self.assertEqual(await agent.run(), "Done")
            self.assertEqual(agent.messages[1]["content"], instruction)
            self.assertIn("Call read_file", agent.messages[4]["content"])
            histories.append(agent.messages)
        changes = [(a, b) for a, b in zip(*histories, strict=True) if a != b]
        self.assertEqual(len(changes), 1)
        before, after = changes[0]
        self.assertEqual(before["content"], instruction)
        self.assertIn("exactly matches", after["content"])

    async def test_empty_summary_requires_positive_packaging_evidence(self):
        for enabled, files, result, allowed in (
            ("1", [{"path": "report.zip"}], {"exit_code": 0, "output": ""}, True),
            ("0", [{"path": "report.zip"}], {"exit_code": 0, "output": ""}, False),
            ("1", [], {"exit_code": 0, "output": ""}, False),
            ("1", [{"path": "report.zip"}], {"exit_code": 1, "output": ""}, False),
            (
                "1",
                [{"path": "report.zip"}],
                {"exit_code": 0, "output": "missing"},
                False,
            ),
            (
                "1",
                [{"path": "report.zip"}],
                {"exit_code": 0, "output": "", "truncated": True},
                False,
            ),
        ):
            with (
                self.subTest(enabled=enabled, files=files, result=result),
                patch.dict(os.environ, VERIFIED_CLOSEOUT=enabled, CHECK_DELIVERY="1"),
            ):
                session = taskbridge.Session(None, {"instruction": "Prepare a report"})
                session.log = AsyncMock()
                session.exec = AsyncMock(return_value=result)
                agent = serve.Agent(session)
                await agent.delivery.declare(files)
                agent.complete = AsyncMock(return_value=reply())
                if allowed:
                    summary = await agent.run()
                    self.assertIn("report.zip", summary)
                    self.assertIn("not verified", summary)
                    self.assertEqual(agent.complete.await_count, 3)
                else:
                    with self.assertRaisesRegex(RuntimeError, "No visible answer"):
                        await agent.run()
