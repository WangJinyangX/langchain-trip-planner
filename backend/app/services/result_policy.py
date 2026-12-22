"""One completion contract for generated, edited and revised itineraries."""
from .attraction_names import valid_attraction

POLICY = "reliability-v1"


def classify(plan, request, report):
    issues = []
    def add(code, scope, reason, action, blocking=True, retryable=False):
        issues.append(dict(code=code, scope=scope, reason=reason, action=action,
                           blocking=blocking, retryable=retryable))
    for warning in report.get("warnings", []):
        add("CONSTRAINT_UNSATISFIED", "plan", warning, "修改要求或调整行程后重新检查")
    for change in report.get("attraction_adjustments", []):
        add("ATTRACTION_COUNT_ADJUSTED", f"day:{change['day_index']}",
            f"第{change['day_index'] + 1}天经排程与约束调整，景点由{change['before_count']}个减少为{change['after_count']}个，原数量未保留",
            "如需保留原数量，请调整每日时间或景点选择后重新核验", False)
    for target in report.get("attraction_targets", []):
        if not target["met"]:
            add("ATTRACTION_TARGET_UNMET", f"day:{target['day_index']}",
                f"第{target['day_index'] + 1}天要求{target['target_count']}个景点，实际安排{target['actual_count']}个，数量目标尚未满足",
                "请补充可用景点或调整每日时间后重新规划；当前行程仍可查看和编辑", False)
    for target in report.get("attraction_count_checks", []):
        if not target["met"]:
            scope = target["scope"]
            label = "全程" if scope == "trip" else f"第{int(scope.split(':')[1]) + 1}天"
            mode = "指定" if target["mode"] == "exact" else "最多"
            excess = target["actual_count"] > target["target_count"]
            action = ("请检查必去景点、固定预约或时间冲突，再调整数量或行程。"
                      if excess else "当前可信候选和可用时间内尚未排足，请调整要求或补充景点。")
            add("ATTRACTION_COUNT_CONFLICT", scope,
                f"{label}{mode}{target['target_count']}个景点，方案包含{target['actual_count']}个。", action)
    for day in plan.days:
        for attraction in day.attractions:
            if not valid_attraction(attraction):
                add("INVALID_POI", f"day:{day.day_index}", "景点身份或坐标无效", "重新选择可信景点")
    route_missing_days = []
    for day in report.get("day_checks", []):
        if day.get("route_minutes") is None:
            route_missing_days.append(day["day_index"] + 1)
        if request.constraints.max_inter_stop_walking_km is not None and day.get("inter_stop_walking_km") is None:
            add("WALKING_LIMIT_UNVERIFIED", f"day:{day['day_index']}", "无法核验指定步行上限",
                "稍后重试或调整交通要求", retryable=True)
    if route_missing_days:
        days = "、".join(f"第{index}天" for index in route_missing_days)
        add("ROUTE_UNAVAILABLE", "plan", f"{days}部分景点间路线暂不可用，Agent 已保留可继续调整的行程",
            "可直接查看行程；出发前确认交通，或在具体行程中调整景点", False, True)
    for index in report.get("degraded_days", []):
        add("RULE_FALLBACK", f"day:{index}", "模型未完成，本日使用可信景点规则安排", "核对安排或重新规划", False, True)
    for gap in report.get("data_gaps", []):
        if gap == "meal_pois_unavailable":
            add("MEAL_POI_UNAVAILABLE", "plan", "暂未获取到可信餐饮候选，未编造餐厅",
                "可稍后重试餐饮推荐或自行补充餐厅", False, True)
        elif gap.startswith("transport_predeparture_buffer_unverified:"):
            add("TRANSPORT_BUFFER_UNVERIFIED", "plan", "固定交通接驳仅按用户输入起止计算，尚未确认提前到站、安检和检票要求",
                "向承运方确认所需提前量并预留到站时间；当前不能保证赶上班次", False)
        elif gap.split(":", 1)[0] in {"arrival_endpoint_unknown", "departure_endpoint_unknown", "start_endpoint_unknown"}:
            reason, action = {
                "arrival_endpoint_unknown": ("抵达地点尚未确认，抵达后的首段接驳路线待核实", "补充实际到达车站、机场或其他抵达地点后重新核验"),
                "departure_endpoint_unknown": ("离开地点尚未确认，离开前的末段接驳路线待核实", "补充实际离开车站、机场或其他离开地点后重新核验"),
                "start_endpoint_unknown": ("当天出发地点尚未确认，首段接驳路线待核实", "补充当天酒店或其他实际出发地点后重新核验"),
            }[gap.split(":", 1)[0]]
            add("DATA_UNVERIFIED", "plan", reason, action, False)
        else:
            add("DATA_UNVERIFIED", "plan", gap, "出行前向官方来源确认", False)
    if plan.weather_notice:
        add("WEATHER_UNAVAILABLE", "plan", plan.weather_notice, "出行前查询天气", False, True)
    for notice in plan.enrichment_notices:
        if notice == "攻略资料检索已关闭，本次行程未使用知识库增强":
            add("RAG_DISABLED", "plan", notice, "如需攻略资料，请启用并配置知识库检索", False)
        elif notice == "部分攻略资料暂无可靠匹配，请以官方信息为准":
            add("RAG_NO_MATCH", "plan", notice, "可继续查看行程；以官方信息为准", False)
        else:
            add("RAG_UNAVAILABLE", "plan", notice, "可继续查看行程，攻略资料请稍后查询", False, True)
    blocking = any(i["blocking"] for i in issues)
    # Fixed product boundaries (reservation / in-attraction walking) remain visible,
    # but are not counted as a runtime outage on every otherwise complete request.
    degraded = any(
        i["code"] in {
            "RULE_FALLBACK", "RAG_UNAVAILABLE", "WEATHER_UNAVAILABLE",
            "ROUTE_UNAVAILABLE", "MEAL_POI_UNAVAILABLE", "ATTRACTION_COUNT_ADJUSTED", "ATTRACTION_TARGET_UNMET",
        }
        for i in issues
    )
    if report.get("time_policy_version") and report.get("feasibility_status") == "unverified":
        degraded = True
    report.update(completion_policy=POLICY, issues=issues,
                  outcome="draft" if blocking else "degraded" if degraded else "complete")
    return report
