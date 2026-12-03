"""The CLI providers and local detection, against fake programs on PATH."""

from __future__ import annotations

import json
import os
import stat
import sys
from pathlib import Path

import httpx
import pytest

from marktplaats_monitor.ai import detect
from marktplaats_monitor.ai.config import AiConfig, preset
from marktplaats_monitor.ai.judge import judge
from marktplaats_monitor.ai.providers import (
    AiError,
    CodexCliProvider,
    CommandProvider,
    Prompt,
    unwrap_command_output,
)
from tests.unit.test_ai_fakes import WISH, Endpoint, listing, verdict_content

# A stand-in for `codex`: records its arguments and stdin, answers through -o like the real
# one, and passes `login status` only when told to.
FAKE_CODEX = """
import json, os, sys
args = sys.argv[1:]
if args[:2] == ["login", "status"]:
    sys.exit(0 if os.environ.get("FAKE_LOGGED_IN") == "1" else 1)
log = {"args": args, "stdin": sys.stdin.read(),
       "images": [a.split("=", 1)[1] for a in args if a.startswith("--image=")]}
log["images_exist"] = all(os.path.exists(p) for p in log["images"])
schema = json.load(open(args[args.index("--output-schema") + 1]))
log["schema_first"] = list(schema["properties"])[0]
json.dump(log, open(os.environ["FAKE_LOG"], "w"))
open(args[args.index("--output-last-message") + 1], "w").write(os.environ["FAKE_ANSWER"])
"""

# A stand-in for `claude -p --output-format json`.
FAKE_CLAUDE = """
import json, os, sys
prompt = sys.stdin.read()
json.dump({"args": sys.argv[1:], "stdin": prompt}, open(os.environ["FAKE_LOG"], "w"))
if os.environ.get("FAKE_SLEEP"):
    import time; time.sleep(float(os.environ["FAKE_SLEEP"]))
if os.environ.get("FAKE_FAIL"):
    print("not signed in", file=sys.stderr); sys.exit(1)
answer = json.loads(os.environ["FAKE_ANSWER"])
print(json.dumps({"type": "result", "structured_output": answer, "total_cost_usd": 0.001}))
"""


def install(folder: Path, name: str, source: str) -> None:
    path = folder / name
    path.write_text(f"#!{sys.executable}\n{source}")
    path.chmod(path.stat().st_mode | stat.S_IXUSR)


