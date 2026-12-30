"""Bounded intent and slot extraction for itinerary conversations.

This parser deliberately covers a small, auditable command set. Unknown or
ambiguous utterances remain research questions instead of causing writes.
"""
from __future__ import annotations

import re

_CN = {"一": 1, "二": 2, "三": 3, "四": 4, "五": 5, "六": 6, "七": 7, "八": 8, "九": 9, "十": 10}


def _number(raw: str) -> int | None:
    if raw.isdigit():
        return int(raw)
    if raw == "两":
        return 2
    if "十" in raw:
        tens, _, units = raw.partition("十")
        return _CN.get(tens, 1) * 10 + _CN.get(units, 0)
    return _CN.get(raw)


def daily_attraction_target(content: str | None, travel_days: int | None = None) -> int | None:
    """Extract only an explicit exact daily count within the 20-activity bound."""
    text = re.sub(r"\s+", "", content or "")
    if re.search(r"第[0-9一二两三四五六七八九十]+天[^，,。；;！？!?]*[0-9一二两三四五六七八九十]+(?:个|处)[^0-9一二两三四五六七八九十或及和与，,。；;！？!?]{0,20}?景点", text):
        return None
    clauses = re.split(r"[，,。；;！？!?]", text)
    values = []
    number = r"(?:[0-9]{1,2}|[一二三四五六七八九]?十[一二三四五六七八九]?|[一二两三四五六七八九])"
    # A count without a day qualifier is unambiguous only for a one-day trip.
    scope = r"(?:每天|每日|当天|当日)"
    if travel_days == 1:
        scope = r"(?:(?:每天|每日|当天|当日)|(?:只|仅)(?:安排|游览|参观|去))"
    counted = number + r"(?:个|处)[^0-9一二两三四五六七八九十或及和与，,。；;！？!?]{0,20}?景点"
    for clause in clauses:
        if not re.search(scope, clause) or "景点" not in clause:
            continue
        if re.search(r"不要|不必|不用|不能|不想|不需要|不要求|不一定|无需|无须|别|最多|至少|不超过|不少于|以上|以下|以内|左右|大约|约|[到至~～-]", clause):
            return None
        if len(re.findall(counted, clause)) != 1:
            return None
        matches = list(re.finditer(scope + r"(?:恰好|正好|安排|游览|参观|去|只|各|要|有)*?(" + number + r")(?:个|处)[^0-9一二两三四五六七八九十或及和与，,。；;！？!?]{0,20}?景点", clause))
        if len(matches) != 1:
            return None
        value = _number(matches[0].group(1))
        if value is None or not 1 <= value <= 20:
            return None
        values.append(value)
    return values[0] if values and len(set(values)) == 1 else None


def attraction_reduction(content: str) -> int | None:
    """Recognize an explicit count; vague pacing requests stay with the planner."""
    text = re.sub(r"\s+", "", content)
    matches = list(re.finditer(r"(?<![至最不])(?:减少|少安排|少去|去掉|删掉|删除|少)([1-9][0-9]?|[一二两三四五六七八九十])(?:个|处)?景点", text))
    if len(matches) != 1:
        return None
    match = matches[0]
    if re.search(r"(?:不要|不用|不必|不能|不可|别)(?:再)?$", text[:match.start()]):
        return None
    raw = match.group(1)
    return _number(raw)


def named_attraction_preference(content: str | None) -> str | None:
    """Recognize one explicitly preferred name; the map provider resolves its identity."""
    clauses = re.split(r"[，,。；;！？!?\n]", content or "")
    names = set()
    for clause in clauses:
        match = re.fullmatch(r'(?:希望|想|有时间(?:的话)?)?\s*(?:优先|首选)\s*'
                             r'(?:(?:去|游览|参观|安排)\s*)?[“「《"]?([\w·\-（）() ]{2,64})[”」》"]?',
                             clause.strip())
        if match:
            names.add(match.group(1).strip())
    if len(names) != 1:
        return None
    name = names.pop()
    if len(name) < 2 or re.search(r"或者|以及|附近|周边|而不是", name):
        return None
    exclusion = r'(?:但(?:是)?)?\s*(?:不去|不想|不要|避开|别)\s*(?:去|游览|参观|安排)?\s*[“「《"]?'
    return None if any(re.fullmatch(exclusion + re.escape(name) + r'[”」》"]?', c.strip()) for c in clauses) else name


def _day_index(text: str) -> int | None:
    match = re.search(r"第\s*([0-9]{1,2}|[一二三四五六七八九十]{1,3})\s*天", text)
    if not match:
        return None
    raw = match.group(1)
    if raw.isdigit():
        value = int(raw)
    elif "十" in raw:
        tens, _, units = raw.partition("十")
        value = _CN.get(tens, 1) * 10 + _CN.get(units, 0)
    else:
        value = _CN.get(raw)
    return value - 1 if value and value > 0 else None


_MEAL_CHOICES = r"火锅|小吃|烤鸭|烤肉|海鲜|早茶|川菜|素食|本地菜|当地美食"
_MEAL_NEGATION = r"(?:不|别|不要|不用|不想|不必|无需)(?:再)?"
_MEAL_REQUEST = re.compile(rf"(?:增加|加入|安排|想吃|去吃|加)(?:一顿|一家|个|点)?({_MEAL_CHOICES})")


