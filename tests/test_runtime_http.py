"""Live loopback tests against an isolated project and queue. No external requests."""

import asyncio
import os
import socket
import sqlite3
from contextlib import asynccontextmanager
from unittest.mock import Mock

import httpx
import pytest
import uvicorn

from reporelay.jobs import Jobs
from reporelay.project import Project
from reporelay.runtime_http import serve_runtime

TOKEN = "02" * 32
AUTH = {"Authorization": "Bearer " + TOKEN}
KEY = {"Idempotency-Key": "investigate-01"}
PATH = "/v1/jobs"


@pytest.fixture
def project(tmp_path, monkeypatch):
    monkeypatch.setattr(
        os,
        "environ",
        {
            "REPORELAY_RUNTIME_TOKEN": TOKEN,
            "REPORELAY_MCP_TOKEN": "03" * 32,
            "OPENAI_API_KEY": "04" * 32,
        },
    )
    root = tmp_path / "source"
    root.mkdir()
    return Project(root, state=tmp_path / "state")


@asynccontextmanager
async def runtime(project, monkeypatch):
    # Reserve the listener before starting Uvicorn so that no other local process
    # can race the test for an unauthenticated socket.
    with socket.socket() as bound:
        bound.bind(("127.0.0.1", 0))
        port = bound.getsockname()[1]
        start = Mock()
        monkeypatch.setattr(uvicorn, "run", start)
        serve_runtime(project, port)
        options = start.call_args.kwargs
        assert options["host"] == "127.0.0.1" and options["port"] == port
        assert not options["access_log"] and not options["proxy_headers"]
        server = uvicorn.Server(uvicorn.Config(*start.call_args.args, log_config=None, **options))
        task = asyncio.create_task(server.serve(sockets=[bound]))
        try:
            async with asyncio.timeout(3):
                while not server.started:
                    if task.done():
                        await task
                        pytest.fail("runtime stopped before startup")
                    await asyncio.sleep(0.005)
            async with httpx.AsyncClient(
                base_url=f"http://127.0.0.1:{port}", trust_env=False, timeout=3, headers=AUTH
            ) as client:
                yield client
        finally:
            server.should_exit = True
            await asyncio.wait_for(task, timeout=4)


def test_idempotent_submission_no_worker_and_cancel(project, monkeypatch):
    queue = Jobs(project.db)
    other = Project(project.workspace.root, env="ci", state=project.folder.parent)
    other_id = Jobs(other.db).enqueue("private project")
    monkeypatch.setattr(Jobs, "work_one", Mock(side_effect=AssertionError("worker invoked")))

    async def run():
        async with runtime(project, monkeypatch) as client:
            payload = {"question": "Inspect tests"}
            requests = await asyncio.gather(
                *[client.post(PATH, json=payload, headers=KEY) for _ in range(3)]
            )
            assert all(r.status_code == 202 for r in requests)
            job = requests[0].json()["id"]
            assert all(r.json() == {"id": job} for r in requests)
            assert (
                await client.post(PATH, json={"question": "Other"}, headers=KEY)
            ).status_code == 409
            assert (await client.get(f"{PATH}/{other_id}")).status_code == 404
            assert (await client.post(f"{PATH}/{other_id}/cancel")).status_code == 404
            one = await client.get(f"{PATH}/{job}")
            assert one.json() == {"id": job, "status": "queued", "attempts": 0}
            assert one.headers["cache-control"] == "no-store"
            assert (await client.get(PATH)).json() == {"jobs": [one.json()]}
            assert queue.get(job)["question"] == payload["question"]
            for _ in range(2):
                r = await client.post(f"{PATH}/{job}/cancel")
                assert r.json() == {"id": job, "status": "cancelled", "attempts": 0}
            assert (await client.post(PATH, json=payload, headers=KEY)).json() == {"id": job}
            assert queue.get(job)["status"] == "cancelled"
            assert Jobs(other.db).get(other_id)["status"] == "queued"
            assert not list(project.workspace.root.iterdir())

    asyncio.run(run())
    Jobs.work_one.assert_not_called()


def test_worker_result_only_visible_locally(project, monkeypatch):
    queue = Jobs(project.db)

    async def local_worker(question):
        return "internal result"

    async def run():
        async with runtime(project, monkeypatch) as client:
            response = await client.post(PATH, json={"question": "internal question"}, headers=KEY)
            job = response.json()["id"]
            await queue.work_one(local_worker)
            assert queue.get(job)["result"] == "internal result"
            metadata = {"id": job, "status": "succeeded", "attempts": 1}
            assert (await client.get(f"{PATH}/{job}")).json() == metadata
            assert (await client.post(f"{PATH}/{job}/cancel")).json() == metadata
            assert (await client.get(PATH)).json() == {"jobs": [metadata]}

    asyncio.run(run())


