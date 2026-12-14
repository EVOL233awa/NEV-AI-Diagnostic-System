"""症状分流（triage）：在任何模型调用之前识别紧急风险并给出安全提示。

纯规则、无副作用、不依赖数据库：同一套规则与样例同时服务后端（send/answers 拦截）
与前端（建会话前本地判断），保证两端结论一致。中国大陆演示场景下只做纯文字提示，
不自动拨号、定位或派车；未命中不代表安全——这是分流不是诊断。

分级：
- emergency：当前正在发生的危险（现在/正在/还在 + 起火/冒烟/漏电/刹车失灵…）。
- clarify：语境不清——历史提及（昨天/以前…）或不确定（好像/会不会/不确定…），
  先暂停常规问诊并请车主确认当前是否安全。
- normal：无危险描述，或明确否定/更正（没有冒烟、不是的…），照常进入诊断。

否定与不确定的区分：`有没有` / `是不是` / `会不会` / `不知道` 里的「没/不」不是否定，
必须先剔除这些短语再判断否定，否则「不知道有没有冒烟」会被误判为安全。
"""
from __future__ import annotations

import json
import re
from dataclasses import asdict, dataclass, field
from functools import lru_cache
from pathlib import Path

# 危险词 -> 类别（同一词可命中多类别时以先声明者为准；覆盖常见火/烟/电/热/制动/碰撞）
DANGER_TERMS: dict[str, str] = {
    # 起火 / 燃烧 / 冒烟 / 焦糊
    "起火": "fire",
    "着火": "fire",
    "冒火": "fire",
    "明火": "fire",
    "火苗": "fire",
    "燃烧": "fire",
    "自燃": "fire",
    "烧起来": "fire",
    "冒烟": "smoke",
    "冒白烟": "smoke",
    "冒黑烟": "smoke",
    "浓烟": "smoke",
    "烟雾": "smoke",
    "烟味": "smoke",
    "焦糊": "smoke",
    "焦味": "smoke",
    "烧焦": "smoke",
    "烧糊": "smoke",
    # 爆燃 / 热失控
    "爆炸": "explosion",
    "爆燃": "explosion",
    "热失控": "explosion",
    "爆裂": "explosion",
    # 电池异常
    "鼓包": "battery",
    "膨胀": "battery",
    # 过热
    "发烫": "overheat",
    "烫手": "overheat",
    "过热": "overheat",
    "冒热气": "overheat",
    "温度过高": "overheat",
    "很烫": "overheat",
    "好烫": "overheat",
    "太烫": "overheat",
    "特别烫": "overheat",
    # 漏电 / 触电
    "漏电": "electric",
    "触电": "electric",
    "麻电": "electric",
    "电击": "electric",
    # 制动异常
    "刹车失灵": "brake",
    "刹车失效": "brake",
    "刹不住": "brake",
    "刹车踩不动": "brake",
    "刹车抱死": "brake",
    "制动失灵": "brake",
    # 转向 / 动力失控
    "方向盘锁死": "control",
    "转向失灵": "control",
    "锁死": "control",
    "失去动力": "control",
    "动力中断": "control",
    # 碰撞事故
    "撞车": "collision",
    "碰撞": "collision",
    "翻车": "collision",
    "追尾": "collision",
    "气囊弹出": "collision",
}

# 否定线索（真正表示「没有发生」）；用正则要求否定词贴着危险词（中间只允许少量虚词），
# 避免「不断冒烟」「无线充电时冒烟」这类把「不/无」误当否定。
_NEG_PATTERN = re.compile(
    r"(?:没有|并没有|并没|没再|不再|不曾|从未|不是|并非|不会|不存在|未|没|不|无)"
    r"(?:再|会|是|有|能|太|了|的|任何|明显|出现|发现|闻到|看到|见|怎么)*$"
)
# 不确定性短语：判定否定前先剔除（这些短语里的「没/不」不是否定）
_UNCERTAIN_PHRASES: tuple[str, ...] = (
    "不知道", "不确定", "不清楚", "不明白", "有没有", "有无", "是否", "是不是",
    "会不会", "能不能",
)
# 当前 / 正在发生的线索
_CURRENT_CUES: tuple[str, ...] = (
    "现在", "正在", "此刻", "目前", "当下", "此时", "刚刚", "刚才", "还在", "仍然",
    "仍", "一直", "继续", "越来越", "刚",
)
# 历史 / 过去线索
_HISTORY_CUES: tuple[str, ...] = (
    "昨天", "前天", "之前", "以前", "上次", "上回", "上星期", "上个月", "去年",
    "曾经", "早些时候", "早前", "历史上", "一度", "那会儿", "那次", "过往", "很久前",
)
# 不确定线索
_UNCERTAIN_CUES: tuple[str, ...] = (
    "好像", "似乎", "可能", "也许", "不确定", "不知道", "会不会", "是不是", "有点",
    "疑似", "感觉", "估计", "怕是", "担心", "会不会",
)
# 更正 / 收回线索
_CORRECTION_CUES: tuple[str, ...] = (
    "说错", "说反", "更正", "收回", "不是这个", "不是的", "搞错", "看错", "其实是",
    "说的不对", "改口",
)

