"""状态渲染、配置值转换、GIF 首帧提取与动作发现结果解析（从 main.py 抽离）。"""

from __future__ import annotations

from typing import Any

from astrbot.api.event import AstrMessageEvent

from ..core.json_actions import loads_json_repaired

BUILD_STAMP_HASH_UNKNOWN = "未计算"


def _build_stamp_lines(build: dict[str, Any]) -> list[str]:
    """构建戳 → 给用户看的两三行（与启动日志是同一套事实）。"""

    version = str(build.get("version") or "未知版本")
    hash_text = str(build.get("hash") or BUILD_STAMP_HASH_UNKNOWN)
    directory = str(build.get("dir") or "")
    if build.get("error"):
        return [
            f"构建戳：{version} · hash {hash_text}（{build['error']}）",
            f"代码目录：{directory}",
        ]
    first = f"构建戳：{version} · {build.get('files', 0)} files · hash {hash_text}"
    extras: list[str] = []
    if build.get("skipped"):
        extras.append(f"跳过 {build['skipped']} 个超过 8MB 的文件")
    notes = str(build.get("notes") or "")
    if notes:
        # 越界跳过不是算不出来：与 skipped 并列显示，别互相覆盖。
        extras.append(f"未计入：{notes}")
    if extras:
        first += f"（{'；'.join(extras)}）"
    return [
        first,
        f"代码目录：{directory}",
        f"文件最后改动：{build.get('mtime') or ''}",
    ]



def node_label(world: Any, node_id: str) -> str:
    """节点 id -> 中文名（拿不到就退回 id）。"""

    node = world.node_map().get(node_id) if world is not None else None
    return (node.name or node.id) if node is not None else (node_id or "？")



def _help_text(pronoun: str = "她") -> str:
    """指令帮助文案。pronoun 由全局设置里的性别决定（她/他/ta）。"""

    return (
        "虚拟世界指令：\n"
        f"· /vw status            {pronoun}现在在哪、在做什么、心情如何\n"
        f"· /vw recall <话题>     让{pronoun}回忆某个话题\n"
        f"· /vw memory            看看{pronoun}记得你什么\n"
        f"· /vw forget me [话题]  让{pronoun}忘记关于你的记忆\n"
        f"· /vw event <一句话>   给她安排一件会发生的事（看她怎么处理）\n"
        f"· /vw event list       看最近的事件线索\n"
        f"· /vw ability          看{pronoun}的本事（能力值，管理员）\n"
        f"· /vw thread           看{pronoun}手头没完的事（管理员）\n"
        "· /vw pending          看在等你拍板的事（管理员）\n"
        "· /vw approve|deny <id> 准 / 不让她做（主人）\n"
        "· /vw schedule          查看日程\n"
        "· /vw schedule run <id> 立刻跑一遍某条日程（管理员）\n"
        "· /vw map               查看地图\n"
        "· /vw nickname lock|unlock|set <文本>|reset   群名片控制（管理员）\n"
        "· /vw session list|add [ID]|remove <ID>|enable|disable <ID>   会话白名单（管理员）\n"
        "· /vw reload            热加载配置（管理员）\n"
        "· /vw reset [会话]      重置某个会话的状态（管理员）\n"
        "· /vw restore-default   恢复默认配置（管理员）\n"
        "· /vw debug on|off|state|plan|stop|memories|session|tools|prompt|autoprompt|tick|decide|agent|ledger|index   调试（管理员）"
    )


def _cfg_bool(value: Any, default: bool) -> bool:
    if value is None:
        return default
    if isinstance(value, str):
        return value.strip().lower() in ("1", "true", "yes", "on", "开启", "是")
    return bool(value)


def _cfg_int(value: Any, default: int) -> int:
    try:
        return int(value)
    except (TypeError, ValueError):
        return default


def _positive_int(value: Any, default: int) -> int:
    """页面传来的数字：认不出或不是正数就用默认值（不把垃圾读成 0）。"""

    try:
        number = int(value)
    except (TypeError, ValueError):
        return default
    return number if number > 0 else default


def _positive_float(value: Any, default: float) -> float:
    try:
        number = float(value)
    except (TypeError, ValueError):
        return default
    return number if number > 0 else default


def _command_args(event: AstrMessageEvent) -> list[str]:
    text = (event.get_message_str() or "").strip()
    if not text:
        return []
    parts = text.split()
    if parts and parts[0].lstrip("/").lower() in ("vw", "世界", "virtualworld"):
        parts = parts[1:]
    return parts


