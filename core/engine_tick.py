"""R4 tick orchestration seam: one public engine tick, ordered side effects."""

from __future__ import annotations

from typing import TYPE_CHECKING

from .engine_components._base import TickOutcome

if TYPE_CHECKING:
    from .engine import VirtualWorldEngine


async def run_tick(self: VirtualWorldEngine) -> list[TickOutcome]:
    """推进所有启用会话的世界时钟。返回需要发送的消息。"""

    self._last_tick_at = self._now()
    try:
        # 天气是全局的：整轮只查一次，放在会话循环之前，
        # 这样它写的事件也已经越过各会话的回显游标（静默刷新不快发到群里）
        await self.maybe_refresh_weather()
    except Exception as exc:
        self._log("debug", f"静默刷新天气失败：{exc}")
    outcomes: list[TickOutcome] = []
    # 先把临时会话表读进内存再算 tick 列表：``tick_session_ids`` 靠 ``state_key``
    # 去重，而它要知道"这条临时会话归属哪份状态"（用户 m00001 追加需求）。表没
    # 读进来时会退化成"临时会话自己一份世界"，那一拍就白推了——重启后的第一拍
    # 正好是这个状态（``sweep_temp_sessions`` 在下面才跑）。
    try:
        await self.load_temp_sessions()
    except Exception as exc:  # noqa: BLE001
        self._log("debug", f"临时会话预读失败：{exc}")
    # 同一个她只推一次：组里的几个群 / 私聊共用一份状态，
    # 按会话各推一遍等于她的时间、精力、事件频率乘以会话数。
    for session_id in self.tick_session_ids():
        try:
            outcome = await self._tick_session(session_id)
        except Exception as exc:  # 单个会话出错不影响其他会话
            self._log("warning", f"tick 失败 session={session_id}: {exc}")
            continue
        if outcome is not None:
            outcomes.append(outcome)
    try:
        outcomes.extend(await self.run_schedules())
    except Exception as exc:
        self._log("warning", f"日程检查失败: {exc}")
    # 谈资过期与占位释放：放在 tick 里而不是"读的时候才判"（清单 §2.4）——
    # 判在写入和读取两边都做了，但只有按时扫一遍，页面和数据库里的状态才会
    # 跟"已经不能用了"这件事一致；否则用户看到的永远是 available。
    await self.sweep_topic_expiry()
    # P1-3：等待/暂缓到期就收成失败。等待态不占执行槽，没人扫就会一直挂着，
    # 账本上也看不出"它其实已经等死了"。
    try:
        await self.sweep_experience_dependencies()
    except Exception as exc:
        self._log("debug", f"经验依赖降级失败：{exc}")
    try:
        await self.sweep_waiting_tasks()
    except Exception as exc:
        self._log("debug", f"等待到期扫尾失败：{exc}")
    # 追问（用户 m27236）：她问完等回话，到点了没人接就再问一句（默认等 10 分钟、只追一次）
    try:
        await self.sweep_follow_ups()
    except Exception as exc:
        self._log("warning", f"追问扫尾失败：{exc}")
    # 临时会话（用户 m00001）：到点置 expired——**只改状态，不发消息**。
    # 到期不是"她该主动说点什么"，而是"这条会话先搁着，他再开口才收尾"。
    try:
        await self.sweep_temp_sessions()
    except Exception as exc:
        self._log("warning", f"临时会话到期扫描失败：{exc}")
    # 「等会儿」（用户 m00001）：到期就写回 state.intention 提醒她；提醒满次数
    # 还没动就丢掉这条待办——不再复读。放在既有 tick 收尾里，不另起时钟。
    try:
        await self.sweep_commitments()
    except Exception as exc:
        self._log("warning", f"「等会儿」扫尾失败：{exc}")
    # 对话记忆：把攒着的片段总结成一条（放在这里是为了不占着会话锁调模型）
    for session_id in self.tick_session_ids():
        try:
            flushed = await self.flush_pending_memory(session_id)
        except Exception as exc:
            self._log("warning", f"总结对话记忆失败 session={session_id}: {exc}")
            continue
        if flushed is not None:
            outcomes.append(flushed)
    for outcome in outcomes:
        await self._deliver(outcome)
    # 用户 2026-10-24：攒图评审。**只在她空闲时**做（没有待回复、没有在途动作），
    # 并且放在投递之后——评审是一次静默的轻量模型调用，不发言；失败只 WARN，
    # 绝不影响这一拍的投递。
    await self._tick_meme_collect_reviews()
    # 阶段B1（WP3）：向量索引的批量作业在 tick 里驱动——召回路径只读，写索引是
    # 队列的事。未配置时 :meth:`TopicIndexQueue.run_batch` 零宿主调用、零库调用，
    # 失败只降级。**放在所有投递之后**：批量预算是秒级（默认 30 秒），摆在前头会
    # 让这一拍里"总结对话记忆 + 投递"陪着一起等；放最后只影响下一拍的起点，而且
    # 刚刚由记忆总结新登记的谈资能赶在同一拍入队。
    await self._drive_topic_index()
    # A6：配置异步整理队列（A4）也在这里开动——它自己不起定时器，不驱动就永远
    # 没人跑。与谈资索引同一位置（都在投递之后）、同一纪律（小步、超时、失败只
    # 降级）；**没有可用的整理模型时一次库调用都不发**（判据在
    # :meth:`_config_index_queue_or_none` 里，早于任何认领）。
    # 用户 m29086：睡眠期间自动把缺简述的动作排进队列（醒着每小时、睡着每 5 分钟
    # 扫一次，纯内存判断；全都整理过就一条都不排）。**排在驱动之前**：这一拍排
    # 进去的，能在同一拍的 ``_drive_config_index`` 里就被认领。
    try:
        tidied = await self.auto_tidy_actions()
    except Exception as exc:
        tidied = {}
        self._log_throttled("warning", "auto-tidy", f"自动整理动作简述失败：{exc}")
    # After schedules and delivery: consider a single quiet opportunity, never await a model here.
    try:
        from . import agent_learning
        # Action summaries may have no helper provider. Do not mistake that
        # for an awake user group; task learning uses the Agent port.
        sleeping = None if tidied.get('skipped') in ('no_model', 'not_due') else tidied.get('sleeping')
        tidy = await self._tidy_knowledge_if_due(sleeping)
        for outcome in outcomes:
            started = getattr(outcome, 'reflection_start', 0)
            if started:
                agent_learning.schedule(self, outcome.session_id, started)
        if tidy.get('sleeping'):
            agent_learning.schedule_sleep(self)
    except Exception as exc:
        self._log_throttled("warning", "auto-tidy-knowledge", f"整理学到的东西失败：{exc}")
    await self._drive_config_index()
    # 预热排在索引之后：它只是给回话省延迟的后台小活，不跟索引抢这一拍。
    self._schedule_topic_prefetch()
    return outcomes