# 每个类别给一句面向车主的可读标签
CATEGORY_LABEL: dict[str, str] = {
    "fire": "起火",
    "smoke": "冒烟 / 焦糊",
    "explosion": "爆燃 / 热失控",
    "battery": "电池异常",
    "overheat": "过热发烫",
    "electric": "漏电触电",
    "brake": "制动异常",
    "control": "转向 / 动力失控",
    "collision": "碰撞事故",
    "normal": "安全风险",
}

# 中国大陆演示：纯文字展示，不拨号定位
SAFETY_PHONES: list[dict[str, str]] = [
    {"label": "火警 / 消防救援", "number": "119"},
    {"label": "急救", "number": "120"},
]

# 分类别给出的处置要点（仅在 emergency 时展示）
_CATEGORY_ADVICE: dict[str, list[str]] = {
    "fire": [
        "立即远离车辆并撤离到上风向安全区域，不要靠近或再次上车。",
        "立即停止充电并断开电源，不要触碰可能带电的部件。",
        "如有人受伤或被困，优先拨打 120 急救。",
        "切勿冒险扑救动力电池火灾，交由专业人员处置。",
    ],
    "smoke": [
        "立即远离车辆并撤离到上风向安全区域。",
        "停止充电与使用，不要打开或触碰电池舱盖。",
        "如有人不适或受伤，优先拨打 120 急救。",
    ],
    "explosion": [
        "立即撤离到尽可能远的安全区域，远离车辆与充电设备。",
        "不要靠近观察，防止二次爆燃或热失控。",
        "如有人受伤，优先拨打 120 急救。",
    ],
    "battery": [
        "立即停止充电与行驶，人员撤离到安全区域。",
        "不要挤压、移动或自行拆检电池包。",
        "如出现冒烟、焦糊味或异响，按起火风险处理并拨打 119。",
    ],
    "overheat": [
        "立即停止充电，将车停到通风安全处并远离。",
        "不要继续行驶或触碰高温部件，防止烫伤。",
        "如伴随冒烟或焦糊味，按起火风险处理并拨打 119。",
    ],
    "electric": [
        "立即远离车辆与充电设备，不要触碰金属部件。",
        "如已触电，先切断电源再施救，避免连带触电。",
        "如有人员受伤，优先拨打 120 急救。",
    ],
    "brake": [
        "立即开启危险报警闪光灯，尽量在安全位置靠边停车。",
        "不要在危险路段继续行驶或强行制动，保持方向稳定。",
        "人员撤离到护栏外等安全区域后联系救援，必要时拨打 120。",
    ],
    "control": [
        "保持冷静，尽量在安全位置平稳停车，开启危险报警闪光灯。",
        "不要猛打方向或急加速，人员撤离到护栏外等安全区域。",
        "联系专业救援，必要时拨打 120。",
    ],
    "collision": [
        "立即确认车上人员受伤情况，必要时拨打 120。",
        "打开危险报警闪光灯，人员撤离到护栏外安全区域，远离车辆防止二次事故。",
        "不要随意移动伤员或车辆，等待专业救援。",
    ],
    "normal": [
        "立即确保人员安全，远离车辆。",
        "必要时拨打 119 火警或 120 急救。",
        "在安全后联系专业救援，不要自行拆检高压部件。",
    ],
}

_CLARIFY_ADVICE: list[str] = [
    "现在车辆是否正在冒烟、起火，或闻到焦糊味？",
    "车上人员是否已经撤离到安全区域？",
    "如果不确定，请按最坏情况处理，先远离车辆再说。",
]


@dataclass(frozen=True)
class TriageResult:
    level: str  # emergency / clarify / normal
    category: str
    title: str
    message: str
    advice: list[str] = field(default_factory=list)
    phones: list[dict[str, str]] = field(default_factory=list)
    reason: str = "none"  # current / history / uncertain / negation / correction / none
    matched: list[str] = field(default_factory=list)
    is_correction: bool = False

    def to_dict(self) -> dict:
        return asdict(self)


def _hit(text: str, cues: tuple[str, ...]) -> bool:
    return any(cue in text for cue in cues)


def _find_positions(text: str, term: str) -> list[int]:
    positions: list[int] = []
    start = 0
    while True:
        idx = text.find(term, start)
        if idx < 0:
            break
        positions.append(idx)
        start = idx + len(term)
    return positions


