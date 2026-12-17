"""Verify the Windows worker before dispatch; never retry a submitted task."""
from __future__ import annotations

import asyncio
import json
import os
import re
import tempfile
from pathlib import Path

from .agent_cli_live import CodexRPC, ProtocolError
from .agent_cli_models import codex_config

_NONCE_RE = re.compile(r"^[0-9a-f]{64}$")
_SCRIPT = (
    "$ErrorActionPreference='Stop';$b=New-Object byte[] 32;"
    "$r=[Security.Cryptography.RandomNumberGenerator]::Create();"
    "try{$r.GetBytes($b)}finally{$r.Dispose()};"
    "$n=[BitConverter]::ToString($b).Replace('-','').ToLowerInvariant();"
    "$p=[IO.Path]::Combine((Get-Location).Path,'probe.txt');"
    "$fs=[IO.File]::Open($p,[IO.FileMode]::CreateNew,[IO.FileAccess]::Write,[IO.FileShare]::None);"
    "try{$d=[Text.Encoding]::ASCII.GetBytes($n);$fs.Write($d,0,$d.Length)}finally{$fs.Dispose()};"
    "[IO.File]::ReadAllText($p,[Text.Encoding]::ASCII)"
)


async def check_workspace(rpc, directory):
    """Verify sandboxed workspace write/read via command/exec RPC."""
    raw_dir = Path(directory)
    if raw_dir.is_symlink():
        return "invalid_output"
    base = raw_dir.resolve(strict=True)
    if not base.is_dir():
        return "execution_failed"
    shell = Path(os.environ["SystemRoot"]) / "System32/WindowsPowerShell/v1.0/powershell.exe"
    params = {
        "command": [str(shell), "-NoProfile", "-NonInteractive", "-Command", _SCRIPT],
        "cwd": str(base),
        "timeoutMs": 6000,
        "sandboxPolicy": {
            "type": "workspaceWrite",
            "networkAccess": False,
            "writableRoots": [],
            "excludeTmpdirEnvVar": True,
            "excludeSlashTmp": True,
        },
    }
    result = await rpc(10, "command/exec", params)
    if not isinstance(result, dict):
        return "invalid_output"
    exit_code, stdout = result.get("exitCode"), result.get("stdout")
    if isinstance(exit_code, bool) or not isinstance(exit_code, int):
        return "invalid_output"
    if exit_code != 0:
        return "execution_failed"
    if not isinstance(stdout, str) or len(stdout) > 256:
        return "invalid_output"
    nonce = stdout.strip()
    if not _NONCE_RE.fullmatch(nonce):
        return "invalid_output"
    probe = base / "probe.txt"
    if probe.is_symlink():
        return "invalid_output"
    try:
        resolved = probe.resolve(strict=True)
    except OSError:
        return "execution_failed"
    if resolved.parent != base or not resolved.is_file():
        return "invalid_output"
    with resolved.open("rb") as fh:
        return "ok" if fh.read(65) == nonce.encode("ascii") else "invalid_output"


def allow_mxc(config):
    windows = config.get('windows', {})
    return (isinstance(windows, dict) and windows.get('sandbox') in (None, 'elevated')
            and windows.get('allow_mxc') is not False)


def server_args(policy, backend=''):
    from .agent_local_cli import _codex_restrictions
    config = codex_config()[1]
    override = ('-c', 'windows.sandbox="mxc"') if backend == 'mxc' and allow_mxc(config) else ()
    return ('app-server', '--listen', 'stdio://', *_codex_restrictions(config),
            '-c', 'approval_policy="never"', '-c', 'sandbox_mode=' + json.dumps(policy), *override)


async def _attempt(command, extra, parent, backend):
    from .agent_local_cli import _start_windows
    env = {**os.environ, **extra}
    env.pop('DEEPSEEK_API_KEY', None)
    args = (*command, *server_args('workspace-write', backend))
    with tempfile.TemporaryDirectory(prefix='solis-check-', dir=parent) as directory:
        rpc = CodexRPC()
        proc = await _start_windows(args, directory, env)
        try:
            await rpc.initialize(proc)
            return await check_workspace(rpc._rpc, directory)
        finally:
            proc.solis_job.close()
            proc.stdin.close()
            try:
                await asyncio.wait_for(proc.wait(), 2)
            except asyncio.TimeoutError:
                pass


async def probe(command, extra, parent=None):
    """Use the original backend first. Never change login, approval or task permissions."""
    if not command or not Path(command[0]).is_absolute():
        return ''
    try:
        if parent is not None:
            parent = Path(parent)
            if not parent.is_absolute() or parent.resolve() != parent:
                return ''
            parent.mkdir(exist_ok=True, parents=True)
        for backend in ('default', 'mxc'):
            if backend == 'mxc' and not allow_mxc(codex_config()[1]):
                break
            try:
                status = await asyncio.wait_for(_attempt(command, extra, parent, backend), 10)
            except ProtocolError as exc:
                # A pre-execution service failure is different from a bad readback.
                if str(exc) == 'command/exec':
                    continue
                break
            return backend if status == 'ok' else ''
    except (OSError, RuntimeError, asyncio.TimeoutError, TypeError, KeyError, ValueError):
        pass
    return ''