def test_bad_auth_invalid_hosts_origins_and_proxy_headers(project, monkeypatch):
    async def run():
        async with runtime(project, monkeypatch) as client:
            for headers, status in [
                ({"Host": "not-loopback.invalid"}, 421),
                ({"Host": "127.0.0.1:1"}, 421),
                ({"Origin": "null"}, 403),
                ({"Origin": "http://127.0.0.1"}, 403),
                ({"X-Forwarded-For": "127.0.0.1"}, 403),
                ({"Forwarded": "for=127.0.0.1"}, 403),
                ({"Authorization": "Bearer wrong"}, 401),
                ([("Authorization", "Bearer " + TOKEN)] * 2, 401),
            ]:
                res = await client.get(PATH, headers=headers)
                assert res.status_code == status
                assert TOKEN not in res.text
            client.headers.pop("authorization")
            assert (
                await client.post(PATH, headers=KEY, json={"question": "bad"})
            ).status_code == 401
            assert not Jobs(project.db).list()

    asyncio.run(run())


def test_rejects_invalid_input_and_oversized_chunks(project, monkeypatch):
    async def chunks():
        yield b'{"question":"'
        for _ in range(4):
            yield b"x" * 65536
        yield b'"}'

    async def run():
        async with runtime(project, monkeypatch) as client:
            for payload in [
                {},
                {"question": " "},
                {"question": "q" * 48001},
                {"question": "\0"},
                {"question": "q", "project": "other"},
                {"question": "q", "command": "pwd"},
                {"question": "q", "owner": "other"},
                {"question": "q", "role": "edit"},
                {"question": "04" * 32},
                {"question": "03" * 32},
                {"question": TOKEN},
            ]:
                res = await client.post(PATH, headers=KEY, json=payload)
                assert res.status_code == 400
                assert res.json() == {"error": "invalid_job"}
            headers = {**KEY, "Content-Type": "application/json"}
            for bad in [
                b'{"question":"a","question":"b"}',
                b"[]",
                b'{"question":"\\ud800"}',
                b"\xff",
            ]:
                assert (await client.post(PATH, headers=headers, content=bad)).status_code == 400
            assert (await client.post(PATH, headers=headers, content=chunks())).status_code == 413
            assert (await client.post(PATH, headers=KEY, content="hello")).status_code == 415
            assert (await client.post(PATH, json={"question": "q"})).status_code == 400
            assert (await client.post(PATH + "/work")).status_code == 404
            assert (await client.post("/v1/shell")).status_code == 404
            assert (await client.get(PATH + "?scope=all")).status_code == 400
            assert (await client.delete(PATH)).status_code == 405
            assert (
                await client.post(PATH + "/" + "1" * 32 + "/cancel", json={})
            ).status_code == 400
            assert not Jobs(project.db).list()

    asyncio.run(run())


def test_database_failure_is_not_disclosed(project, monkeypatch):
    async def run():
        async with runtime(project, monkeypatch) as client:
            monkeypatch.setattr(Jobs, "list", Mock(side_effect=sqlite3.Error("internal path")))
            res = await client.get(PATH)
            assert res.status_code == 503 and res.json() == {"error": "queue_unavailable"}

    asyncio.run(run())


@pytest.mark.parametrize("token", ["", "sk-" + "a" * 61, "other", "03" * 32, "04" * 32])
def test_token_is_independent(project, token):
    os.environ["REPORELAY_RUNTIME_TOKEN"] = token
    with pytest.raises(ValueError, match="REPORELAY_RUNTIME_TOKEN"):
        serve_runtime(project, 8765)


@pytest.mark.parametrize("port", [-1, 65536, False, 0])
def test_invalid_port(project, port):
    with pytest.raises(ValueError, match="端口"):
        serve_runtime(project, port)


def test_runtime_cli_and_token_isolation(project, monkeypatch, capsys):
    from reporelay import cli, mcp_io, runtime_http
    from reporelay.privacy import require_safe

    callback = Mock(return_value=None)
    monkeypatch.setattr(runtime_http, "serve_runtime", callback)
    flags = ["--root", str(project.workspace.root), "--state", str(project.folder.parent)]
    assert cli.main([*flags, "runtime", "--port", "8040"]) == 0
    assert callback.call_args.args[1] == 8040 and callback.call_args.kwargs["audit"] is None
    with pytest.raises(ValueError):
        require_safe({"arguments": {"text": TOKEN}})
    assert cli.main([*flags, "chat", TOKEN]) == 2
    assert TOKEN not in capsys.readouterr().err
    monkeypatch.setenv("REPORELAY_MCP_TOKEN", TOKEN)
    with pytest.raises(ValueError):
        mcp_io.remote_http("http://127.0.0.1:8181/mcp")
