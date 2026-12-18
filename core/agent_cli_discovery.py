"""Local CLI discovery. Never run a web-supplied command line or a shell wrapper."""
from __future__ import annotations

import os
from pathlib import Path
import subprocess
import threading
import time

_STORE_CODEX_CACHE: tuple[float, tuple[Path, ...]] = (0.0, ())
_STORE_CODEX_LOCK = threading.Lock()
_STORE_CODEX_LOADING = False


def _query_store_codex() -> tuple[Path, ...]:
    system = Path(os.environ.get('SystemRoot', r'C:\Windows'))
    ps = system / 'System32/WindowsPowerShell/v1.0/powershell.exe'
    try:
        found = subprocess.run(
            [str(ps), '-NoProfile', '-NonInteractive', '-Command',
             '[Console]::OutputEncoding=[Text.Encoding]::UTF8; '
             '(Get-AppxPackage -Name OpenAI.Codex | Select-Object -First 1).InstallLocation'],
            stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
            timeout=4, creationflags=getattr(subprocess, 'CREATE_NO_WINDOW', 0),
        )
        location = found.stdout.decode('utf-8-sig').strip()
        if not found.returncode and location:
            return (Path(location) / 'app/resources/codex.exe',)
    except (OSError, UnicodeError, subprocess.TimeoutExpired):
        pass
    return ()


def _refresh_store_codex() -> tuple[Path, ...]:
    global _STORE_CODEX_CACHE, _STORE_CODEX_LOADING
    try:
        result = _query_store_codex()
        with _STORE_CODEX_LOCK:
            _STORE_CODEX_CACHE = (time.monotonic() + 600.0, result)
        return result
    finally:
        with _STORE_CODEX_LOCK:
            _STORE_CODEX_LOADING = False


def _store_codex(*, quick: bool = False):
    global _STORE_CODEX_LOADING
    now = time.monotonic()
    with _STORE_CODEX_LOCK:
        exp, cached = _STORE_CODEX_CACHE
        if now < exp:
            yield from cached
            return
        if quick:
            if not _STORE_CODEX_LOADING:
                _STORE_CODEX_LOADING = True
                threading.Thread(target=_refresh_store_codex, daemon=True).start()
            return
    yield from _refresh_store_codex()


def _candidates(kind, *, quick: bool = False):
    override = os.getenv(f'SOLIS_{kind.upper()}_CLI', '').strip().strip('"')
    if override:
        yield Path(override)
    # Never search AstrBot's working directory implicitly on Windows.
    for directory in os.get_exec_path():
        folder = Path(directory.strip('"'))
        if folder.is_absolute():
            yield folder / (kind + '.exe' if os.name == 'nt' else kind)
            if os.name == 'nt' and kind == 'dsh':
                yield folder / 'dsh.cmd'
    if os.name == 'nt':
        if kind == 'dsh':
            yield Path.home() / 'AppData/Local/Programs/DeepSeek Harness/resources/runtime/cli/bin/dsh.cmd'
        elif kind == 'agy':
            yield Path.home() / 'AppData/Local/agy/bin/agy.exe'
        else:
            yield from _store_codex(quick=quick)
            # npm shims are scripts. Locate the bundled native binary instead.
            npm = Path(os.getenv('APPDATA') or Path.home() / 'AppData/Roaming') / 'npm/node_modules/@openai'
            for base in (npm, npm / 'codex/node_modules/@openai'):
                yield from base.glob('codex*/vendor/*-pc-windows-msvc/codex/codex.exe')
    else:
        for folder in (Path.home() / '.local/bin', Path('/usr/local/bin'), Path('/opt/homebrew/bin')):
            yield folder / kind


