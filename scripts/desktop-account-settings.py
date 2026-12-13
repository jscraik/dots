"""Prepare reviewed account additions with the Desktop app's native TOML writer."""

import asyncio
import json
import os
from pathlib import Path
import tempfile
import tomllib


async def request(process, sequence, method, params):
    if process.stdin is None or process.stdout is None:
        raise RuntimeError("Desktop settings service pipes are unavailable")
    message = {"id": sequence, "method": method, "params": params}
    process.stdin.write(json.dumps(message).encode() + b"\n")
    await process.stdin.drain()
    return await read_response(process.stdout, sequence, method)


async def read_response(stream, sequence, method):
    """Skip notifications and require a response to this specific request."""
    while line := await stream.readline():
        reply = json.loads(line)
        if not isinstance(reply, dict):
            raise ValueError("Invalid Desktop response during " + method)
        if reply.get("id") != sequence:
            continue
        if "error" in reply:
            raise ValueError("Desktop rejected " + method)
        if "result" not in reply:
            raise ValueError("Missing Desktop result for " + method)
        return reply["result"]
    raise ValueError("Desktop closed its settings service during " + method)


def user_version(result):
    """Only the user's own layer can authorize an optimistic settings update."""
    if not isinstance(result, dict) or not isinstance(result.get("layers"), list):
        raise ValueError("Desktop did not return configuration layers")
    layers = [layer for layer in result["layers"] if is_user_layer(layer)]
    if len(layers) != 1 or not layers[0].get("version"):
        raise ValueError("Expected one versioned Desktop user layer")
    return layers[0]["version"]


def is_user_layer(layer):
    if not isinstance(layer, dict) or not isinstance(layer.get("name"), dict):
        raise ValueError("Invalid Desktop configuration layer")
    return layer["name"].get("type") == "user"


def settings_env(home, config):
    return {
        "HOME": str(home),
        "CODEX_HOME": str(config.parent),
        "TMPDIR": str(home),
        "XDG_CONFIG_HOME": str(home / ".config"),
        "XDG_CACHE_HOME": str(home / ".cache"),
        "XDG_DATA_HOME": str(home / ".local/share"),
        "PATH": os.defpath,
        "LANG": "en_US.UTF-8",
    }


async def initialize(process):
    """Complete the handshake before reading the current user layer."""
    client = {"name": "dots-desktop", "version": "1"}
    params = {"clientInfo": client, "capabilities": {"experimentalApi": True}}
    await request(process, 1, "initialize", params)
    process.stdin.write(b'{"method":"initialized","params":{}}\n')


async def save_user_settings(process, home, config, edits):
    await initialize(process)
    params = {"cwd": str(home), "includeLayers": True}
    result = await request(process, 2, "config/read", params)
    params = {
        "filePath": str(config),
        "edits": edits,
        "expectedVersion": user_version(result),
        "reloadUserConfig": True,
    }
    saved = await request(process, 3, "config/batchWrite", params)
    if not isinstance(saved, dict) or saved.get("status") != "ok":
        raise ValueError("Desktop did not confirm the private settings write")


async def stop_server(process):
    if process.returncode is None:
        process.terminate()
    try:
        await asyncio.wait_for(process.wait(), 3)
    except TimeoutError:
        process.kill()
        await process.wait()


async def start_server(binary, home, config, limit):
    return await asyncio.create_subprocess_exec(
        str(binary),
        "app-server",
        "--listen",
        "stdio://",
        cwd=home,
        env=settings_env(home, config),
        limit=limit,
        stdin=asyncio.subprocess.PIPE,
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.DEVNULL,
    )


async def write_settings(binary, home, config, edits):
    process = await start_server(binary, home, config, limit=4 * 1024 * 1024)
    try:
        async with asyncio.timeout(30):
            await save_user_settings(process, home, config, edits)
    finally:
        await stop_server(process)


def stage_config(home, public):
    """Verify the exact public bytes before Desktop adds any private settings."""
    config = home / ".codex/config.toml"
    config.parent.mkdir(mode=0o700)
    with config.open("xb") as handle:
        os.fchmod(handle.fileno(), 0o600)
        handle.write(public)
        handle.flush()
        os.fsync(handle.fileno())
    if config.read_bytes() != public:
        raise ValueError("Staged Desktop configuration differs from canonical bytes")
    return config


def materialize(binary, public, edits, expected):
    """Keep exact source bytes unless Desktop must add private settings."""
    if not edits:
        return public
    with tempfile.TemporaryDirectory(prefix="dots-desktop-settings-") as directory:
        home = Path(directory).resolve()
        config = stage_config(home, public)
        asyncio.run(write_settings(binary, home, config, edits))
        result = config.read_bytes()
    actual = tomllib.loads(result.decode())
    if json.dumps(actual, sort_keys=True) != json.dumps(expected, sort_keys=True):
        raise ValueError(
            "Desktop wrote settings outside the reviewed private additions"
        )
    return result
