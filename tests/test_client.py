import asyncio
import json
import re

import httpx

from campfire_mcp import cli
from campfire_mcp.server import mcp
from campfire_mcp.client import (
    AgentBridgeClient,
    default_config_path,
    load_configuration,
    save_configuration,
)


CREDENTIAL = "cfi_" + "a" * 32 + "." + "b" * 43


def test_configuration_stays_in_user_profile_and_round_trips(tmp_path, monkeypatch) -> None:
    path = tmp_path / "profile" / "config.json"
    monkeypatch.setenv("CAMPFIRE_CONFIG_PATH", str(path))
    saved = save_configuration(
        api_url="https://api.campfiresms.com/", credential=CREDENTIAL
    )
    assert saved == path
    assert default_config_path() == path
    assert load_configuration() == {
        "api_url": "https://api.campfiresms.com",
        "credential": CREDENTIAL,
    }
    assert json.loads(path.read_text(encoding="utf-8"))["credential"] == CREDENTIAL


def test_client_never_sends_a_phone_binding(tmp_path, monkeypatch) -> None:
    requests: list[httpx.Request] = []

    def request(method, url, **kwargs):
        built = httpx.Request(
            method,
            url,
            headers=kwargs.get("headers"),
            json=kwargs.get("json"),
            params=kwargs.get("params"),
        )
        requests.append(built)
        if method == "POST" and url.endswith("/v1/bridges"):
            return httpx.Response(
                201,
                request=built,
                json={"bridge_id": "bridge_test", "status": "ACTIVE"},
            )
        return httpx.Response(200, request=built, json={"status": "ACTIVE"})

    monkeypatch.setattr(httpx, "request", request)
    client = AgentBridgeClient(
        api_url="https://api.campfiresms.com",
        credential=CREDENTIAL,
        state_path=tmp_path / "bridge.json",
    )
    opened = client.open_bridge(runtime_session_id="session-1", label="repo")
    assert opened["bridge_id"] == "bridge_test"
    body = requests[0].content.decode()
    assert "owner_phone_number" not in body
    assert "+1" not in body
    assert requests[0].headers["Authorization"] == f"Bearer {CREDENTIAL}"


def test_configure_validates_without_printing_credential(tmp_path, monkeypatch, capsys) -> None:
    path = tmp_path / "config.json"
    monkeypatch.setenv("CAMPFIRE_CONFIG_PATH", str(path))
    monkeypatch.setattr("builtins.input", lambda _: "https://api.campfiresms.com")
    monkeypatch.setattr(cli.getpass, "getpass", lambda _: CREDENTIAL)
    monkeypatch.setattr(
        AgentBridgeClient,
        "credential_status",
        lambda self: {
            "credential_id": "a" * 32,
            "expires_at": "2027-08-21T00:00:00Z",
            "status": "ready",
        },
    )
    result = cli.configure(skip_validation=False, skip_codex=True)
    assert result == 0
    output = capsys.readouterr()
    assert CREDENTIAL not in output.out
    assert CREDENTIAL not in output.err
    assert load_configuration(path)["credential"] == CREDENTIAL


def test_configure_rejects_non_https_remote_origin(tmp_path, monkeypatch) -> None:
    monkeypatch.setenv("CAMPFIRE_CONFIG_PATH", str(tmp_path / "config.json"))
    monkeypatch.setattr("builtins.input", lambda _: "http://api.example.com")
    monkeypatch.setattr(cli.getpass, "getpass", lambda _: CREDENTIAL)
    assert cli.configure(skip_validation=True, skip_codex=True) == 2


def test_credential_shape_matches_backend_contract() -> None:
    assert re.fullmatch(r"cfi_[0-9a-f]{32}\.[A-Za-z0-9_-]{40,}", CREDENTIAL)


def test_mcp_server_registers_only_the_public_bridge_tools() -> None:
    tools = asyncio.run(mcp.list_tools())
    assert [tool.name for tool in tools] == [
        "campfire_open_bridge",
        "campfire_check_messages",
        "campfire_ack",
        "campfire_send_message",
        "campfire_close_bridge",
    ]
