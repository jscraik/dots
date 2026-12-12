"""Prepare reviewed account additions with the Desktop app's native TOML writer."""

import asyncio
import json
import os
from pathlib import Path
import tempfile
import tomllib


async def request(process, sequence, method, params):
    message = {"id": sequence, "method": method, "params": params}
    process.stdin.write(json.dumps(message).encode() + b"\n")
    await process.stdin.drain()
    while line := await process.stdout.readline():
        reply = json.loads(line)
        if reply.get("id") == sequence:
            if "error" in reply:
                raise ValueError("Desktop rejected " + method)
            return reply["result"]
    raise ValueError("Desktop closed its settings service during " + method)


async def write_settings(binary, home, config, edits):
    env = {
        "HOME": str(home),
        "CODEX_HOME": str(config.parent),
        "TMPDIR": str(home),
        "XDG_CONFIG_HOME": str(home / ".config"),
        "XDG_CACHE_HOME": str(home / ".cache"),
        "XDG_DATA_HOME": str(home / ".local/share"),
        "PATH": os.defpath,
        "LANG": "en_US.UTF-8",
    }
    process = await asyncio.create_subprocess_exec(
        str(binary),
        "app-server",
        "--listen",
        "stdio://",
        cwd=home,
        env=env,
        stdin=asyncio.subprocess.PIPE,
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.DEVNULL,
        limit=4 * 1024 * 1024,
    )
    try:
        async with asyncio.timeout(30):
            await request(
                process,
                1,
                "initialize",
                {
                    "clientInfo": {"name": "dots-desktop", "version": "1"},
                    "capabilities": {"experimentalApi": True},
                },
            )
            if process.stdin is None:
                raise RuntimeError("Desktop settings input pipe is unavailable")
            process.stdin.write(b'{"method":"initialized","params":{}}\n')
            result = await request(
                process, 2, "config/read", {"cwd": str(home), "includeLayers": True}
            )
            (user,) = [
                layer for layer in result["layers"] if layer["name"]["type"] == "user"
            ]
            saved = await request(
                process,
                3,
                "config/batchWrite",
                {
                    "filePath": str(config),
                    "edits": edits,
                    "expectedVersion": user["version"],
                    "reloadUserConfig": True,
                },
            )
            if saved.get("status") != "ok":
                raise ValueError("Desktop did not confirm the private settings write")
    finally:
        if process.returncode is None:
            process.terminate()
        try:
            await asyncio.wait_for(process.wait(), 3)
        except TimeoutError:
            process.kill()
            await process.wait()


def materialize(binary, public, edits, expected):
    """Keep the exact source when no local edits exist. Use only a disposable home."""
    if not edits:
        return public
    with tempfile.TemporaryDirectory(prefix="dots-desktop-settings-") as directory:
        home = Path(directory).resolve()
        config = home / ".codex/config.toml"
        config.parent.mkdir(mode=0o700)
        with config.open("xb") as handle:
            os.fchmod(handle.fileno(), 0o600)
            handle.write(public)
            handle.flush()
            os.fsync(handle.fileno())
        if config.read_bytes() != public:
            raise ValueError(
                "Staged Desktop configuration differs from canonical bytes"
            )
        asyncio.run(write_settings(binary, home, config, edits))
        result = config.read_bytes()
    if json.dumps(tomllib.loads(result.decode()), sort_keys=True) != json.dumps(
        expected, sort_keys=True
    ):
        raise ValueError(
            "Desktop wrote settings outside the reviewed private additions"
        )
    return result