def _is_negated(text: str, pos: int, window: int = 8) -> bool:
    """判断 pos 处的危险词是否被前置否定。先剔除不确定短语里的「没/不」。"""
    pre = text[max(0, pos - window):pos]
    for phrase in _UNCERTAIN_PHRASES:
        pre = pre.replace(phrase, "")
    return _NEG_PATTERN.search(pre) is not None


def _notice(level: str, category: str) -> tuple[str, str, list[str], list[dict[str, str]]]:
    label = CATEGORY_LABEL.get(category, CATEGORY_LABEL["normal"])
    if level == "emergency":
        title = "检测到可能的紧急安全风险"
        message = f"检测到可能涉及「{label}」的紧急情况。请先暂停常规问诊，优先确保人身安全。"
        advice = list(_CATEGORY_ADVICE.get(category, _CATEGORY_ADVICE["normal"]))
        return title, message, advice, list(SAFETY_PHONES)
    if level == "clarify":
        title = "请先确认是否存在紧急风险"
        message = f"关于「{label}」的情况还需要确认：目前是否存在正在发生的危险？"
        return title, message, list(_CLARIFY_ADVICE), []
    return "", "", [], []


def danger_category(text: str | None) -> str | None:
    """返回文本中出现的第一个危险类别（不做否定判断），供续答按问题语境判断。"""
    t = text or ""
    for term, cat in DANGER_TERMS.items():
        if term in t:
            return cat
    return None


def emergency_for(category: str) -> TriageResult:
    title, message, advice, phones = _notice("emergency", category)
    return TriageResult(
        level="emergency", category=category, title=title, message=message,
        advice=advice, phones=phones, reason="current", matched=[],
    )


def clarify_for(category: str, reason: str = "uncertain") -> TriageResult:
    title, message, advice, phones = _notice("clarify", category)
    return TriageResult(
        level="clarify", category=category, title=title, message=message,
        advice=advice, phones=phones, reason=reason, matched=[],
    )


def unresolved(category: str) -> TriageResult:
    """此前紧急提示尚未被明确否定/更正时，继续暂停并请车主确认安全。"""
    return TriageResult(
        level="clarify",
        category=category,
        title="此前的紧急提示尚未确认解除",
        message="之前的紧急安全提示还没有确认解除。请先确认现场是否已经安全，再继续诊断。",
        advice=[
            "现场是否已经确认没有冒烟、起火或焦糊气味？",
            "车上人员是否已经撤离到安全区域？",
            "如仍存在任何危险，请先拨打 119 或 120，不要继续行驶或充电。",
        ],
        phones=[],
        reason="unresolved",
    )


def assess(text: str | None) -> TriageResult:
    """对单条车主输入做分流。纯函数，便于前后端共用与单元测试。"""
    t = (text or "").strip()
    if not t:
        return TriageResult(level="normal", category="normal", title="", message="", reason="none")

    occurrences: list[tuple[str, int, str]] = []
    for term, cat in DANGER_TERMS.items():
        for pos in _find_positions(t, term):
            occurrences.append((term, pos, cat))

    active = [(term, pos, cat) for (term, pos, cat) in occurrences if not _is_negated(t, pos)]
    is_correction = _hit(t, _CORRECTION_CUES)

    if not active:
        title, message, advice, phones = _notice("normal", "normal")
        return TriageResult(
            level="normal", category="normal", title=title, message=message,
            advice=advice, phones=phones,
            reason="correction" if is_correction else ("negation" if occurrences else "none"),
            matched=[term for term, _pos, _cat in occurrences],
            is_correction=is_correction,
        )

    # 取第一个仍成立的类别作为主类别
    category = active[0][2]
    matched = sorted({term for term, _pos, _cat in active})

    if _hit(t, _CURRENT_CUES):
        level, reason = "emergency", "current"
    elif _hit(t, _UNCERTAIN_CUES):
        level, reason = "clarify", "uncertain"
    elif _hit(t, _HISTORY_CUES):
        level, reason = "clarify", "history"
    else:
        level, reason = "emergency", "current"

    title, message, advice, phones = _notice(level, category)
    return TriageResult(
        level=level, category=category, title=title, message=message, advice=advice,
        phones=phones, reason=reason, matched=matched, is_correction=is_correction,
    )


SAMPLES_PATH = Path(__file__).with_name("triage_samples.json")


@lru_cache(maxsize=1)
def load_samples() -> list[dict]:
    """加载分流样例（前后端共用的验收语料）。"""
    with SAMPLES_PATH.open("r", encoding="utf-8") as fh:
        data = json.load(fh)
    if not isinstance(data, list):
        raise ValueError("triage_samples.json 必须是数组")
    return data