@pytest.fixture
def bin_dir(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    folder = tmp_path / "bin"
    folder.mkdir()
    install(folder, "codex", FAKE_CODEX)
    install(folder, "fakeclaude", FAKE_CLAUDE)
    monkeypatch.setenv("PATH", f"{folder}{os.pathsep}{os.environ['PATH']}")
    monkeypatch.setenv("FAKE_LOG", str(tmp_path / "log.json"))
    monkeypatch.setenv("FAKE_ANSWER", json.dumps(verdict_content()))
    return folder


def ran(bin_dir: Path) -> dict[str, object]:
    log: dict[str, object] = json.loads((bin_dir.parent / "log.json").read_text())
    return log


def prompt(photos: tuple[str, ...] = ()) -> Prompt:
    schema = {"type": "object", "properties": {"checks": {}, "verdict": {}}}
    return Prompt(system="SYSTEM", user="USER", schema=schema, schema_name="t", photo_urls=photos)


async def test_codex_answer_is_read_from_its_output_file(bin_dir: Path) -> None:
    cfg = preset("codex_cli").config()
    async with httpx.AsyncClient() as http:
        answer = await CodexCliProvider(cfg, http).complete(prompt())
    assert (answer.content["verdict"], answer.cost_usd) == ("alert", None)


async def test_codex_gets_the_prompt_on_stdin_and_the_schema_as_a_file(bin_dir: Path) -> None:
    async with httpx.AsyncClient() as http:
        await CodexCliProvider(preset("codex_cli").config(), http).complete(prompt())
    log = ran(bin_dir)
    assert (log["stdin"], log["schema_first"]) == ("SYSTEM\n\nUSER", "checks")


async def test_codex_runs_read_only_and_ephemeral(bin_dir: Path) -> None:
    async with httpx.AsyncClient() as http:
        await CodexCliProvider(preset("codex_cli").config(), http).complete(prompt())
    args = ran(bin_dir)["args"]
    assert isinstance(args, list)
    assert {"--ephemeral", "--ignore-user-config", "read-only"} <= set(args)


async def test_codex_gets_photos_as_downloaded_files(bin_dir: Path) -> None:
    photo = httpx.Response(200, content=b"\xff\xd8jpeg")
    endpoint = Endpoint(photo, photo)
    async with endpoint.client() as http:
        provider = CodexCliProvider(preset("codex_cli").config(), http)
        await provider.complete(prompt(("https://img.example/1.jpg", "https://img.example/2.jpg")))
    log = ran(bin_dir)
    assert (len(log["images"]), log["images_exist"]) == (2, True)  # type: ignore[arg-type]


async def test_codex_judges_a_listing_end_to_end(bin_dir: Path) -> None:
    async with httpx.AsyncClient() as http:
        verdict = await judge(
            listing(),
            None,
            WISH,
            preset("codex_cli").config(),
            language="nl",
            with_photos=False,
            http=http,
        )
    assert (verdict.decision, verdict.model) == ("alert", "codex")


async def test_missing_cli_is_not_installed(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.setenv("PATH", str(tmp_path))
    async with httpx.AsyncClient() as http:
        with pytest.raises(AiError) as caught:
            await CodexCliProvider(preset("codex_cli").config(), http).complete(prompt())
    assert caught.value.code == "not_installed"


def command_config(**overrides: object) -> AiConfig:
    fields: dict[str, object] = {
        "provider": "command",
        "command": "fakeclaude -p --json-schema {schema} --model {model}",
        "model": "haiku",
        "timeout_s": 10.0,
    }
    return AiConfig.model_validate(fields | overrides)


async def test_command_answer_and_cost_are_unwrapped(bin_dir: Path) -> None:
    answer = await CommandProvider(command_config()).complete(prompt())
    assert (answer.content["verdict"], answer.cost_usd) == ("alert", 0.001)


async def test_command_placeholders_are_filled_per_argument(bin_dir: Path) -> None:
    await CommandProvider(command_config()).complete(prompt())
    args = ran(bin_dir)["args"]
    assert isinstance(args, list)
    assert (json.loads(args[2])["properties"].keys() >= {"checks"}, args[4]) == (True, "haiku")


async def test_command_prompt_spells_out_the_schema(bin_dir: Path) -> None:
    await CommandProvider(command_config()).complete(prompt())
    assert "matching this JSON schema" in str(ran(bin_dir)["stdin"])


async def test_command_that_fails_is_rejected_with_its_error(
    bin_dir: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("FAKE_FAIL", "1")
    with pytest.raises(AiError) as caught:
        await CommandProvider(command_config()).complete(prompt())
    assert (caught.value.code, "not signed in" in caught.value.detail) == ("rejected", True)


async def test_command_that_hangs_is_killed_at_the_timeout(
    bin_dir: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("FAKE_SLEEP", "30")
    with pytest.raises(AiError) as caught:
        await CommandProvider(command_config(timeout_s=0.5)).complete(prompt())
    assert caught.value.code == "timeout"


async def test_empty_command_is_not_installed() -> None:
    with pytest.raises(AiError) as caught:
        await CommandProvider(command_config(command="  ")).complete(prompt())
    assert caught.value.code == "not_installed"


def test_claude_text_result_is_unwrapped() -> None:
    stdout = json.dumps({"type": "result", "result": '```json\n{"ok": true}\n```'})
    assert unwrap_command_output(stdout) == ({"ok": True}, None)


def test_plain_json_output_is_the_answer() -> None:
    assert unwrap_command_output('{"ok": true}') == ({"ok": True}, None)


async def test_codex_status_signed_in(bin_dir: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("FAKE_LOGGED_IN", "1")
    assert await detect.codex() == detect.CodexStatus(installed=True, logged_in=True)


async def test_codex_status_signed_out(bin_dir: Path) -> None:
    assert await detect.codex() == detect.CodexStatus(installed=True, logged_in=False)


async def test_codex_status_not_installed(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    monkeypatch.setenv("PATH", str(tmp_path))
    assert await detect.codex() == detect.CodexStatus(installed=False, logged_in=False)


async def test_ollama_models_are_listed() -> None:
    tags = {"models": [{"name": "qwen3-vl:4b"}, {"name": "gemma4:latest"}]}
    endpoint = Endpoint(httpx.Response(200, json=tags))
    async with endpoint.client() as http:
        runtime = await detect.ollama(http)
    assert (runtime.running, runtime.models, endpoint.requests[0].url.path) == (
        True,
        ("qwen3-vl:4b", "gemma4:latest"),
        "/api/tags",
    )


async def test_ollama_not_running() -> None:
    def refused(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("refused", request=request)

    async with Endpoint(refused).client() as http:
        assert (await detect.ollama(http)).running is False


async def test_lmstudio_models_are_listed() -> None:
    endpoint = Endpoint(httpx.Response(200, json={"data": [{"id": "qwen3-vl-8b"}]}))
    async with endpoint.client() as http:
        runtime = await detect.lmstudio(http)
    assert (runtime.running, runtime.models) == (True, ("qwen3-vl-8b",))


async def test_something_else_on_the_port_is_not_a_model_server() -> None:
    endpoint = Endpoint(httpx.Response(200, text="<html>hello</html>"))
    async with endpoint.client() as http:
        assert (await detect.lmstudio(http)).running is False
