"""Build administrator-facing model choices without returning raw client configuration."""
from __future__ import annotations

import json
import os
import re
import subprocess
import time
from pathlib import Path

_AGY_CACHE: tuple[float, dict[str, list[str]]] = (0.0, {})
_AGY_EFFORTS = ['none', 'low', 'medium', 'high', 'xhigh', 'max']


def _read(path: Path) -> str:
    try:
        if path.is_file() and path.stat().st_size <= 8 * 1024 * 1024:
            return path.read_text('utf-8-sig')
    except (ValueError, OSError, UnicodeError):
        pass
    return ''


def _identifier(value):
    return value if isinstance(value, str) and re.fullmatch(r'[\w][\w.:/@+~-]{0,127}', value) else ''


def _levels(values):
    if not isinstance(values, (dict, list)):
        return []
    levels = [v.get('effort', v.get('id')) if isinstance(v, dict) else v for v in values]
    return list(dict.fromkeys(v for v in levels if isinstance(v, str) and re.fullmatch(r'[a-z][a-z0-9_-]{0,31}', v)))


def codex_config():
    home = Path(os.getenv('CODEX_HOME') or Path.home() / '.codex')
    try:
        try:
            import tomllib
        except ImportError:
            import tomli as tomllib
        config = tomllib.loads(_read(home / 'config.toml'))
    except (ImportError, ValueError, RecursionError):
        config = {}
    return home, config


def _codex():
    home, config = codex_config()
    default = _identifier(config.get('model'))
    catalog = config.get('model_catalog_json')
    source = home / 'models_cache.json'
    if isinstance(catalog, str) and catalog:
        source = home / Path(catalog).expanduser()
    try:
        data = json.loads(_read(source))
    except (ValueError, RecursionError):
        data = {}
    choices = {}
    rows = data.get('models') if isinstance(data, dict) else data
    for row in rows if isinstance(rows, list) else []:
        if not isinstance(row, dict) or row.get('visibility') in ('hide', 'hidden'):
            continue
        model = _identifier(row.get('slug') or row.get('id'))
        if model:
            choices[model] = _levels(row.get('supported_reasoning_levels', row.get('supportedReasoningEfforts')))
    if default:
        choices.setdefault(default, [])
    return default, choices


def _dsh_layers(home):
    try:
        import yaml
    except ImportError:
        return
    for path in (home / 'cordis.patch.yml', home / 'profiles/headless/cordis.patch.yml'):
        try:
            # YAML 1.1 treats the effort ID "off" as boolean False. Preserve IDs verbatim.
            rows = yaml.load(_read(path), Loader=yaml.BaseLoader)
        except (yaml.YAMLError, RecursionError, ValueError):
            continue
        for row in rows if isinstance(rows, list) else []:
            if isinstance(row, dict) and isinstance(row.get('config'), dict):
                yield row.get('id'), row['config']


def _dsh():
    # Built-in headless defaults; explicit provider settings take precedence.
    home = Path(os.getenv('DSH_HOME') or Path.home() / '.dsh')
    default = {'provider': 'deepseek-official', 'model': 'deepseek-flash'}
    providers = {'deepseek-official': {'models': [{'id': 'deepseek-flash'}, {'id': 'deepseek-v4-pro'}]}}
    for section, config in _dsh_layers(home):
        if section == 'agent-default-model':
            default.update(config)
        elif section == 'llm-deepseek':
            providers['deepseek-official'].update(config)
        elif section == 'llm-pi-ai' and isinstance(config.get('providers'), dict):
            for key, value in config['providers'].items():
                if _identifier(key) and isinstance(value, dict):
                    providers.setdefault(key, {}).update(value)
    choices = {}
    for provider, config in providers.items():
        rows = config.get('models')
        for row in rows if isinstance(rows, list) else []:
            if isinstance(row, str):
                row = {'id': row}
            if not isinstance(row, dict) or not _identifier(row.get('id')):
                continue
            levels = row.get('reasoningEfforts', config.get('reasoningEfforts'))
            if provider == 'deepseek-official':
                if config.get('thinking') == 'disabled':
                    levels = ['off']
                elif levels is None:
                    levels = ['off', 'low', 'high', 'max']
            choices[f"{provider}/{row['id']}"] = _levels(levels)
    provider, model = _identifier(default.get('provider')), _identifier(default.get('model'))
    current = f'{provider}/{model}' if provider and model else model
    if current:
        choices.setdefault(current, [])
    return current, choices


def _agy():
    global _AGY_CACHE
    settings_path = Path.home() / '.gemini/antigravity-cli/settings.json'
    try:
        cfg = json.loads(_read(settings_path)) if settings_path.is_file() else {}
    except (ValueError, RecursionError):
        cfg = {}
    default = _identifier(cfg.get('model')) if isinstance(cfg, dict) else ''
    now = time.monotonic()
    choices: dict[str, list[str]] = {}
    if _AGY_CACHE[1] and now < _AGY_CACHE[0]:
        choices = {k: list(v) for k, v in _AGY_CACHE[1].items()}
    else:
        from .agent_cli_discovery import local_command
        cmd, extra = local_command('agy')
        if cmd:
            try:
                res = subprocess.run(
                    (*cmd, 'models'), stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                    stderr=subprocess.DEVNULL, timeout=10, env={**os.environ, **extra},
                    creationflags=getattr(subprocess, 'CREATE_NO_WINDOW', 0),
                )
                if res.returncode == 0:
                    for raw_line in res.stdout.decode('utf-8', 'replace').splitlines():
                        line = raw_line.strip()
                        if not line or line.startswith('Fetching'):
                            continue
                        model_id = _identifier(line.split('\t', 1)[0].split()[0])
                        if model_id:
                            choices[model_id] = list(_AGY_EFFORTS)
            except (OSError, subprocess.TimeoutExpired):
                pass
        if choices:
            _AGY_CACHE = (now + 60.0, {k: list(v) for k, v in choices.items()})
    if not choices:
        for fallback_id in (
            'gemini-4-hydrogen-medium', 'gemini-4-hydrogen-high',
            'gemini-4-carbon-medium', 'gemini-4-carbon-high',
            'gemini-4-neon-medium', 'gemini-4-neon-high',
            'gemini-pro-orchestrator',
        ):
            choices[fallback_id] = list(_AGY_EFFORTS)
    if default:
        choices.setdefault(default, list(_AGY_EFFORTS))
    return default, choices


def model_catalog(kind):
    if kind == 'codex':
        default, choices = _codex()
    elif kind == 'agy':
        default, choices = _agy()
    else:
        default, choices = _dsh()
    return {'default': default, 'choices': [{'id': k, 'efforts': v} for k, v in choices.items()]}


def validate_effort(kind, row):
    effort = row.get('reasoning_effort')
    if not effort:
        return
    catalog = model_catalog(kind)
    model = row['model'] or catalog['default']
    if kind == 'dsh' and '/' not in model:
        provider = row.get('provider') or catalog['default'].partition('/')[0]
        model = f'{provider}/{model}'
    options = next((item['efforts'] for item in catalog['choices'] if item['id'] == model), [])
    if effort not in options:
        raise ValueError('该模型未声明所选推理强度，请刷新模型列表或使用客户端默认值。')