def _gif_first_frame(data: bytes) -> bytes | None:
    """把一张 GIF 截到**第一帧就结束**（管理页 M1 只显示静态首帧，不做播放）。

    做法是按 GIF 结构走一遍：文件头 + 逻辑屏幕描述符 + 全局色表，然后一路
    跳过扩展块，找到第一个图像描述符（``0x2C``），把"宽高 + 局部色表 + 亮码
    长度 + 第一段 LZW 数据子块"收完就补一个 ``0x3B`` 收尾。解析不动就返回
    ``None``，调用方原样发整张图——宁可让浏览器自己解，也不发坏字节。
    """

    if len(data) < 14 or data[:6] not in (b"GIF87a", b"GIF89a"):
        return None
    flags = data[10]
    pos = 13
    if flags & 0x80:
        pos += 3 * (2 ** ((flags & 0x07) + 1))
    while pos < len(data):
        marker = data[pos]
        if marker == 0x3B:  # 文件结尾：本来就只有一帧
            return None
        if marker == 0x21:  # 扩展块：标签 + 一串子块
            if pos + 2 > len(data):
                return None
            pos += 2
            if data[pos - 1] == 0xF9:  # 图形控制扩展是固定长度
                if pos + 6 > len(data):
                    return None
                pos += 6
            while pos < len(data) and data[pos]:
                pos += data[pos] + 1
            pos += 1
            continue
        if marker != 0x2C:  # 认不出的块，别硬猜
            return None
        if pos + 10 > len(data):
            return None
        local = data[pos + 9]
        end = pos + 10
        if local & 0x80:
            end += 3 * (2 ** ((local & 0x07) + 1))
        if end + 1 > len(data):
            return None
        block = data[end]
        end += 1 + block
        if end > len(data):
            return None
        return data[:end] + b"\x3b"
    return None


def _event_persona_id(event: AstrMessageEvent) -> str:
    for attr in ("persona_id",):
        value = getattr(event, attr, None)
        if isinstance(value, str) and value:
            return value
    session = getattr(event, "session", None)
    value = getattr(session, "persona_id", None) if session is not None else None
    return value if isinstance(value, str) else ""


def _render_status(
    snapshot: dict[str, Any],
    pronoun: str = "她",
    *,
    build: dict[str, Any] | None = None,
    agency: dict[str, Any] | None = None,
    topic_steer: dict[str, Any] | None = None,
) -> str:
    values = snapshot.get("values", {})
    action = snapshot.get("current_action") or {}
    action_text = action.get("desc") or action.get("type") or "没在做什么"
    travel = snapshot.get("travel") or []
    lines = [
        f"{pronoun}现在在【{snapshot.get('node_name') or snapshot.get('node_id')}】",
        f"状态：{snapshot.get('state')}　心情：{snapshot.get('mood')}",
        f"正在做：{action_text}",
        "数值："
        f"精力 {values.get('energy', 0):.2f}　孤独 {values.get('loneliness', 0):.2f}　"
        f"好奇 {values.get('curiosity', 0):.2f}　心潮 {values.get('affect', 0):.2f}　"
        f"无聊 {values.get('boredom', 0):.2f}　欲求 {values.get('desire', 0):.2f}",
        f"世界时间：{snapshot.get('world_time')} tick"
        f"（1 tick = {int(snapshot.get('tick_seconds', 60))} 秒）",
    ]
    # T12 Step 2：「她自己的打算」加一行——只在调用方显式传了 agency 时才加；
    # 不传（老签名）时输出逐字节不变，`build is None` 那条老断言照样成立。
    head: list[str] = []
    if agency is not None:
        head.append(_agency_status_line(agency))
    # T12 Step 3：话题层那行（「话头：拐到了「X」，还没接着说」）。没有挂着的事就不加，
    # 所以关掉话题层、或者她这轮没拐过时，输出与以前逐字节相同。
    topic_line = _topic_steer_status_line(topic_steer)
    if topic_line:
        head.append(topic_line)
    if head:
        lines[3:3] = head
    if travel:
        lines.append(
            "从这里出发："
            + "、".join(f"{item['name']} {item['ticks']} tick" for item in travel)
        )
    if snapshot.get("unanswered_count"):
        lines.append(f"连续无人回应：{snapshot['unanswered_count']} 次")
    # build is None 时必须逐字节保持原有输出（老用例按旧签名断言）
    if build is not None:
        lines.extend(_build_stamp_lines(build))
    return "\n".join(lines)