def _trusted_install(kind, path):
    # A dashboard path cannot nominate an arbitrary executable in downloads or task output.
    pinned = os.getenv(f'SOLIS_{kind.upper()}_CLI', '').strip().strip('"')
    if pinned and Path(pinned) == path:
        return True
    if any(Path(folder.strip('"')) == path.parent for folder in os.get_exec_path()):
        return True
    if os.name == 'nt':
        roots = [Path(os.getenv('ProgramFiles') or 'C:/Program Files'),
                 Path(os.getenv('ProgramFiles(x86)') or 'C:/Program Files (x86)'),
                 Path.home() / 'AppData/Local/Programs', Path.home() / 'AppData/Local/agy',
                 Path.home() / 'AppData/Roaming/npm']
    else:
        roots = [Path('/usr'), Path('/opt'), Path('/Applications'), Path.home() / '.local/bin']
    return any(root in path.parents for root in roots)


def _launcher(kind, path, manual):
    if not path.is_absolute() or str(path).startswith(('\\\\', '//')) or '..' in path.parts:
        return (), {}
    if os.name == 'nt':
        expected = ('dsh.exe', 'dsh.cmd') if kind == 'dsh' else ('agy.exe',) if kind == 'agy' else ('codex.exe',)
        if path.name.lower() not in expected:
            return (), {}
    elif path.name != kind or not os.access(path, os.X_OK):
        return (), {}
    if manual and not _trusted_install(kind, path):
        return (), {}
    if not path.is_file():
        return (), {}
    resolved = path.resolve(strict=True)
    if str(resolved).startswith(('\\\\', '//')) or 'local_agent_workspaces' in str(resolved).lower().split(os.sep):
        return (), {}
    if manual and path != resolved and not _trusted_install(kind, resolved):
        return (), {}
    if os.name == 'nt':
        if kind == 'codex' and (resolved.parent / 'resources/codex.exe').is_file():
            return (), {}  # The desktop app has the same basename as its CLI.
        if resolved.name.lower() != path.name.lower():
            return (), {}
        if path.suffix.lower() == '.cmd':
            if tuple(s.lower() for s in resolved.parent.parts[-4:]) != ('resources', 'runtime', 'cli', 'bin'):
                return (), {}
            resources = resolved.parents[3]
            exe = resources.parent / 'DeepSeek Harness.exe'
            entry = resources / 'app.asar/dsh/node_modules/@deepseek-ai/dsh-desktop-host/lib/cli.js'
            if exe.is_file() and (resources / 'app.asar').is_file():
                return (str(exe), '--expose-internals', str(entry)), {'ELECTRON_RUN_AS_NODE': '1'}
            return (), {}
    return (str(resolved),), {}


def discover(kind, manual='', *, quick: bool = False):
    if kind not in ('codex', 'dsh', 'agy'):
        raise ValueError('未知的本地执行器')
    paths = [Path(manual)] if manual else _candidates(kind, quick=quick)
    for path in paths:
        try:
            command, env = _launcher(kind, path, bool(manual))
            if command:
                return str(path), command, env
        except (OSError, ValueError, RuntimeError):
            continue
    return '', (), {}


def local_command(kind, manual=''):
    _, command, env = discover(kind, manual)
    return command, env


def path_hint(kind):
    note = (f' 自动搜索成功时无需填写。若安装在自定义目录且路径不被接受，请在运行 AstrBot 的电脑上'
            f'将环境变量 SOLIS_{kind.upper()}_CLI 设为启动文件的完整路径，然后重启 AstrBot。')
    if os.name != 'nt':
        return f'指定 AstrBot 所在主机上 {kind} 可执行文件的绝对路径，不含参数。' + note
    if kind == 'codex':
        return '指定 codex.exe 的完整路径。商店版位于安装目录的 app\\resources 下。请勿填写目录、快捷方式或 codex.cmd。' + note
    if kind == 'agy':
        return '指定 agy.exe 的完整路径（默认位于 %LOCALAPPDATA%\\agy\\bin\\agy.exe），不是桌面程序 Antigravity.exe。' + note
    return '指定 dsh.exe 或安装目录中 resources\\runtime\\cli\\bin\\dsh.cmd 的完整路径，不是桌面程序 DeepSeek Harness.exe。' + note
