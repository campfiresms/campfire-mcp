"""Campfire connector setup, validation, and STDIO entry point."""

from __future__ import annotations

import argparse
import getpass
import re
import shutil
import subprocess
import sys
from pathlib import Path
from urllib.parse import urlparse

from .client import (
    AgentBridgeClient,
    BridgeAPIError,
    default_config_path,
    save_configuration,
)


_CREDENTIAL = re.compile(r"^cfi_[0-9a-f]{32}\.[A-Za-z0-9_-]{40,}$")


def _valid_url(value: str) -> bool:
    parsed = urlparse(value)
    if parsed.scheme == "https" and bool(parsed.netloc) and not parsed.path.rstrip("/"):
        return True
    return parsed.scheme == "http" and parsed.hostname in {"127.0.0.1", "localhost"}


def _register_codex() -> None:
    codex = shutil.which("codex")
    if not codex:
        print(
            "Codex CLI was not found. In ChatGPT desktop, open Settings → MCP servers, "
            f"add a STDIO server named 'campfire', command '{sys.executable}', arguments "
            "'-m', 'campfire_mcp.cli', 'serve', "
            "then restart."
        )
        return
    result = subprocess.run(
        [
            codex,
            "mcp",
            "add",
            "campfire",
            "--",
            sys.executable,
            "-m",
            "campfire_mcp.cli",
            "serve",
        ],
        capture_output=True,
        text=True,
        timeout=30,
        check=False,
    )
    if result.returncode == 0:
        print("Registered Campfire in Codex. Restart Codex to load it.")
        return
    detail = (result.stderr or result.stdout).strip()
    print("Campfire was saved, but Codex registration needs attention.")
    if detail:
        print(detail)
    print("Run: codex mcp remove campfire")
    print(
        "Then: codex mcp add campfire -- "
        f'"{sys.executable}" -m campfire_mcp.cli serve'
    )


def configure(*, skip_validation: bool, skip_codex: bool) -> int:
    default_url = "https://api.campfiresms.com"
    api_url = input(f"Campfire service URL [{default_url}]: ").strip() or default_url
    if not _valid_url(api_url):
        print("Use an HTTPS origin with no path (or localhost for development).", file=sys.stderr)
        return 2
    credential = getpass.getpass("Installation credential: ").strip()
    if not _CREDENTIAL.fullmatch(credential):
        print("That does not look like a Campfire installation credential.", file=sys.stderr)
        return 2
    if not skip_validation:
        try:
            status = AgentBridgeClient(
                api_url=api_url,
                credential=credential,
                state_path=default_config_path().with_name("bridge.json"),
            ).credential_status()
        except BridgeAPIError as exc:
            print(f"Credential validation failed: {exc}", file=sys.stderr)
            return 1
        credential_id = status.get("credential_id", "unknown")
        print(f"Validated installation {credential_id}.")
    path = save_configuration(api_url=api_url, credential=credential)
    print(f"Saved Campfire configuration to {path}.")
    if not skip_codex:
        _register_codex()
    return 0


def status() -> int:
    try:
        payload = AgentBridgeClient.from_configuration().credential_status()
    except BridgeAPIError as exc:
        print(f"Campfire unavailable: {exc}", file=sys.stderr)
        return 1
    print(f"Campfire installation: {payload.get('credential_id', 'unknown')}")
    print(f"Credential expires: {payload.get('expires_at', 'unknown')}")
    print("Status: ready")
    return 0


def main() -> None:
    parser = argparse.ArgumentParser(description="Configure the Campfire Codex connector")
    commands = parser.add_subparsers(dest="command", required=True)
    configure_parser = commands.add_parser("configure", help="Save and validate a credential")
    configure_parser.add_argument(
        "--skip-validation", action="store_true", help=argparse.SUPPRESS
    )
    configure_parser.add_argument(
        "--skip-codex", action="store_true", help="Do not register the MCP server"
    )
    commands.add_parser("status", help="Validate this installation")
    commands.add_parser("serve", help="Run the STDIO MCP server")
    args = parser.parse_args()
    if args.command == "configure":
        result = configure(
            skip_validation=args.skip_validation,
            skip_codex=args.skip_codex,
        )
    elif args.command == "status":
        result = status()
    else:
        from .server import main as serve

        serve()
        result = 0
    raise SystemExit(result)


if __name__ == "__main__":
    main()