def _agency_status_line(agency: dict[str, Any]) -> str:
    """`/vw status` 里那行「打算：<意图>（来源/强度）｜本周让位 N 次」。

    读的是 ``engine.agency_section`` 给的同一份快照（``snapshot["agency"]``）；
    面板缺字段一律降级成"暂时没有"，绝不给状态命令抛异常。
    """

    data = agency if isinstance(agency, dict) else {}
    intention = data.get("intention")
    panel = intention if isinstance(intention, dict) else {}
    text = str(panel.get("text") or "").strip()
    try:
        yielded = int(data.get("yield_week") or 0)
    except (TypeError, ValueError):
        yielded = 0
    if not text:
        return f"打算：暂时没有｜本周让位 {yielded} 次"
    origin = str(panel.get("origin_label") or "来路不明")
    strength = str(panel.get("strength_label") or "说不清")
    return f"打算：{text}（{origin}/{strength}）｜本周让位 {yielded} 次"


def _topic_steer_status_line(panel: Any) -> str:
    """`/vw status` 里那行「话头：拐到了「X」，还没接着说」（没挂着的事返回空串）。

    读的是 ``engine.snapshot`` 给的 ``snapshot["topic_steer"]["line"]``；字段缺、
    类型不对一律当"没有这一行"，绝不给状态命令抛异常。
    """

    data = panel if isinstance(panel, dict) else {}
    return str(data.get("line") or "").strip()


def _parse_action_discovery_reply(reply: Any) -> dict[str, Any]:
    """整理模型的原话 → A3 允许写的字段 dict（坏输出回空 dict，绝不抛）。

    模型经常把 JSON 包在 ```json 里、或者在前后多说一句，所以这里只做"从第一个 `{`
    到最后一个 `}` 截一段再解析"，再按 A3 的字段类型粗归一。**不许**把解析失败当成
    "整理成功但没内容"——返回空 dict 之后调用方会记一次失败并重试。
    """

    raw = str(reply or "").strip()
    if not raw:
        return {}
    start, end = raw.find("{"), raw.rfind("}")
    if start < 0 or end <= start:
        return {}
    parsed, _repaired, _newlines = loads_json_repaired(raw[start : end + 1])
    if not isinstance(parsed, dict):
        return {}
    out: dict[str, Any] = {}
    summary = " ".join(str(parsed.get("summary") or "").split())
    if summary:
        out["summary"] = summary[:80]
    when = " ".join(str(parsed.get("when_to_use") or "").split())
    if when:
        out["when_to_use"] = when[:120]
    for key, limit in (("key_constraints", 3), ("tags", 4)):
        values = parsed.get(key)
        if isinstance(values, str):
            values = [values]
        if isinstance(values, (list, tuple)):
            cleaned = [" ".join(str(item).split())[:40] for item in values]
            picked = [item for item in cleaned if item][:limit]
            if picked:
                out[key] = picked
    policy = str(parsed.get("detail_policy") or "").strip()
    if policy in ("auto", "always", "on_demand"):
        out["detail_policy"] = policy
    return out


def _validated_action(raw: Any) -> Any:
    """原始动作 dict → 校验后的定义（认不出回 ``None``，绝不抛）。

    A3 的指纹/判据都只认"载荷里出现过的字段"，原始 dict 与校验后的定义算出来不一样；
    所有"要不要重排""指纹变了没"的比较都必须**先过这一道**，否则两边永远对不上。
    """

    if raw is None:
        return None
    try:
        from ..core.action_discovery import _as_definition

        return _as_definition(dict(raw) if isinstance(raw, dict) else raw)
    except Exception:
        return None


def _action_discovery_reason(definition: Any) -> str:
    """为什么这条动作要整理：一句中文（预览页给人看）。"""

    try:
        from ..core.action_discovery import (
            DISCOVERY_GENERATOR_VERSION,
            discovery_of,
            discovery_input_hash,
        )

        discovery = discovery_of(definition)
        if not str(getattr(discovery, "summary", "") or ""):
            return "还没有简述"
        if str(getattr(discovery, "input_hash", "") or "") != discovery_input_hash(definition):
            return "这条动作改过（名字、说明或约束变了）"
        if str(getattr(discovery, "generator_version", "") or "") != DISCOVERY_GENERATOR_VERSION:
            return "整理方式升级了，旧结果作废"
        status = str(getattr(discovery, "status", "") or "")
        if status in ("failed", "stale"):
            return "上次没整理成，需要重来"
    except Exception:
        pass
    return "需要重新整理"
