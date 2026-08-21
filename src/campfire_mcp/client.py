"""Authenticated Campfire bridge client with user-profile configuration."""

from __future__ import annotations

import json
import os
from pathlib import Path
from typing import Any

import httpx


class BridgeAPIError(RuntimeError):
    def __init__(
        self,
        message: str,
        *,
        status_code: int | None = None,
        code: str | None = None,
    ) -> None:
        super().__init__(message)
        self.status_code = status_code
        self.code = code


def default_config_path() -> Path:
    configured = os.getenv("CAMPFIRE_CONFIG_PATH", "")
    if configured:
        return Path(configured).expanduser()
    if os.name == "nt":
        root = Path(os.getenv("LOCALAPPDATA", str(Path.home() / "AppData" / "Local")))
        return root / "Campfire" / "config.json"
    root = Path(os.getenv("XDG_CONFIG_HOME", str(Path.home() / ".config")))
    return root / "campfire" / "config.json"


def default_state_path() -> Path:
    configured = os.getenv("CAMPFIRE_BRIDGE_STATE_PATH", "")
    if configured:
        return Path(configured).expanduser()
    return default_config_path().with_name("bridge.json")


def load_configuration(path: Path | None = None) -> dict[str, str]:
    config_path = path or default_config_path()
    if not config_path.exists():
        return {}
    try:
        payload = json.loads(config_path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise BridgeAPIError(f"Campfire configuration is invalid: {config_path}") from exc
    if payload.get("version") != 1:
        raise BridgeAPIError(f"Campfire configuration is invalid: {config_path}")
    return {
        key: value
        for key, value in payload.items()
        if key in {"api_url", "credential"} and isinstance(value, str)
    }


def save_configuration(*, api_url: str, credential: str, path: Path | None = None) -> Path:
    config_path = path or default_config_path()
    config_path.parent.mkdir(parents=True, exist_ok=True)
    try:
        os.chmod(config_path.parent, 0o700)
    except OSError:
        pass
    temporary = config_path.with_suffix(config_path.suffix + ".tmp")
    temporary.write_text(
        json.dumps(
            {"version": 1, "api_url": api_url.rstrip("/"), "credential": credential},
            indent=2,
        )
        + "\n",
        encoding="utf-8",
    )
    try:
        os.chmod(temporary, 0o600)
    except OSError:
        pass
    temporary.replace(config_path)
    try:
        os.chmod(config_path, 0o600)
    except OSError:
        pass
    return config_path


class AgentBridgeClient:
    def __init__(self, *, api_url: str, credential: str, state_path: Path) -> None:
        self._api_url = api_url.rstrip("/")
        self._credential = credential
        self._state_path = state_path

    @classmethod
    def from_configuration(cls) -> "AgentBridgeClient":
        saved = load_configuration()
        credential = os.getenv("CAMPFIRE_CREDENTIAL", saved.get("credential", ""))
        if not credential:
            raise BridgeAPIError("Run 'py -m campfire_mcp.cli configure' first")
        api_url = os.getenv(
            "CAMPFIRE_API_URL", saved.get("api_url", "https://api.campfiresms.com")
        )
        return cls(
            api_url=api_url,
            credential=credential,
            state_path=default_state_path(),
        )

    def _request(self, method: str, path: str, **kwargs: Any) -> dict[str, Any]:
        try:
            response = httpx.request(
                method,
                f"{self._api_url}{path}",
                headers={"Authorization": f"Bearer {self._credential}"},
                timeout=15,
                **kwargs,
            )
        except httpx.RequestError as exc:
            raise BridgeAPIError("Campfire is unreachable") from exc
        if response.is_error:
            code: str | None = None
            try:
                detail = response.json().get("detail", {})
                code = detail.get("code") if isinstance(detail, dict) else None
            except ValueError:
                pass
            raise BridgeAPIError(
                f"Campfire request failed with HTTP {response.status_code}",
                status_code=response.status_code,
                code=code,
            )
        try:
            payload = response.json()
        except ValueError as exc:
            raise BridgeAPIError("Campfire returned an invalid response") from exc
        if not isinstance(payload, dict):
            raise BridgeAPIError("Campfire returned an invalid response")
        return payload

    def credential_status(self) -> dict[str, Any]:
        return self._request("GET", "/v1/credential")

    def _load_state(self) -> dict[str, Any]:
        if not self._state_path.exists():
            return {"version": 1, "bridge_id": None, "delivered_message_ids": []}
        try:
            state = json.loads(self._state_path.read_text(encoding="utf-8"))
        except (OSError, ValueError) as exc:
            raise BridgeAPIError("Local Campfire bridge state is invalid") from exc
        if state.get("version") != 1 or not isinstance(
            state.get("delivered_message_ids"), list
        ):
            raise BridgeAPIError("Local Campfire bridge state is invalid")
        return state

    def _save_state(self, state: dict[str, Any]) -> None:
        self._state_path.parent.mkdir(parents=True, exist_ok=True)
        temporary = self._state_path.with_suffix(self._state_path.suffix + ".tmp")
        temporary.write_text(json.dumps(state, indent=2) + "\n", encoding="utf-8")
        try:
            os.chmod(temporary, 0o600)
        except OSError:
            pass
        temporary.replace(self._state_path)

    def bridge_id(self) -> str | None:
        value = self._load_state().get("bridge_id")
        return value if isinstance(value, str) and value else None

    def open_bridge(
        self, *, runtime_session_id: str | None = None, label: str | None = None
    ) -> dict[str, Any]:
        state = self._load_state()
        existing_id = state.get("bridge_id")
        if isinstance(existing_id, str) and existing_id:
            try:
                existing = self._request("GET", f"/v1/bridges/{existing_id}")
                if existing.get("status") == "ACTIVE":
                    return existing
            except BridgeAPIError as exc:
                if exc.status_code != 404:
                    raise
        bridge = self._request(
            "POST",
            "/v1/bridges",
            json={
                "runtime_type": "codex",
                "runtime_session_id": runtime_session_id,
                "label": label,
            },
        )
        state = {
            "version": 1,
            "bridge_id": bridge["bridge_id"],
            "delivered_message_ids": [],
        }
        self._save_state(state)
        return bridge

    def check_messages(self, *, limit: int = 50) -> dict[str, Any]:
        bridge_id = self._require_bridge_id()
        return self._request(
            "GET", f"/v1/bridges/{bridge_id}/messages", params={"limit": limit}
        )

    def acknowledge(self, message_ids: list[str]) -> dict[str, Any]:
        bridge_id = self._require_bridge_id()
        return self._request(
            "POST", f"/v1/bridges/{bridge_id}/ack", json={"message_ids": message_ids}
        )

    def send_message(self, body: str) -> dict[str, Any]:
        bridge_id = self._require_bridge_id()
        return self._request(
            "POST", f"/v1/bridges/{bridge_id}/messages/send", json={"body": body}
        )

    def close_bridge(self) -> dict[str, Any]:
        bridge_id = self.bridge_id()
        if not bridge_id:
            return {"status": "NO_BRIDGE"}
        result = self._request("POST", f"/v1/bridges/{bridge_id}/close")
        self._save_state(
            {"version": 1, "bridge_id": None, "delivered_message_ids": []}
        )
        return result

    def _require_bridge_id(self) -> str:
        bridge_id = self.bridge_id()
        if not bridge_id:
            raise BridgeAPIError("No Campfire bridge is open for this Codex session")
        return bridge_id
