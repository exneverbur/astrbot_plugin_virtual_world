"""随机手滑 SUITE：同音错字 / 拼音误触回车 / 劈半句连发 + 撤回重发或补字自纠。

保留 ``CONFUSABLE_CHARS``、``inject_typo``、``apply_typo_to_messages`` 向后兼容；
``apply_liveliness_quirks`` 在此基础上扩展出：
1. ``typo``：同音/近形错字，发送后按概率撤回重发、直接补正字或干脆不改；
2. ``pinyin``：输入法没选词直接按到回车打出一段拼音（如 ``jiuxiangzy``），必撤回重发或补字（绝不装死）；
3. ``split_half``：手快误触发送，把较长一句劈成前后两半连发。
"""

from __future__ import annotations

import random
import re
from dataclasses import dataclass
from typing import Iterable

# 常见拼音同音 / 手机输入法高频误触字映射（字 -> 候选错字元组）
# 选词原则：一眼能看懂原本想打哪个字，且发单字纠偏时自然不违和。
CONFUSABLE_CHARS: dict[str, tuple[str, ...]] = {
    "在": ("再",),
    "再": ("在",),
    "的": ("地", "得"),
    "地": ("的", "得"),
    "得": ("的", "地"),
    "他": ("她", "它"),
    "她": ("他",),
    "它": ("他",),
    "做": ("作",),
    "作": ("做",),
    "像": ("象",),
    "象": ("像",),
    "那": ("哪",),
    "哪": ("那",),
    "买": ("卖",),
    "卖": ("买",),
    "带": ("戴",),
    "戴": ("带",),
    "以": ("已",),
    "已": ("以",),
    "因": ("应",),
    "应": ("因",),
    "进": ("近",),
    "近": ("进",),
    "真": ("正",),
    "快": ("块",),
    "块": ("快",),
    "回": ("会",),
    "会": ("回",),
    "话": ("画",),
    "事": ("是",),
    "是": ("事",),
    "气": ("起",),
    "起": ("气",),
    "想": ("响",),
    "看": ("砍",),
    "没": ("每",),
    "就": ("酒",),
    "明": ("名",),
    "名": ("明",),
    "完": ("玩",),
    "玩": ("完",),
    "坐": ("座", "做"),
    "座": ("坐",),
    "常": ("长",),
    "长": ("常",),
    "新": ("心",),
    "心": ("新",),
    "知": ("只",),
    "只": ("知",),
    "记": ("计",),
    "问": ("闻",),
    "听": ("停",),
    "跟": ("根",),
    "别": ("憋",),
    "对": ("队",),
    "发": ("法",),
    "觉": ("决",),
    "还": ("孩",),
}

_SKIP_PATTERNS = (
    re.compile(r"https?://", re.IGNORECASE),
    re.compile(r"```"),
    re.compile(r"^\s*[（(].*[）)]\s*$"),
    re.compile(r"[\{\}]"),
)


def _is_eligible_text(text: str, *, min_length: int) -> bool:
    clean = str(text or "").strip()
    if len(clean) < max(1, int(min_length)):
        return False
    for pattern in _SKIP_PATTERNS:
        if pattern.search(clean):
            return False
    return True


def _protected_indices(text: str) -> set[int]:
    """保护括号内容、@ 名字、引号专名等，避免把系统注记或专有名词改坏。"""

    protected: set[int] = set()
    for pattern in (
        re.compile(r"（[^）]*）"),
        re.compile(r"\([^\)]*\)"),
        re.compile(r"［[^］]*］"),
        re.compile(r"\[[^\]]*\]"),
        re.compile(r"「[^」]*」"),
        re.compile(r"@\S+"),
    ):
        for match in pattern.finditer(text):
            protected.update(range(match.start(), match.end()))
    return protected


def inject_typo(
    text: str,
    *,
    min_length: int = 6,
    rng: random.Random | None = None,
) -> tuple[str, str] | None:
    """尝试对一句文本注入单个错字，返回 ``(错字版文本, 纠正单字)``；不适合则返回 ``None``。"""

    clean = str(text or "").strip()
    if not _is_eligible_text(clean, min_length=min_length):
        return None
    protected = _protected_indices(clean)
    candidates: list[tuple[int, str, str]] = []
    for index, ch in enumerate(clean):
        if index in protected:
            continue
        choices = CONFUSABLE_CHARS.get(ch)
        if choices:
            for alt in choices:
                if alt != ch:
                    candidates.append((index, ch, alt))
    if not candidates:
        return None
    picker = rng if rng is not None else random
    index, original, replacement = picker.choice(candidates)
    typo_text = clean[:index] + replacement + clean[index + 1 :]
    return typo_text, original