def mentions_meal_choice(instruction: str) -> bool:
    """Also invalidate drafts where a negated choice used to be treated as positive."""
    return bool(_MEAL_REQUEST.search(re.sub(r"\s+", "", instruction)))


def revised_meal_preferences(previous: list[str], meal: str | None, instruction: str) -> list[str]:
    """Replace only standalone food tags. Preserve dietary restrictions and other preferences."""
    if not meal:
        declined = {m.group(1) for m in _MEAL_REQUEST.finditer(re.sub(r"\s+", "", instruction))}
        return [tag for tag in previous if tag.removesuffix("餐厅").strip() not in declined]
    kept = [tag for tag in previous if not re.fullmatch(
        rf"(?:(?:{_MEAL_CHOICES}|美食)(?:\s*餐厅)?|餐厅)", tag.strip())]
    # Without an old tag to replace the hint travels separately in the prompt.
    return [*kept, f"{meal} 餐厅"] if len(kept) < len(previous) else kept


def revision_preferences(text: str) -> dict[str, object]:
    """Only controlled vocabulary may influence a map query or planner hints."""
    text = re.sub(r"\s+", "", text)
    patch: dict[str, object] = {}
    if re.search(r"轻松|少走|别太累|不要太累|别太赶|慢一点", text):
        patch["pace"] = "relaxed"
    for meal in _MEAL_REQUEST.finditer(text):
        if re.search(rf"{_MEAL_NEGATION}$", text[:meal.start()]):
            if patch.get("meal_keyword") == meal.group(1):
                del patch["meal_keyword"]
            continue
        patch["meal_keyword"] = meal.group(1)
    if not re.search(r"(?:不要|别|不必|不用|不想|不)(?:再)?(?:更换|换|改|替换)", text) and re.search(
        r"(?:换|改)(?:一家|个|一下)?(?:酒店|住宿)|(?:酒店|住宿)(?:给我|帮我)?(?:换|改成|更换|替换)", text
    ):
        patch["replace_hotel"] = True
    return patch


def classify_assistant_intent(content: str, travel_days: int) -> dict:
    text = re.sub(r"\s+", "", content or "")
    day_index = _day_index(text)
    patch = revision_preferences(text)
    inquiry_text = text
    if "meal_keyword" in patch and not re.search(r"[?？]", text):
        # Only a final explicit replacement can override the earlier negation.
        inquiry_text = re.sub(
            rf"{_MEAL_NEGATION}{_MEAL_REQUEST.pattern}(?=[，,；;](?:改为|改成)?{_MEAL_REQUEST.pattern}[。！!]?$)",
            "", text)
    inquiry = re.search(
        r"只(?:是)?(?:想)?(?:问|了解|查询|咨询)|(?:别|不(?:要|用|想|必)?|无需|取消)(?:再)?(?:改|调|换|更换|替换|加|删|安排|吃|去吃|想吃)"
        r"|怎么|怎样|如何|为什么|是否|哪[里家个儿]|有什么|推荐|几点|多少钱|需要预约|附近有|吗[？?]?$", inquiry_text)
    # A polite request can end in 吗. A question about feasibility or facts stays read-only.
    if inquiry and inquiry.group().startswith("吗") and re.search(r"(?:帮我|请|能不能)(?:加|改|调|换|安排)", text):
        inquiry = None
    hotel_read = "酒店" in text and any(word in text for word in ("推荐", "附近", "哪家", "怎么样"))
    revision = not inquiry and (bool(patch) or attraction_reduction(text) is not None or re.search(
        r"增加|加入|删除|去掉|替换|改排|调整|换成|不要去|多留(?:点|些|一点|一些)?时间(?:给|在)"
        r"|(?:加|添|插入)(?:一?[个处座家])?(?:公园|景点|博物馆|美术馆|展馆|餐厅|寺庙)", text))

    if hotel_read and not revision:
        return {"intent": "recommend_hotel", "operation": "read_only", "target_day": day_index,
                "missing_slots": [], "constraints_patch": {}, "confirmation_required": False,
                "reply": "我会基于当前行程和公开资料推荐附近酒店，不会直接修改住宿。"}
    if not revision:
        return {"intent": "research", "operation": "read_only", "target_day": day_index,
                "missing_slots": [], "constraints_patch": {}, "confirmation_required": False, "reply": ""}

    if day_index is None and travel_days == 1:
        day_index = 0
    if day_index is None:
        return {"intent": "revise_day", "operation": "propose_change", "target_day": None,
                "missing_slots": ["target_day"], "constraints_patch": {}, "confirmation_required": True,
                "reply": "你想调整第几天？请说“第1天”“第2天”等，我会只生成待确认方案。"}
    if day_index >= travel_days:
        return {"intent": "revise_day", "operation": "propose_change", "target_day": None,
                "missing_slots": ["target_day"], "constraints_patch": {}, "confirmation_required": True,
                "reply": f"当前行程只有{travel_days}天，请重新指定要调整的日期。"}

    return {"intent": "revise_day", "operation": "propose_change", "target_day": day_index,
            "missing_slots": [], "constraints_patch": patch, "confirmation_required": True,
            "reply": f"已识别为第{day_index + 1}天的局部调整，将生成待确认方案。"}