def apply_typo_to_messages(
    messages: Iterable[str],
    *,
    enabled: bool = True,
    probability: float = 0.03,
    min_length: int = 6,
    max_per_conversation: int = 1,
    rng: random.Random | None = None,
) -> tuple[list[str], list[tuple[int, str, str]]]:
    """按概率在消息列表里注入错字与紧随其后的正字纠偏。

    返回 ``(新消息列表, [(原消息下标, 原句, 正字), ...])``。
    """

    items = [str(m).strip() for m in messages if str(m).strip()]
    if not enabled or not items or int(max_per_conversation or 0) <= 0:
        return items, []
    prob = max(0.0, min(1.0, float(probability or 0.0)))
    if prob <= 0.0:
        return items, []
    picker = rng if rng is not None else random
    if picker.random() >= prob:
        return items, []

    eligible_indices = [
        idx
        for idx, line in enumerate(items)
        if _is_eligible_text(line, min_length=min_length)
        and any(ch in CONFUSABLE_CHARS for ch in line)
    ]
    if not eligible_indices:
        return items, []

    # 优先选较长的一句（更有打错的自然感），并按 max_per_conversation 上限处理
    chosen = picker.choice(eligible_indices)
    injected = inject_typo(items[chosen], min_length=min_length, rng=picker)
    if injected is None:
        return items, []
    typo_text, fix_char = injected
    out = list(items)
    out[chosen] = typo_text
    out.insert(chosen + 1, fix_char)
    return out, [(chosen, items[chosen], fix_char)]


# ---------------------------------------------------------------------------
# Phase 1 扩展：常用汉字拼音表 + 活人手滑套件（零外部依赖）
# ---------------------------------------------------------------------------

_PINYIN_GROUPS: tuple[tuple[str, str], ...] = (
    ("wo", "我卧窝握"), ("ni", "你泥拟"), ("ta", "他她它塌踏"), ("men", "们门闷"),
    ("zhe", "这着遮折"), ("na", "那哪拿纳"), ("shei", "谁"), ("shen", "什神深身伸慎"),
    ("me", "么"), ("zen", "怎"), ("wei", "为位未味喂微围违尾"), ("sha", "啥傻杀砂"),
    ("yin", "因音阴银引饮"), ("suo", "所锁缩"), ("yi", "以已意一医衣依疑议易艺益译"),
    ("dan", "但单担蛋淡弹"), ("ran", "然燃染"), ("hou", "后候厚猴喉"), ("sui", "虽随碎岁"),
    ("ru", "如入乳"), ("guo", "果过锅国"), ("zhen", "真阵镇震针"), ("de", "的得地"),
    ("le", "了乐勒"), ("ba", "吧把八爸罢拔"), ("ya", "呀压鸭牙芽押"), ("a", "啊阿"),
    ("ne", "呢"), ("o", "哦"), ("wa", "哇挖娃瓦袜"), ("en", "嗯恩"),
    ("ha", "哈"), ("tai", "太台抬态"), ("hao", "好号毫耗"), ("bu", "不步布部补"),
    ("shi", "是事时实十使试识石市适室"), ("zai", "在再载"), ("you", "有又由右游友邮"),
    ("mei", "没每美妹眉煤"), ("dou", "都斗豆逗"), ("hai", "还海害孩"), ("jiu", "就酒久九救旧"),
    ("shuo", "说"), ("xiang", "想向像象香响箱项享"), ("jue", "觉绝决"), ("ying", "应影硬迎"),
    ("gai", "该改盖概"), ("ke", "可刻客课渴克科"), ("neng", "能"), ("hui", "回会灰挥毁"),
    ("yao", "要药咬腰邀"), ("qu", "去取趣区曲"), ("lai", "来"), ("zou", "走"),
    ("pao", "跑泡炮"), ("kan", "看砍"), ("ting", "听停厅挺"), ("chi", "吃迟池持"),
    ("he", "喝和合何河盒核"), ("shui", "水睡谁税"), ("jiao", "叫觉教交较脚角"),
    ("wan", "玩完晚碗万弯"), ("duan", "断端短段"), ("dian", "点电店垫典"),
    ("nao", "脑闹恼"), ("bei", "杯被背北倍备辈"), ("da", "大打答搭达"),
    ("xiao", "小笑校消"), ("duo", "多躲"), ("shao", "少烧稍"), ("kuai", "快块筷"),
    ("man", "慢满漫"), ("zao", "早"), ("wu", "午五无物误屋舞"), ("zhong", "中重种钟终"),
    ("jin", "今近进金紧禁"), ("ming", "明名命"), ("tian", "天甜添田"), ("zuo", "昨做作坐座左"),
    ("gang", "刚钢港"), ("cai", "才菜猜财"), ("xian", "先现线险显"), ("zheng", "正整症"),
    ("gen", "跟根"), ("bie", "别"), ("dui", "对队"), ("cuo", "错措"),
    ("fan", "饭反翻烦犯返"), ("tang", "汤烫糖躺堂"), ("guo", "锅"),
    ("shou", "手收受瘦守首"), ("jiao", "脚"), ("yan", "眼盐言严研演"), ("lian", "脸连练联"),
    ("xin", "心新信辛"), ("qing", "情清请轻青"), ("gao", "高告搞糕"), ("xing", "行醒兴星形性姓"),
    ("le", "了"), ("lei", "累类泪"), ("kun", "困"), ("e", "饿恶额"),
    ("leng", "冷"), ("re", "热"), ("teng", "疼腾"), ("tong", "痛通同"),
    ("pa", "怕爬趴"), ("xi", "喜洗细戏息吸系西"), ("huan", "欢换还环"),
    ("nan", "难男南"), ("chu", "出除厨处"), ("jin", "进"), ("wen", "问闻温稳文"),
    ("ti", "提题体替踢"), ("wang", "忘望往网王"), ("ji", "记几急机鸡挤寄极及级集"),
    ("zhao", "找着照招"), ("dao", "到道倒刀岛"), ("gei", "给"), ("rang", "让"),
    ("ba", "把"), ("bei", "被"), ("cong", "从"), ("dao", "到"),
    ("du", "读度肚堵赌"), ("xie", "写些鞋谢歇血"), ("hua", "话画花滑化划"),
    ("zi", "字自子紫"), ("pin", "拼品"), ("chong", "重冲充虫"), ("fa", "发法罚"),
    ("che", "撤车扯"), ("song", "送松"), ("deng", "等灯瞪登"), ("xia", "下夏吓"),
    ("shang", "上商伤尚"), ("li", "里理力离礼立"), ("wai", "外"), ("bian", "边变便遍编辨"),
    ("qian", "前钱千浅欠签"), ("pang", "旁胖"), ("zhuo", "桌捉着"), ("yi", "椅"),
    ("chuang", "床窗闯创"), ("men", "门"), ("jia", "家加假价架驾"), ("qun", "群裙"),
    ("si", "死四丝私思司撕"), ("liao", "聊料了"), ("huo", "或活火货伙"), ("zhe", "者这"),
    ("dan", "但"), ("zhi", "知只之直指纸止支值"), ("dao", "道"), ("dong", "东懂动冻洞"),
    ("xi", "西"), ("wu", "物"), ("shi", "事"), ("guai", "怪乖拐"),
    ("qi", "气起期奇骑器弃"), ("ba", "把"), ("peng", "碰棚朋"), ("sa", "撒洒"),
    ("lou", "漏楼"), ("zang", "脏葬藏"), ("huai", "坏怀"), ("lan", "懒蓝烂篮拦"),
    ("mang", "忙盲茫"), ("luan", "乱"), ("chou", "抽丑愁臭"), ("sha", "啥"),
    ("gou", "够狗沟购构"), ("mao", "猫冒毛帽"), ("zhu", "煮主住注助猪"), ("chao", "炒吵超潮"),
    ("ka", "卡咖"), ("cha", "查茶差插擦"), ("sou", "搜"), ("pai", "拍排牌派"),
    ("zhao", "照"), ("sheng", "生声省剩胜升"), ("bing", "病冰并饼"), ("sha", "傻"),
    ("feng", "风疯封峰缝"), ("yu", "雨鱼语遇与于育余预"), ("xue", "雪学"), ("tian", "天"),
    ("bang", "帮绑棒傍"), ("ma", "吗嘛妈马骂码麻"), ("ne", "呢"), ("hei", "黑嘿"),
    ("hong", "红烘哄轰"), ("bai", "白摆百败拜"), ("lv", "绿"), ("huang", "黄慌晃皇"),
    ("qing", "请"), ("xie", "谢"), ("duan", "断"), ("dian", "电"),
    ("kong", "空控恐"), ("man", "慢"), ("jiu", "救"), ("ming", "命"),
    ("wei", "喂"), ("ai", "哎爱矮挨"), ("o", "哦"), ("yo", "哟"),
    ("hei", "嘿"), ("keng", "坑"), ("pian", "骗片偏"), ("zha", "炸扎"),
    ("wan", "完"), ("dan", "蛋"), ("liang", "凉量两亮谅晾"), ("gan", "干敢赶感"),
    ("shi", "湿"), ("mo", "摸抹墨没"), ("ca", "擦"), ("chui", "吹垂"),
    ("shao", "烧"), ("hu", "糊呼虎互户护"), ("yan", "烟"), ("wei", "味"),
    ("ku", "苦哭库裤"), ("xian", "咸"), ("suan", "算酸"), ("la", "辣拉啦"),
    ("tian", "甜"), ("bao", "包抱保报爆饱薄"), ("diu", "丢"), ("diao", "掉调钓"),
    ("sui", "碎"), ("za", "砸杂"), ("shu", "输书数熟鼠叔树"), ("ying", "赢硬"),
    ("du", "赌"), ("pe", "赔"), ("pei", "赔陪配"), ("huan", "还"),
    ("qian", "钱"), ("kuai", "块"), ("mao", "毛"), ("fen", "分粉份奋"),
    ("miao", "秒妙描"), ("zhong", "钟"), ("xiao", "小"), ("shi", "时"),
    ("jin", "今"), ("ming", "明"), ("zuo", "昨"), ("zao", "早"),
    ("wan", "晚"), ("ye", "也夜爷业叶页"), ("gong", "工公功共供"), ("zuo", "作"),
    ("ke", "课"), ("xue", "学"), ("lao", "老劳捞"), ("shi", "师"),
    ("tong", "同"), ("xue", "学"), ("peng", "朋"), ("you", "友"),
    ("ge", "个各哥歌割搁"), ("tiao", "条跳挑"), ("zhang", "张长账涨掌"), ("ju", "句局举聚拒具"),
    ("ci", "次词刺辞此"), ("jian", "见件间建健肩剪捡减"), ("cheng", "成城程承乘称诚"),
    ("gong", "功"), ("bai", "败"), ("ren", "人认忍任"), ("ji", "己"),
    ("qing", "清"), ("chu", "楚"), ("ming", "明"), ("bai", "白"),
    ("ta", "踏"), ("ma", "嘛"), ("de", "的"), ("ye", "也"),
    ("zui", "最嘴醉罪"), ("jiao", "角"), ("lian", "脸"), ("yan", "眼"),
    ("bi", "比笔闭鼻避必毕"), ("chuan", "穿传船串喘"), ("dai", "带戴呆代待袋"),
    ("na", "拿"), ("fang", "放房方防访芳"), ("zou", "走"), ("ting", "停"),
    ("deng", "等"), ("dao", "到"), ("le", "了"), ("ba", "吧"),
    ("jing", "劲静净境镜经精"), ("gan", "感干敢赶"), ("cuo", "错措"), ("zheng", "正整"),
)

COMMON_PINYIN: dict[str, str] = {}
for _py, _chars in _PINYIN_GROUPS:
    for _ch in _chars:
        COMMON_PINYIN.setdefault(_ch, _py)

_SERIOUS_MARKERS: tuple[str, ...] = (
    "难过", "别哭", "不哭", "抱抱你", "辛苦了", "别伤心", "对不起", "出事", "节哀", "撑不住",
)

_CONJUNCTION_SPLIT_RE = re.compile(r"(把|给|去|就|但|然后|结果|突然|刚才|结果|其实|不过)")


@dataclass
class QuirkEdit:
    """单次活人手滑改动描述（供引擎与发送层执行撤回/补发/分段）。"""

    index: int
    kind: str  # "typo" | "pinyin" | "split_half"
    original: str
    sent_text: str
    followup_text: str = ""
    resolution: str = "followup"  # "followup" | "recall_resend" | "ignore" | "split"
    delay_seconds: float = 1.6


def _is_liveliness_eligible(text: str, *, min_length: int) -> bool:
    clean = str(text or "").strip()
    if not _is_eligible_text(clean, min_length=min_length):
        return False
    if "@" in clean or "\n" in clean:
        return False
    if any(marker in clean for marker in _SERIOUS_MARKERS):
        return False
    return True


def inject_pinyin_slip(
    text: str,
    *,
    min_length: int = 8,
    rng: random.Random | None = None,
) -> tuple[str, str] | None:
    """模拟打字没选词直接回车：只把整句最末尾 2~4 个连续汉字变成拼音（绝不在句中变拼音后又恢复汉字）。"""

    clean = str(text or "").strip()
    if not _is_liveliness_eligible(clean, min_length=min_length):
        return None
    protected = _protected_indices(clean)
    picker = rng if rng is not None else random
    # 跳过句末纯标点/空白，定位整句最后一个有效汉字的结束位置
    tail_end = len(clean)
    while tail_end > 0 and clean[tail_end - 1] in "。！？!?~～…，,、. ":
        tail_end -= 1
    if tail_end < 3:
        return None
    # 仅允许从句尾向前截取 2~4 个连续汉字，且不跨过空格/标点、不截掉整句开头
    spans: list[tuple[int, int]] = []
    for length in (2, 3, 4):
        start = tail_end - length
        if start < max(2, tail_end // 3):
            continue
        if any(idx in protected for idx in range(start, tail_end)):
            continue
        segment = clean[start:tail_end]
        if all(ch in COMMON_PINYIN for ch in segment):
            spans.append((start, tail_end))
    if not spans:
        return None
    start, end = picker.choice(spans)
    segment = clean[start:end]
    mode = picker.random()
    parts: list[str] = []
    for idx, ch in enumerate(segment):
        py = COMMON_PINYIN[ch]
        if mode < 0.45:
            parts.append(py)
        elif mode < 0.80:
            parts.append(py if idx < len(segment) - 1 else py[0])
        else:
            parts.append(py[0] if idx > 0 else py)
    pinyin_chunk = "".join(parts)
    if not pinyin_chunk or len(pinyin_chunk) < 2:
        return None
    # 误触回车直接发送时，拼音即为整条消息的末尾（不保留未打出的句末标点）
    quirked = clean[:start] + pinyin_chunk
    fix_segment = clean[start:]
    return quirked, fix_segment


def split_half_message(
    text: str,
    *,
    min_length: int = 12,
    rng: random.Random | None = None,
) -> tuple[str, str] | None:
    """模拟手快先按了发送，把较长一句从自然语义断点劈成两半连发。"""

    clean = str(text or "").strip()
    if not _is_liveliness_eligible(clean, min_length=min_length):
        return None
    protected = _protected_indices(clean)
    n = len(clean)
    lo = max(4, n // 3)
    hi = min(n - 4, (2 * n) // 3)
    if lo > hi:
        return None
    candidates: list[int] = []
    for match in _CONJUNCTION_SPLIT_RE.finditer(clean):
        pos = match.start()
        if lo <= pos <= hi and pos not in protected and (pos - 1) not in protected:
            candidates.append(pos)
    if not candidates:
        for pos in range(lo, hi + 1):
            if pos in protected or (pos - 1) in protected:
                continue
            if "\u4e00" <= clean[pos - 1] <= "\u9fff" and "\u4e00" <= clean[pos] <= "\u9fff":
                candidates.append(pos)
    if not candidates:
        return None
    picker = rng if rng is not None else random
    cut = picker.choice(candidates)
    first = clean[:cut].strip()
    second = clean[cut:].strip()
    if len(first) < 3 or len(second) < 3:
        return None
    return first, second


def apply_liveliness_quirks(
    messages: Iterable[str],
    *,
    enabled: bool = True,
    probability: float = 0.04,
    min_length: int = 6,
    max_per_conversation: int = 1,
    typo_enabled: bool = True,
    pinyin_enabled: bool = True,
    split_enabled: bool = True,
    allow_recall: bool = True,
    valence: float = 0.0,
    rng: random.Random | None = None,
) -> tuple[list[str], list[QuirkEdit]]:
    """在一轮回复里按概率注入 1 次活人打字手滑（错字 / 拼音误触 / 劈半句）。

    不含任何中英/符号手滑；遇到 URL、代码、@ 提及、低效价严肃安慰话术时自动跳过。
    """

    items = [str(m).strip() for m in messages if str(m).strip()]
    if not enabled or not items or int(max_per_conversation or 0) <= 0:
        return items, []
    if float(valence or 0.0) <= -0.35:
        return items, []
    if any(any(marker in line for marker in _SERIOUS_MARKERS) for line in items):
        return items, []
    prob = max(0.0, min(1.0, float(probability or 0.0)))
    if prob <= 0.0:
        return items, []
    picker = rng if rng is not None else random
    if picker.random() >= prob:
        return items, []

    eligible = [
        idx
        for idx, line in enumerate(items)
        if _is_liveliness_eligible(line, min_length=min_length)
    ]
    if not eligible:
        return items, []

    chosen = picker.choice(eligible)
    orig = items[chosen]
    candidates: list[tuple[str, tuple[str, str]]] = []
    if typo_enabled:
        hit = inject_typo(orig, min_length=min_length, rng=picker)
        if hit is not None:
            candidates.append(("typo", hit))
    if pinyin_enabled:
        hit = inject_pinyin_slip(orig, min_length=max(min_length, 8), rng=picker)
        if hit is not None:
            candidates.append(("pinyin", hit))
    if split_enabled:
        hit = split_half_message(orig, min_length=max(min_length, 12), rng=picker)
        if hit is not None:
            candidates.append(("split_half", hit))
    if not candidates:
        return items, []

    # 权重：typo ~45%, pinyin ~35%, split_half ~20%
    weights = {"typo": 0.45, "pinyin": 0.35, "split_half": 0.20}
    total_w = sum(weights[k] for k, _ in candidates)
    roll = picker.random() * total_w
    acc = 0.0
    picked_kind, picked_pair = candidates[-1]
    for k, pair in candidates:
        acc += weights[k]
        if roll <= acc:
            picked_kind, picked_pair = k, pair
            break

    out = list(items)
    if picked_kind == "split_half":
        first, second = picked_pair
        out[chosen] = first
        out.insert(chosen + 1, second)
        edit = QuirkEdit(
            index=chosen,
            kind="split_half",
            original=orig,
            sent_text=first,
            followup_text=second,
            resolution="split",
            delay_seconds=round(picker.uniform(1.3, 2.0), 2),
        )
        return out, [edit]

    sent_text, fix_part = picked_pair
    delay = round(picker.uniform(1.5, 2.8), 2)
    r = picker.random()
    if picked_kind == "pinyin":
        # 拼音手滑绝不装死不改：能撤回时 65% 撤回重发，否则补字
        if allow_recall and r < 0.65:
            resolution = "recall_resend"
            followup = ""
        else:
            resolution = "followup"
            followup = fix_part
    else:
        # 错字：能撤回时 40% 撤回重发、45% 补正字、15% 懒得改
        if allow_recall and r < 0.40:
            resolution = "recall_resend"
            followup = ""
        elif r < 0.85:
            resolution = "followup"
            followup = fix_part
        else:
            resolution = "ignore"
            followup = ""

    if resolution == "followup":
        out[chosen] = sent_text
        out.insert(chosen + 1, followup)
    elif resolution == "ignore":
        out[chosen] = sent_text
    # recall_resend 时 out[chosen] 保持原句（给聊天历史留干净正文），发送端通过 recall_quirks 替换发出

    edit = QuirkEdit(
        index=chosen,
        kind=picked_kind,
        original=orig,
        sent_text=sent_text,
        followup_text=followup or fix_part,
        resolution=resolution,
        delay_seconds=delay,
    )
    return out, [edit]
